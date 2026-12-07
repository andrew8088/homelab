#!/bin/bash
set -euo pipefail

# Build a versioned Lira image, import it into k3s, force a rollout, and prove
# that the new version is healthy. The application build increments its minor
# version and updates package.json/package-lock.json; this script commits that
# version bump before deploying the image.

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(dirname "$SCRIPT_DIR")"
LIRA_APP_DIR="${LIRA_APP_DIR:-$REPO_ROOT/../lira-app}"
LIRA_MANIFEST="$REPO_ROOT/apps/lira/deployment.yaml"

K3S_NODE="${K3S_NODE:-k3s-prod}"
KUBE_CONTEXT="default"
NAMESPACE="lira"
DEPLOYMENT="lira"
DEPLOY_IMAGE="lira:latest"
DEPLOY_SECRETS=0

usage() {
    printf 'Usage: %s [--deploy-secrets|-s]\n' "${0##*/}"
}

while [ "$#" -gt 0 ]; do
    case "$1" in
        --deploy-secrets|-s)
            DEPLOY_SECRETS=1
            ;;
        -h|--help)
            usage
            exit 0
            ;;
        *)
            usage >&2
            error "Unknown option: $1"
            ;;
    esac
    shift
done

RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[0;33m'
BLUE='\033[0;34m'
NC='\033[0m'

log() { printf '%b[INFO]%b %s\n' "$BLUE" "$NC" "$1"; }
success() { printf '%b[OK]%b %s\n' "$GREEN" "$NC" "$1"; }
warn() { printf '%b[WARN]%b %s\n' "$YELLOW" "$NC" "$1"; }
error() { printf '%b[ERROR]%b %s\n' "$RED" "$NC" "$1" >&2; exit 1; }

require_command() {
    command -v "$1" >/dev/null 2>&1 || error "Required command not found: $1"
}

for command_name in docker git kubectl lsof node npm ps python3 ssh; do
    require_command "$command_name"
done

[ -f "$LIRA_APP_DIR/package.json" ] || error "lira-app not found at $LIRA_APP_DIR"
[ -f "$LIRA_APP_DIR/package-lock.json" ] ||
    error "lira-app package lock not found at $LIRA_APP_DIR/package-lock.json"
[ -f "$LIRA_MANIFEST" ] || error "Lira deployment manifest not found at $LIRA_MANIFEST"

grep -Eq '^[[:space:]]*image:[[:space:]]*(docker.io/library/)?lira(:latest|@sha256:[a-f0-9]{64})[[:space:]]*$' "$LIRA_MANIFEST" ||
    error "Deployment manifest must reference the local Lira image"
grep -Eq '^[[:space:]]*imagePullPolicy:[[:space:]]*Never[[:space:]]*$' "$LIRA_MANIFEST" ||
    error "Deployment manifest no longer uses imagePullPolicy: Never"

log "Checking Docker, Kubernetes, and k3s access..."
docker info >/dev/null 2>&1 || error "Docker is not available"
kubectl --context "$KUBE_CONTEXT" get --raw=/readyz >/dev/null ||
    error "Kubernetes context '$KUBE_CONTEXT' is not ready"
ssh -o BatchMode=yes -o ConnectTimeout=10 "$K3S_NODE" "sudo k3s ctr version >/dev/null" ||
    error "Cannot access k3s containerd on $K3S_NODE"
success "Deployment prerequisites are available"

PACKAGE_FILES=(package.json package-lock.json)
if ! git -C "$LIRA_APP_DIR" diff --quiet HEAD -- "${PACKAGE_FILES[@]}"; then
    error "lira-app package manifests must be clean before the automatic version commit"
fi

if [ -n "$(git -C "$LIRA_APP_DIR" status --porcelain)" ]; then
    if [ "${ALLOW_DIRTY:-0}" != "1" ]; then
        error "lira-app has uncommitted changes; commit them first or explicitly set ALLOW_DIRTY=1"
    fi
    warn "ALLOW_DIRTY=1: uncommitted lira-app changes will be included in this release"
fi

allocate_loopback_port() {
    node -e '
        const server = require("node:net").createServer();
        server.on("error", (error) => {
            console.error(error);
            process.exitCode = 1;
        });
        server.listen(0, "127.0.0.1", () => {
            const address = server.address();
            if (!address || typeof address === "string") {
                console.error("Could not allocate a loopback port");
                process.exitCode = 1;
                server.close();
                return;
            }
            console.log(address.port);
            server.close();
        });
    '
}

PLAYWRIGHT_PORT="$(allocate_loopback_port)"
case "$PLAYWRIGHT_PORT" in
    '' | *[!0-9]*) error "Could not allocate an isolated Playwright port" ;;
esac

cleanup_browser_test_server() {
    local listener_pid
    local listener_command

    while IFS= read -r listener_pid; do
        [ -n "$listener_pid" ] || continue
        listener_command="$(ps -p "$listener_pid" -o command= 2>/dev/null || true)"
        case "$listener_command" in
            *scripts/start-browser-test-server.mjs*)
                kill "$listener_pid" 2>/dev/null || true
                ;;
        esac
    done < <(lsof -nP -tiTCP:"$PLAYWRIGHT_PORT" -sTCP:LISTEN 2>/dev/null || true)
}

