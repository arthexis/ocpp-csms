#!/usr/bin/env bash
# Run last on a disposable GitHub-hosted integration runner only.
set -euo pipefail
[[ "${GITHUB_ACTIONS:-}" == true && "${RUNNER_ENVIRONMENT:-}" == github-hosted ]]
[[ "$(id -u)" != 0 ]]
root="$HOME/.local/share/ocpp-csms"
storage="$HOME/ocpp-csms-data"
site=/etc/nginx/conf.d/ocpp-csms-private-diagnostics.conf
unrelated=/etc/nginx/conf.d/ci-unrelated-keep.conf
exposure=/etc/ocpp-csms/exposure.toml
diagnostics=/etc/ocpp-csms/diagnostics-https.json
archive=/var/lib/ocpp-csms/diagnostics/ci-uninstall-preserve
tls=/etc/ocpp-csms/tls/ci-uninstall-preserve
die() { echo "::error::$*" >&2; exit 1; }

test -d "$root" && test -d "$storage"
sudo systemctl is-active --quiet ocpp-csms-diagnose.socket
for path in "$site" "$unrelated" "$exposure" "$diagnostics" "$archive" "$tls"; do
  sudo test ! -e "$path" || die "Refusing to overwrite existing fixture path $path"
done
# Make an unrelated private-site configuration at the fixed managed path.
printf '# unrelated site; preserve\n' | sudo tee "$site" >/dev/null
if ./deploy.sh --uninstall; then
  die "uninstall unexpectedly accepted an ambiguous private site"
fi
sudo grep -F 'unrelated site; preserve' "$site" >/dev/null
test -d "$root"
sudo systemctl is-active --quiet ocpp-csms-diagnose.socket

# A managed site and stale selections may be removed; durable files may not.
printf '# Managed by ocpp-csms private diagnostics (CI fixture)\n' | sudo tee "$site" >/dev/null
printf '# another application\n' | sudo tee "$unrelated" >/dev/null
printf 'hostname = "example.test"\n' | sudo tee "$exposure" >/dev/null
printf '{"hostname":"example.test"}\n' | sudo tee "$diagnostics" >/dev/null
printf 'diagnostic evidence\n' | sudo tee "$archive" >/dev/null
printf 'TLS evidence\n' | sudo tee "$tls" >/dev/null
sudo nginx -t

db="$(find "$storage/schemas" -name ocpp-csms.sqlite3 -print -quit)"
test -f "$db"
db_id="$(stat -c '%d:%i' "$db")"

./deploy.sh --uninstall
for path in "$root" "$site" "$exposure" "$diagnostics" /run/ocpp-csms-diagnose.sock \
  /etc/systemd/system/ocpp-csms-diagnose.socket /etc/systemd/system/ocpp-csms-diagnose.service; do
  sudo test ! -e "$path" || die "Uninstall left $path"
done
if sudo systemctl is-active --quiet ocpp-csms-diagnose.socket; then
  die "Diagnostic activation socket still active"
fi
sudo grep -F 'another application' "$unrelated" >/dev/null
sudo grep -F 'diagnostic evidence' "$archive" >/dev/null
sudo grep -F 'TLS evidence' "$tls" >/dev/null
test "$(stat -c '%d:%i' "$db")" = "$db_id"
# Same operation on the already removed installation must converge.
./deploy.sh --uninstall
sudo test -f "$unrelated"
test "$(stat -c '%d:%i' "$db")" = "$db_id"
echo "PASS: bounded diagnostics uninstall, idempotence, unrelated configuration and durable evidence preserved"
