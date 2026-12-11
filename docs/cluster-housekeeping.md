# K3s housekeeping

## Evicted Pods and finished Jobs

Generate the read-only eviction report with:

```sh
kubectl --context default get pods -A -o json | python3 scripts/report-evicted-pods.py
```

Columns are namespace, Pod, UID, controlling owner and eviction transition (UTC). The report requires a failed, evicted Pod with a controlling owner and a kubelet disruption timestamp older than seven days. Creation time cannot establish eviction age. On December 10, 50 of 78 evicted records qualified. The other 28 lacked that timestamp. The report performs no deletion.

On k3s-prod, `homelab-evicted-pod-cleanup.timer` runs daily at 05:30 UTC and catches up after downtime. Its oneshot service runs `scripts/cleanup-evicted-pods.py` from `/usr/local/libexec/homelab-evicted-pod-cleanup.py`. The units are in `config/evicted-pod-cleanup/`. The cleaner includes controller-owned failed evictions and Succeeded Pods controlled by a ReplicaSet whose true DisruptionTarget condition records termination by the kubelet for low ephemeral storage. The seven-day retention starts at the matching condition’s transition time. When the kubelet timestamp is missing, it retains the Pod for seven days from first observation of its UID, recorded in `/var/lib/homelab-evicted-pod-cleanup/first-seen.json`. Deletion requires the observed UID and resource version to still match. Check runs with `journalctl -u homelab-evicted-pod-cleanup.service` on the node.

There were no application Jobs or CronJobs. The two completed Traefik install Jobs belong to K3s. For future application Jobs, use `spec.ttlSecondsAfterFinished: 604800` after arranging independent retention of the Job result, Pod termination status, relevant events and failure logs. For CronJobs put the TTL under `spec.jobTemplate.spec` and preserve the existing successful and failed history limits. A history limit can remove a Job before its TTL expires.

## Deployment revisions

Kept already retains three old ReplicaSets. Lira's current and previous image passed the isolated database compatibility rehearsal documented in [image retention](image-retention.md). Its Deployment now retains three old ReplicaSets plus the active one. Use the verified digest and compatible database for recovery. A historical ReplicaSet can still point to a moving tag. Keep the current limits on other applications until their proposed rollback image and database combination has been exercised. Keep Helm-managed components under their respective release tools.

Before rollout, all live application Deployment images matched the AB-9 inventory. The node reported v1.36.7+k3s1. Server-side diff of the eleven application Kustomizations found one unrelated Home Assistant ConfigMap difference. The Lira manifest passed server-side dry-run, and its only spec difference was revisionHistoryLimit.

## Journal retention and evidence

The node drop-in is [70-homelab-journal-budget.conf](../config/70-homelab-journal-budget.conf). It sets a 1 GiB persistent journal budget and a 30-day age limit on VM201. These settings act on archived journals. Check usage with `journalctl --disk-usage`, filesystem capacity with `df -h /`, and historical free-space samples with `journalctl -u homelab-health@root.service`. Proxmox has its own outage investigation and logging policy.

Before applying the budget, capture the boot list, native journals, events, Pod status, Jobs and ReplicaSets to a private evidence directory on Primary and verify the native journals with journalctl, compare boot IDs, and check the compressed Kubernetes metadata and SHA-256 manifest. The December 10 capture is at `/mnt/primary/.ab16-evidence-XlBEpypE`. Query the saved journals with `sudo journalctl --directory=/mnt/primary/.ab16-evidence-XlBEpypE/native`. Treat the capture as private operational data.

## Excluded data

The scope is Kubernetes metadata and VM201 journals. The residual Current, FreshRSS and Habits directories contain application or database state. Their numeric owners were respectively 1993:1993, 0:33 and 999:0. Other legacy app directories also remain on Primary. Vault recovery on Backup contains PhotoRec recovery trees and is owned by the k3s account. Filesystem ownership alone cannot establish a data owner's approval or that another verified copy exists. Keep these directories, offline Vault material and the AB-13 pre-hop checkpoints outside automated cleanup.

After applying the limit, journal use fell from 3.9 GiB to 993.7 MiB and measured 1001.7 MiB on the next check. Root utilization went from 78% to 73%, with 17 GiB available. Journald, K3s and the root monitoring timer were active, and the node was Ready. Evidence verification included byte comparisons, a successful entry lookup for each of 16 boots, and a full SHA-256 readback. Eleven unclean journal fragments and the previous machine-ID journal directory were saved separately. Lira reconciled from eleven ReplicaSets to four and its manifest had no remaining drift.
