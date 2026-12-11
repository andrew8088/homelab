#!/usr/bin/env python3
"""Run under the homelab-evicted-pod-cleanup systemd service."""
import json
import os
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

kubectl = ["/usr/local/bin/k3s", "kubectl", "--context", "default", "--request-timeout=60s"]
state = Path(os.environ["STATE_DIRECTORY"]) / "first-seen.json"
previous = json.loads(state.read_text()) if state.exists() else {}
pods = []
for phase in ("Failed", "Succeeded"):
    pods.extend(json.loads(subprocess.check_output([
        *kubectl, "get", "pods", "-A", f"--field-selector=status.phase={phase}", "-o", "json"
    ]))["items"])
now = datetime.now(timezone.utc)
observed = {}
expired = []
for pod in pods:
    meta, status = pod["metadata"], pod["status"]
    owner = next((o for o in meta.get("ownerReferences", []) if o.get("controller")), None)
    if not owner:
        continue
    disruptions = [c for c in status.get("conditions", [])
                   if c.get("type") == "DisruptionTarget" and c.get("status") == "True"
                   and c.get("reason") == "TerminationByKubelet"]
    if status.get("phase") == "Succeeded" and owner.get("kind") == "ReplicaSet":
        disruptions = [c for c in disruptions if c.get("message", "").startswith(
            "The node was low on resource: ephemeral-storage.")]
        if not disruptions:
            continue
    elif status.get("phase") != "Failed" or status.get("reason") != "Evicted":
        continue
    uid = meta["uid"]
    times = [datetime.fromisoformat(c["lastTransitionTime"].replace("Z", "+00:00"))
             for c in disruptions if c.get("lastTransitionTime")]
    if times:
        since = max(times)
    else:
        observed[uid] = previous.get(uid, now.isoformat())
        since = datetime.fromisoformat(observed[uid])
    if now - since >= timedelta(days=7):
        expired.append(meta)

# Persist observation clocks before issuing any deletes. Each run prunes stale UIDs.
temporary = state.with_suffix(".tmp")
temporary.write_text(json.dumps(observed, sort_keys=True))
temporary.replace(state)
print(f"Eligible: {len(expired)}, tracking first observation: {len(observed)}", flush=True)
failures = 0
for meta in expired:
    path = f"/api/v1/namespaces/{meta['namespace']}/pods/{meta['name']}"
    options = {"apiVersion": "v1", "kind": "DeleteOptions", "preconditions": {
        "uid": meta["uid"], "resourceVersion": meta["resourceVersion"]}}
    result = subprocess.run([*kubectl, "delete", "--raw", path, "-f", "-"],
                            input=json.dumps(options), text=True, stdout=subprocess.DEVNULL)
    if result.returncode:
        failures += 1
    else:
        print(f"Deleted {meta['namespace']}/{meta['name']} {meta['uid']}", flush=True)
raise SystemExit(bool(failures))
