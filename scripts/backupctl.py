#!/usr/bin/env python3
"""Root-only, gated backup operations on k3s-prod. No production restores."""
import argparse
import contextlib
import datetime as dt
import fcntl
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import signal
import stat
import subprocess
import sys
import time
import urllib.request
import uuid
from zoneinfo import ZoneInfo

import backup_fs as fs
from backup_policy import select
from backup_image_archive import image_reference

HERE = Path(__file__).resolve().parent


def module(name, file):
    spec = importlib.util.spec_from_file_location(name, HERE / file)
    result = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(result)
    return result


bulk = module('bulk', 'incremental-bulk-backup.py')
recovery = module('recovery', 'manual-recovery-backup.py')
LOCAL = Path('/var/lib/homelab-backup')
CONFIG = Path('/etc/homelab-backup/monitoring.json')
STATE = bulk.STATE
ARTIFACTS = Path('/mnt/primary/.homelab-backup-artifacts')
TAG = 'automated-recovery-v1'
BASELINE = '20261207T160553Z'
KNOWN_BULK = {BASELINE: '33cdb7df7a8c4317fe648f1cfb3a42d8c07de23351ba5955bc6e9edc317640a9',
              '20261208T144729Z': '1bfec5b40523fed01649d631765b44479bffbfa37cd5052221971a5d218780a7'}
ZONE = ZoneInfo('America/Toronto')
GATES = ['incremental-trial', 'isolated-restore', 'clean-vm-rehearsal', 'alerts-tested']


def now():
    return dt.datetime.now(dt.timezone.utc)


def run_id():
    return now().strftime('%Y%m%dT%H%M%SZ')


def log(message):
    print(now().isoformat(), message, flush=True)


def write(path, value):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fs.atomic_json(path, value)


def read(path):
    return json.loads(path.read_text())


def execute(args, timeout=7200):
    # stdout/stderr can include recovery credentials; never relay failures.
    p = subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout)
    fs.require(p.returncode == 0, f'{Path(args[0]).name} failed ({p.returncode}); private output withheld')
    return p.stdout.decode()


def mount(destination):
    point = '/mnt/' + destination
    fs.require(os.path.ismount(point), f'{destination} drive is not mounted')
    fs.require(execute(['findmnt', '-rn', '-o', 'UUID', '--target', point]).strip() == bulk.UUIDS[point],
               f'{destination} drive identity mismatch')
    fs.require(Path(point).resolve() == Path(point), 'Mount path is a symlink')


def capacity(destination, reserve=200 * 2**30):
    mount(destination)
    free = shutil.disk_usage('/mnt/' + destination).free
    fs.require(free >= reserve, f'{destination}: free space below reserve; no emergency pruning')
    if destination == 'backup' and free < 500 * 2**30:
        log(destination + ': free space below 500 GiB warning threshold')
        ping('backup-space', 'fail', optional=True)
    elif destination == 'backup':
        ping('backup-space', optional=True)
    return free


def config():
    s = CONFIG.lstat()
    fs.require(stat.S_ISREG(s.st_mode) and s.st_uid == 0 and stat.S_IMODE(s.st_mode) == 0o600,
               'Monitoring configuration must be root-owned mode 0600')
    return read(CONFIG)


def ping(check, phase='', optional=False):
    if not CONFIG.exists() and optional:
        return
    checks = config()['checks']
    if check not in checks and optional:
        return
    token = checks[check]
    fs.require(re.fullmatch(r'[a-f0-9-]{36}', token) is not None, 'Invalid healthcheck identifier')
    # Only the check UUID is configured. No credentials or logs in request body.
    url = 'https://hc-ping.com/' + token + (('/' + phase) if phase else '')
    for attempt in range(3):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, data=b'', method='POST'), timeout=15) as response:
                fs.require(response.status == 200, 'Monitoring ping rejected')
            return
        except Exception:
            if attempt == 2:
                raise RuntimeError('Monitoring delivery failed; check connectivity and private configuration') from None
            time.sleep(2)


@contextlib.contextmanager
def monitored(check, required=False, health_key=None):
    ping(check, 'start', optional=not required)
    try:
        yield
    except BaseException:
        if check in ['restore', 'verification']:
            verification_health(health_key or check, False)
        try:
            ping(check, 'fail', optional=not required)
        except Exception:
            log('Failure notification could not be delivered; missed-run monitoring remains independent')
        raise
    else:
        if check in ['restore', 'verification']:
            verification_health(health_key or check, True)
        ping(check, optional=not required)


def verification_health(check=None, passed=None, destination='backup'):
    path = LOCAL / 'verification-health.json'
    result = read(path) if path.exists() else {}
    if check is not None:
        key = ('verification-' + destination) if check == 'verification' else check
        result[key] = {'passed': passed, 'time_utc': now().isoformat()}
        if key.startswith('verification-') and result.get('verification', {}).get('passed') is False:
            destinations = [result.get('verification-' + name, {}).get('passed') for name in ('backup', 'vault')]
            if destinations == [True, True]:
                del result['verification']
        write(path, result)
    return all(row.get('passed') is True for row in result.values())


