"""Persist Kubernetes workload incidents and watch cursors together on Primary."""
import datetime as dt
import json
import logging
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import signal
import sqlite3
import ssl
import threading
import time
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import Request, urlopen

DB = "/data/incidents.sqlite"
SA = Path("/var/run/secrets/kubernetes.io/serviceaccount")
API = "https://kubernetes.default.svc"
PATHS = {"Pod": "/api/v1/pods", "Job": "/apis/batch/v1/jobs", "Event": "/api/v1/events"}
RETENTION = 180 * 86400
READY = {}
TLS = ssl.create_default_context(cafile=str(SA / "ca.crt"))


def seconds(value):
    return dt.datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()


def incidents(kind, obj):
    meta = obj["metadata"]
    status = obj.get("status", {})
    owner = next((o["name"] for o in meta.get("ownerReferences", []) if o["kind"] == "Job"), "")
    uid = meta["uid"]

    def row(key, category, stamp, reason, detail, container="", name=None, job=None):
        return (key, seconds(stamp) if stamp else time.time(), category, meta["namespace"],
                name or meta["name"], owner if job is None else job, container, reason,
                detail[:4096], "Reported" if stamp else "First observed")

    if kind == "Event":
        ref = obj["involvedObject"]
        if obj.get("type") == "Warning" and ref["kind"] in ("Pod", "Job"):
            stamp = (obj.get("series", {}).get("lastObservedTime") or obj.get("lastTimestamp")
                     or obj.get("eventTime") or meta["creationTimestamp"])
            if ref["kind"] == "Pod" and obj.get("reason") == "Evicted" and ref.get("uid"):
                yield row(ref["uid"], "Evicted", stamp, "Evicted", obj.get("message", ""), name=ref["name"])
            yield row(uid, "Warning", stamp, obj.get("reason", ""), obj.get("message", ""),
                      name=ref["name"], job=ref["name"] if ref["kind"] == "Job" else "")
        return
    if kind == "Job":
        for cond in status.get("conditions", []):
            if cond["type"] == "Failed" and cond["status"] == "True":
                yield row(uid, "Job failed", cond.get("lastTransitionTime"), cond.get("reason", "Failed"),
                          cond.get("message", ""), job=meta["name"])
        return
    disruption = next((c for c in status.get("conditions", [])
                       if c["type"] == "DisruptionTarget" and c["status"] == "True"), {})
    if status.get("reason") == "Evicted" or disruption.get("reason") == "EvictionByEvictionAPI":
        yield row(uid, "Evicted", disruption.get("lastTransitionTime"),
                  status.get("reason") or disruption["reason"],
                  status.get("message") or disruption.get("message", ""))
    for group in ("initContainerStatuses", "containerStatuses", "ephemeralContainerStatuses"):
        for c in status.get(group, []):
            for field in ("state", "lastState"):
                term = c.get(field, {}).get("terminated")
                if not term:
                    continue
                restarted = field == "lastState" and c.get("restartCount", 0) > 0
                if not restarted and term.get("exitCode") == 0:
                    continue
                # Kubelet uses an unknown placeholder when it cannot find the old container.
                stamp = term.get("finishedAt")
                if stamp and stamp.startswith("0001-"):
                    stamp = None
                identity = term.get("containerID") or stamp or str(c.get("restartCount", 0))
                detail = f'Exit code {term.get("exitCode")}'
                if term.get("signal"):
                    detail += f', signal {term["signal"]}'
                if term.get("message"):
                    detail += " · " + term["message"]
                yield row(f'{uid}/{c["name"]}/{identity}', "Restarted" if restarted else "Terminated",
                          stamp, term.get("reason") or "Terminated", detail, c["name"])


def persist(db, kind, objects, version):
    now = time.time()
    with db:
        for obj in objects:
            for record in incidents(kind, obj):
                if record[1] < now - RETENTION:
                    continue
                db.execute("""INSERT INTO incident VALUES (?,?,?,?,?,?,?,?,?,?)
                    ON CONFLICT(key) DO UPDATE SET
                      ts=CASE WHEN excluded.clock='First observed' THEN incident.ts ELSE excluded.ts END,
                      clock=CASE WHEN excluded.clock='Reported' THEN excluded.clock ELSE incident.clock END,
                      job=CASE WHEN excluded.job='' THEN incident.job ELSE excluded.job END,
                      category=excluded.category, reason=excluded.reason, detail=excluded.detail
                    WHERE incident.category!='Restarted' OR excluded.category='Restarted'""", record)
        db.execute("INSERT OR REPLACE INTO cursor VALUES (?,?)", (kind, version))


