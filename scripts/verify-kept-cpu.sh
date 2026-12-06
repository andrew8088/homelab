#!/usr/bin/env bash
# Exercise the native image-processing dependency in the deployed image,
# independently of Kept's database, setup state, or application readiness.
set -euo pipefail

K3S_NODE="${K3S_NODE:-k3s-prod}"
KUBE_CONTEXT="${KUBE_CONTEXT:-default}"
image="$(kubectl --context "$KUBE_CONTEXT" -n kept get deployment kept \
  -o 'jsonpath={.spec.template.spec.containers[0].image}')"

# CRI stores a digest reference without the optional tag in containerd.
if [[ "$image" =~ ^(ghcr.io/keptinventory/kept)(:[^@]+)?@(sha256:[a-f0-9]{64})$ ]]; then
  image="${BASH_REMATCH[1]}@${BASH_REMATCH[3]}"
else
  echo "Expected Kept's official digest-pinned image, got an unsupported reference." >&2
  exit 1
fi

probe='const sharp = require("/app/apps/server/node_modules/sharp"); sharp({create:{width:1,height:1,channels:3,background:"red"}}).png().toBuffer().then(b => { if (!b.subarray(0,8).equals(Buffer.from([137,80,78,71,13,10,26,10]))) throw new Error("Invalid PNG"); console.log("PASS: sharp produced a PNG (" + b.length + " bytes)"); }).catch(e => { console.error(e.message); process.exitCode = 1; });'
printf -v remote_command '%q ' sudo k3s ctr run --rm --net-host \
  --read-only --user 10001:10001 "$image" kept-cpu-probe node -e "$probe"
ssh -o BatchMode=yes -o ConnectTimeout=10 "$K3S_NODE" "$remote_command"
