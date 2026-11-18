#!/usr/bin/env bash
# Run on the Matter host: sudo bash setup-matter-network.sh eth0 <Thread-OMR-prefix>
# No Thread credentials, radio, RA overrides, or forwarding changes.
set -euo pipefail
interface="${1:?LAN interface required}"
thread_prefix="${2:?Thread OMR IPv6 prefix required}"
[[ $EUID -eq 0 ]] || { echo 'Run with sudo on the Matter host.' >&2; exit 1; }
python3 - "$interface" "$thread_prefix" <<'PY'
import ipaddress, pathlib, sys
assert pathlib.Path('/sys/class/net', sys.argv[1]).exists(), 'Unknown interface'
network = ipaddress.IPv6Network(sys.argv[2], strict=True)
assert network.prefixlen == 64 and network.subnet_of(ipaddress.IPv6Network('fc00::/7')), 'Expected Thread ULA /64'
PY
# Verify that this is the currently advertised routed network before opening it.
ip -6 route show "$thread_prefix" | grep -F "dev $interface" >/dev/null
ufw status | grep -q '^Status: active'
ufw allow in on "$interface" proto udp from "$thread_prefix" to any comment 'Matter Thread reports'
# Sleepy devices can report after the default conntrack entry has expired.
printf '%s\n' 'net.netfilter.nf_conntrack_udp_timeout_stream = 3600' > /etc/sysctl.d/90-matter-udp.conf
sysctl -p /etc/sysctl.d/90-matter-udp.conf
echo 'Existing network manager RA handling and IPv6 forwarding settings preserved.'