def gates():
    results = {}
    for name in GATES:
        path = STATE / (name + '.json')
        results[name] = path.is_file() and read(path).get('passed') is True
    return results


def require_gates():
    missing = [k for k, v in gates().items() if not v]
    fs.require(not missing, 'Activation/pruning blocked by gates: ' + ', '.join(missing))
    fs.require(CONFIG.exists(), 'Monitoring configuration is missing')
    fs.require(all(k in config()['checks'] for k in ['app', 'bulk', 'verification', 'restore', 'vault', 'backup-space']),
               'Required monitoring checks are missing')
    fs.require(config().get('onepassword_item'), 'Monitoring recovery reference is missing')
    nightly_path = STATE / 'nightly-last-success.json'
    nightly = read(nightly_path) if nightly_path.is_file() else {}
    run = nightly.get('run')
    fs.require(nightly.get('passed') is True and re.fullmatch(r'\d{8}T\d{6}Z', run or '') is not None,
               'A verified nightly completion is required')
    bulk_path = STATE / 'owned-bulk' / (run + '.json')
    bulk_proof = read(bulk_path) if bulk_path.is_file() else {}
    app_proof = app_records('backup').get(run, {})
    fs.require(app_proof.get('run') == run and bulk_proof.get('passed') is True and bulk_proof.get('run') == run,
               'Nightly completion does not match owned app and bulk receipts')
    vault_path = STATE / 'vault-last-success.json'
    vault = read(vault_path) if vault_path.is_file() else {}
    vault_run = vault.get('run')
    fs.require(re.fullmatch(r'\d{8}T\d{6}Z', vault_run or '') is not None,
               'A verified Vault completion with matching owned receipt is required')
    vault_bulk_path = STATE / 'owned-vault-bulk' / (vault_run + '.json')
    vault_bulk = read(vault_bulk_path) if vault_bulk_path.is_file() else {}
    fs.require(vault.get('passed') is True and vault_bulk.get('passed') is True and vault_bulk.get('run') == vault_run,
               'A verified Vault completion with matching owned receipt is required')
    vault_app_run = vault.get('app_run')
    vault_app = app_records('vault').get(vault_app_run, {})
    fs.require(re.fullmatch(r'\d{8}T\d{6}Z', vault_app_run or '') is not None
               and vault_app.get('run') == vault_app_run,
               'Vault completion has no matching verified app receipt')


def owned_receipts(destination='backup'):
    return STATE / ('app-' + destination)


def app_records(destination='backup'):
    directory = owned_receipts(destination)
    records = {}
    for p in sorted(directory.glob('*.json')):
        if re.fullmatch(r'\d{8}T\d{6}Z.json', p.name):
            r = read(p)
            fs.require(r.get('passed') is True and r.get('tag') == TAG, 'Unexpected app receipt')
            fs.require(re.fullmatch('[a-f0-9]{64}', r['snapshot_id']) is not None, 'Invalid snapshot proof')
            records[p.stem] = r
    return records


def restic(destination, *args, timeout=21600):
    mount(destination)
    return recovery.restic(destination, *args, timeout=timeout)


def app_progress(run, phase, **details):
    mount('backup')
    write(STATE / 'app-progress' / (run + '.json'), {'run': run, 'phase': phase,
          'updated_utc': now().isoformat(), **details})
    log('App recovery: ' + phase)