trap cleanup_browser_test_server EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

log "Running the Lira checks..."
(
    cd "$LIRA_APP_DIR"
    LIRA_PLAYWRIGHT_PORT="$PLAYWRIGHT_PORT" npm run check
)
cleanup_browser_test_server
trap - EXIT INT TERM
success "Lira checks passed"

log "Building the versioned linux/amd64 image..."
(
    cd "$LIRA_APP_DIR"
    npm run build:container -- --platform linux/amd64
)

APP_VERSION="$(node -p "require('$LIRA_APP_DIR/package.json').version")"
if git -C "$LIRA_APP_DIR" diff --quiet HEAD -- "${PACKAGE_FILES[@]}"; then
    error "Container build did not update package.json and package-lock.json"
fi
git -C "$LIRA_APP_DIR" commit --only -m "Bump version to $APP_VERSION" -- "${PACKAGE_FILES[@]}"
success "Committed the Lira $APP_VERSION package version bump"

SOURCE_IMAGE="lira-app:$APP_VERSION"
docker image inspect "$SOURCE_IMAGE" >/dev/null 2>&1 ||
    error "Container build did not produce $SOURCE_IMAGE"
docker tag "$SOURCE_IMAGE" "$DEPLOY_IMAGE"
LOCAL_IMAGE_ID="$(docker image inspect --format '{{.Id}}' "$DEPLOY_IMAGE")"
success "Built Lira $APP_VERSION as $DEPLOY_IMAGE ($LOCAL_IMAGE_ID)"

log "Importing $DEPLOY_IMAGE into $K3S_NODE..."
docker save "$DEPLOY_IMAGE" | ssh "$K3S_NODE" "sudo k3s ctr images import -"
success "Image imported into k3s"
python3 "$SCRIPT_DIR/pin-local-image.py" lira --host "$K3S_NODE" \
    --expected-image-id "$LOCAL_IMAGE_ID"
PINNED_IMAGE="$(awk '$1 == "image:" && $2 ~ /^docker.io\/library\/lira@sha256:/ {print $2}' "$LIRA_MANIFEST")"
[ -n "$PINNED_IMAGE" ] || error "No verified Lira digest pin was written"

log "Applying manifests and restarting the deployment..."
if [ "$DEPLOY_SECRETS" -eq 1 ]; then
    "$SCRIPT_DIR/deploy.sh" "$NAMESPACE"
else
    kubectl config use-context "$KUBE_CONTEXT"
    kubectl apply -f "$REPO_ROOT/apps/$NAMESPACE/namespace.yaml"
    kubectl apply -k "$REPO_ROOT/apps/$NAMESPACE"
fi
kubectl rollout restart "deployment/$DEPLOYMENT" -n "$NAMESPACE"
kubectl rollout status "deployment/$DEPLOYMENT" -n "$NAMESPACE" --timeout=120s
success "Deployment rollout completed"

POD_NAME="$(
    kubectl get pods -n "$NAMESPACE" -l "app=$DEPLOYMENT" \
        --sort-by=.metadata.creationTimestamp \
        -o jsonpath='{.items[-1].metadata.name}'
)"
[ -n "$POD_NAME" ] || error "No Lira pod found after rollout"

POD_IMAGE_ID="$(
    kubectl get pod "$POD_NAME" -n "$NAMESPACE" \
        -o jsonpath='{.status.containerStatuses[?(@.name=="lira")].imageID}'
)"
[ "$POD_IMAGE_ID" = "$LOCAL_IMAGE_ID" ] || [ "$POD_IMAGE_ID" = "$PINNED_IMAGE" ] ||
    error "Running image mismatch: built $LOCAL_IMAGE_ID, pod uses $POD_IMAGE_ID"
success "Pod $POD_NAME is running the image that was just built"

log "Checking runtime health and version..."
RUNTIME_DETAILS="$(
    kubectl exec -n "$NAMESPACE" "$POD_NAME" -c lira -- \
        node --input-type=module -e '
            const expectedVersion = process.argv[1];
            const healthResponse = await fetch("http://127.0.0.1:3000/healthz");
            if (!healthResponse.ok) {
                throw new Error(`Health check returned HTTP ${healthResponse.status}`);
            }
            const health = await healthResponse.json();
            if (health.status !== "ok") {
                throw new Error(`Unexpected health response: ${JSON.stringify(health)}`);
            }
            const settingsResponse = await fetch("http://127.0.0.1:3000/settings");
            if (!settingsResponse.ok) {
                throw new Error(`Settings check returned HTTP ${settingsResponse.status}`);
            }
            const settings = await settingsResponse.text();
            if (!settings.includes(`Version ${expectedVersion}`)) {
                throw new Error(`Settings does not display Version ${expectedVersion}`);
            }
            console.log(JSON.stringify({ health, version: expectedVersion }));
        ' "$APP_VERSION"
)"
success "Runtime verified: $RUNTIME_DETAILS"

success "Lira $APP_VERSION is available at https://lira.twin-barley.ts.net"
