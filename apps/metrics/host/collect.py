#!/usr/bin/env python3
"""Publish host filesystem samples and verified backup times to node_exporter."""
import datetime as dt
import json
import os
from pathlib import Path
import subprocess
import tempfile

OUT = Path("/var/lib/homelab-metrics")
STATE = Path("/mnt/backup/homelab-backup-state")
MOUNTS = ("/", "/mnt/primary", "/mnt/backup", "/mnt/vault")


def samples():
    for mount in MOUNTS:
        if not os.path.ismount(mount):
            continue
        fs = os.statvfs(mount)
        for name, value in (("available_bytes", fs.f_bavail * fs.f_frsize),
                            ("size_bytes", fs.f_blocks * fs.f_frsize)):
            yield f'homelab_filesystem_{name}{{mountpoint="{mount}"}} {value}'

    # The nightly timer can fire twice or skip. The receipt records actual work.
    if os.path.ismount("/mnt/backup"):
        for target in ("nightly", "vault"):
            path = STATE / f"{target}-last-success.json"
            if not path.exists():
                continue
            receipt = json.loads(path.read_text())
            if receipt.get("passed") is True:
                start = dt.datetime.strptime(receipt["run"], "%Y%m%dT%H%M%SZ").replace(tzinfo=dt.timezone.utc)
                finish = dt.datetime.fromisoformat(receipt["time_utc"])
                for name, when in (("start", start), ("verified", finish)):
                    yield f'homelab_backup_last_{name}_seconds{{backup="{target}"}} {when.timestamp()}'

    for label, unit in (("nightly", "nightly-backup"), ("scrub", "backup-scrub"),
                        ("restore-test", "backup-restore-test")):
        pid = subprocess.check_output(["systemctl", "show", f"homelab-{unit}.service",
                                       "--property=MainPID", "--value"], text=True)
        yield f'homelab_backup_service_running{{operation="{label}"}} {int(int(pid) > 0)}'


def main():
    data = "\n".join(samples()) + "\n"
    with tempfile.NamedTemporaryFile(mode="w", dir=OUT, delete=False) as out:
        out.write(data)
        os.fchmod(out.fileno(), 0o644)
    os.replace(out.name, OUT / "host.prom")


if __name__ == "__main__":
    main()