def extras(stage):
    """Capture autonomous source, host configuration, exact cached images/tools."""
    capacity('primary', 102 * 2**30)
    ARTIFACTS.mkdir(mode=0o700, exist_ok=True)
    source_info = read(ARTIFACTS / 'repository.json')
    archive_name = source_info.get('archive', 'repository.tar.gz')
    fs.require(Path(archive_name).name == archive_name, 'Unsafe repository archive reference')
    source = ARTIFACTS / archive_name
    fs.require(source.is_file() and not source.is_symlink(), 'Installed repository recovery archive is missing')
    fs.require(source_info['sha256'] == fs.digest_file(source), 'Recovery source archive differs from its receipt')
    target = stage / 'extras'
    target.mkdir(mode=0o700)
    recovery.copy_preserving(source, target / 'repository.tar.gz')
    write(target / 'repository.json', source_info)
    artifacts = module('artifacts_backup', 'artifacts_backup.py')
    dep = artifacts.deployment(stage)
    requirement = ARTIFACTS / 'artifacts-required.json'
    fs.require(dep is not None or not requirement.exists(), 'Required Artifacts deployment is missing from capture')
    if requirement.exists():
        recovery.copy_preserving(requirement, target / 'artifacts-required.json')
    fixture = ARTIFACTS / 'artifacts-fixture.json'
    fs.require(not requirement.exists() or not read(requirement).get('synthetic_fixture_required') or fixture.exists(), 'Required Artifacts synthetic fixture descriptor is missing')
    if dep is not None and fixture.exists():
        fs.require(fixture.is_file() and not fixture.is_symlink() and fixture.stat().st_size <= 16 * 2**10, 'Unsafe Artifacts synthetic fixture descriptor')
        recovery.copy_preserving(fixture, target / 'artifacts-fixture.json')
    if dep is not None:
        image, = [c['image'] for c in dep['spec']['template']['spec']['containers'] if c['name'] == 'artifacts']
        reference = image_reference(image)
        fs.require(re.fullmatch(r'docker.io/library/artifacts@sha256:[0-9a-f]{64}', reference), 'Artifacts release must be pinned')
        receipt = ARTIFACTS / 'artifacts' / (reference.split(':')[-1] + '.json')
        fs.require(receipt.is_file() and not receipt.is_symlink(), 'Artifacts recovery source receipt is missing')
        info = read(receipt)
        fs.require(info.get('image_reference') == reference, 'Artifacts source receipt image differs')
        fs.require(re.fullmatch(r'artifacts-source-[0-9a-f]{64}\.tar', info.get('archive', '')), 'Unsafe Artifacts source archive name')
        archive = receipt.parent / info['archive']
        fs.require(archive.is_file() and not archive.is_symlink() and fs.digest_file(archive) == info['sha256'], 'Artifacts recovery source hash differs')
        recovery.copy_preserving(archive, target / 'artifacts-source.tar')
        recovery.copy_preserving(receipt, target / 'artifacts-source.json')
    recovery.copy_preserving(HERE, target / 'backup-tooling')
    # Dedicated Proxmox key has a server-side forced read-only export command.
    text = execute(['ssh', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=10',
                    '-o', 'StrictHostKeyChecking=yes', '-o', 'IdentitiesOnly=yes',
                    '-o', 'UserKnownHostsFile=/etc/homelab-backup/proxmox_known_hosts',
                    '-i', '/etc/homelab-backup/proxmox_config_ed25519',
                    'root@192.168.0.100', 'homelab-config-export'])
    exported = json.loads(text)
    fs.require(exported.get('vmid') == 201 and 'config' in exported, 'Unexpected VM configuration export')
    write(target / 'proxmox-vm201.json', exported)
    recovery.copy_preserving(Path('/usr/local/bin/k3s'), target / 'k3s')
    write(target / 'k3s-version.json', {'version': execute(['k3s', '--version']).strip()})
    listing = execute(['k3s', 'ctr', 'images', 'list'])
    entries = [line.split() for line in listing.splitlines()[1:] if line.strip()]
    fs.require(entries and all(len(row) >= 3 for row in entries), 'Invalid local image inventory')
    image_archive = module('image_archive', 'backup_image_archive.py')
    missing = image_archive.missing_groups(entries)
    write(target / 'image-inventory.json', {'cached_images': entries, 'recovered_public_blob_groups': missing})
    entries = [r for r in entries if r[2] not in missing]
    identity = '\n'.join(sorted(row[0] + ' ' + row[2] for row in entries)) + '\n'
    fingerprint = hashlib.sha256(identity.encode()).hexdigest()
    archive = ARTIFACTS / ('images-' + fingerprint + '.tar')
    proof = archive.with_suffix('.json')
    if not archive.exists():
        content_root = '/var/lib/rancher/k3s/agent/containerd/io.containerd.content.v1.content'
        upper_bound = int(execute(['du', '-sb', content_root]).split()[0]) + 2 * 2**30
        capacity('primary', 100 * 2**30 + upper_bound)
        temporary = archive.with_suffix('.partial')
        fs.require(not temporary.exists(), 'Image export was interrupted; inspect its partial file')
        execute(['k3s', 'ctr', 'images', 'export', '--local', '--skip-manifest-json', '--platform', 'linux/amd64', str(temporary),
                 *sorted(row[0] for row in entries)])
        sha = fs.digest_file(temporary)
        fs.syncfs(ARTIFACTS)
        os.rename(temporary, archive)
        write(proof, {'sha256': sha, 'fingerprint': fingerprint, 'inventory': identity})
    fs.require(read(proof)['sha256'] == fs.digest_file(archive), 'Cached image archive is damaged')
    os.link(archive, target / 'container-images.tar')
    recovery.copy_preserving(proof, target / 'container-images.json')
    for index, group in enumerate(missing.values()):
        key = hashlib.sha256(json.dumps(group, sort_keys=True).encode()).hexdigest()
        additional = ARTIFACTS / ('registry-image-' + key + '.tar')
        additional_proof = additional.with_suffix('.json')
        if not additional.exists():
            temporary = additional.with_suffix('.partial')
            info = image_archive.archive(group['entries'], temporary, group['repository'], group['registry'])
            fs.syncfs(ARTIFACTS)
            os.rename(temporary, additional)
            write(additional_proof, info)
        fs.require(read(additional_proof)['sha256'] == fs.digest_file(additional), 'Recovered image cache is damaged')
        os.link(additional, target / ('registry-image-' + str(index) + '.tar'))
        recovery.copy_preserving(additional_proof, target / ('registry-image-' + str(index) + '.json'))
    calibre = Path('/var/tmp/homelab-calibre-verify/calibre-9.20.0-x86_64.txz')
    fs.require(calibre.is_file(), 'Calibre offline verification utility is missing')
    recovery.copy_preserving(calibre, target / calibre.name)
    write(target / 'calibre-archive.json', {'sha256': fs.digest_file(calibre)})


