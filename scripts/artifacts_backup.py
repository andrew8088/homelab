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
import unicodedata
from datetime import datetime


# Schema 4 adds only a rebuildable current Markdown index. Keep the
# authoritative source, receipt, binding and state inventories unchanged.
SUPPORTED_SCHEMAS = (1, 2, 3, 4, 5, 6)


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def digest_file(path):
    value = hashlib.sha256()
    with path.open('rb') as stream:
        for block in iter(lambda: stream.read(8 * 2**20), b''):
            value.update(block)
    return value.hexdigest()


def version_digest(title, slug, format, source, sdk, media=None, persistence='none', state_schema='', datasets=None):
    # Match Go encoding/json's struct field order and default HTML escaping.
    fields = {'Title': title, 'Slug': slug, 'Format': format, 'Source': source,
              'SDK': sdk, 'Media': dict(sorted((media or {}).items()))}
    if format == 'html':
        fields.update(Persistence=persistence, StateSchema=state_schema)
        if datasets:
            fields['Datasets'] = dict(sorted(datasets.items()))
    return hashlib.sha256(go_json(fields).encode()).hexdigest()


def go_json(fields):
    value = json.dumps(fields, ensure_ascii=False, separators=(',', ':'))
    for character, escaped in [('<', '\\u003c'), ('>', '\\u003e'), ('&', '\\u0026'),
                               ('\u2028', '\\u2028'), ('\u2029', '\\u2029')]:
        value = value.replace(character, escaped)
    return value


def deployment(stage):
    path = stage / 'cluster/deployments.json'
    if not path.is_file():
        return None
    found = [d for d in json.loads(path.read_text())['items']
             if d['metadata']['namespace'] == 'artifacts' and d['metadata']['name'] == 'artifacts']
    require(len(found) <= 1, 'Ambiguous Artifacts deployment inventory')
    return found[0] if found else None


def inspect_data(data, scratch):
    try:
        return _inspect_data(data, scratch)
    except (sqlite3.Error, UnicodeError, ValueError, TypeError, KeyError, RecursionError):
        # Driver/parser errors can contain user text. Never send those to logs.
        raise RuntimeError('Artifacts semantic recovery verification failed') from None


