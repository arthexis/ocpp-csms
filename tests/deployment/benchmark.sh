#!/usr/bin/env bash
# Only on a fresh hosted runner. Never discard even the disposable databases.
set -euo pipefail
[[ ${GITHUB_ACTIONS:-} == true && ${RUNNER_ENVIRONMENT:-} == github-hosted &&
   ${GITHUB_JOB:-} == deployment_benchmark ]] || exit 2
# Counterbalance the order within each runner; the aggregate validates that
# all four original samples and all five phases were actually measured.
case "${1:-all}" in
  1) samples=(before-1 after-1) ;;
  2) samples=(after-2 before-2) ;;
  all) samples=(before-1 after-1 after-2 before-2) ;;
  *) echo "Unknown benchmark pair" >&2; exit 2 ;;
esac
[[ $# -le 1 ]] || exit 2
source tests/deployment/timing_receipts.sh
owner="$HOME/.local/share/ocpp-csms"
data="$HOME/ocpp-csms-data"
scratch="$(mktemp -d)"
[[ ! -e "$owner" && ! -L "$owner" && ! -e "$data" && ! -L "$data" ]]
# Never depend on the hosted runner's interface name or use its real uplink.
[[ "$(id -u)" != 0 && ! -e /sys/class/net/ocppci0 && ! -e /etc/systemd/system/ocpp-discover.service ]]
sudo ip link add ocppci0 type dummy
trap 'sudo ip link del ocppci0' EXIT
sudo ip link set ocppci0 up
[[ -z "$(ip -o -4 addr show dev ocppci0)" ]]
fixture=(--no-private-diag-probe -- -e ocpp_discover_interface=ocppci0 -e ocpp_csms_host=127.0.0.1)
# Measure the incremental Discover change while the pre-split commit is
# available. Squash merges may retain only the original #443 baseline.
BASELINE=f44f3e819acac53d34d42e98d67c36099f3ca02b
if ! git cat-file -e "$BASELINE^{commit}" 2>/dev/null; then
  BASELINE=0262d81405fd17919192c18c77458e72a71aaae7
fi
echo "Configuration comparison baseline $BASELINE"
export VARIANT TRIAL BASELINE
for sample in "${samples[@]}"; do
  VARIANT="${sample%-*}"
  TRIAL="${sample#*-}"
  git worktree add --detach "$scratch/$sample" HEAD
  (
    cd "$scratch/$sample"
    git config --local user.email ci@example.invalid
    git config --local user.name 'CI Fixture'
    if [[ $VARIANT == before ]]; then
      # Compare only the configuration tasks. Keep identical timing on both sides.
      git restore --source="$BASELINE" -- \
        ansible/roles/ocpp_discover/templates/ocpp-discover.service.j2 \
        ansible/roles/ocpp_discover/tasks/main.yml \
        ansible/roles/ocpp_discover/tasks/on-demand.yml \
        ansible/roles/ocpp_diagnostics_receiver/tasks/main.yml \
        ansible/roles/ocpp_diagnostics_receiver/tasks/verify.yml
      git commit -qam 'fixture: compare configuration with separate module invocations'
    fi
    run_timed_deploy clean-install handoff "${fixture[@]}"
    assert_current_release
    old="$(readlink -f "$owner/current")"
    pid="$(systemctl show ocpp-csms.service -p MainPID --value)"
    upload=/var/lib/ocpp-csms/diagnostics
    timestamp="$(stat -c %z "$upload")"
    run_timed_deploy unchanged-reinstall unchanged "${fixture[@]}"
    if [[ $VARIANT == after ]]; then
      test "$(stat -c %z "$upload")" = "$timestamp"
    fi
    units=(/etc/systemd/system/ocpp-discover{,-restore}.service)
    metadata="$(stat -c '%i %z' "${units[@]}")"
    git commit --allow-empty -qm 'fixture: same schema'
    candidate="$owner/releases/$(git rev-parse --short=12 HEAD)"
    test ! -e "$candidate"
    run_timed_deploy stage unchanged --stage-only "${fixture[@]}"
    test -x "$candidate/venv/bin/ocpp-csms"
    test "$(readlink -f "$owner/current")" = "$old"
    test "$(systemctl show ocpp-csms.service -p MainPID --value)" = "$pid"
    unit="$owner/candidate/ocpp-csms.service"
    checksum="$(sha256sum "$unit")"
    printf 'invalid staged content\n' > "$unit"
    run_timed_deploy same-schema-activation handoff "${fixture[@]}"
    test "$(sha256sum "$unit")" = "$checksum"
    if [[ $VARIANT == after ]]; then
      test "$(stat -c '%i %z' "${units[@]}")" = "$metadata"
    fi
    assert_current_release
    schema="$(awk '/^CURRENT_SCHEMA_VERSION = / {print $3}' src/ocpp_csms/schema.py)"
    [[ "$schema" =~ ^[1-9][0-9]*$ ]]
    sed -i "s/^CURRENT_SCHEMA_VERSION = $schema$/CURRENT_SCHEMA_VERSION = $((schema+1))/" src/ocpp_csms/schema.py
    git commit -qam 'fixture: advance schema without staging'
    # Exercise the repair path on both sides, only on this disposable runner.
    sudo setfacl -x "d:u:$(id -u)" "$upload"
    run_timed_deploy schema-advance handoff "${fixture[@]}"
    getfacl -cpnE -- "$upload" | grep -Fx "default:user:$(id -u):rwx"
    assert_current_release
    test -f "$data/schemas/$schema/ocpp-csms.sqlite3"
    test -f "$data/schemas/$((schema+1))/ocpp-csms.sqlite3"
    ./deploy.sh --uninstall
    test ! -e "$owner"
    mv "$data" "$scratch/data-$sample"
  )
done
