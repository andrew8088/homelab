#!/bin/bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(dirname "$SCRIPT_DIR")"
QUESTIONABLE_APP_DIR="${QUESTIONABLE_APP_DIR:-$REPO_ROOT/../questionable}"
K3S_NODE="${K3S_NODE:-k3s-prod}"
KUBE_CONTEXT="${KUBE_CONTEXT:-default}"
IMAGE="questionable:latest"

for command_name in docker kubectl node npm python3 ssh; do
    command -v "$command_name" >/dev/null 2>&1 || {
        echo "Required command not found: $command_name" >&2
        exit 1
    }
done

test -f "$QUESTIONABLE_APP_DIR/jeopardy.db"
test -f "$QUESTIONABLE_APP_DIR/package-lock.json"
docker info >/dev/null
kubectl --context "$KUBE_CONTEXT" get --raw=/readyz >/dev/null
ssh -o BatchMode=yes -o ConnectTimeout=10 "$K3S_NODE" 'sudo k3s ctr version >/dev/null'

echo 'Checking Questionable...'
(
    cd "$QUESTIONABLE_APP_DIR"
    npm ci --no-audit --no-fund
    npm run check
    docker build --platform linux/amd64 -t "$IMAGE" .
)
LOCAL_IMAGE_ID="$(docker image inspect --format '{{.Id}}' "$IMAGE")"

echo "Importing $IMAGE into $K3S_NODE..."
docker save "$IMAGE" | ssh "$K3S_NODE" 'sudo k3s ctr images import -'
python3 "$SCRIPT_DIR/pin-local-image.py" questionable --host "$K3S_NODE" \
    --expected-image-id "$LOCAL_IMAGE_ID"
PINNED_IMAGE="$(awk '$1 == "image:" && $2 ~ /^docker.io\/library\/questionable@sha256:/ {print $2}' "$REPO_ROOT/apps/questionable/deployment.yaml")"
test -n "$PINNED_IMAGE"

echo 'Applying Questionable manifests...'
# This app has no secrets; do not invoke the 1Password sync.
kubectl --context "$KUBE_CONTEXT" apply -k "$REPO_ROOT/apps/questionable"
kubectl --context "$KUBE_CONTEXT" rollout restart deployment/questionable -n questionable
kubectl --context "$KUBE_CONTEXT" rollout status deployment/questionable -n questionable --timeout=180s

POD_NAME="$(kubectl --context "$KUBE_CONTEXT" get pods -n questionable \
    -l app=questionable --sort-by=.metadata.creationTimestamp \
    -o jsonpath='{.items[-1].metadata.name}')"
POD_IMAGE_ID="$(kubectl --context "$KUBE_CONTEXT" get pod "$POD_NAME" -n questionable \
    -o jsonpath='{.status.containerStatuses[?(@.name=="questionable")].imageID}')"
if [ "$POD_IMAGE_ID" != "$LOCAL_IMAGE_ID" ] && [ "$POD_IMAGE_ID" != "$PINNED_IMAGE" ]; then
    echo "Image mismatch: built $LOCAL_IMAGE_ID, running $POD_IMAGE_ID" >&2
    exit 1
fi

kubectl --context "$KUBE_CONTEXT" exec -n questionable "$POD_NAME" -c questionable -- \
    node --input-type=module -e '
        for (const path of ["/healthz", "/readyz", "/api/category"]) {
            const response = await fetch("http://127.0.0.1:3000" + path);
            if (!response.ok) throw new Error(`${path}: HTTP ${response.status}`);
            const data = await response.json();
            if (path === "/api/category") {
                if (!data.category || data.clues?.length !== 5) throw new Error("Invalid category");
                console.log(JSON.stringify({ path, category: data.category, clues: data.clues.length }));
            } else {
                if (data.status !== "ok") throw new Error(`Unhealthy: ${path}`);
                console.log(JSON.stringify({ path, ...data }));
            }
        }
    '

echo "Verified $POD_NAME running $LOCAL_IMAGE_ID"
echo 'Tailscale URL: https://questionable.twin-barley.ts.net'
echo 'On first deployment, allow the Tailscale operator time to provision HTTPS.'
