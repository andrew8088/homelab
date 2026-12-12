"""Serve only the three precomputed directory summaries, without host access."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import signal
import time
from urllib.parse import parse_qs, urlsplit

DATA = Path(os.environ.get('DISK_USAGE_DATA', '/data'))
DRIVES = ('primary', 'backup', 'vault')


def snapshot(drive, now=None):
    now = time.time() if now is None else now
    try:
        data = json.loads((DATA / (drive + '.json')).read_text())
    except (OSError, ValueError):
        data = dict(drive=drive, mountpoint='/mnt/' + drive, last_success=0, rows=[],
                    status='awaiting', error='No readable snapshot yet')
    success = data.get('last_success', 0)
    data['scanned_at'] = success * 1000 if success else None
    data['age_seconds'] = max(0, now - success) if success else None
    if data['status'] == 'ok' and data['age_seconds'] > 9000:
        data['status'] = 'stale'
    return data


def directories(data):
    rows = data.get('rows') or [dict(id='directory:/', parent='', name='/', path=data['mountpoint'],
                                    depth=0, kind='directory', bytes=0, shared_bytes=0)]
    meta = {k: data.get(k) for k in ('drive', 'status', 'last_success', 'age_seconds', 'error',
                                    'available_bytes', 'capacity_bytes', 'directory_bytes')}
    return [dict(row, **meta) for row in rows]


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        url = urlsplit(self.path)
        if url.path in ('/health', '/ready'):
            body = {'ok': True}
        elif url.path == '/status':
            body = [{k: v for k, v in snapshot(drive).items() if k != 'rows'} for drive in DRIVES]
        elif url.path == '/directories':
            drive = parse_qs(url.query).get('drive', [''])[0]
            if drive not in DRIVES:
                self.send_error(400, 'Unknown drive')
                return
            body = directories(snapshot(drive))
        else:
            self.send_error(404)
            return
        data = json.dumps(body, separators=(',', ':'), allow_nan=False).encode()
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, fmt, *args):
        pass


if __name__ == '__main__':
    def stop(signum, frame):
        raise SystemExit(0)
    signal.signal(signal.SIGTERM, stop)
    ThreadingHTTPServer(('', 8080), Handler).serve_forever()
