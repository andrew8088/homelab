"""Filesystem primitives shared by homelab backup jobs (Linux, root-owned state)."""
import collections
import contextlib
import ctypes
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import sqlite3
import stat


class Changed(RuntimeError):
    pass


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def signature(s):
    return [s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns,
            s.st_mode, s.st_uid, s.st_gid]


def legacy_signature(s):
    return signature(s)[:5]


def relative(value, allow_root=False):
    if allow_root and value == '.':
        return value
    parts = PurePosixPath(value).parts
    require(bool(parts) and not value.startswith('/') and str(PurePosixPath(value)) == value
            and all(p not in ['.', '..'] for p in parts) and '\x00' not in value, 'Unsafe relative path')
    value.encode('utf-8')
    return value


@contextlib.contextmanager
def directory(root, value='.'):
    relative(value, True)
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_NOATIME
    fd = os.open(root, flags)
    try:
        device = os.fstat(fd).st_dev
        if value != '.':
            for component in PurePosixPath(value).parts:
                child = os.open(component, flags, dir_fd=fd)
                os.close(fd)
                fd = child
                require(os.fstat(fd).st_dev == device, 'Nested filesystem refused')
        yield fd
    finally:
        os.close(fd)


@contextlib.contextmanager
def regular(root, value):
    path = PurePosixPath(relative(value))
    with directory(root, str(path.parent)) as parent:
        fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NOATIME, dir_fd=parent)
        try:
            require(stat.S_ISREG(os.fstat(fd).st_mode) and os.fstat(fd).st_dev == os.fstat(parent).st_dev,
                    'Expected regular file on the same filesystem')
            yield fd, parent, path.name
        finally:
            os.close(fd)


def metadata(s, xattr_target, link_target=None):
    result = {'mode': stat.S_IMODE(s.st_mode), 'uid': s.st_uid, 'gid': s.st_gid, 'mtime_ns': s.st_mtime_ns}
    if stat.S_ISREG(s.st_mode):
        result.update(type='file', size=s.st_size)
    elif stat.S_ISDIR(s.st_mode):
        result['type'] = 'directory'
    elif stat.S_ISLNK(s.st_mode):
        result.update(type='symlink', target=link_target)
    else:
        raise RuntimeError('Unsupported special file')
    if isinstance(xattr_target, int):
        attrs = {n: os.getxattr(xattr_target, n) for n in sorted(os.listxattr(xattr_target))}
    else:
        attrs = {n: os.getxattr(xattr_target, n, follow_symlinks=False)
                 for n in sorted(os.listxattr(xattr_target, follow_symlinks=False))}
    result['xattrs'] = {n: hashlib.sha256(v).hexdigest() for n, v in attrs.items()}
    return result


def inspect(fd, parent, name):
    before = signature(os.fstat(fd))
    result = metadata(os.fstat(fd), fd)
    if before != signature(os.fstat(fd)) or before != signature(os.stat(name, dir_fd=parent, follow_symlinks=False)):
        raise Changed('File identity or metadata changed while inspecting')
    return before, result