def api(path, params):
    token = (SA / "token").read_text().strip()
    req = Request(API + path + "?" + urlencode(params), headers={"Authorization": "Bearer " + token})
    return urlopen(req, context=TLS, timeout=90)


def watch(kind, path):
    with sqlite3.connect(DB, timeout=30) as db:
        while True:
            try:
                cursor = db.execute("SELECT version FROM cursor WHERE kind=?", (kind,)).fetchone()
                if not cursor:
                    # A complete list and its resourceVersion form a consistent starting point.
                    with api(path, {}) as resp:
                        data = json.load(resp)
                    persist(db, kind, data["items"], data["metadata"]["resourceVersion"])
                    cursor = (data["metadata"]["resourceVersion"],)
                args = dict(watch="true", resourceVersion=cursor[0], timeoutSeconds=55,
                            allowWatchBookmarks="true")
                with api(path, args) as resp:
                    READY[kind] = time.monotonic()
                    for line in resp:
                        event = json.loads(line)
                        obj = event["object"]
                        if event["type"] == "ERROR":
                            if obj.get("code") == 410:
                                with db:
                                    db.execute("DELETE FROM cursor WHERE kind=?", (kind,))
                            raise RuntimeError("Kubernetes watch ended: " + str(obj.get("code")))
                        persist(db, kind, [] if event["type"] == "BOOKMARK" else [obj],
                                obj["metadata"]["resourceVersion"])
                        READY[kind] = time.monotonic()
            except Exception as exc:
                if isinstance(exc, HTTPError) and exc.code == 410:
                    with db:
                        db.execute("DELETE FROM cursor WHERE kind=?", (kind,))
                READY.pop(kind, None)
                logging.warning("%s watch: %s", kind, exc)
                time.sleep(3)


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        url = urlsplit(self.path)
        code = 200
        if url.path == "/ready":
            recent = all(time.monotonic() - READY.get(k, -1000) < 150 for k in PATHS)
            code, body = (200 if recent else 503), {"watching": sorted(READY)}
        elif url.path == "/health":
            body = {"ok": True}
        elif url.path == "/incidents":
            params = parse_qs(url.query)
            try:
                start = int(params["from"][0]) / 1000
                end = int(params["to"][0]) / 1000
                group = params["group"][0]
                categories = {"pods": ("Restarted", "Terminated", "Evicted"),
                              "jobs": ("Job failed",), "warnings": ("Warning",)}[group]
            except (KeyError, ValueError):
                self.send_error(400)
                return
            marks = ",".join("?" for _ in categories)
            with sqlite3.connect(DB, timeout=10) as db:
                db.row_factory = sqlite3.Row
                rows = db.execute(f"""SELECT CAST(ts*1000 AS INTEGER) AS time, category, namespace,
                    name, job, container, reason, detail, clock FROM incident
                    WHERE ts BETWEEN ? AND ? AND category IN ({marks}) ORDER BY ts DESC LIMIT 2000""",
                                  (start, end, *categories))
                body = [dict(r) for r in rows]
        else:
            self.send_error(404)
            return
        data = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, fmt, *args):
        pass


def main():
    # PID 1 must handle SIGTERM explicitly during Kubernetes rollouts.
    def stop(signum, frame):
        raise SystemExit(0)

    signal.signal(signal.SIGTERM, stop)
    with sqlite3.connect(DB) as db:
        db.executescript("""PRAGMA journal_mode=WAL;
            CREATE TABLE IF NOT EXISTS incident(key TEXT PRIMARY KEY, ts REAL, category TEXT,
                namespace TEXT, name TEXT, job TEXT, container TEXT, reason TEXT, detail TEXT, clock TEXT);
            CREATE INDEX IF NOT EXISTS incident_time ON incident(ts);
            CREATE TABLE IF NOT EXISTS cursor(kind TEXT PRIMARY KEY, version TEXT);""")
    for kind, path in PATHS.items():
        threading.Thread(target=watch, args=(kind, path), daemon=True).start()
    server = ThreadingHTTPServer(("", 8080), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    while True:
        with sqlite3.connect(DB, timeout=30) as db:
            db.execute("DELETE FROM incident WHERE ts < ?", (time.time() - RETENTION,))
        time.sleep(3600)


if __name__ == "__main__":
    main()