def supervised_capture(run):
    """Bound capture duration and keep the OS-disk rollback journal authoritative."""
    path = LOCAL / 'logs' / (run + '-capture.log')
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with path.open('xb') as output:
        child = subprocess.Popen([sys.executable, str(HERE / 'manual-recovery-backup.py'),
                                  'capture', '--run', run], stdout=output, stderr=output, start_new_session=True)
        deadline = time.monotonic() + 2700
        try:
            while child.poll() is None:
                fs.require(time.monotonic() < deadline, 'Capture exceeded 45 minute limit')
                capacity('primary', 101 * 2**30)
                time.sleep(5)
            fs.require(child.returncode == 0, 'Capture failed; see private capture log and recovery journal')
        finally:
            if child.poll() is None:
                child.terminate()
                try:
                    child.wait(timeout=600)
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.wait()
            recovery.recover_paused(run)


def verify_app(run, destination, snapshot, target=None, reuse=False):
    """Read back all files and SQLite; PostgreSQL archive structure in no-network containers.

    This does not claim a full SQL/application restore. That has a separate gate.
    """
    size = json.loads(restic(destination, 'stats', snapshot, '--json', '--mode', 'restore-size'))['total_size']
    capacity('primary', 100 * 2**30 + size)
    target = target or recovery.VERIFY / run / destination
    if reuse:
        fs.require(target.is_dir() and not target.is_symlink() and target.resolve() == target,
                   'Unsafe existing private restore target')
    else:
        fs.require(not target.exists(), 'Verification target exists; refusing overwrite')
        app_progress(run, 'restoring-' + destination, snapshot_id=snapshot, bytes=size)
        restic(destination, 'restore', snapshot, '--target', str(target), '--verify')
    restored = target / str(recovery.STAGING / run).lstrip('/')
    # Bind verification to the authenticated repository, including when resuming
    # a restore whose final utility check failed. Never trust a self-written
    # manifest in an existing working directory.
    expected = json.loads(restic(destination, 'dump', snapshot, str(recovery.STAGING / run / 'file-manifest.json')))
    fs.require(read(restored / 'file-manifest.json') == expected, 'Restored manifest differs from sealed snapshot')
    app_progress(run, 'checking-restored-files-' + destination, entries=len(expected))
    fs.require(expected == recovery.file_manifest(restored), 'Restored content or metadata differs')
    report = read(restored / 'capture.json')
    app_progress(run, 'checking-sqlite-' + destination, databases=len(report['sqlite']))
    for name, counts in report['sqlite'].items():
        fs.relative(name)
        database = restored / name
        scratch_bytes = sum(p.stat().st_size for p in [database, database.with_name(database.name+'-wal'), database.with_name(database.name+'-journal')]
                            if p.is_file())
        capacity('primary', 100 * 2**30 + scratch_bytes)
        fs.require(recovery.sqlite_copy_check(database) == counts, 'Restored SQLite data differs')
    toc = 0
    app_progress(run, 'checking-postgres-archives-' + destination)
    for server in report['postgres']:
        fs.require('@sha256:' in server['image'], 'PostgreSQL verification requires a pinned image')
        for database in server['databases']:
            fs.relative(database['dump'])
            fs.require((restored / database['dump']).is_file(), 'Missing PostgreSQL dump')
            execute(['k3s', 'ctr', 'run', '--rm', '--mount',
                     f'type=bind,src={(restored / database["dump"]).parent},dst=/recovery,options=rbind:ro',
                     '--user', '0:0', '--memory-limit', str(512 * 2**20), '--cpus', '1',
                     image_reference(server['image']), 'hb-toc-' + uuid.uuid4().hex,
                     'pg_restore', '--list', '/recovery/' + Path(database['dump']).name])
            toc += 1
    artifacts = module('artifacts_backup', 'artifacts_backup.py').verify_snapshot(restored, recovery.VERIFY)
    result = {'passed': True, 'tag': TAG, 'run': run, 'snapshot_id': snapshot, 'destination': destination,
              'artifacts': artifacts,
              'artifacts_pause_seconds': report.get('artifacts_pause_seconds'),
              'files_and_metadata': len(expected), 'sqlite': len(report['sqlite']), 'postgres_archives': toc,
              'postgres_test': 'isolated archive TOC; full SQL/application restore is a separate gate',
              'stage_path': str(recovery.STAGING / run), 'logical_bytes': size,
              'image_archives': sorted({row['sha256'] for name, row in expected.items()
                  if name == 'extras/container-images.tar' or re.fullmatch(r'extras/registry-image-\d+.tar', name)}),
              'time_utc': now().isoformat()}
    write(owned_receipts(destination) / (run + '.json'), result)
    app_progress(run, 'complete-' + destination, snapshot_id=snapshot, passed=True)
    log(destination + ' encrypted snapshot readback passed')
    return result


