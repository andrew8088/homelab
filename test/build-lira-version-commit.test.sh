#!/bin/bash
set -euo pipefail

TEST_TMP_DIR="$(mktemp -d)"
cleanup() {
    rm -rf "$TEST_TMP_DIR"
}
trap cleanup EXIT

FAKE_BIN="$TEST_TMP_DIR/bin"
FAKE_LIRA_APP="$TEST_TMP_DIR/lira-app"
FAKE_REPO="$TEST_TMP_DIR/homelab"
BUILD_OUTPUT="$TEST_TMP_DIR/build-output"
mkdir -p "$FAKE_BIN" "$FAKE_LIRA_APP"
mkdir -p "$FAKE_REPO/scripts" "$FAKE_REPO/apps/lira"
cp "$(dirname "$0")/../scripts/build-lira.sh" "$FAKE_REPO/scripts/"
cp "$(dirname "$0")/../scripts/pin-local-image.py" "$FAKE_REPO/scripts/"
cp "$(dirname "$0")/../apps/lira/deployment.yaml" "$FAKE_REPO/apps/lira/"

printf '{"name":"lira-app","version":"1.2.3"}\n' >"$FAKE_LIRA_APP/package.json"
printf '{"name":"lira-app","version":"1.2.3","lockfileVersion":3,"packages":{"":{"name":"lira-app","version":"1.2.3"}}}\n' \
    >"$FAKE_LIRA_APP/package-lock.json"
printf 'original app work\n' >"$FAKE_LIRA_APP/notes.txt"

git -C "$FAKE_LIRA_APP" init -q
git -C "$FAKE_LIRA_APP" config user.name "Build Lira Test"
git -C "$FAKE_LIRA_APP" config user.email "build-lira-test@example.com"
git -C "$FAKE_LIRA_APP" add package.json package-lock.json notes.txt
git -C "$FAKE_LIRA_APP" commit -q -m "Initial package version"
printf 'uncommitted app work\n' >"$FAKE_LIRA_APP/notes.txt"
git -C "$FAKE_LIRA_APP" add notes.txt

printf '%s\n' \
    '#!/bin/sh' \
    'case "$*" in' \
    '    "run check") exit 0 ;;' \
    '    "run build:container -- --platform linux/amd64")' \
    '        printf '\''{"name":"lira-app","version":"1.3.0"}\n'\'' >package.json' \
    '        printf '\''{"name":"lira-app","version":"1.3.0","lockfileVersion":3,"packages":{"":{"name":"lira-app","version":"1.3.0"}}}\n'\'' >package-lock.json' \
    '        exit 0' \
    '        ;;' \
    'esac' \
    'exit 1' >"$FAKE_BIN/npm"

printf '%s\n' \
    '#!/bin/sh' \
    'if [ "$1" = "info" ] || [ "$1" = "tag" ]; then exit 0; fi' \
    'if [ "$1 $2" = "image inspect" ]; then' \
    '    case "$*" in *"--format"*) printf "sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa\n" ;; esac' \
    '    exit 0' \
    'fi' \
    'if [ "$1" = "save" ]; then printf "fake image\n"; exit 0; fi' \
    'exit 1' >"$FAKE_BIN/docker"

printf '%s\n' \
    '#!/bin/sh' \
    'case "$*" in' \
    '    *"get pods"*) printf "lira-test-pod" ;;' \
    '    *"get pod lira-test-pod"*) printf "docker.io/library/lira@sha256:bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb" ;;' \
    '    *"exec "*"lira-test-pod"*) printf '\''{"health":{"status":"ok"},"version":"1.3.0"}\n'\'' ;;' \
    'esac' \
    'exit 0' >"$FAKE_BIN/kubectl"

cat >"$FAKE_BIN/ssh" <<'SH'
#!/bin/sh
case "$*" in
    *"sudo -n python3 -c"*)
        printf '%s\n' '{"reference":"docker.io/library/lira@sha256:bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb","image_id":"sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"}'
        ;;
    *) cat >/dev/null ;;
esac
SH
printf '#!/bin/sh\nprintf "ID TITLE\\n"\n' >"$FAKE_BIN/op"
chmod +x "$FAKE_BIN/npm" "$FAKE_BIN/docker" "$FAKE_BIN/kubectl" "$FAKE_BIN/ssh" "$FAKE_BIN/op"

PATH="$FAKE_BIN:$PATH" \
    ALLOW_DIRTY=1 \
    LIRA_APP_DIR="$FAKE_LIRA_APP" \
    K3S_NODE="test-k3s-node" \
    "$FAKE_REPO/scripts/build-lira.sh" >"$BUILD_OUTPUT" 2>&1

if [ "$(git -C "$FAKE_LIRA_APP" log -1 --format=%s)" != "Bump version to 1.3.0" ]; then
    echo "Expected the package version bump commit" >&2
    cat "$BUILD_OUTPUT" >&2
    exit 1
fi

if [ "$(git -C "$FAKE_LIRA_APP" status --porcelain)" != "M  notes.txt" ]; then
    echo "Expected the version commit to preserve unrelated staged app work" >&2
    git -C "$FAKE_LIRA_APP" status --short >&2
    exit 1
fi

committed_files="$(git -C "$FAKE_LIRA_APP" diff-tree --no-commit-id --name-only -r HEAD)"
if [ "$committed_files" != $'package-lock.json\npackage.json' ]; then
    echo "Expected only package.json and package-lock.json in the version commit" >&2
    printf '%s\n' "$committed_files" >&2
    exit 1
fi

echo "build-lira version commit test passed"
