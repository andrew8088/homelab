#!/bin/bash
# Bring up the database alone, verify the restore, then test the client group.
set -euo pipefail
umask 077
guest_uuid=${1:?Supply disposable guest UUID}
namespace=${2:?Supply database namespace}
[[ $(cat /sys/class/dmi/id/product_uuid) == "$guest_uuid" ]]
[[ -z $(ip route show default) ]]
case $namespace in
    kept) database=kept-postgres ;;
    habits|immich) database=postgres ;;
    *) exit 2 ;;
esac
tools=/opt/homelab-rehearsal-tools
root=/var/lib/homelab-rehearsal
k=(/opt/homelab-rehearsal/k3s kubectl --kubeconfig /run/homelab-rehearsal-kubeconfig --context default -n "$namespace")
receipt="$root/$namespace-postgres-passed.json"
[[ ! -e $receipt ]]
trap '"${k[@]}" scale "deployment/$database" --replicas=0 >/dev/null || true' EXIT
"${k[@]}" scale "deployment/$database" --replicas=1 >/dev/null
"${k[@]}" rollout status "deployment/$database" --timeout=7m
python3 "$tools/rehearsal-postgres.py" "$guest_uuid" "$root/media" "$namespace" > "$receipt.tmp" 2> "$root/$namespace-postgres.log"
mv "$receipt.tmp" "$receipt"
cat "$receipt"
python3 "$tools/rehearsal-check-apps.py" "$guest_uuid" "$namespace"