def app_backup(run, captured=False):
    capacity('backup')
    recovery.preflight()
    stage = recovery.STAGING / run
    fs.require(not (STATE / 'app-created' / (run + '.json')).exists() and run not in app_records(),
               'This run already has an encrypted snapshot; verify it rather than creating another')
    fs.require(not json.loads(restic('backup', 'snapshots', '--json', '--tag', TAG + ',run=' + run)),
               'An encrypted snapshot already exists for this run')
    if captured:
        fs.require((stage / 'capture.json').is_file(), 'Only a completed capture can be packaged again')
        fs.require(read(stage / 'capture.json').get('completed_utc'), 'Capture is incomplete')
        recover()
        fs.require(all(not read(p) for p in recovery.JOURNALS.glob('*-paused.json')), 'A capture still has paused workloads')
        if (stage / 'extras').exists():
            registry = fs.Integrity(LOCAL / 'scratch-cleanup.sqlite')
            try:
                fs.discard_tree(stage / 'extras', stage, registry)
            finally:
                registry.close()
    else:
        fs.require(not stage.exists(), 'Capture path exists; use a new run or explicitly finish its completed capture')
        app_progress(run, 'capturing')
        supervised_capture(run)
    app_progress(run, 'archiving-recovery-dependencies')
    extras(stage)
    app_progress(run, 'sealing-file-manifest')
    recovery.write_json(stage / 'file-manifest.json', recovery.file_manifest(stage))
    estimated = sum(p.lstat().st_size for p in stage.rglob('*') if p.is_file() and not p.is_symlink())
    capacity('backup', 200 * 2**30 + estimated + 256 * 2**20)
    app_progress(run, 'writing-encrypted-snapshot')
    output = restic('backup', 'backup', '--json', '--host', 'k3s-prod', '--tag', TAG, '--tag', 'run=' + run, str(stage))
    summary = next(json.loads(line) for line in output.splitlines()
                   if json.loads(line).get('message_type') == 'summary')
    write(STATE / 'app-created' / (run + '.json'), summary)
    return verify_app(run, 'backup', summary['snapshot_id'])


def bulk_backup(run):
    bulk.preflight()
    STATE.mkdir(mode=0o700, exist_ok=True)
    result = bulk.Snapshot(run, previous=bulk.latest_snapshot(bulk.DESTINATION)).execute()
    write(STATE / 'owned-bulk' / (run + '.json'), {'passed': True, 'run': run,
          'manifest_sha256': result['verification']['manifest_sha256']})
    return result


def vault_sync(run, reuse_incomplete=None):
    capacity('vault')
    records = app_records()
    fs.require(records, 'No verified automated app snapshot to copy')
    app_run = max(records)
    source_id = records[app_run]['snapshot_id']
    size = records[app_run].get('logical_bytes')
    if size is None:
        size = json.loads(restic('backup', 'stats', source_id, '--json', '--mode', 'restore-size'))['total_size']
    capacity('vault', 200 * 2**30 + size + 256 * 2**20)
    restic('vault', 'copy', '--from-repo', '/mnt/backup/homelab-restic', '--from-password-file',
           '/etc/homelab-backup/backup.password', source_id)
    snapshots = json.loads(restic('vault', 'snapshots', '--json', '--tag', TAG + ',run=' + app_run))
    fs.require(len(snapshots) == 1, 'Ambiguous copied app snapshot')
    if app_run not in app_records('vault'):
        verify_app(app_run, 'vault', snapshots[0]['id'])
    trusted = bulk.latest_snapshot(bulk.DESTINATION)
    fs.require(trusted is not None, 'No completed bulk snapshot')
    destination = Path('/mnt/vault/homelab-bulk')
    state = Path('/mnt/vault/homelab-backup-state')
    bulk.preflight(destination, trusted['path'] / 'data', vault=True)
    state.mkdir(mode=0o700, exist_ok=True)
    registry = fs.Integrity(STATE / 'integrity.sqlite')
    try:
        result = bulk.Snapshot(run, trusted['path'] / 'data', destination, state,
                               bulk.latest_snapshot(destination), trusted, registry,
                               reuse_incomplete=reuse_incomplete).execute()
    finally:
        registry.close()
    write(STATE / 'owned-vault-bulk' / (run + '.json'), {'passed': True, 'run': run,
          'manifest_sha256': result['verification']['manifest_sha256']})
    write(STATE / 'vault-last-success.json', {'passed': True, 'run': run, 'app_run': app_run, 'time_utc': now().isoformat()})


def recover():
    results = []
    for path in recovery.JOURNALS.glob('*-paused.json'):
        if read(path):
            results.append(recovery.recover_paused(path.name.removesuffix('-paused.json')))
    return results


def restore_test(run=None):
    records = app_records()
    fs.require(records, 'No verified automated recovery snapshot')
    run = run or max(records)
    fs.require(run in records, 'Run has no verified app receipt')
    target = recovery.VERIFY / run / ('rehearsal-' + run_id())
    verify_app(run, 'backup', records[run]['snapshot_id'], target)
    restored = target / str(recovery.STAGING / run).lstrip('/')
    work = recovery.VERIFY / run / ('isolated-' + run_id())
    result = module('isolated', 'isolated-backup-restore.py').verify(restored, work, recovery)
    result.update(run=run, time_utc=now().isoformat())
    write(STATE / 'isolated-restore.json', result)
    return result


