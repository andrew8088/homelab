# Homelab metrics

Open [Homelab overview](https://metrics.twin-barley.ts.net/d/homelab-overview/homelab-overview) from the tailnet. On a user-owned Tailscale device, Grafana signs you in automatically as a Viewer using the ingress proxy’s Tailscale-User-Login header. Click the star beside a dashboard title to save it in your Starred list. Tagged devices without a user identity receive anonymous viewer access. The Grafana ingress policy restricts traffic to the metrics Tailscale proxy. Preserve that boundary when changing ingress or authentication.

Grafana keeps users and stars in SQLite under `/mnt/primary/homelab-metrics/grafana`. This directory survives pod replacement and sits outside the app recovery tree. Dashboards and datasources are provisioned from Git.

Prometheus samples every 30 seconds. It reads container CPU and pod eth0 byte counters from the node's authenticated kubelet endpoint. A node_exporter instance exposes the host collector's textfile inside the cluster. The collector samples available and total bytes for mounted filesystems, systemd MainPID for scheduled operations, and the start and verification timestamps in the Nightly and Vault success receipts. Vault receipt times remain visible when Vault is unplugged and Backup is mounted. A missing filesystem leaves a gap in the graph.

The activity timeline tracks service execution, including failures and retries. Short invocations can fall between samples. The latest verified times describe the successful backup through verification, which may finish before service cleanup. Historical graphs accumulate from installation. The existing external health checks continue to handle notifications.

The TSDB lives at `/mnt/primary/homelab-metrics/prometheus`, outside the application recovery tree. Prometheus retains up to 90 days with an 8 GB retention target. Allow additional space for the write-ahead log, head and compaction. Metric history is disposable on recovery.

## Network usage

Open [Network usage](https://metrics.twin-barley.ts.net/d/homelab-network/network-usage) while streaming. The outbound graph measures aggregate Jellyfin traffic at its pod interface in bits per second. Select the playback interval to estimate bytes sent. Concurrent streams, UI traffic and buffering all contribute. Router traffic, tunnel overhead and individual client attribution require different measurements. The namespace comparison excludes proxies to avoid double counting.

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
