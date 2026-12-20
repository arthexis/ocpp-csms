#!/usr/bin/env bash
# Run last on a disposable GitHub-hosted integration runner only.
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/timing_receipts.sh"
[[ "${GITHUB_ACTIONS:-}" == true && "${RUNNER_ENVIRONMENT:-}" == github-hosted ]]
[[ "$(id -u)" != 0 ]]
root="$HOME/.local/share/ocpp-csms"
storage="$HOME/ocpp-csms-data"
site=/etc/nginx/conf.d/ocpp-csms-private-diagnostics.conf
unrelated=/etc/nginx/conf.d/ci-unrelated-keep.conf
pending=/etc/nginx/.ocpp-csms-uninstall-pending
bad=/etc/nginx/conf.d/ci-uninstall-invalid.conf
public_host=ci-uninstall.example.invalid
public_available=/etc/nginx/sites-available/$public_host
public_enabled=/etc/nginx/sites-enabled/$public_host
exposure=/etc/ocpp-csms/exposure.toml
diagnostics=/etc/ocpp-csms/diagnostics-https.json
archive=/var/lib/ocpp-csms/diagnostics/ci-uninstall-preserve
tls=/etc/ocpp-csms/tls/ci-uninstall-preserve
die() { echo "::error::$*" >&2; exit 1; }

test -d "$root" && test -d "$storage"
sudo systemctl is-active --quiet ocpp-csms-diagnose.socket
for path in "$site" "$unrelated" "$exposure" "$diagnostics" "$archive" "$tls" "$pending" "$bad" "$public_available" "$public_enabled"; do
  sudo test ! -e "$path" && sudo test ! -L "$path" || die "Refusing to overwrite existing fixture path $path"
done
# Retired mode must also fail through Ansible extra vars before APT or cutover.
pid="$(systemctl show ocpp-csms.service -p MainPID --value)"
if ./deploy.sh -- -e ocpp_csms_dev=true; then
  die "retired development variable was accepted"
fi
test "$(systemctl show ocpp-csms.service -p MainPID --value)" = "$pid"

# Make an unrelated private-site configuration at the fixed managed path.
printf '# unrelated site; preserve\n' | sudo tee "$site" >/dev/null
if ./deploy.sh --uninstall; then
  die "uninstall unexpectedly accepted an ambiguous private site"
fi
sudo grep -F 'unrelated site; preserve' "$site" >/dev/null
test -d "$root"
sudo systemctl is-active --quiet ocpp-csms-diagnose.socket

# A managed site and stale selections may be removed; durable files may not.
port="$(python3 - <<'PY'
import socket
with socket.socket() as sock:
    sock.bind(("127.0.0.1", 0))
    print(sock.getsockname()[1])
PY
)"
printf '# Managed by ocpp-csms private diagnostics (CI fixture)\nserver { listen 127.0.0.1:%s; return 204; }\n' "$port" | sudo tee "$site" >/dev/null
printf '# another application\n' | sudo tee "$unrelated" >/dev/null
# An abandoned ACME bootstrap belongs to CSMS even without a certificate.
sudo tee "$public_available" >/dev/null <<EOF
# HTTP-only bootstrap for ACME HTTP-01; no OCPP proxy on plaintext HTTP.
server {
    listen 80;
    server_name $public_host;
    location ^~ /.well-known/acme-challenge/ { root /var/www/ocpp-csms-acme; }
    location / { return 404; }
}
EOF
# Do not unlink a different application's enabled entry merely by hostname.
sudo ln -s "$unrelated" "$public_enabled"
if ./deploy.sh --uninstall; then
  die "uninstall accepted an unrelated enabled site"
fi
sudo test -L "$public_enabled"
sudo test -f "$public_available"
sudo systemctl is-active --quiet ocpp-csms-diagnose.socket
sudo rm "$public_enabled"
sudo ln -s "$public_available" "$public_enabled"
printf 'hostname = "example.test"\n' | sudo tee "$exposure" >/dev/null
printf '{"hostname":"example.test"}\n' | sudo tee "$diagnostics" >/dev/null
printf 'diagnostic evidence\n' | sudo tee "$archive" >/dev/null
printf 'TLS evidence\n' | sudo tee "$tls" >/dev/null
sudo nginx -t
# Hosted runners may have nginx installed but inactive; only the disposable
# fixture starts it. Uninstall itself must never start an inactive service.
if sudo systemctl is-active --quiet nginx; then
  sudo systemctl reload nginx
else
  sudo systemctl start nginx
fi
private_live() { curl --noproxy '*' --silent --fail --max-time 1 "http://127.0.0.1:$port/" >/dev/null; }
for _ in {1..20}; do private_live && break; sleep 0.2; done
private_live || die "fixture endpoint was not live"

db="$(find "$storage/schemas" -name ocpp-csms.sqlite3 -print -quit)"
test -f "$db"
db_id="$(stat -c '%d:%i' "$db")"

# Fail after site removal, before nginx reload: a retry must still reload
# the live configuration even though the managed files are already absent.
printf 'invalid_ci_uninstall_directive;\n' | sudo tee "$bad" >/dev/null
if ./deploy.sh --uninstall; then
  die "uninstall completed despite invalid nginx configuration"
fi
sudo test -f "$pending" || die "uninstall lost pending nginx convergence"
for path in "$site" "$public_available" "$public_enabled"; do
  sudo test ! -e "$path" && sudo test ! -L "$path" || die "Uninstall left $path"
done
sudo test -f "$exposure" && sudo test -f "$diagnostics"
test -d "$root"
private_live || die "old nginx configuration is not live after failed validation"
sudo rm "$bad"

./deploy.sh --uninstall
for _ in {1..20}; do if ! private_live; then break; fi; sleep 0.2; done
if private_live; then die "retry left old nginx endpoint live"; fi
for path in "$root" "$site" "$exposure" "$diagnostics" "$pending" "$public_available" "$public_enabled" /run/ocpp-csms-diagnose.sock \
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

# Recover the same installation without changing retained application data.
run_timed_deploy reinstall-after-uninstall handoff --no-private-diag-probe
assert_current_release
sudo systemctl is-active --quiet ocpp-csms-diagnose.socket
test "$(stat -c '%d:%i' "$db")" = "$db_id"
python3 tests/deployment/discover_storage_contract.py
sudo grep -F 'another application' "$unrelated" >/dev/null
sudo grep -F 'diagnostic evidence' "$archive" >/dev/null
sudo grep -F 'TLS evidence' "$tls" >/dev/null
echo "PASS: reinstall reuses retained SQLite, restores receiver and preserves unrelated evidence"
