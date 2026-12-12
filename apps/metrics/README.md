# Homelab metrics

Open [Homelab overview](https://metrics.twin-barley.ts.net/d/homelab-overview/homelab-overview) from the tailnet. On a user-owned Tailscale device, Grafana signs you in automatically as a Viewer using the ingress proxy’s Tailscale-User-Login header. Click the star beside a dashboard title to save it in your Starred list. Tagged devices without a user identity receive anonymous viewer access. The Grafana ingress policy restricts traffic to the metrics Tailscale proxy. Preserve that boundary when changing ingress or authentication.

Grafana keeps users and stars in SQLite under `/mnt/primary/homelab-metrics/grafana`. This directory survives pod replacement and sits outside the app recovery tree. Dashboards and datasources are provisioned from Git.

Prometheus samples every 30 seconds. It reads container CPU and pod eth0 byte counters from the node's authenticated kubelet endpoint. A node_exporter instance exposes the host collector's textfile inside the cluster. The collector samples available and total bytes for mounted filesystems, systemd MainPID for scheduled operations, and the start and verification timestamps in the Nightly and Vault success receipts. Vault receipt times remain visible when Vault is unplugged and Backup is mounted. A missing filesystem leaves a gap in the graph.

The activity timeline tracks service execution, including failures and retries. Short invocations can fall between samples. The latest verified times describe the successful backup through verification, which may finish before service cleanup. Historical graphs accumulate from installation. The existing external health checks continue to handle notifications.

The TSDB lives at `/mnt/primary/homelab-metrics/prometheus`, outside the application recovery tree. Prometheus retains up to 90 days with an 8 GB retention target. Allow additional space for the write-ahead log, head and compaction. Metric history is disposable on recovery.

## Network usage

Open [Network usage](https://metrics.twin-barley.ts.net/d/homelab-network/network-usage) while streaming. The outbound graph measures aggregate Jellyfin traffic at its pod interface in bits per second. Select the playback interval to estimate bytes sent. Concurrent streams, UI traffic and buffering all contribute. Router traffic, tunnel overhead and individual client attribution require different measurements. The namespace comparison excludes proxies to avoid double counting.

## Disk breakdown

Open [Disk breakdown](https://metrics.twin-barley.ts.net/d/homelab-disks/disk-breakdown)
for Primary, Backup and Vault. Each sunburst shows up to ten directory levels
below its mountpoint. Each drive has its own full-width chart row. Hover for
sizes and paths, click a directory to zoom, and click
the chart center to return. Grafana's panel full-screen view gives labels more
room. The chart expands the largest branches first, with up to 1,500 nodes and
twelve children per expanded directory; remaining children are combined into
Other without losing their bytes. The table can search every measured directory.
Choose its drive with Table drive, enter a path/name substring in Directory
filter, and use Table page to browse 2,000 entries at a time. The result summary
shows the matching entry count and page count. Column filters affect the current
page. Parent totals include their children, so summing the whole table
double-counts space.

The host's `homelab-disk-usage.timer` runs hourly at minute 20, with up to one
minute of jitter. A separate metadata-only scanner visits the entire tree
recursively but exports directory summaries only. It reads allocated blocks
rather than file contents or apparent sizes. Hidden directories are included; symlinks are not
followed and nested mounts are excluded, including same-device bind mounts.
Filesystem UUID and root identity are checked before and after each scan.

Hard-linked files are counted once per drive. Shared allocation appears at the
nearest displayed common parent as **Shared hard-linked data**, rather than
being charged to an arbitrary backup snapshot. At the depth limit it is folded
into that directory's total and reported in its shared-size field. This is
physical directory allocation, not a prediction of space reclaimed by deleting
an individual snapshot. Restic's encrypted repository is shown by its on-disk
directories; it cannot expose the original directories inside encrypted backups.

The service scans drives sequentially at low CPU and idle I/O priority, with a
50% CPU quota, 512 MiB memory ceiling and five-minute timeout per drive. It skips
a drive if the common backup-operation lock is already held. It never holds
that lock during scanning; a backup that starts later can proceed. Live writes
can cause small accounting differences. Filesystem usage, reserved free space,
and the signed difference between filesystem usage and directory allocation are
reported separately in the status table. Disappearing entries are counted.

Small status manifests live at `/var/lib/homelab-disk-usage/{drive}.json`.
Directory rows are indexed in `{drive}.sqlite` in the same directory. Each index
is built in a temporary database and atomically replaced; open readers can
finish using the previous index. The API opens each published database read-only
and returns bounded chart data or one table page.
Only the latest successful directory result is retained per drive, with the
latest attempt's status. Offline drives, errors and skipped scans keep their
last successful result and show a warning. Successful results older than 2.5
hours are marked stale. The dashboard reads these snapshots every five minutes;
opening or refreshing it never triggers a drive scan. The time picker does not
select historical directory results.

The internal `disk-usage` service mounts only the snapshot directory read-only,
runs without root or Kubernetes credentials, and accepts traffic only from
Grafana. Infinity 4.1.9 reads its allowlisted endpoints. Business Charts 7.3.0
renders the sunbursts; both signed plugins are in the versioned read-only plugin
directory. The installer pins the chart archive's SHA-256, and Grafana validates
its signature when loading it. Directory names are visible to the existing
tailnet Grafana viewers; individual filenames and file contents are not exposed.

To install or restore just this feature, copy the sibling files from
`apps/metrics/host/` to k3s-prod and run `sh install-disk-usage.sh` as root, after
the existing metrics/Infinity host setup. Then apply `apps/metrics` as below.
The main `install.sh` includes this step. For collector failures inspect
`journalctl -u homelab-disk-usage.service`; to request a fresh scan use
`sudo systemctl start homelab-disk-usage.service`. The snapshot API's `/status`,
`/directories?drive=primary&view=chart`, `/directories?drive=primary&page=1&search=`
and `/directory-status?drive=primary` endpoints are internal only. The installer
migrates legacy JSON snapshots into indexes without rescanning the drives.

The chart function lives in `disk-sunburst.js`; regenerate its provisioned
dashboard with `python3 -B apps/metrics/build-disk-dashboard.py`. Validate with
`python3 -B test/disk-usage.test.py`, `node test/disk-sunburst.test.cjs`, and
`kubectl --context default apply --dry-run=server -k apps/metrics`.

For rollback, disable and stop `homelab-disk-usage.timer` and its service, remove
the disk dashboard, datasource, API resources and egress allowance, and restore
Grafana's previous `grafana-plugins-4.1.9` hostPath before reapplying. The previous
plugin directory is preserved. Snapshot state can remain for inspection.

Validated on December 12, 2026 with Grafana 13.4.0 and a valid community
signature for Business Charts 7.3.0. The first four-level production pass took
36 seconds on Primary, 101 seconds on Backup and 45 seconds on Vault. Backup
and Vault allocation totals matched GNU `du -x -s -B1` exactly; Primary differed
by 140 KiB during live writes. Every displayed hierarchy reconciled to its
parent totals. Collector/API regression tests and chart checks passed.

The ten-level indexed pass on the same day completed in 3 minutes 51 seconds
at the existing 50% CPU quota: Primary 36 seconds, Backup 127 seconds, Vault
67 seconds, including index creation. It retained approximately 161,000,
112,500 and 71,800 directory/group entries respectively. Collection traverses
the entire tree at either depth, so the higher limit mainly adds indexing and
output work. Expect roughly four minutes for the current data; disk load and
cache state can change timings. Each chart response remained below 1 MB, and
full-index search, pagination, and concurrent reads passed at the existing API
resource limits.

## Pod and job history

Open [Pod and job health](https://metrics.twin-barley.ts.net/d/pod-job-health/pod-and-job-health) and select a time range. Match a failed Job to its pod by namespace and Job name to see the exit reason, exit code, signal and available termination message. Restart rows use the previous container's finish time. Evictions without a reported time are labeled **First observed**. Warnings show the latest occurrence of each Kubernetes Event. Each table shows up to 2,000 records, newest first.

A single read-only API watcher lists the current Pods, Jobs and Events, then follows all three resource streams. It writes the incident and watch position together in SQLite on Primary and resumes after a rollout. The database at `/mnt/primary/homelab-metrics/incidents` keeps 180 days of observations, independent of pod deletion, Job TTL and Kubernetes Event expiry. It is local telemetry outside the app recovery tree. The collector reads Kubernetes status and Warning events. Application logs are outside its scope. A process that provides only an exit code may require separate application logs to diagnose.

During an outage, the watcher can replay changes while its Kubernetes watch position is valid. After that position expires, it relists surviving objects. Objects deleted before the initial list or during an unrecoverable watch gap may have no history. Inspect `kubectl --context default -n metrics logs deployment/incident-history` for watch errors.

Grafana reads the internal service through the signed Infinity datasource plugin. The host installer pins and verifies its Linux/amd64 package and mounts the installed directory read-only. Dashboard access follows the existing tailnet viewer policy. Termination messages and Warning details are visible to those viewers.

## Install or restore

From the repository root, copy the files in `apps/metrics/host/` to a temporary directory on k3s-prod and run its `install.sh` as root. The installer verifies the Primary mount UUID, creates the TSDB directory, installs the collector and starts its timer. Then apply the manifests.

```sh
kubectl --context default apply -k apps/metrics
kubectl --context default -n metrics wait --for=condition=Available deployment --all --timeout=5m
curl --fail https://metrics.twin-barley.ts.net/api/health
```

For missing host data, check `systemctl status homelab-metrics.timer`, `journalctl -u homelab-metrics.service` and the textfile age on k3s-prod. For missing CPU data, inspect Prometheus scrape targets and the kubelet certificate and service-account authorization.
