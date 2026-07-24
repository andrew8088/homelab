#!/bin/bash
set -euo pipefail

TEST_TMP_DIR="$(mktemp -d)"
TEST_SERVER_PID=""
cleanup() {
    if [ -n "$TEST_SERVER_PID" ] && kill -0 "$TEST_SERVER_PID" 2>/dev/null; then
        kill "$TEST_SERVER_PID" 2>/dev/null || true
    fi
    rm -rf "$TEST_TMP_DIR"
}
trap cleanup EXIT

FAKE_BIN="$TEST_TMP_DIR/bin"
FAKE_LIRA_APP="$TEST_TMP_DIR/lira-app"
CAPTURED_PORT="$TEST_TMP_DIR/playwright-port"
CAPTURED_PID="$TEST_TMP_DIR/playwright-pid"
CAPTURED_READY="$TEST_TMP_DIR/playwright-ready"
BUILD_OUTPUT="$TEST_TMP_DIR/build-output"
mkdir -p "$FAKE_BIN" "$FAKE_LIRA_APP/scripts"
printf '{"version":"1.2.3"}\n' >"$FAKE_LIRA_APP/package.json"
printf '{"version":"1.2.3","lockfileVersion":3}\n' >"$FAKE_LIRA_APP/package-lock.json"
printf '%s\n' \
    'import { writeFileSync } from "node:fs";' \
    'import { createServer } from "node:net";' \
    'const server = createServer();' \
    'server.listen(Number(process.env.LIRA_PLAYWRIGHT_PORT), "127.0.0.1", () => {' \
    '    writeFileSync(process.env.CAPTURED_READY, "ready");' \
    '});' >"$FAKE_LIRA_APP/scripts/start-browser-test-server.mjs"

for command_name in docker git kubectl ssh; do
    printf '#!/bin/sh\nexit 0\n' >"$FAKE_BIN/$command_name"
    chmod +x "$FAKE_BIN/$command_name"
done

printf '%s\n' \
    '#!/bin/sh' \
    'if [ "$*" = "run check" ]; then' \
    '    printf "%s\n" "${LIRA_PLAYWRIGHT_PORT-}" >"$CAPTURED_PORT"' \
    '    node scripts/start-browser-test-server.mjs &' \
    '    printf "%s\n" "$!" >"$CAPTURED_PID"' \
    '    attempt=0' \
    '    while [ ! -f "$CAPTURED_READY" ] && [ "$attempt" -lt 100 ]; do' \
    '        sleep 0.01' \
    '        attempt=$((attempt + 1))' \
    '    done' \
    '    [ -f "$CAPTURED_READY" ] || exit 74' \
    '    exit 73' \
    'fi' \
    'exit 0' >"$FAKE_BIN/npm"
chmod +x "$FAKE_BIN/npm"

export CAPTURED_PID CAPTURED_PORT CAPTURED_READY
set +e
PATH="$FAKE_BIN:$PATH" \
    LIRA_APP_DIR="$FAKE_LIRA_APP" \
    K3S_NODE="test-k3s-node" \
    "$(dirname "$0")/../scripts/build-lira.sh" >"$BUILD_OUTPUT" 2>&1
build_result=$?
set -e

if [ "$build_result" -ne 73 ]; then
    echo "Expected the npm check sentinel exit code 73, got $build_result" >&2
    cat "$BUILD_OUTPUT" >&2
    exit 1
fi

playwright_port="$(cat "$CAPTURED_PORT")"
case "$playwright_port" in
    '' | *[!0-9]*)
        echo "Expected build-lira.sh to assign a numeric LIRA_PLAYWRIGHT_PORT" >&2
        exit 1
        ;;
esac

if [ "$playwright_port" -lt 1 ] || [ "$playwright_port" -gt 65535 ]; then
    echo "Assigned Playwright port is out of range: $playwright_port" >&2
    exit 1
fi

if [ "$playwright_port" -eq 4312 ]; then
    echo "Expected an isolated Playwright port, got the shared default 4312" >&2
    exit 1
fi

TEST_SERVER_PID="$(cat "$CAPTURED_PID")"
attempt=0
while kill -0 "$TEST_SERVER_PID" 2>/dev/null && [ "$attempt" -lt 100 ]; do
    sleep 0.01
    attempt=$((attempt + 1))
done

if kill -0 "$TEST_SERVER_PID" 2>/dev/null; then
    echo "Expected build-lira.sh to clean up its Playwright server (PID $TEST_SERVER_PID)" >&2
    exit 1
fi

echo "build-lira Playwright port isolation test passed"
