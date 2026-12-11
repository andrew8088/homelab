#!/bin/sh
# Run as root on k3s-prod. Pin the signed datasource plugin used by Grafana.
set -eu
test "$(findmnt -n -o UUID --mountpoint /mnt/primary)" = d086f758-5c91-41d4-84a6-0aa7d89a411d
base=/mnt/primary/homelab-metrics
install -d -m 0750 -o 65534 -g 65534 "$base/incidents"
plugins="$base/grafana-plugins-4.1.9"
if [ ! -d "$plugins/yesoreyeram-infinity-datasource" ]; then
    stage=$(mktemp -d "$base/.plugin-XXXXXX")
    trap 'rm -rf "$stage"' EXIT
    curl -fsSL 'https://grafana.com/api/plugins/yesoreyeram-infinity-datasource/versions/4.1.9/download?os=linux&arch=amd64' -o "$stage/plugin.zip"
    (cd "$stage" && echo 'b7d9e7219e26f655c9b03dc19c3d58bd2c4243c5b603956dab34c1c299c3cbe4  plugin.zip' | sha256sum -c -)
    python3 -m zipfile -e "$stage/plugin.zip" "$stage/extracted"
    chmod 0755 "$stage/extracted/yesoreyeram-infinity-datasource/gpx_infinity_linux_amd64"
    install -d -m 0755 "$plugins"
    mv "$stage/extracted/yesoreyeram-infinity-datasource" "$plugins/"
fi
