"""Read bounded views of atomically published, immutable directory indexes."""
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import heapq
import json
import os
from pathlib import Path
import signal
import sqlite3
import time
from urllib.parse import parse_qs, urlsplit

DATA = Path(os.environ.get('DISK_USAGE_DATA', '/data'))
DRIVES = ('primary', 'backup', 'vault')
PAGE_SIZE = 2000
CHART_NODES = 1500


def snapshot(drive, now=None):
    now = time.time() if now is None else now
    try:
        path = DATA / (drive + '.json')
        if path.stat().st_size > 65536:
            raise ValueError('Legacy snapshot is awaiting indexing')
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        data = dict(drive=drive, mountpoint='/mnt/' + drive, last_success=0,
                    status='awaiting', error='No readable snapshot yet')
    success = data.get('last_success', 0)
    data['scanned_at'] = success * 1000 if success else None
    data['age_seconds'] = max(0, now - success) if success else None
    if success and data['status'] == 'ok' and data['age_seconds'] > 9000:
        data['status'] = 'stale'
    return data


def connection(drive):
    db = sqlite3.connect(f'file:{DATA / (drive + ".sqlite")}?mode=ro&immutable=1', uri=True)
    db.row_factory = sqlite3.Row
    return db


def chart_rows(db, budget=CHART_NODES):
    root = dict(db.execute("SELECT * FROM directory WHERE parent='' ").fetchone())
    rows = [root]
    pending = [(-root['bytes'], root['id'])]
    # Expand the largest branches first so useful deep paths survive the bound.
    while pending and len(rows) < budget:
        _, parent = heapq.heappop(pending)
        children = [dict(row) for row in db.execute(
            'SELECT * FROM directory WHERE parent=? AND bytes>0 ORDER BY bytes DESC,id LIMIT 13', (parent,))]
        if not children:
            continue
        room = budget - len(rows)
        shown = children[:min(12, room - 1)] if len(children) > min(12, room) else children
        rows.extend(shown)
        for row in shown:
            if row['kind'] == 'directory':
                heapq.heappush(pending, (-row['bytes'], row['id']))
        if len(shown) < len(children):
            total, count = db.execute('SELECT SUM(bytes),COUNT(*) FROM directory WHERE parent=? AND bytes>0', (parent,)).fetchone()
            owner = db.execute('SELECT path,depth FROM directory WHERE id=?', (parent,)).fetchone()
            rows.append(dict(id='other:' + parent, parent=parent, name=f'Other ({count - len(shown)} branches)',
                             path=owner['path'], depth=owner['depth'] + 1, kind='other',
                             bytes=total - sum(row['bytes'] for row in shown), shared_bytes=0, direct_bytes=0))
    return rows


def listing(db, search, page):
    where = "WHERE instr(lower(path || ' ' || name),lower(?))>0" if search else ''
    params = (search,) if search else ()
    count = db.execute('SELECT COUNT(*) FROM directory ' + where, params).fetchone()[0]
    pages = max(1, (count + PAGE_SIZE - 1) // PAGE_SIZE)
    page = min(page, pages)
    rows = [dict(row) for row in db.execute('SELECT * FROM directory ' + where +
             ' ORDER BY bytes DESC,id LIMIT ? OFFSET ?', params + (PAGE_SIZE, (page - 1) * PAGE_SIZE))]
    return rows, dict(matching_entries=count, page=page, pages=pages, page_size=PAGE_SIZE)


def directories(data, rows, awaiting=False):
    if awaiting:
        rows = [dict(id='directory:/', parent='', name='/', path=data['mountpoint'],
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
            body = [snapshot(drive) for drive in DRIVES]
        elif url.path in ('/directories', '/directory-status'):
            params = parse_qs(url.query)
            drive = params.get('drive', [''])[0]
            try:
                page = int(params.get('page', ['1'])[0])
                if drive not in DRIVES or not 1 <= page <= 1000000:
                    raise ValueError()
            except ValueError:
                self.send_error(400, 'Invalid drive or page')
                return
            data = snapshot(drive)
            try:
                with closing(connection(drive)) as db:
                    if params.get('view', [''])[0] == 'chart' and url.path == '/directories':
                        body = directories(data, chart_rows(db))
                    else:
                        rows, info = listing(db, params.get('search', [''])[0], page)
                        body = [info] if url.path == '/directory-status' else directories(data, rows)
            except sqlite3.Error:
                if data.get('last_success'):
                    self.send_error(503, 'Directory index unavailable')
                    return
                body = [] if url.path == '/directory-status' else directories(data, [], awaiting=True)
        else:
            self.send_error(404)
            return
        encoded = json.dumps(body, separators=(',', ':'), allow_nan=False).encode()
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Content-Length', str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)

    def log_message(self, fmt, *args):
        pass


if __name__ == '__main__':
    def stop(signum, frame):
        raise SystemExit(0)
    signal.signal(signal.SIGTERM, stop)
    ThreadingHTTPServer(('', 8080), Handler).serve_forever()
