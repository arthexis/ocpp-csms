#!/usr/bin/env bash
# Verify fresh CSMS and preservation of old Discover state on a disposable VM.
set -euo pipefail
[[ ${GITHUB_ACTIONS:-} == true && ${RUNNER_ENVIRONMENT:-} == github-hosted && "$(id -u)" != 0 ]] || exit 2
source "$(dirname "${BASH_SOURCE[0]}")/timing_receipts.sh"
[[ ! -e "$HOME/.local/share/ocpp-csms" && ! -e "$HOME/ocpp-csms-data" ]]
legacy=(/etc/systemd/system/ocpp-discover.service /etc/systemd/system/ocpp-discover-restore.service /etc/systemd/system/ocpp-discover-dhcp.service /etc/ocpp-discover /var/lib/ocpp-discover /usr/local/bin/ocpp-discover)
for path in "${legacy[@]}"; do sudo test ! -e "$path" && sudo test ! -L "$path"; done
fixture=(--no-private-diag-probe -- -e ocpp_csms_host=127.0.0.1)
run_timed_deploy clean-install handoff "${fixture[@]}"
assert_current_release
python3 tests/deployment/csms_storage_contract.py
for path in "${legacy[@]}"; do sudo test ! -e "$path" && sudo test ! -L "$path"; done
echo 'PASS: fresh install created no Discover service, state or CLI symlink'
# Inert legacy artifacts: no discovery or networking is run. These are
# intentionally unmarked and must remain untouched by a CSMS-only install.
sudo install -d -m 0755 /etc/ocpp-discover /var/lib/ocpp-discover
printf 'legacy configuration fixture\n' | sudo tee /etc/ocpp-discover/lifecycle-mode >/dev/null
printf 'legacy evidence fixture\n' | sudo tee /var/lib/ocpp-discover/discovered.json >/dev/null
printf 'legacy fragment fixture (not loaded)\n' | sudo tee /etc/ocpp-discover/nftables.conf >/dev/null
for unit in ocpp-discover ocpp-discover-restore; do
  printf '[Unit]\nDescription=Inert CI legacy fixture\n[Service]\nType=oneshot\nExecStart=/usr/bin/true\n' | sudo tee "/etc/systemd/system/$unit.service" >/dev/null
done
sudo systemctl daemon-reload
snapshot() {
  sudo stat -c '%n %i %a %u %g %s %Y' "${legacy[@]:0:2}" /etc/ocpp-discover/lifecycle-mode /etc/ocpp-discover/nftables.conf /var/lib/ocpp-discover/discovered.json
  sudo sha256sum "${legacy[@]:0:2}" /etc/ocpp-discover/lifecycle-mode /etc/ocpp-discover/nftables.conf /var/lib/ocpp-discover/discovered.json
  for unit in ocpp-discover.service ocpp-discover-restore.service; do
    systemctl show "$unit" -p LoadState -p UnitFileState -p ActiveState
  done
}
before="$(snapshot)"
run_timed_deploy unchanged-reinstall unchanged "${fixture[@]}"
test "$(snapshot)" = "$before"
# Real same-schema activation from a different revision preserves legacy state.
repo="$(git rev-parse --show-toplevel)"
scratch="$(mktemp -d)"
trap 'git -C "$repo" worktree remove --force "$scratch/candidate" 2>/dev/null || true; rmdir "$scratch" 2>/dev/null || true' EXIT
git worktree add --detach "$scratch/candidate" HEAD
(
  cd "$scratch/candidate"
  git -c user.name='CI fixture' -c user.email='ci@example.invalid' commit --allow-empty -qm 'fixture: same-schema activation'
  run_timed_deploy same-schema-activation handoff "${fixture[@]}"
  assert_current_release
)
test "$(snapshot)" = "$before"
sudo test ! -e /etc/systemd/system/ocpp-discover-dhcp.service
sudo test ! -e /usr/local/bin/ocpp-discover
echo 'PASS: same-revision and new-revision activation preserve legacy unit, config and evidence without modifying network'
# Explicit uninstall must not leave a broken shared runtime if legacy units
# remain. It fails before stopping CSMS or mutating any legacy artifact.
if ./deploy.sh --uninstall; then echo 'unexpected successful uninstall with legacy units' >&2; exit 1; fi
test "$(snapshot)" = "$before"
systemctl is-active --quiet ocpp-csms.service
echo 'PASS: legacy retirement stays manual; CSMS and old artifacts preserved'
