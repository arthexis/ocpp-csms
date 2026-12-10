#!/usr/bin/env bash
# Actual DHCP lease on a disposable cable. Never run against an appliance.
set -euo pipefail
[[ "${GITHUB_ACTIONS:-}" == true && "${RUNNER_ENVIRONMENT:-}" == github-hosted ]]
[[ "$EUID" -eq 0 ]]
repo="$(cd "$(dirname "$0")/../.." && pwd)"
tmp="$(mktemp -d)"
pi="od-pi-$BASHPID"
charger="od-ch-$BASHPID"
pi_link="odp$BASHPID"
ch_link="odc$BASHPID"
server_pid=""
cleanup() {
  if [[ -n "$server_pid" ]]; then
    kill "$server_pid" 2>/dev/null || true
    wait "$server_pid" 2>/dev/null || true
  fi
  ip netns delete "$charger" 2>/dev/null || true
  ip netns delete "$pi" 2>/dev/null || true
  ip link delete "$pi_link" 2>/dev/null || true
  rm -rf "$tmp"
}
trap cleanup EXIT

ip netns add "$pi"
ip netns add "$charger"
ip link add "$pi_link" netns "$pi" type veth peer name "$ch_link" netns "$charger"
ip -n "$pi" addr add 192.0.2.1/24 dev "$pi_link"
ip -n "$pi" link set "$pi_link" up
ip -n "$charger" link set "$ch_link" up
test -z "$(ip -n "$charger" -o -4 addr show dev "$ch_link")"
test -z "$(ip -n "$charger" -4 route show)"
test -z "$(ip netns exec "$pi" nft list tables)"

# Render the production template. The host-only hardware guard is exercised
# separately: this fixture deliberately uses veth, not a physical interface.
python3 - "$repo" "$pi_link" "$tmp" <<'PY'
import sys
from pathlib import Path
from jinja2 import Environment, StrictUndefined

repo, interface, tmp = sys.argv[1:]
source = Path(repo, "ansible/roles/ocpp_discover/templates/charger-dhcp.conf.j2")
rendered = Environment(undefined=StrictUndefined).from_string(source.read_text()).render(
    ocpp_discover_interface=interface,
    ocpp_discover_dhcp_start="192.0.2.20",
    ocpp_discover_dhcp_end="192.0.2.20",
)
# Egress and DNS controls are part of the production configuration, not
# injected for this fixture. Only the lease file path is redirected.
lease_setting = "dhcp-leasefile=/var/lib/ocpp-discover-dhcp/leases"
assert rendered.count(lease_setting) == 1
Path(tmp, "dnsmasq.conf").write_text(
    rendered.replace(lease_setting, f"dhcp-leasefile={tmp}/leases") + "\n"
)
PY
chmod 0755 "$tmp"
chown nobody:nogroup "$tmp"
dnsmasq --test --conf-file="$tmp/dnsmasq.conf"
ip netns exec "$pi" dnsmasq --keep-in-foreground --conf-file="$tmp/dnsmasq.conf" >"$tmp/server.log" 2>&1 &
server_pid=$!

# The address may only be installed by the client event callback after a
# real DHCP ACK; refuse any router/DNS options or unexpected lease.
cat >"$tmp/client-script" <<'CLIENT'
#!/bin/sh
set -eu
[ "$1" = bound ] || exit 0
[ "$ip" = 192.0.2.20 ]
[ "$subnet" = 255.255.255.0 ]
[ -z "${router:-}" ] && [ -z "${dns:-}" ]
ip address add "$ip/24" dev "$interface"
CLIENT
chmod 0755 "$tmp/client-script"
if ! timeout 15 ip netns exec "$charger" udhcpc -f -n -q -t 4 -T 2 -i "$ch_link" -s "$tmp/client-script"; then
  cat "$tmp/server.log"
  exit 1
fi
grep -q ' 192\.0\.2\.20/24 ' < <(ip -n "$charger" -o -4 addr show dev "$ch_link")
test -z "$(ip -n "$charger" -4 route show default)"
grep -q ' 192\.0\.2\.20 ' "$tmp/leases"
test -z "$(ip netns exec "$pi" nft list tables)"
echo "PASS: zero-state charger obtained an isolated DHCP lease with no router, DNS or redirect"
