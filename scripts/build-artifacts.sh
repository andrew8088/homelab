#!/bin/bash
# Build/import only. Apply the reviewed deployment separately after its preflight.
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(dirname "$SCRIPT_DIR")"
ARTIFACTS_APP_DIR="${ARTIFACTS_APP_DIR:-$REPO_ROOT/../artifacts}"
K3S_NODE="${K3S_NODE:-k3s-prod}"

for command_name in go python3 ssh git; do command -v "$command_name" >/dev/null; done
test -z "$(git -C "$ARTIFACTS_APP_DIR" status --porcelain --untracked-files=no)" || {
    echo 'Commit and review tracked application changes before release.' >&2; exit 1;
}
REVISION="$(git -C "$ARTIFACTS_APP_DIR" rev-parse HEAD)"
EPOCH="$(git -C "$ARTIFACTS_APP_DIR" show -s --format=%ct HEAD)"
RELEASE_DIR="$(mktemp -d "${TMPDIR:-/tmp}/artifacts-release.XXXXXX")"
trap 'rm -rf "$RELEASE_DIR"' EXIT
mkdir "$RELEASE_DIR/source"
# Untracked files never enter the build or recovery archive.
git -C "$ARTIFACTS_APP_DIR" archive --format=tar "$REVISION" > "$RELEASE_DIR/source.tar"
tar -xf "$RELEASE_DIR/source.tar" -C "$RELEASE_DIR/source"
(
    cd "$RELEASE_DIR/source"
    make check
    CGO_ENABLED=0 GOOS=linux GOARCH=amd64 go build -trimpath \
        -ldflags "-s -w -X main.revision=$REVISION" -o "$RELEASE_DIR/artifacts" ./cmd/artifacts
    python3 scripts/build-oci.py --binary "$RELEASE_DIR/artifacts" --revision "$REVISION" \
        --epoch "$EPOCH" --output "$RELEASE_DIR/image.tar" > "$RELEASE_DIR/image.json"
)
# Updating the latest tag must not race the coordinator's image inventory/export.
ssh -o BatchMode=yes -o ConnectTimeout=10 "$K3S_NODE" \
    'sudo -n flock -n /run/lock/homelab-backup-operation.lock k3s ctr images import --platform linux/amd64 -' < "$RELEASE_DIR/image.tar"
IMAGE_ID="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["image_configuration"])' "$RELEASE_DIR/image.json")"
python3 "$SCRIPT_DIR/pin-local-image.py" artifacts --host "$K3S_NODE" --expected-image-id "$IMAGE_ID"
# Stage exact source by image digest for encrypted extras. No live app changes.
python3 "$SCRIPT_DIR/stage-artifacts-source.py" --host "$K3S_NODE" \
    --archive "$RELEASE_DIR/source.tar" --receipt "$RELEASE_DIR/image.json"
echo 'Imported and pinned the reviewed image; deployment has not been applied.'
