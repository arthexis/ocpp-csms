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
csms_pid=""
peer_pid=""
cleanup() {
  for pid in "$peer_pid" "$csms_pid" "$server_pid"; do
    if [[ -n "$pid" ]]; then
      kill "$pid" 2>/dev/null || true
      wait "$pid" 2>/dev/null || true
    fi
  done
  ip netns delete "$charger" 2>/dev/null || true
  ip netns delete "$pi" 2>/dev/null || true
  ip link delete "$pi_link" 2>/dev/null || true
  rm -rf "$tmp"
}
trap cleanup EXIT

ip netns add "$pi"
ip netns add "$charger"
ip link add "$pi_link" netns "$pi" type veth peer name "$ch_link" netns "$charger"
ip -n "$pi" link set lo up
ip -n "$charger" link set lo up
ip -n "$pi" addr add 10.253.57.1/24 dev "$pi_link"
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
    ocpp_discover_dhcp_start="10.253.57.20",
    ocpp_discover_dhcp_end="10.253.57.20",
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
[ "$ip" = 10.253.57.20 ]
[ "$subnet" = 255.255.255.0 ]
[ -z "${router:-}" ] && [ -z "${dns:-}" ]
ip address add "$ip/24" dev "$interface"
CLIENT
chmod 0755 "$tmp/client-script"
if ! timeout 15 ip netns exec "$charger" udhcpc -f -n -q -t 4 -T 2 -i "$ch_link" -s "$tmp/client-script"; then
  cat "$tmp/server.log"
  exit 1
fi
grep -q ' 10\.253\.57\.20/24 ' < <(ip -n "$charger" -o -4 addr show dev "$ch_link")
test -z "$(ip -n "$charger" -4 route show default)"
grep -q ' 10\.253\.57\.20 ' "$tmp/leases"
test -z "$(ip netns exec "$pi" nft list tables)"
echo "PASS: zero-state charger obtained an isolated DHCP lease with no router, DNS or redirect"


# Do not preseed any OCPP state. Use the same newly leased charger and run
# negative protocol evidence first; only the subsequent real OCPP frame may
# promote an adaptation. All listeners and nftables are namespace-local.
python3 -m venv "$tmp/venv"
# pip builds local sources in place. Never create root-owned egg-info or
# build files in the shared checkout used by the subsequent Ansible fixture.
mkdir "$tmp/package-source"
cp "$repo/pyproject.toml" "$repo/README.md" "$tmp/package-source/"
cp -R "$repo/src" "$tmp/package-source/src"
"$tmp/venv/bin/python" -m pip install --quiet "$tmp/package-source"
python="$tmp/venv/bin/python"
fixture="$repo/tests/deployment/discover_direct_proof_fixture.py"
mkdir "$tmp/csms"
export OCPP_CSMS_AUTH_CONFIG="$tmp/no-auth.json"
ip netns exec "$pi" "$python" -m ocpp_csms.cli --data-dir "$tmp/csms" serve --host 0.0.0.0 --port 9000 >"$tmp/csms.log" 2>&1 &
csms_pid=$!
for _ in {1..50}; do
  if [[ -n "$(ip netns exec "$pi" ss -H -ltn sport = :9000)" ]]; then break; fi
  sleep 0.2
done
if [[ -z "$(ip netns exec "$pi" ss -H -ltn sport = :9000)" ]]; then
  cat "$tmp/csms.log"
  exit 1
fi
test ! -e "$tmp/state/discovered.json"
for mode in non_ocpp ocpp; do
  ip -n "$charger" neigh flush to 10.253.57.10 dev "$ch_link"
  ip netns exec "$charger" "$python" "$fixture" peer 10.253.57.10 8000 "$mode" &
  peer_pid=$!
  if ! timeout 25 ip netns exec "$pi" "$python" "$fixture" prove "$tmp" "$pi_link" 10.253.57.10 10.253.57.20 "$mode"; then
    cat "$tmp/csms.log"
    exit 1
  fi
  if [[ "$mode" = non_ocpp ]]; then
    kill "$peer_pid" 2>/dev/null || true
    wait "$peer_pid" 2>/dev/null || true
  else
    wait "$peer_pid"
  fi
  peer_pid=""
done
echo "PASS: real DHCP-to-8000 OCPP proof, rollback of ordinary TCP, and isolated persistence"


# Separate static duplicate-IP cases, still confined to the disposable cable.
# The Pi and charger genuinely start with the same IPv4 address; no recovery
# or target alias is preconfigured. Stop the isolated DHCP process first.
kill "$server_pid"
wait "$server_pid" || true
server_pid=""
ip netns exec "$pi" nft delete table ip ocpp_field_redirect
ip -n "$pi" address del 10.253.57.10/32 dev "$pi_link"
ip -n "$pi" address del 10.253.57.1/24 dev "$pi_link"
ip -n "$charger" address del 10.253.57.20/24 dev "$ch_link"
ip -n "$pi" address add 10.253.57.30/24 dev "$pi_link"
ip -n "$charger" address add 10.253.57.30/24 dev "$ch_link"
mv "$tmp/state" "$tmp/initial-state"
mv "$tmp/isolated.nft" "$tmp/initial-route.nft"
for mode in duplicate_non_ocpp duplicate_ocpp; do
  ip -n "$charger" neigh flush to 10.253.57.10 dev "$ch_link"
  ip netns exec "$charger" "$python" "$fixture" peer 10.253.57.10 8000 "$mode" &
  peer_pid=$!
  if ! timeout 40 ip netns exec "$pi" "$python" "$fixture" prove "$tmp" "$pi_link" 10.253.57.10 10.253.57.30 "$mode"; then
    cat "$tmp/csms.log"
    exit 1
  fi
  if [[ "$mode" = duplicate_non_ocpp ]]; then
    kill "$peer_pid" 2>/dev/null || true
    wait "$peer_pid" 2>/dev/null || true
  else
    wait "$peer_pid"
  fi
  peer_pid=""
done
echo "PASS: real duplicate IPv4 rollback and Pi-only recovery with fresh OCPP proof"