def _inspect_data(data, scratch):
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
            require(schema in SUPPORTED_SCHEMAS, 'Unsupported Artifacts recovery schema')
            artifacts = db.execute('SELECT id,head,current FROM artifacts ORDER BY id').fetchall()
            contracts = {}
            if schema >= 3:
                contracts = {row[0]: row[1:] for row in db.execute('SELECT id,format,persistence,state_schema,owner_id,generation,archived_at FROM artifacts ORDER BY id')}
                for format, persistence, state_schema, owner, generation, _ in contracts.values():
                    require((format in ('markdown', 'html') or schema >= 5 and format == 'dataset') and persistence in ('none', 'kv') and isinstance(owner, str) and owner and type(generation) is int and 0 <= generation <= 9_000_000_000_000_000, 'Invalid Artifacts runtime contract')
                    require((persistence == 'none' and state_schema == '') or (format == 'html' and persistence == 'kv' and re.fullmatch(r'[A-Za-z][A-Za-z0-9_.-]{0,63}', state_schema)), 'Invalid Artifacts saved-data contract')
            rows = db.execute('''SELECT v.artifact_id,v.number,v.digest,v.source,v.title,v.slug,a.format,v.sdk_version
                                 FROM versions v JOIN artifacts a ON a.id=v.artifact_id ORDER BY v.artifact_id,v.number''')
            bindings = db.execute('SELECT artifact_id,number,alias,media_id FROM version_media ORDER BY artifact_id,number,alias').fetchall() if schema >= 2 else []
            maps = {}
            for artifact, number, alias, media_id in bindings:
                require(re.fullmatch(r'[A-Za-z][A-Za-z0-9_-]{0,63}', alias), 'Invalid Artifacts media alias')
                maps.setdefault((artifact, number), {})[alias] = media_id
            dashboards = {}
            first_bound = {}
            if schema >= 6:
                for artifact, version, alias, target, pin in db.execute(
                        'SELECT artifact_id,version,alias,dataset_id,revision FROM html_datasets'):
                    source_contract, target_contract = contracts[artifact], contracts[target]
                    require(source_contract[0] == 'html' and target_contract[0] == 'dataset' and
                            source_contract[3] == target_contract[3] and type(pin) is int and pin >= 0 and
                            re.fullmatch(r'[A-Za-z][A-Za-z0-9_-]{0,63}', alias), 'Invalid HTML dataset binding')
                    entries = dashboards.setdefault((artifact, version), {})
                    require(alias not in entries and len(entries) < 8, 'Invalid HTML dataset alias count')
                    entries[alias] = {'artifact_id': target, 'revision': pin or 'current'}
                    first_bound[artifact] = min(first_bound.get(artifact, version), version)
            versions = []
            numbers = set()
            heads = {}
            for artifact, number, digest, source, title, slug, format, sdk in rows:
                media_map = maps.get((artifact, number), {})
                require(schema >= 3 or format == 'markdown', 'Unsupported historical Artifacts HTML contract')
                persistence, state_schema = contracts[artifact][1:3] if schema >= 3 else ('none', '')
                require(len(media_map) <= 64 and digest == version_digest(title, slug, format, source, sdk, media_map, persistence, state_schema, dashboards.get((artifact, number))), 'Artifacts immutable version digest differs')
                versions.append([artifact, number, digest, hashlib.sha256(source.encode()).hexdigest()])
                numbers.add((artifact, number))
                heads[artifact] = max(heads.get(artifact, 0), number)
            for key, entries in dashboards.items():
                require(key in numbers and all(binding['revision'] == 'current' or
                        (binding['artifact_id'], binding['revision']) in numbers for binding in entries.values()),
                        'Missing HTML dataset version')
            for artifact, head, current in artifacts:
                if artifact in first_bound and current >= first_bound[artifact]:
                    require(db.execute("SELECT 1 FROM events WHERE owner_id=? AND artifact_id=? AND version=? AND operation='activate'",
                                       (contracts[artifact][3], artifact, current)).fetchone(), 'HTML activation is missing')
                pending = current == 0 and schema >= 3 and (contracts[artifact][:2] == ('html', 'kv') or artifact in first_bound)
                require((artifact, head) in numbers and (pending or (artifact, current) in numbers), 'Artifacts version pointer is missing')
                require(head == heads[artifact], 'Artifacts head is inconsistent')
                if schema >= 5 and contracts[artifact][0] == 'dataset':
                    require(current == head, 'Dataset current pointer differs from head')
            receipts = {tuple(json.loads(row[0])[key] for key in ['artifact_id', 'version'])
                        for row in db.execute("SELECT receipt FROM requests WHERE operation IN ('create_artifact','copy_artifact','add_version','restore_source','append_records','correct_records')")}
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
            if schema >= 3:
                inventory['contracts'] = [[key, *value] for key, value in contracts.items()]
                inventory.update(inspect_state(db, contracts, numbers))
            if schema >= 5:
                inventory['datasets'] = inspect_datasets(db, contracts)
    return json.loads(json.dumps(inventory))


def state_key(key):
    require(isinstance(key, str) and 0 < len(key.encode('utf8')) <= 256 and
            not any(unicodedata.category(c) == 'Cc' for c in key), 'Invalid Artifacts saved-data key')


def state_value(raw):
    """Validate bounded JSON without converting arbitrary numbers to host floats."""
    try:
        require(isinstance(raw, str) and 0 < len(raw.encode('utf8')) <= 65536, 'Invalid Artifacts saved-data value size')
        def invalid_constant(_):
            raise ValueError('non-JSON number')
        value = json.loads(raw, parse_int=lambda _: 0, parse_float=lambda _: 0, parse_constant=invalid_constant)
        pending = [(value, 0)]
        while pending:
            item, depth = pending.pop()
            if isinstance(item, str):
                item.encode('utf8')  # Reject lone escaped Unicode surrogates.
            if isinstance(item, (list, dict)):
                require(depth < 32, 'Artifacts saved-data JSON depth exceeds 32')
                if isinstance(item, dict):
                    for key in item:
                        key.encode('utf8')
                    item = item.values()
                pending.extend((child, depth + 1) for child in item)
        return len(raw.encode('utf8'))
    except (ValueError, TypeError, UnicodeError, RecursionError):
        raise RuntimeError('Invalid Artifacts saved-data JSON') from None