def cleanup_verified(run):
    """Remove only private scratch for a fully read-back encrypted snapshot.

    Recovery no longer depends on staging: its source, image archive and tool
    dependencies are all inside Restic. Vault later copies that sealed snapshot.
    """
    fs.require(run in app_records(), 'Scratch cleanup needs a verified app receipt')
    capacity('primary', 0)
    prune_artifact_cache()
    registry = fs.Integrity(LOCAL / 'scratch-cleanup.sqlite')
    try:
        for parent in [recovery.STAGING, recovery.VERIFY]:
            target = parent / run
            if target.exists():
                fs.discard_tree(target, parent, registry)
    finally:
        registry.close()


def prune_artifact_cache():
    """Bound reproducible image scratch; delete only archives sealed in verified sets.

    Keep current linked captures plus two newest cache archives per kind. Unknown
    files, partial exports and archives without a verified recovery copy stay.
    """
    fs.require(ARTIFACTS.is_dir() and ARTIFACTS.resolve() == ARTIFACTS, 'Unsafe artifact cache root')
    verified = {sha for row in app_records().values() for sha in row.get('image_archives', [])}
    removed = []
    for kind in ['images', 'registry-image']:
        paths = [p for p in ARTIFACTS.iterdir() if re.fullmatch(kind + r'-[a-f0-9]{64}.tar', p.name)
                 and p.is_file() and not p.is_symlink()]
        paths.sort(key=lambda p: p.stat().st_mtime_ns, reverse=True)
        for path in paths[2:]:
            proof = path.with_suffix('.json')
            if not proof.is_file() or proof.is_symlink():
                continue
            sha = read(proof).get('sha256')
            if sha not in verified:
                continue
            with fs.regular(ARTIFACTS, path.name) as (fd, parent, leaf):
                sig, md = fs.inspect(fd, parent, leaf)
                if os.fstat(fd).st_nlink != 1:
                    continue
                fs.require(os.fstat(fd).st_uid == 0 and fs.digest_fd(fd, sig) == sha, 'Cache cleanup proof mismatch')
                fs.inspect(fd, parent, leaf)
                os.unlink(leaf, dir_fd=parent)
                proof.unlink()
                os.fsync(parent)
                removed.append(path.name)
    return removed


def scrub(destination='backup'):
    mount(destination)
    root = Path('/mnt') / destination / 'homelab-bulk'
    state = Path('/mnt') / destination / 'homelab-backup-state'
    registry = fs.Integrity(state / 'integrity.sqlite')
    seen, total = {}, 0
    try:
        for path in sorted(root.iterdir()):
            if not re.fullmatch(r'\d{8}T\d{6}Z', path.name):
                continue
            snapshot = bulk.load_snapshot(path)
            inventory = fs.scan(path / 'data', bulk.NAMES)
            forward, reverse = {}, {}
            fs.require(set(inventory) == set(snapshot['manifest']), 'Scrub path set changed')
            for name, row in inventory.items():
                expected = snapshot['manifest'][name]
                fs.require(row['metadata'] == expected['metadata'], 'Scrub metadata mismatch')
                if row['metadata']['type'] != 'file':
                    continue
                with fs.regular(path / 'data', name) as (fd, parent, leaf):
                    sig, md = fs.inspect(fd, parent, leaf)
                    key = tuple(sig[:2])
                    original = tuple(snapshot['proofs'][name]['destination'][:2])
                    fs.require(forward.setdefault(original, key) == key and reverse.setdefault(key, original) == original,
                               'Scrub hard-link relationships differ')
                    if key in seen:
                        fs.require(seen[key] == (sig, md, expected['sha256']), 'Shared scrub inode differs')
                    else:
                        fs.require(fs.digest_fd(fd, sig, cold=True) == expected['sha256'], 'Full scrub checksum mismatch')
                        total += sig[2]
                        seen[key] = (sig, md, expected['sha256'])
                        registry.remember(sig, md, expected['sha256'])
                    fs.inspect(fd, parent, leaf)
            registry.commit()
        restic(destination, 'check', '--read-data')
        write(STATE / (destination + '-full-scrub.json'), {'passed': True, 'unique_files': len(seen),
              'bytes_read': total, 'time_utc': now().isoformat()})
    finally:
        registry.close()


def retention_enabled():
    path = LOCAL / 'retention-enabled.json'
    return path.is_file() and read(path).get('enabled') is True


