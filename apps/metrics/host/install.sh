#!/bin/sh
# Run as root on k3s-prod with the sibling files present.
set -eu
cd "$(dirname "$0")"
test "$(findmnt -n -o UUID --mountpoint /mnt/primary)" = d086f758-5c91-41d4-84a6-0aa7d89a411d
install -d -m 0750 -o 65534 -g 65534 /mnt/primary/homelab-metrics/prometheus
install -d -m 0750 -o 472 -g 472 /mnt/primary/homelab-metrics/grafana
install -d -m 0755 /usr/local/lib/homelab-metrics
install -m 0644 collect.py /usr/local/lib/homelab-metrics/collect.py
install -m 0644 homelab-metrics.service homelab-metrics.timer /etc/systemd/system/
systemctl daemon-reload
systemctl start homelab-metrics.service
systemctl enable --now homelab-metrics.timer
./install-history.sh
./install-disk-usage.sh
