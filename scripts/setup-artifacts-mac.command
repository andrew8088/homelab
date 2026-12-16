#!/bin/zsh -f
# Run as the Mac user who runs Codex. No client credentials are needed.
emulate -L zsh
set -euo pipefail
umask 077
export PATH=/usr/bin:/bin:/usr/sbin:/sbin
die() { print -u2 -r -- "$1"; exit 1; }
(( EUID != 0 )) || die 'Run this as your normal Mac user.'
root=${CODEX_HOME:-$HOME/.codex}
config="$root/config.toml"
endpoint=https://artifacts.twin-barley.ts.net/mcp
[[ ! -L "$config" ]] || die 'Refusing to replace a configuration symlink.'
mkdir -p "$root"
work=$(mktemp -d "$root/.artifacts-setup.XXXXXXXX")
trap 'rm -f "$work/config" "$work/response"; rmdir "$work"' EXIT

print 'Checking Artifacts MCP over Tailscale…'
curl -qfsS --max-time 20 -H 'Content-Type: application/json' \
  -H 'Accept: application/json, text/event-stream' \
  -H 'MCP-Protocol-Version: 2026-07-28' -H 'Mcp-Method: tools/list' \
  --data '{"jsonrpc":"2.0","id":1,"method":"tools/list","params":{"_meta":{"io.modelcontextprotocol/protocolVersion":"2026-07-28","io.modelcontextprotocol/clientInfo":{"name":"artifacts-mac-setup","version":"1"},"io.modelcontextprotocol/clientCapabilities":{}}}}' \
  -o "$work/response" "$endpoint" || die 'Connect to Tailscale as the Artifacts owner and retry.'
plutil -extract result.tools json -o - "$work/response" | grep -F 'create_artifact' >/dev/null ||
  die 'The expected Artifacts tools were unavailable.'

# Migrate only the exact helper lines from our two previous Mac setups.
# Preserve other servers and refuse to change custom authentication.
if [[ -f "$config" ]] && grep -Eq "^[[:space:]]*\\[[[:space:]]*[\"']?mcp_servers[\"']?[[:space:]]*\\.[[:space:]]*[\"']?artifacts[\"']?[[:space:]]*[] .]" "$config"; then
  awk -v home="$HOME" -v url="$endpoint" '
    /^[[:space:]]*\[/ { active = ($0 == "[mcp_servers.artifacts]"); count += active }
    active && $0 == "url = \"" url "\"" { matched++ }
    active && ($0 == "http_headers_helper = \"" home "/.config/artifacts/headers.py\"" ||
               $0 == "http_headers_helper = \"" home "/.config/artifacts/mac2-headers\"") { next }
    active && /^[[:space:]]*(http_headers_helper|http_headers|env_http_headers|bearer_token_env_var)[[:space:]]*=/ { custom=1 }
    {print}
    END {if (count!=1 || matched!=1 || custom) exit 1}
  ' "$config" > "$work/config" || die "Custom Artifacts settings found in $config. Left unchanged."
else
  if [[ -f "$config" ]]; then cat "$config" > "$work/config"; fi
  cat >> "$work/config" <<BLOCK

[mcp_servers.artifacts]
url = "$endpoint"
default_tools_approval_mode = "writes"
startup_timeout_sec = 20
tool_timeout_sec = 30
BLOCK
fi
if [[ -f "$config" ]]; then
  if cmp -s "$config" "$work/config"; then
    print 'Artifacts MCP verified. Codex is already configured.'
    exit 0
  fi
  backup=$(mktemp "$root/config.toml.before-artifacts.XXXXXXXX")
  cat "$config" > "$backup"
  print -r -- "Existing configuration saved to $backup"
fi
mv "$work/config" "$config"
print 'Artifacts MCP verified and installed. Quit and reopen Codex, then ask it to list your artifacts.'
