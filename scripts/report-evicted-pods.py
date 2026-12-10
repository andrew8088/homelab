#!/usr/bin/env python3
"""Report old controller-owned eviction records from a kubectl JSON list on stdin."""
import json
import sys
from datetime import datetime, timedelta, timezone

cutoff = datetime.now(timezone.utc) - timedelta(days=7)
for pod in json.load(sys.stdin)["items"]:
    if pod.get("kind", "Pod") != "Pod":
        continue
    meta, status = pod["metadata"], pod.get("status", {})
    owners = [owner for owner in meta.get("ownerReferences", []) if owner.get("controller")]
    if not owners or status.get("phase") != "Failed" or status.get("reason") != "Evicted":
        continue
    times = [c["lastTransitionTime"] for c in status.get("conditions", [])
             if c.get("type") == "DisruptionTarget" and c.get("status") == "True"
             and c.get("reason") == "TerminationByKubelet" and c.get("lastTransitionTime")]
    if times and datetime.fromisoformat(max(times).replace("Z", "+00:00")) < cutoff:
        print(meta["namespace"], meta["name"], meta["uid"], owners[0]["name"], max(times), sep="\t")