def scan(root, names):
    """Capture paths, metadata, and source identities without following symlinks."""
    result = {}
    device = Path(root).stat().st_dev
    for name in names:
        relative(name)
        require('/' not in name, 'Top-level scope must be an explicit name')
        with directory(root, name):
            pass
        def fail(error):
            raise error
        for parent, dirs, files, parent_fd in os.fwalk(Path(root) / name, follow_symlinks=False, onerror=fail):
            require(os.fstat(parent_fd).st_dev == device, 'Nested filesystem refused')
            entries = [('.', os.fstat(parent_fd))]
            for child in list(dirs):
                s = os.stat(child, dir_fd=parent_fd, follow_symlinks=False)
                require(s.st_dev == device, 'Nested filesystem refused')
                if not stat.S_ISDIR(s.st_mode):
                    dirs.remove(child)
                    entries.append((child, s))
            entries.extend((child, os.stat(child, dir_fd=parent_fd, follow_symlinks=False)) for child in files)
            for child, s in entries:
                require(s.st_dev == device, 'Nested filesystem refused')
                path = Path(parent) if child == '.' else Path(parent) / child
                rel = relative(str(path.relative_to(root)))
                before = signature(s)
                if stat.S_ISDIR(s.st_mode):
                    md = metadata(s, parent_fd)
                    require(before == signature(os.fstat(parent_fd)), 'Directory changed while inspecting')
                elif stat.S_ISREG(s.st_mode):
                    fd = os.open(child, os.O_RDONLY | os.O_NOFOLLOW | os.O_NOATIME, dir_fd=parent_fd)
                    try:
                        actual, md = inspect(fd, parent_fd, child)
                        if actual != before:
                            raise Changed('File changed during inventory')
                    finally:
                        os.close(fd)
                elif stat.S_ISLNK(s.st_mode):
                    md = metadata(s, f'/proc/self/fd/{parent_fd}/{child}', os.readlink(child, dir_fd=parent_fd))
                    if before != signature(os.stat(child, dir_fd=parent_fd, follow_symlinks=False)):
                        raise Changed('Symlink changed during inventory')
                else:
                    raise RuntimeError('Special files are outside backup scope')
                require(rel not in result, 'Duplicate inventory path')
                result[rel] = {'signature': before, 'metadata': md, 'links': s.st_nlink,
                               'allocated': s.st_blocks * 512}
    return result


def digest_fd(fd, expected=None, cold=False):
    before = signature(os.fstat(fd))
    if expected is not None and before != expected:
        raise Changed('File changed before hashing')
    if cold and hasattr(os, 'posix_fadvise'):
        os.posix_fadvise(fd, 0, 0, os.POSIX_FADV_DONTNEED)
    os.lseek(fd, 0, os.SEEK_SET)
    h = hashlib.sha256()
    while True:
        block = os.read(fd, 8 * 2**20)
        if not block:
            break
        h.update(block)
    if before != signature(os.fstat(fd)):
        raise Changed('File changed while hashing')
    return h.hexdigest()


def digest_file(path):
    with regular(path.parent, path.name) as (fd, parent, name):
        value = digest_fd(fd)
        inspect(fd, parent, name)
        return value


def syncfs(path):
    with directory(path) as fd:
        libc = ctypes.CDLL(None, use_errno=True)
        if libc.syncfs(fd) != 0:
            raise OSError(ctypes.get_errno(), 'Filesystem flush failed')


def atomic_json(path, value):
    temporary = path.with_name(path.name + '.tmp')
    with temporary.open('w') as stream:
        json.dump(value, stream, indent=2)
        stream.write('\n')
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, path)
    with directory(path.parent) as fd:
        os.fsync(fd)


def copy_attributes(source_fd, target_fd, expected):
    require(metadata(os.fstat(source_fd), source_fd) == expected, 'Source attributes changed')
    os.fchown(target_fd, expected['uid'], expected['gid'])
    os.fchmod(target_fd, expected['mode'])
    raw = {n: os.getxattr(source_fd, n) for n in os.listxattr(source_fd)}
    for name in os.listxattr(target_fd):
        if name not in raw:
            os.removexattr(target_fd, name)
    for name, value in raw.items():
        os.setxattr(target_fd, name, value)
    os.utime(target_fd, ns=(os.fstat(source_fd).st_atime_ns, expected['mtime_ns']))
    require(metadata(os.fstat(target_fd), target_fd) == expected, 'Copied attributes differ')