def retention(execute_deletions=False, destination='backup'):
    mount(destination)
    if execute_deletions:
        require_gates()
        fs.require(retention_enabled(), 'Retention is disabled until activation')
        fs.require(verification_health(destination=destination), 'Retention held: latest full scrub or restore test failed')
        if destination == 'backup':
            adopt_known_bulk()
    app = app_records(destination)
    # Explicit snapshot IDs avoid Restic's path grouping of dated staging dirs.
    old_app = select(app, daily=14, weekly=8, monthly=12) if destination == 'backup' else select(app, recent=4, monthly=3)
    root = Path('/mnt') / destination / 'homelab-bulk'
    owner = STATE / ('owned-bulk' if destination == 'backup' else 'owned-vault-bulk')
    candidates = {}
    for p in owner.glob('*.json'):
        proof = read(p)
        fs.require(re.fullmatch(r'\d{8}T\d{6}Z', p.stem) is not None and proof.get('passed') is True,
                   'Invalid automation ownership receipt')
        snapshot = bulk.load_snapshot(root / p.stem)
        fs.require(proof['manifest_sha256'] == snapshot['complete']['verification']['manifest_sha256'],
                   'Bulk ownership proof does not match snapshot')
        candidates[p.stem] = snapshot
    released = BASELINE in candidates and len(set(candidates) - {BASELINE}) >= 2
    old_bulk = select(candidates, daily=7, weekly=4, monthly=3, protected=[] if released else [BASELINE]) if destination == 'backup' else select(candidates, recent=4, monthly=3)
    result = {'destination': destination, 'app_runs': old_app, 'bulk_runs': old_bulk, 'executed': False}
    if not execute_deletions:
        return result
    require_gates()
    fs.require(verification_health(destination=destination), 'Retention held: latest full scrub or restore test failed')
    live = {r['id']: r for r in json.loads(restic(destination, 'snapshots', '--json'))}
    for run in old_app:
        record = app[run]
        snap = live.get(record['snapshot_id'])
        fs.require(snap and TAG in snap.get('tags', []) and 'run=' + run in snap.get('tags', [])
                   and snap['paths'] == [record['stage_path']], 'App deletion scope mismatch')
    write(STATE / (destination + '-retention-plan.json'), result)
    for run in old_app:
        restic(destination, 'forget', app[run]['snapshot_id'])
        # Archive proof outside active selection; legacy receipts never selected.
        source = owned_receipts(destination) / (run + '.json')
        archive = STATE / 'expired' / ('app-' + destination) / source.name
        archive.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.rename(source, archive)
    if old_app:
        restic(destination, 'prune')
        restic(destination, 'check')
    registry = fs.Integrity(Path('/mnt') / destination / 'homelab-backup-state/integrity.sqlite')
    try:
        for run in old_bulk:
            fs.require(run != BASELINE or released, 'Baseline is protected until two replacements and all gates pass')
            fs.discard_tree(root / run, root, registry)
            source = owner / (run + '.json')
            archive = STATE / 'expired' / owner.name / source.name
            archive.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            os.rename(source, archive)
    finally:
        registry.close()
    result['executed'] = True
    return result


def adopt_known_bulk():
    """Only the two fingerprinted setup snapshots may enter approved retention.

    The baseline remains pinned until all gates and two verified replacements.
    Unknown/other legacy trees never become deletion candidates.
    """
    require_gates()
    fs.require(verification_health(), 'Known snapshot adoption held after failed verification')
    owner = STATE / 'owned-bulk'
    trial = '20261208T144729Z'
    receipt = STATE / 'incremental-trial.json'
    fs.require(receipt.is_file() and read(receipt).get('passed') is True
               and read(receipt).get('completed_run') == trial, 'Independent trial proof is missing')
    def adopt(run):
        path = owner / (run + '.json')
        if path.exists():
            return
        expired = STATE / 'expired' / 'owned-bulk' / path.name
        if expired.exists():
            fs.require(read(expired).get('manifest_sha256') == KNOWN_BULK[run], 'Expired setup receipt fingerprint changed')
            return
        snapshot = bulk.load_snapshot(bulk.DESTINATION / run)
        sha = snapshot['complete']['verification']['manifest_sha256']
        fs.require(sha == KNOWN_BULK[run], 'Known setup snapshot fingerprint changed')
        write(path, {'passed': True, 'run': run, 'manifest_sha256': sha,
                     'adopted_known_setup_snapshot': True, 'time_utc': now().isoformat()})
    adopt(trial)
    replacements = []
    for path in owner.glob('*.json'):
        if path.stem == BASELINE:
            continue
        fs.require(re.fullmatch(r'\d{8}T\d{6}Z', path.stem) is not None, 'Unsafe replacement receipt')
        proof = read(path)
        snapshot = bulk.load_snapshot(bulk.DESTINATION / path.stem)
        fs.require(proof.get('passed') is True and proof['manifest_sha256'] == snapshot['complete']['verification']['manifest_sha256'],
                   'Replacement verification proof differs')
        replacements.append(path.stem)
    if len(replacements) >= 2:
        adopt(BASELINE)


