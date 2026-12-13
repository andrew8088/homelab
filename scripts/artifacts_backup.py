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


def version_digest(title, slug, format, source, sdk, media=None):
    # Match Go encoding/json's struct field order and default HTML escaping.
    value = json.dumps({'Title': title, 'Slug': slug, 'Format': format, 'Source': source,
                        'SDK': sdk, 'Media': dict(sorted((media or {}).items()))}, ensure_ascii=False, separators=(',', ':'))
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
    require((data / '.initialized').is_file() and not (data / '.initialized').is_symlink(), 'Unsafe Artifacts initialization marker')
    require((data / '.initialized').read_bytes() == b'artifacts-data-v1\n', 'Missing Artifacts initialization marker')
    require((data / 'blobs').is_dir() and not (data / 'blobs').is_symlink(), 'Missing Artifacts blob directory')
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
            schema = db.execute('PRAGMA user_version').fetchone()[0]
            require(schema in (1, 2), 'Unsupported Artifacts recovery schema')
            artifacts = db.execute('SELECT id,head,current FROM artifacts ORDER BY id').fetchall()
            rows = db.execute('''SELECT v.artifact_id,v.number,v.digest,v.source,v.title,v.slug,a.format,v.sdk_version
                                 FROM versions v JOIN artifacts a ON a.id=v.artifact_id ORDER BY v.artifact_id,v.number''')
            bindings = db.execute('SELECT artifact_id,number,alias,media_id FROM version_media ORDER BY artifact_id,number,alias').fetchall() if schema >= 2 else []
            maps = {}
            for artifact, number, alias, media_id in bindings:
                require(re.fullmatch(r'[A-Za-z][A-Za-z0-9_-]{0,63}', alias), 'Invalid Artifacts media alias')
                maps.setdefault((artifact, number), {})[alias] = media_id
            versions = []
            numbers = set()
            heads = {}
            for artifact, number, digest, source, title, slug, format, sdk in rows:
                media_map = maps.get((artifact, number), {})
                require(len(media_map) <= 64 and digest == version_digest(title, slug, format, source, sdk, media_map), 'Artifacts immutable version digest differs')
                versions.append([artifact, number, digest, hashlib.sha256(source.encode()).hexdigest()])
                numbers.add((artifact, number))
                heads[artifact] = max(heads.get(artifact, 0), number)
            for artifact, head, current in artifacts:
                require((artifact, head) in numbers and (artifact, current) in numbers, 'Artifacts version pointer is missing')
                require(head == heads[artifact], 'Artifacts head is inconsistent')
            receipts = {tuple(json.loads(row[0])[key] for key in ['artifact_id', 'version'])
                        for row in db.execute("SELECT receipt FROM requests WHERE operation IN ('create_artifact','add_version','restore_source')")}
            require(numbers == receipts, 'Artifacts publication receipt inventory is incomplete')
            inventory = {'artifacts': artifacts, 'versions': versions, 'media': []}
            tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if schema == 1:
                require(not {'media', 'version_media'} & tables, 'Media schema requires an updated recovery verifier')
            else:
                require(not db.execute('SELECT 1 FROM version_media vm JOIN artifacts a ON a.id=vm.artifact_id JOIN media m ON m.id=vm.media_id WHERE a.owner_id!=m.owner_id LIMIT 1').fetchall(), 'Artifacts media owner differs')
                media = db.execute('SELECT id,digest,size,type,width,height,duration_ms FROM media ORDER BY id').fetchall()
                media_receipts = [json.loads(row[0]) for row in db.execute("SELECT receipt FROM requests WHERE operation='store_media'")]
                require({(m[0], m[1], m[2]) for m in media} == {(r['id'], r['sha256'], r['size']) for r in media_receipts}, 'Artifacts media receipt inventory is incomplete')
                verified = set()
                for media_id, digest, size, kind, width, height, duration in media:
                    require(re.fullmatch(r'm_[A-Za-z0-9_-]{22}', media_id) and re.fullmatch(r'[0-9a-f]{64}', digest), 'Invalid Artifacts media identity')
                    require(kind in ('image/png', 'image/jpeg', 'image/webp', 'video/mp4', 'video/webm') and size > 0 and width > 0 and height > 0 and duration >= 0, 'Invalid Artifacts media metadata')
                    blob = data / 'blobs' / digest[:2] / digest
                    require(blob.parent.is_dir() and not blob.parent.is_symlink() and blob.is_file() and not blob.is_symlink() and blob.stat().st_size == size, 'Referenced Artifacts blob is missing or differs')
                    if digest not in verified:
                        require(digest_file(blob) == digest, 'Referenced Artifacts blob hash differs')
                        verified.add(digest)
                inventory['media'] = media
                inventory['bindings'] = bindings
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