class Integrity:
    """Verified inode state; controlled link/unlink operations may advance ctime."""
    def __init__(self, path):
        self.db = sqlite3.connect(path)
        self.db.execute('PRAGMA journal_mode=WAL')
        self.db.execute('CREATE TABLE IF NOT EXISTS proof(dev INTEGER,ino INTEGER,sig TEXT,metadata TEXT,sha TEXT,PRIMARY KEY(dev,ino))')

    def known(self, sig, md, sha):
        row = self.db.execute('SELECT sig,metadata,sha FROM proof WHERE dev=? AND ino=?', sig[:2]).fetchone()
        return bool(row and json.loads(row[0]) == sig and json.loads(row[1]) == md and row[2] == sha)

    def remember(self, sig, md, sha):
        self.db.execute('INSERT OR REPLACE INTO proof VALUES (?,?,?,?,?)',
                        (*sig[:2], json.dumps(sig), json.dumps(md), sha))

    def get(self, sig):
        row = self.db.execute('SELECT sig,metadata,sha FROM proof WHERE dev=? AND ino=?', sig[:2]).fetchone()
        return (json.loads(row[0]), json.loads(row[1]), row[2]) if row else None

    def forget(self, sig):
        self.db.execute('DELETE FROM proof WHERE dev=? AND ino=?', sig[:2])

    def certify(self, fd, parent, name, md, sha, legacy=None):
        sig, current = inspect(fd, parent, name)
        require(current == md, 'Previous snapshot metadata differs from its manifest')
        if self.known(sig, md, sha):
            return sig, False
        inherited = bool(legacy and legacy['destination'] == sig[:5] and legacy['metadata'] == md and legacy['sha256'] == sha)
        if not inherited:
            require(digest_fd(fd, sig, cold=True) == sha, 'Previous snapshot content differs from its verified manifest')
            inspect(fd, parent, name)
        self.remember(sig, md, sha)
        return sig, not inherited

    def controlled(self, fd, before, md, sha):
        after = signature(os.fstat(fd))
        require(all(after[i] == before[i] for i in range(8) if i != 4)
                and metadata(os.fstat(fd), fd) == md, 'Content identity or metadata changed during link operation')
        self.remember(after, md, sha)

    def commit(self):
        self.db.commit()

    def close(self):
        self.db.commit()
        self.db.close()


def discard_tree(root, allowed_parent, integrity):
    """Remove one explicitly authorized tree; never follow a directory symlink.

    Retained hard-link inode proofs advance only when the pre-unlink proof was
    valid. Unknown/mismatched proofs are invalidated, never silently refreshed.
    Callers must validate the run marker and retention gate before calling.
    """
    require(root.parent == allowed_parent and root.resolve() == root and allowed_parent.resolve() == allowed_parent
            and root.is_dir() and not root.is_symlink(), 'Unsafe cleanup root')
    device = root.stat().st_dev
    removed = collections.Counter()
    def fail(error):
        raise error
    for parent, dirs, files, parent_fd in os.fwalk(root, topdown=False, follow_symlinks=False, onerror=fail):
        require(os.fstat(parent_fd).st_dev == device, 'Nested filesystem refused during cleanup')
        for name in files + dirs:
            current = os.stat(name, dir_fd=parent_fd, follow_symlinks=False)
            require(current.st_dev == device, 'Nested filesystem refused during cleanup')
            if stat.S_ISDIR(current.st_mode):
                os.rmdir(name, dir_fd=parent_fd)
                removed['directories'] += 1
            elif stat.S_ISLNK(current.st_mode):
                os.unlink(name, dir_fd=parent_fd)
                removed['symlinks'] += 1
            elif stat.S_ISREG(current.st_mode):
                fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NOATIME, dir_fd=parent_fd)
                try:
                    before, md = inspect(fd, parent_fd, name)
                    links = os.fstat(fd).st_nlink
                    proof = integrity.get(before)
                    valid = bool(proof and proof[0] == before and proof[1] == md)
                    os.unlink(name, dir_fd=parent_fd)
                    require(os.fstat(fd).st_nlink == links - 1, 'Unexpected hard-link count after cleanup')
                    if valid and os.fstat(fd).st_nlink:
                        integrity.controlled(fd, before, md, proof[2])
                    else:
                        integrity.forget(before)
                finally:
                    os.close(fd)
                removed['files'] += 1
            else:
                raise RuntimeError('Special file refused during cleanup')
        os.fsync(parent_fd)
        integrity.commit()
    with directory(allowed_parent) as parent_fd:
        os.rmdir(root.name, dir_fd=parent_fd)
        os.fsync(parent_fd)
    integrity.commit()
    return dict(removed)
