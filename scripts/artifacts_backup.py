"""Semantic Artifacts recovery verification, independent of a running service.

Read only disposable SQLite copies. All returned inventories stay in encrypted
backup metadata; console receipts should contain aggregate counts only.
"""
import hashlib
import json
from pathlib import Path
import re
import shutil
import sqlite3
import tarfile
import tempfile


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def digest_file(path):
    value = hashlib.sha256()
    with path.open('rb') as stream:
        for block in iter(lambda: stream.read(8 * 2**20), b''):
            value.update(block)
    return value.hexdigest()


def version_digest(title, slug, format, source, sdk):
    # Match Go encoding/json's struct field order and default HTML escaping.
    value = json.dumps({'Title': title, 'Slug': slug, 'Format': format, 'Source': source,
                        'SDK': sdk, 'Media': {}}, ensure_ascii=False, separators=(',', ':'))
    for character, escaped in [('<', '\\u003c'), ('>', '\\u003e'), ('&', '\\u0026'),
                               ('\u2028', '\\u2028'), ('\u2029', '\\u2029')]:
        value = value.replace(character, escaped)
    return hashlib.sha256(value.encode()).hexdigest()


def deployment(stage):
    path = stage / 'cluster/deployments.json'
    if not path.is_file():
        return None
    found = [d for d in json.loads(path.read_text())['items']
             if d['metadata']['namespace'] == 'artifacts' and d['metadata']['name'] == 'artifacts']
    require(len(found) <= 1, 'Ambiguous Artifacts deployment inventory')
    return found[0] if found else None


def inspect_data(data, scratch):
    require(data.is_dir() and not data.is_symlink(), 'Missing Artifacts data directory')
    require((data / '.initialized').read_bytes() == b'artifacts-data-v1\n', 'Missing Artifacts initialization marker')
    database = data / 'artifacts.sqlite'
    require(database.is_file() and not database.is_symlink(), 'Missing Artifacts database')
    scratch.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='artifacts-check-', dir=scratch) as directory:
        target = Path(directory) / database.name
        for suffix in ['', '-wal', '-shm', '-journal']:
            source = database.with_name(database.name + suffix)
            if source.exists():
                require(source.is_file() and not source.is_symlink(), 'Unsafe Artifacts SQLite sidecar')
                shutil.copy2(source, target.with_name(target.name + suffix))
        with sqlite3.connect(target.as_uri() + '?mode=ro', uri=True, timeout=30) as db:
            require(db.execute('PRAGMA integrity_check').fetchall() == [('ok',)], 'Artifacts SQLite integrity failed')
            require(not db.execute('PRAGMA foreign_key_check').fetchall(), 'Artifacts foreign keys failed')
            require(db.execute('PRAGMA user_version').fetchone()[0] == 1, 'Unsupported Artifacts recovery schema')
            artifacts = db.execute('SELECT id,head,current FROM artifacts ORDER BY id').fetchall()
            rows = db.execute('''SELECT v.artifact_id,v.number,v.digest,v.source,v.title,v.slug,a.format,v.sdk_version
                                 FROM versions v JOIN artifacts a ON a.id=v.artifact_id ORDER BY v.artifact_id,v.number''').fetchall()
            for _, _, digest, source, title, slug, format, sdk in rows:
                require(digest == version_digest(title, slug, format, source, sdk), 'Artifacts immutable version digest differs')
            versions = [row[:4] for row in rows]
            numbers = {(a, n) for a, n, _, _ in versions}
            for artifact, head, current in artifacts:
                require((artifact, head) in numbers and (artifact, current) in numbers, 'Artifacts version pointer is missing')
                require(head == max(n for a, n in numbers if a == artifact), 'Artifacts head is inconsistent')
            receipts = {tuple(json.loads(row[0])[key] for key in ['artifact_id', 'version'])
                        for row in db.execute("SELECT receipt FROM requests WHERE operation IN ('create_artifact','add_version','restore_source')")}
            require(numbers == receipts, 'Artifacts publication receipt inventory is incomplete')
            inventory = {'artifacts': artifacts, 'versions': [[a, n, d, hashlib.sha256(s.encode()).hexdigest()]
                         for a, n, d, s in versions], 'media': []}
            tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            # Media tables arrive in a numbered future migration. Schema 1 must
            # contain no blob references, including standalone library media.
            require(not {'media', 'version_media'} & tables, 'Media schema requires an updated recovery verifier')
    return json.loads(json.dumps(inventory))


def verify_source(stage, image):
    receipt = stage / 'extras/artifacts-source.json'
    require(receipt.is_file() and not receipt.is_symlink(), 'Missing Artifacts release source receipt')
    info = json.loads(receipt.read_text())
    canonical = image if image.startswith('docker.io/library/') else 'docker.io/library/' + image
    require(info.get('image_reference') == canonical and re.fullmatch(r'docker.io/library/artifacts@sha256:[0-9a-f]{64}', canonical),
            'Artifacts source receipt does not match the captured image')
    require(re.fullmatch(r'[0-9a-f]{40}', info.get('git_revision', '')), 'Invalid Artifacts source revision')
    archive = stage / 'extras/artifacts-source.tar'
    require(archive.is_file() and not archive.is_symlink() and digest_file(archive) == info.get('sha256'),
            'Artifacts source archive differs from its release receipt')
    with tarfile.open(archive) as source:
        require(source.pax_headers.get('comment') == info['git_revision'], 'Artifacts source archive Git revision differs')
        require({'go.mod', 'go.sum', 'cmd/artifacts/main.go', 'web/viewer.ts', 'migrations/001_library.sql'} <= set(source.getnames()),
                'Artifacts source recovery archive is incomplete')
        require(all(not Path(m.name).is_absolute() and '..' not in Path(m.name).parts and (m.isfile() or m.isdir())
                    for m in source.getmembers()), 'Unsafe Artifacts source recovery member')
    return info


def verify_snapshot(stage, scratch):
    dep = deployment(stage)
    required = (stage / 'extras/artifacts-required.json').is_file()
    data = stage / 'files/artifacts-data'
    if dep is None:
        require(not required and not data.exists(), 'Required Artifacts deployment/data coverage is missing')
        return None  # Historical snapshot from before Artifacts onboarding.
    paths = {v['hostPath']['path'] for v in dep['spec']['template']['spec'].get('volumes', []) if 'hostPath' in v}
    require(paths == {'/mnt/primary/k3s-storage/artifacts-data'}, 'Artifacts hostPath coverage differs')
    report = json.loads((stage / 'capture.json').read_text())
    require('files/artifacts-data/artifacts.sqlite' in report['sqlite'], 'Artifacts database absent from SQLite inventory')
    observed = inspect_data(data, scratch)
    require(observed == report.get('artifacts'), 'Artifacts revision inventory differs from capture')
    image, = [c['image'] for c in dep['spec']['template']['spec']['containers'] if c['name'] == 'artifacts']
    verify_source(stage, image)
    return {'artifacts': len(observed['artifacts']), 'versions': len(observed['versions']), 'media': len(observed['media'])}
