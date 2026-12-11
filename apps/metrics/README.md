# Homelab metrics

Open [Homelab overview](https://metrics.twin-barley.ts.net/d/homelab-overview/homelab-overview) from the tailnet. Grafana grants viewer access through the metrics Tailscale proxy. Change the dashboard and datasource in Git. Grafana rebuilds its local database from provisioning files on pod replacement.

Prometheus samples every 30 seconds. It reads container CPU and pod eth0 byte counters from the node's authenticated kubelet endpoint. A node_exporter instance exposes the host collector's textfile inside the cluster. The collector samples available and total bytes for mounted filesystems, systemd MainPID for scheduled operations, and the start and verification timestamps in the Nightly and Vault success receipts. Vault receipt times remain visible when Vault is unplugged and Backup is mounted. A missing filesystem leaves a gap in the graph.

The activity timeline tracks service execution, including failures and retries. Short invocations can fall between samples. The latest verified times describe the successful backup through verification, which may finish before service cleanup. Historical graphs accumulate from installation. The existing external health checks continue to handle notifications.

The TSDB lives at `/mnt/primary/homelab-metrics/prometheus`, outside the application recovery tree. Prometheus retains up to 90 days with an 8 GB retention target. Allow additional space for the write-ahead log, head and compaction. Metric history is disposable on recovery.

## Network usage

Open [Network usage](https://metrics.twin-barley.ts.net/d/homelab-network/network-usage) while streaming. The outbound graph measures aggregate Jellyfin traffic at its pod interface in bits per second. Select the playback interval to estimate bytes sent. Concurrent streams, UI traffic and buffering all contribute. Router traffic, tunnel overhead and individual client attribution require different measurements. The namespace comparison excludes proxies to avoid double counting.

## Install or restore

From the repository root, copy the files in `apps/metrics/host/` to a temporary directory on k3s-prod and run its `install.sh` as root. The installer verifies the Primary mount UUID, creates the TSDB directory, installs the collector and starts its timer. Then apply the manifests.

```sh
kubectl --context default apply -k apps/metrics
kubectl --context default -n metrics wait --for=condition=Available deployment --all --timeout=5m
curl --fail https://metrics.twin-barley.ts.net/api/health
```

For missing host data, check `systemctl status homelab-metrics.timer`, `journalctl -u homelab-metrics.service` and the textfile age on k3s-prod. For missing CPU data, inspect Prometheus scrape targets and the kubelet certificate and service-account authorization.
