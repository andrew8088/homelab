#!/usr/bin/env python3
"""Dedicated Artifacts checks; never read artifact source, keys or values."""
import argparse
import datetime as dt
import http.client
import json
import os
from pathlib import Path
import ssl
import stat
import sys
import tempfile
import time
import uuid
from urllib.parse import urlsplit


class Fault(RuntimeError):
    pass


def private_json(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(fd) as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o600 or info.st_size > 65536:
            raise Fault('private configuration/state permissions differ')
        return json.load(stream)


def save(path, value):
    if path.parent.stat().st_mode & 0o077:
        raise Fault('state directory must be private')
    with tempfile.NamedTemporaryFile(mode='w', dir=path.parent, delete=False) as stream:
        temporary = Path(stream.name)
        json.dump(value, stream)
        stream.flush()
        os.fsync(stream.fileno())
    try:
        os.replace(temporary, path)
        fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    finally:
        temporary.unlink(missing_ok=True)


def read_https(origin, path):
    url = urlsplit(origin)
    if url.scheme != 'https' or not url.hostname or not url.hostname.endswith('.ts.net') or url.path or url.query or url.fragment or url.username or url.password:
        raise Fault('expected a canonical tailnet HTTPS origin')
    connection = http.client.HTTPSConnection(url.hostname, url.port or 443, timeout=10)
    try:
        connection.connect()
        if ssl.cert_time_to_seconds(connection.sock.getpeercert()['notAfter']) - time.time() < 14 * 86400:
            raise Fault('TLS certificate expires within 14 days')
        connection.request('GET', path, headers={'Cache-Control': 'no-store'})
        response = connection.getresponse()
        body = response.read(32769)
        if response.status in (502, 503, 504):
            raise OSError('temporary backend interruption')
        if response.status != 200 or len(body) > 32768:
            raise Fault('authenticated HTTPS response failed')
        return body
    finally:
        connection.close()


def service_faults(value, previous):
    fields = ['database_bytes', 'wal_bytes', 'blob_bytes', 'orphan_bytes', 'reserved_bytes',
              'used_bytes', 'budget_bytes', 'free_bytes', 'minimum_free_bytes', 'save_errors_total', 'save_busy_total']
    if value.get('schema') != 3 or not isinstance(value.get('started_at'), str) or any(type(value.get(field)) is not int or value[field] < 0 for field in fields) or value.get('severity') not in ('ok', 'warning', 'critical') or type(value.get('read_only')) is not bool or type(value.get('draining')) is not bool:
        raise Fault('unexpected aggregate status contract')
    faults = []
    if value['severity'] != 'ok':
        faults.append('durable storage capacity ' + value['severity'])
    if value['wal_bytes'] >= 128 * 2**20:
        faults.append('WAL exceeds 128 MiB')
    if value['orphan_bytes'] >= max(value['budget_bytes'] // 10, 1):
        faults.append('unreferenced blobs exceed 10% of budget')
    if value['read_only'] or value['draining']:
        faults.append('service is not accepting saves')
    prior = previous if previous.get('started_at') == value['started_at'] else {}
    for field, message in [('save_errors_total', 'new durable save failure'), ('save_busy_total', 'new SQLite busy failure')]:
        if value[field] > prior.get(field, 0):
            faults.append(message)
    return faults


def service(config, previous):
    # A normal cold capture is brief. Retry transport failures for the 90-second
    # warning window; never suppress an authenticated storage/save warning.
    deadline = time.monotonic() + 90
    while True:
        try:
            value = json.loads(read_https(config['viewer_origin'], '/api/v1/status'))
            if read_https(config['renderer_origin'], '/readyz') != b'ok\n':
                raise Fault('renderer readiness failed')
            return service_faults(value, previous), {field: value[field] for field in ['started_at', 'save_errors_total', 'save_busy_total']}, value
        except Fault:
            raise
        except (OSError, http.client.HTTPException):
            if time.monotonic() >= deadline:
                raise Fault('HTTPS service unavailable for the warning window') from None
            time.sleep(5)


def age(value, now):
    return now - dt.datetime.fromisoformat(value.replace('Z', '+00:00')).timestamp()


def node_faults(journals, receipt, capture, now):
    faults = []
    for records in journals:
        for record in records:
            if record.get('namespace') == 'artifacts' and age(record['paused_utc'], now) >= 90:
                faults.append('Artifacts capture interruption reached 90 seconds')
    if receipt.get('passed') is not True or not 0 <= age(receipt['time_utc'], now) <= 30 * 3600:
        faults.append('verified app backup missing or older than 30 hours')
    artifacts = receipt.get('artifacts') or {}
    if artifacts.get('synthetic_fixture') is not True or artifacts.get('state_keys', 0) < 1 or artifacts.get('checkpoints', 0) < 2:
        faults.append('verified synthetic saved-data coverage missing')
    if (capture.get('artifacts_pause_seconds') or 0) >= 90:
        faults.append('latest Artifacts capture exceeded its warning budget')
    return faults


def node():
    state = Path('/mnt/backup/homelab-backup-state')
    journals = [json.loads(p.read_text()) for p in Path('/var/lib/homelab-backup/recovery').glob('*-paused.json')]
    receipts = sorted((state / 'app-backup').glob('*.json'), key=lambda p: p.stat().st_mtime_ns)
    if not receipts:
        raise Fault('no verified app backup receipt')
    receipt = json.loads(receipts[-1].read_text())
    capture = {'artifacts_pause_seconds': receipt.get('artifacts_pause_seconds')}
    return node_faults(journals, receipt, capture, time.time()), {}, {'pause_seconds': capture.get('artifacts_pause_seconds'), 'verified_backup_age_seconds': round(age(receipt['time_utc'], time.time()))}


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('mode', choices=['service', 'node'])
    cli.add_argument('--config', type=Path, required=True)
    cli.add_argument('--state', type=Path)
    cli.add_argument('--dry-run', action='store_true')
    args = cli.parse_args()
    config = private_json(args.config)
    state_path = args.state or args.config.with_name(args.mode + '-state.json')
    previous = private_json(state_path) if state_path.exists() else {}
    try:
        faults, following, metrics = service(config, previous) if args.mode == 'service' else node()
    except Fault as error:
        faults, following, metrics = [str(error)], previous, {}
    except (OSError, ValueError, KeyError, TypeError, http.client.HTTPException):
        faults, following, metrics = ['monitor could not verify its inputs'], previous, {}
    print(json.dumps({'healthy': not faults, 'faults': faults, 'metrics': metrics}), flush=True)
    if not args.dry_run:
        ident = str(uuid.UUID(config['check_id']))
        connection = http.client.HTTPSConnection('hc-ping.com', timeout=10)
        try:
            connection.request('POST', '/' + ident + ('/fail' if faults else ''), body=b'')
            if connection.getresponse().status != 200:
                raise Fault('monitoring ping was rejected')
        finally:
            connection.close()
        save(state_path, following)
    return int(bool(faults))


if __name__ == '__main__':
    try:
        sys.exit(main())
    except Exception:
        raise SystemExit('Artifacts monitoring failed; private details withheld') from None
