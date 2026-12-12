#!/bin/bash
# Start the worker only after the restored API and held workload state passed.
set -euo pipefail

guest_uuid=${1:?Supply disposable guest UUID}
[[ $(cat /sys/class/dmi/id/product_uuid) == "$guest_uuid" ]]
[[ $(ls /sys/class/net | sort) == $'lo\nrehearsal0' ]]
[[ -z $(ip route show default) ]]
[[ ! -e /mnt/primary/k3s-storage/kept-postgres/PG_VERSION ]]
unit=homelab-rehearsal-cluster
k3s=/opt/homelab-rehearsal/k3s
data=/var/lib/rancher/k3s
config=/run/homelab-rehearsal-kubeconfig
kubectl=("$k3s" kubectl --kubeconfig "$config" --context default --request-timeout=10s)
api_unit=${2:-homelab-rehearsal-api}
[[ $api_unit == homelab-rehearsal-api || $api_unit == homelab-rehearsal-api-retry ]]
systemctl is-active --quiet "$api_unit"
python3 /opt/homelab-rehearsal-tools/rehearsal-hold-workloads.py "$guest_uuid"
systemctl stop "$api_unit"
encryption_flags=()
if [[ -f $data/server/cred/encryption-config.json ]]; then
    encryption_flags+=(--secrets-encryption)
fi
systemd-run --unit="$unit" -p UMask=0022 "$k3s" server \
    "${encryption_flags[@]}" --data-dir "$data" --node-name k3s-prod --node-ip 192.168.0.30 \
    --advertise-address 192.168.0.30 --flannel-iface rehearsal0 \
    --disable-cloud-controller --disable-helm-controller \
    --disable=traefik,servicelb,local-storage,metrics-server \
    --write-kubeconfig "$config"
for attempt in {1..90}; do
    if [[ $("${kubectl[@]}" get --raw /readyz 2>/dev/null || true) == ok ]] &&
       [[ -S /run/k3s/containerd/containerd.sock ]]; then
        echo "Restored API and containerd ready"
        exit 0
    fi
    sleep 2
done
exit 1