def nightly(run, scheduled=False):
    if scheduled:
        require_gates()
        previous = STATE / 'nightly-last-success.json'
        if previous.exists() and dt.datetime.fromisoformat(read(previous)['time_utc']).astimezone(ZONE).date() == now().astimezone(ZONE).date():
            log('A nightly run already completed today')
            return
    recover()
    with monitored('app', scheduled):
        app_backup(run)
    with monitored('bulk', scheduled):
        bulk_backup(run)
        write(STATE / 'nightly-last-success.json', {'passed': True, 'run': run, 'time_utc': now().isoformat()})
    cleanup_verified(run)
    if scheduled:
        if retention_enabled() and verification_health():
            retention(True)
        else:
            log('Retention held; new backups remain available')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('operation', choices=['nightly', 'app', 'verify-app', 'bulk', 'vault', 'scrub', 'restore-test', 'recover', 'retention', 'status', 'activate'])
    parser.add_argument('--run', default=None)
    parser.add_argument('--scheduled', action='store_true')
    parser.add_argument('--finish-captured', action='store_true', help='For app only: package a reviewed completed capture without pausing apps again')
    parser.add_argument('--reuse-restored', action='store_true', help='For verify-app only: rehash the existing private restore against its authenticated snapshot manifest')
    parser.add_argument('--reuse-incomplete', metavar='RUN',
                        help='For the first Vault seed: reuse whole files from the specified failed run after full readback')
    parser.add_argument('--execute', action='store_true', help='Apply gated retention; default is a read-only plan')
    parser.add_argument('--destination', choices=['backup', 'vault'], default='backup')
    args = parser.parse_args()
    fs.require(not args.finish_captured or args.operation == 'app', '--finish-captured is only valid with app')
    fs.require(not args.reuse_restored or args.operation == 'verify-app', '--reuse-restored is only valid with verify-app')
    fs.require(args.reuse_incomplete is None or (args.operation == 'vault' and
               re.fullmatch(r'\d{8}T\d{6}Z', args.reuse_incomplete)), '--reuse-incomplete requires a Vault run identifier')
    fs.require(os.geteuid() == 0, 'Run on k3s-prod as root')
    os.umask(0o077)
    LOCAL.mkdir(mode=0o700, exist_ok=True)
    if args.operation == 'recover':
        with open('/run/lock/homelab-backup-recovery.lock', 'a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            print(json.dumps(recover()))
        return
    if args.operation == 'status':
        mount('backup')
        progress = sorted((STATE / 'app-progress').glob('*.json'), key=lambda p: p.stat().st_mtime_ns)
        print(json.dumps({'gates': gates(), 'monitoring_configured': CONFIG.exists(),
                          'latest_app_progress': read(progress[-1]) if progress else None,
                          'backup_free_bytes': shutil.disk_usage('/mnt/backup').free}, indent=2))
        return
    lock_path = '/run/lock/homelab-backup-operation.lock'
    if args.operation == 'activate':
        timers = ['homelab-nightly-backup.timer', 'homelab-backup-scrub.timer',
                  'homelab-backup-recovery.timer', 'homelab-backup-restore-test.timer']
        with open(lock_path, 'a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            mount('backup')
            require_gates()
            fs.require(verification_health(), 'Activation held after failed verification')
            execute(['systemctl', 'enable', *timers])
            write(LOCAL / 'retention-enabled.json', {'enabled': True, 'time_utc': now().isoformat()})
        # A persistent timer may start a job immediately. Release the job lock first.
        execute(['systemctl', 'start', *timers])
        log('Backup schedules enabled; retention remains guarded by verified receipts')
        return
    run = args.run or run_id()
    fs.require(re.fullmatch(r'\d{8}T\d{6}Z', run) is not None, 'Invalid run ID')
    mount('backup')
    STATE.mkdir(mode=0o700, exist_ok=True)
    def interrupt(signum, frame):
        raise SystemExit('Interrupted; recovery journal retained')
    signal.signal(signal.SIGTERM, interrupt)
    signal.signal(signal.SIGHUP, interrupt)
    with open(lock_path, 'a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if args.operation == 'nightly':
            nightly(run, args.scheduled)
        elif args.operation == 'app':
            with monitored('app'):
                app_backup(run, args.finish_captured)
        elif args.operation == 'verify-app':
            fs.require(args.run is not None, 'Explicit app run is required')
            with monitored('app'):
                snapshots = json.loads(restic(args.destination, 'snapshots', '--json', '--tag', TAG + ',run=' + run))
                fs.require(len(snapshots) == 1, 'Expected exactly one encrypted snapshot')
                target = None if args.reuse_restored else recovery.VERIFY / run / ('verification-' + run_id())
                print(json.dumps(verify_app(run, args.destination, snapshots[0]['id'], target, args.reuse_restored)))
        elif args.operation == 'bulk':
            with monitored('bulk'):
                bulk_backup(run)
        elif args.operation == 'vault':
            with monitored('vault'):
                vault_sync(run, args.reuse_incomplete)
            if retention_enabled() and verification_health(destination='vault'):
                retention(True, 'vault')
        elif args.operation == 'scrub':
            with monitored('verification', args.scheduled, health_key='verification-' + args.destination):
                scrub(args.destination)
        elif args.operation == 'restore-test':
            with monitored('restore', args.scheduled):
                result = restore_test(args.run)
                print(json.dumps(result))
                if args.scheduled:
                    cleanup_verified(result['run'])
        elif args.operation == 'retention':
            print(json.dumps(retention(args.execute, args.destination), indent=2))


if __name__ == '__main__':
    main()
