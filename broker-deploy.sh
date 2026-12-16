#!/bin/sh
# Fixed local owner recipe; no supplied args or privilege grant.
set -eu
[ "$#" -eq 0 ] && [ "$(hostname -s)" = gway-003 ] && [ "$(id -u)" -ne 0 ] || exit 2
root=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd -P)
revision=${root##*/}
case "$revision" in *[!0-9a-f]*|'') exit 2;; esac
[ "${#revision}" -eq 40 ] || exit 2
[ "$root" = "$HOME/.local/share/ocpp-csms/checkouts/$revision" ] || exit 2
[ "$(git -C "$root" rev-parse --verify HEAD)" = "$revision" ] || exit 2
[ "$(git -C "$root" config --get remote.origin.url)" = https://github.com/arthexis/ocpp-csms.git ] || exit 2
[ -z "$(git -C "$root" status --porcelain --untracked-files=all)" ] || exit 2
# Existing owner authorization only; no interactive prompt in the broker.
sudo -n true
cd "$root"
exec ./deploy.sh --no-private-diag-probe -- \
  -e ocpp_discover_wired_auto=true -e ocpp_discover_interface=eth0 \
  -e ocpp_csms_wired_interface=eth0 -e ocpp_discover_dhcp_enabled=false \
  -e '{"ocpp_discover_direct_pair":[],"ocpp_discover_wired_scope":[],"ocpp_discover_duplicate_recovery":[]}' \
  -e ocpp_csms_mcp_default_read=true \
  -e "ocpp_csms_mcp_deployment_checkout=$root" -e "ocpp_csms_mcp_deployment_revision=$revision"
