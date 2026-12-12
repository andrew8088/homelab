#!/bin/sh
# Run as root on k3s-prod, with sibling files present.
set -eu
cd "$(dirname "$0")"
test "$(findmnt -n -o UUID --mountpoint /mnt/primary)" = d086f758-5c91-41d4-84a6-0aa7d89a411d
base=/mnt/primary/homelab-metrics
plugins="$base/grafana-plugins-4.1.9-charts-7.3.0"
if [ ! -d "$plugins/volkovlabs-echarts-panel" ]; then
    stage=$(mktemp -d "$base/.disk-plugin-XXXXXX")
    trap 'rm -rf "$stage"' EXIT
    curl -fsSL 'https://grafana.com/api/plugins/volkovlabs-echarts-panel/versions/7.3.0/download' -o "$stage/plugin.zip"
    (cd "$stage" && echo 'b3255abba531d1c9878354dc59e393edd337019b4305c123a5ed42b4b10ce921  plugin.zip' | sha256sum -c -)
    python3 -m zipfile -e "$stage/plugin.zip" "$stage/extracted"
    test -f "$stage/extracted/volkovlabs-echarts-panel/MANIFEST.txt"
    test -d "$base/grafana-plugins-4.1.9/yesoreyeram-infinity-datasource"
    install -d -m 0755 "$plugins"
    cp -a "$base/grafana-plugins-4.1.9/yesoreyeram-infinity-datasource" "$plugins/"
    mv "$stage/extracted/volkovlabs-echarts-panel" "$plugins/"
fi
install -d -m 0755 /var/lib/homelab-disk-usage /usr/local/lib/homelab-metrics
install -m 0644 collect-disk-usage.py /usr/local/lib/homelab-metrics/
install -m 0644 homelab-disk-usage.service homelab-disk-usage.timer /etc/systemd/system/
/usr/bin/python3 -B /usr/local/lib/homelab-metrics/collect-disk-usage.py --index-existing
systemctl daemon-reload
systemctl start --no-block homelab-disk-usage.service
systemctl enable --now homelab-disk-usage.timer
