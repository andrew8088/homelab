#!/bin/zsh -f
# Run on the second Mac as the account that uses Codex.
emulate -L zsh
set -euo pipefail
umask 077
export PATH=/usr/bin:/bin:/usr/sbin:/sbin
die() { print -u2 -r -- "$1"; exit 1; }
(( EUID != 0 )) || die 'Run this as your normal Mac user.'
root=${CODEX_HOME:-$HOME/.codex}
config="$root/config.toml"
dir="$HOME/.config/artifacts"
helper="$dir/mac2-headers"
endpoint=https://artifacts.twin-barley.ts.net/mcp
service=net.ts.twin-barley.artifacts.codex
account=codex-mac-2
[[ "$helper" != *[\"\\[:cntrl:]]* ]] || die 'Unsupported home directory path.'
[[ ! -L "$config" && ! -L "$dir" && ! -L "$helper" ]] || die 'Refusing to replace a symlink.'
mkdir -p "$dir" "$root"
work=$(mktemp -d "$dir/.setup.XXXXXXXX")
trap 'rm -f "$work/helper" "$work/block" "$work/response"; rmdir "$work"' EXIT
cat > "$work/helper" <<'HELPER'
#!/bin/zsh -f
set -eu
value=$(/usr/bin/security find-generic-password -s net.ts.twin-barley.artifacts.codex -a codex-mac-2 -w)
[[ ${#value} == 64 && "$value" != *[^a-f0-9]* ]] || exit 1
printf '{"Authorization":"Bearer %s"}\n' "$value"
HELPER
chmod 700 "$work/helper"
cat > "$work/block" <<BLOCK
[mcp_servers.artifacts]
url = "$endpoint"
http_headers_helper = "$helper"
default_tools_approval_mode = "writes"
startup_timeout_sec = 20
tool_timeout_sec = 30
BLOCK
configured=0
if [[ -f "$config" ]] && grep -Eq "^[[:space:]]*\\[[[:space:]]*[\"']?mcp_servers[\"']?[[:space:]]*\\.[[:space:]]*[\"']?artifacts[\"']?[[:space:]]*[] .]" "$config"; then
  awk '/^\[mcp_servers\.artifacts\]$/ {n=6} n>0 {print; n--}' "$config" | cmp -s - "$work/block" ||
    die "An Artifacts configuration already exists in $config. It was left unchanged."
  configured=1
fi
if [[ -e "$helper" ]] && ! cmp -s "$helper" "$work/helper"; then
  die "A different helper already exists at $helper."
fi
print 'Checking Artifacts over Tailscale…'
curl -qfsS --max-time 15 --output /dev/null "https://artifacts.twin-barley.ts.net/" ||
  die 'Connect to Tailscale as the Artifacts owner and retry.'
tokenfile="${0:A:h}/mac2.token"
save=0
if [[ -f "$tokenfile" && ! -L "$tokenfile" ]]; then
  token=$(<"$tokenfile")
  save=1
elif token=$(security find-generic-password -s "$service" -a "$account" -w 2>/dev/null); then
  print 'Using the existing Mac Keychain entry.'
else
  read -rs 'token?Paste the Artifacts Mac 2 token (hidden), then press Return: '
  print
  save=1
fi
[[ ${#token} == 64 && "$token" != *[^a-f0-9]* ]] || die 'Expected a 64-character token.'
# Keep the bearer token out of argv, logs and the Codex configuration.
printf 'Authorization: Bearer %s\n' "$token" | curl -qfsS --max-time 20 -H @- \
  -H 'Content-Type: application/json' -H 'Accept: application/json, text/event-stream' \
  -H 'MCP-Protocol-Version: 2026-07-28' -H 'Mcp-Method: tools/list' \
  --data '{"jsonrpc":"2.0","id":1,"method":"tools/list","params":{"_meta":{"io.modelcontextprotocol/protocolVersion":"2026-07-28","io.modelcontextprotocol/clientInfo":{"name":"artifacts-mac-setup","version":"1"},"io.modelcontextprotocol/clientCapabilities":{}}}}' \
  -o "$work/response" "$endpoint" || die 'MCP authentication failed. Check Tailscale and the token.'
plutil -extract result.tools json -o - "$work/response" | grep -F 'create_artifact' >/dev/null ||
  die 'The expected Artifacts tools were unavailable.'
if (( save )); then
  printf 'add-generic-password -U -s %s -a %s -w %s\n' "$service" "$account" "$token" |
    security -i >/dev/null 2>&1 || die 'Could not save the token in Keychain.'
fi
[[ $("$work/helper") == "{\"Authorization\":\"Bearer $token\"}" ]] || die 'Keychain verification failed.'
unset token
mv "$work/helper" "$helper"
if (( ! configured )); then
  if [[ -f "$config" ]]; then
    backup=$(mktemp "$root/config.toml.before-artifacts.XXXXXXXX")
    cat "$config" > "$backup"
    print -r -- "Existing configuration saved to $backup"
  fi
  { print; cat "$work/block"; } >> "$config"
fi
if [[ -f "$tokenfile" && ! -L "$tokenfile" ]]; then
  rm -f "$tokenfile"
fi
print 'Artifacts MCP verified and installed. Quit and reopen Codex, then ask it to list your artifacts.'