def inspect_state(db, contracts, versions):
    state, checkpoints, sizes, counts = [], [], {}, {}
    for owner, artifact, key, value, revision, tombstone in db.execute('SELECT owner_id,artifact_id,key,value,revision,tombstone FROM kv ORDER BY artifact_id,key'):
        contract = contracts.get(artifact)
        require(contract and contract[0:2] == ('html', 'kv') and owner == contract[3], 'Artifacts saved-data owner differs')
        state_key(key)
        size = state_value(value)
        require(type(revision) is int and 0 < revision <= 9_000_000_000_000_000 and tombstone in (0, 1) and (not tombstone or value == 'null'), 'Invalid Artifacts saved-data revision or tombstone')
        sizes[artifact] = sizes.get(artifact, 0) + len(key.encode()) + size + 128
        require(sizes[artifact] <= 5 * 2**20, 'Artifacts saved-data quota exceeded')
        state.append([artifact, hashlib.sha256(key.encode()).hexdigest(), hashlib.sha256(value.encode()).hexdigest(), revision, tombstone])
    for number, owner, artifact, version, generation, schema, reason, snapshot, created in db.execute('SELECT id,owner_id,artifact_id,version,generation,state_schema,reason,snapshot,created_at FROM checkpoints ORDER BY id'):
        contract = contracts.get(artifact)
        require(contract and contract[0:2] == ('html', 'kv') and owner == contract[3] and schema == contract[2] and 0 <= generation <= contract[4] and (version == 0 or (artifact, version) in versions), 'Artifacts checkpoint contract differs')
        require(reason in ('activation', 'data_restore') and len(snapshot.encode()) <= 16 * 2**20 and isinstance(created, str) and created.endswith('Z'), 'Invalid Artifacts checkpoint metadata')
        try:
            datetime.fromisoformat(created)
        except ValueError:
            raise RuntimeError('Invalid Artifacts checkpoint date') from None
        require(db.execute('SELECT json_type(?)', (snapshot,)).fetchone()[0] == 'array', 'Invalid Artifacts checkpoint snapshot')
        counts[artifact] = counts.get(artifact, 0) + 1
        require(counts[artifact] <= 5, 'Artifacts checkpoint retention exceeded')
        keys, size = set(), 0
        # SQLite returns each value as JSON text. Avoid Python numeric coercion,
        # preserve large/exponent numbers, and validate exact serialized bytes.
        query = """SELECT type,json_extract(value,'$.key'),value -> '$.value',json_extract(value,'$.revision'),
                   json_extract(value,'$.tombstone'),json_type(value,'$.revision'),json_type(value,'$.tombstone') FROM json_each(?)"""
        for kind, key, raw, revision, deleted, revision_type, tombstone_type in db.execute(query, (snapshot,)):
            require(kind == 'object', 'Invalid Artifacts checkpoint entry')
            state_key(key)
            require(key not in keys and revision_type == 'integer' and type(revision) is int and 0 < revision <= 9_000_000_000_000_000 and tombstone_type in ('true', 'false') and (not deleted or raw == 'null'), 'Invalid Artifacts checkpoint key or revision')
            keys.add(key)
            size += len(key.encode()) + state_value(raw) + 128
            require(size <= 5 * 2**20, 'Artifacts checkpoint quota exceeded')
        checkpoints.append([number, artifact, version, generation, schema, reason, hashlib.sha256(snapshot.encode()).hexdigest(), created])
    return {'state': state, 'checkpoints': checkpoints}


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
    result = {'artifacts': len(observed['artifacts']), 'versions': len(observed['versions']), 'media': len(observed['media'])}
    if 'state' in observed:
        result.update(state_keys=len(observed['state']), checkpoints=len(observed['checkpoints']))
    if fixture_descriptor(stage, observed) is not None:
        result['synthetic_fixture'] = True
    return result


