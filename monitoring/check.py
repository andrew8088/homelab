#!/usr/bin/env python3
"""Run one homelab check. Ping IDs are loaded only by the reporting process."""
import argparse
import datetime as dt
import http.client
import json
from pathlib import Path
import shutil
import socket
import ssl
import subprocess
import sys
import time
import uuid
from urllib.parse import urlsplit

MOUNTS = {"primary": "d086f758-5c91-41d4-84a6-0aa7d89a411d",
          "backup": "0a9b9252-ee36-4fd4-94f9-72c2de8e49e8",
          "vault": "c74c20bf-0406-4e09-9280-443c249aae6b"}


def age(timestamp):
    return time.time() - dt.datetime.fromisoformat(timestamp.replace("Z", "+00:00")).timestamp()


def items(kind):
    raw = subprocess.check_output(["/usr/local/bin/k3s", "kubectl", "get", kind, "-A",
                                   "--request-timeout=15s", "-o", "json"], timeout=20)
    return json.loads(raw)["items"]


def workloads():
    faults = []
    for pod in items("pods"):
        status = pod.get("status", {})
        name = pod["metadata"]["namespace"] + "/" + pod["metadata"]["name"]
        containers = status.get("initContainerStatuses", []) + status.get("containerStatuses", [])
        if any(c["state"].get("waiting", {}).get("reason") == "CrashLoopBackOff" for c in containers):
            faults.append(name + " crash loop")
        owners = pod["metadata"].get("ownerReferences", [])
        if (status.get("phase") == "Pending" and any(o["kind"] == "Job" for o in owners)
                and age(pod["metadata"]["creationTimestamp"]) >= 900):
            faults.append(name + " pending >=15m")
    unit = "homelab-backup-recovery"
    if subprocess.run(["systemctl", "is-active", "--quiet", unit + ".timer"]).returncode:
        faults.append("backup pause-recovery timer inactive")
    properties = subprocess.check_output(
        ["systemctl", "show", unit + ".service", "-p", "Result", "-p", "ExecMainExitTimestampMonotonic"],
        text=True, timeout=5)
    state = dict(line.split("=", 1) for line in properties.splitlines())
    last_exit = int(state["ExecMainExitTimestampMonotonic"]) / 1_000_000
    if state["Result"] != "success" or time.monotonic() - last_exit > 300:
        faults.append("backup pause-recovery service failed or stale for >5m")
    if faults:
        raise ValueError(", ".join(faults))


def capacity(volume):
    path = "/" if volume == "root" else "/mnt/" + volume
    if volume in MOUNTS:
        result = subprocess.run(["findmnt", "-rn", "--mountpoint", path, "-o", "UUID"],
                                capture_output=True, text=True, check=False)
        if volume == "vault" and result.returncode == 1 and not result.stderr:
            print("Vault disconnected; weekly Vault check tracks sync freshness")
            return
        if result.returncode or result.stdout.strip() != MOUNTS[volume]:
            raise ValueError(path + " missing or unexpected filesystem")
    usage = shutil.disk_usage(path)
    percent = 100 * usage.used / (usage.used + usage.free)
    severity = "critical" if percent >= 90 else "warning" if percent >= 80 else "ok"
    print(f"{path} {severity} used={percent:.2f}% free_bytes={usage.free}", flush=True)
    if severity != "ok":
        raise ValueError(path + " capacity " + severity)


def application(config):
    if "node_address" in config:
        with socket.create_connection((config["node_address"], 6443), timeout=5):
            pass
    url = urlsplit(config["url"])
    if url.scheme != "https" or not url.hostname or not url.hostname.endswith(".ts.net"):
        raise ValueError("Expected a tailnet HTTPS URL")
    conn = http.client.HTTPSConnection(url.hostname, url.port or 443, timeout=10)
    try:
        conn.connect()
        expiry = ssl.cert_time_to_seconds(conn.sock.getpeercert()["notAfter"])
        if expiry - time.time() < 14 * 86400:
            raise ValueError("TLS certificate expires within 14 days")
        conn.request("GET", url.path or "/")
        response = conn.getresponse()
        if response.status != 200 or config["expected"].encode() not in response.read(65536):
            raise ValueError("Application readiness response failed")
    finally:
        conn.close()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("check", choices=["heartbeat", "application", "workloads", "root", *MOUNTS])
    parser.add_argument("--config", type=Path, default=Path("/etc/homelab-healthchecks.json"))
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    config = {}
    if not args.dry_run or args.check == "application":
        config = json.loads(args.config.read_text())
    failed = False
    try:
        if args.check == "application":
            application(config)
        elif args.check == "workloads":
            workloads()
        elif args.check != "heartbeat":
            capacity(args.check)
    except (ValueError, OSError, subprocess.SubprocessError, http.client.HTTPException) as error:
        print(str(error), file=sys.stderr)
        failed = True
    if not args.dry_run:
        ident = str(uuid.UUID(config["checks"][args.check]))
        conn = http.client.HTTPSConnection("hc-ping.com", timeout=10)
        try:
            conn.request("POST", "/" + ident + ("/fail" if failed else ""), body=b"")
            if conn.getresponse().status != 200:
                raise RuntimeError("Healthchecks rejected ping")
        finally:
            conn.close()
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())