def fixture_descriptor(stage, inventory):
    """Bind the permanent synthetic fixture to the cold capture's value hash.

    The registered descriptor contains immutable source/media hashes only. The
    current acknowledged value may change; derive its hash from this capture.
    """
    path = stage / 'extras/artifacts-fixture.json'
    requirement = stage / 'extras/artifacts-required.json'
    required = requirement.is_file() and json.loads(requirement.read_text()).get('synthetic_fixture_required') is True
    if not path.exists():
        require(not required, 'Required Artifacts synthetic fixture descriptor is missing')
        return None
    require(path.is_file() and not path.is_symlink() and path.stat().st_size <= 16 * 2**10, 'Unsafe Artifacts synthetic fixture descriptor')
    fixture = json.loads(path.read_text())
    require(set(fixture) == {'synthetic', 'artifact_id', 'current_version', 'key', 'versions', 'media'}, 'Invalid Artifacts synthetic fixture fields')
    artifact = fixture['artifact_id']
    require(fixture['synthetic'] is True and type(artifact) is int and artifact > 0 and fixture['current_version'] == 2 and fixture['key'] == 'counter', 'Invalid Artifacts synthetic fixture contract')
    require([artifact, 2, 2] in inventory['artifacts'], 'Artifacts synthetic fixture head/current differs')
    versions = fixture['versions']
    require(isinstance(versions, list) and len(versions) == 2, 'Invalid Artifacts synthetic versions')
    for number, version in enumerate(versions, 1):
        require(set(version) == {'version', 'digest'} and version['version'] == number and
                any(row[:3] == [artifact, number, version['digest']] for row in inventory['versions']), 'Artifacts synthetic immutable version differs')
    media = fixture['media']
    require(isinstance(media, list) and 2 <= len(media) <= 8, 'Invalid Artifacts synthetic media')
    for item in media:
        require(set(item) == {'id', 'sha256', 'size'} and any(row[:3] == [item['id'], item['sha256'], item['size']] for row in inventory['media']), 'Artifacts synthetic media differs')
    contract = next((row for row in inventory.get('contracts', []) if row[0] == artifact), [])
    require(contract[1:4] == ['html', 'kv', 'counter.v1'] and contract[-1] is None, 'Artifacts synthetic state contract differs')
    key_hash = hashlib.sha256(b'counter').hexdigest()
    rows = [row for row in inventory.get('state', []) if row[0:2] == [artifact, key_hash]]
    require(len(rows) == 1 and rows[0][4] == 0, 'Artifacts acknowledged synthetic counter is missing')
    require(any(row[1:3] == [artifact, 1] and row[5] == 'activation' for row in inventory.get('checkpoints', [])), 'Artifacts synthetic checkpoint is missing')
    return {**fixture, 'expected_value_sha256': rows[0][2]}


def inspect_datasets(db, contracts):
    """Recompute Go batch digests without parsing canonical JSON numbers as floats."""
    expected = {k for k, v in contracts.items() if v[0] == 'dataset'}
    require(expected == {r[0] for r in db.execute('SELECT artifact_id FROM dataset_schemas')},
            'Dataset schema inventory differs')
    inventory = []
    for artifact, body in db.execute('SELECT artifact_id,body FROM dataset_schemas ORDER BY artifact_id'):
        schema_hash = hashlib.sha256(body.encode()).hexdigest()
        previous, total, originals, last_seq = '', 0, 0, 0
        for number, source, digest in db.execute(
                'SELECT number,source,digest FROM versions WHERE artifact_id=? ORDER BY number', (artifact,)):
            meta = json.loads(source)
            require(meta['schema_digest'] == schema_hash and meta.get('parent_digest', '') == previous,
                    'Dataset manifest chain differs')
            previous = digest
            batch = hashlib.sha256(b'[')
            records = db.execute('''SELECT seq,record_id,data,ingested_at,writer,digest,supersedes,reason
                                    FROM dataset_records WHERE artifact_id=? AND revision=? ORDER BY seq''',
                                 (artifact, number))
            for i, (seq, rid, data, stamp, writer, content, supersedes, reason) in enumerate(records):
                require(seq > last_seq and hashlib.sha256(data.encode()).hexdigest() == content,
                        'Dataset record digest or order differs')
                last_seq = seq
                total += 1
                originals += supersedes is None
                fields = dict(revision=number, ingested_at=stamp, writer=writer, digest=content)
                if supersedes is not None:
                    fields.update(supersedes=supersedes, reason=reason)
                prefix = go_json(dict(record_id=rid))[:-1] + ',"data":'
                if i:
                    batch.update(b',')
                batch.update((prefix + data + ',' + go_json(fields)[1:]).encode())
            batch.update(b']')
            require(batch.hexdigest() == meta['batch_digest'] and meta['history_count'] == total
                    and meta['record_count'] == originals, 'Dataset batch or counts differ')
        inventory.append([artifact, schema_hash, previous, total, originals])
    return inventory
