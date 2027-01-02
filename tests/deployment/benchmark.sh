#!/usr/bin/env bash
# Only on a fresh hosted runner. Never discard even the disposable databases.
set -euo pipefail
[[ ${GITHUB_ACTIONS:-} == true && ${RUNNER_ENVIRONMENT:-} == github-hosted &&
   ${GITHUB_JOB:-} == deployment_benchmark ]] || exit 2
# One complete before/after pair on the same disposable runner.
[[ $# -eq 0 ]] || exit 2
samples=(before-1 after-1)
source tests/deployment/timing_receipts.sh
owner="$HOME/.local/share/ocpp-csms"
data="$HOME/ocpp-csms-data"
scratch="$(mktemp -d)"
[[ ! -e "$owner" && ! -L "$owner" && ! -e "$data" && ! -L "$data" ]]
# Never depend on the hosted runner's interface name or use its real uplink.
[[ "$(id -u)" != 0 && ! -e /sys/class/net/ocppci0 ]]
sudo ip link add ocppci0 type dummy
trap 'sudo ip link del ocppci0' EXIT
sudo ip link set ocppci0 up
[[ -z "$(ip -o -4 addr show dev ocppci0)" ]]
# Exact preceding release, rather than a mixed source overlay.
BASELINE=c9370fab1605dee344e78a9ec54c83afa3a1d2e4
git cat-file -e "$BASELINE^{commit}"
echo "Configuration comparison baseline $BASELINE"
export VARIANT TRIAL BASELINE
for sample in "${samples[@]}"; do
  VARIANT="${sample%-*}"
  TRIAL="${sample#*-}"
  revision=HEAD
  if [[ $VARIANT == before ]]; then revision="$BASELINE"; fi
  git worktree add --detach "$scratch/$sample" "$revision"
  (
    cd "$scratch/$sample"
    git config --local user.email ci@example.invalid
    git config --local user.name 'CI Fixture'
    fixture=(--no-private-diag-probe -- -e ocpp_csms_diagnostics_interface=ocppci0 -e ocpp_csms_host=127.0.0.1)
    run_timed_deploy clean-install handoff "${fixture[@]}"
    assert_current_release
    old="$(readlink -f "$owner/current")"
    pid="$(systemctl show ocpp-csms.service -p MainPID --value)"
    upload=/var/lib/ocpp-csms/diagnostics
    timestamp="$(stat -c %z "$upload")"
    if [[ $VARIANT == after ]]; then
      source tests/deployment/idempotent_deployment.sh
      TEST_SCHEMA="$(awk '/^CURRENT_SCHEMA_VERSION = / {print $3}' src/ocpp_csms/schema.py)"
      [[ "$TEST_SCHEMA" =~ ^[1-9][0-9]*$ ]]
      export TEST_SCHEMA
      capture_idempotent_state
    fi
    run_timed_deploy unchanged-reinstall unchanged "${fixture[@]}"
    if [[ $VARIANT == after ]]; then
      test "$(stat -c %z "$upload")" = "$timestamp"
      assert_idempotent_state
    fi
    git commit --allow-empty -qm 'fixture: same schema'
    candidate="$owner/releases/$(git rev-parse --short=12 HEAD)"
    test ! -e "$candidate"
    run_timed_deploy stage unchanged --stage-only "${fixture[@]}"
    test -x "$candidate/venv/bin/ocpp-csms"
    test "$(readlink -f "$owner/current")" = "$old"
    test "$(systemctl show ocpp-csms.service -p MainPID --value)" = "$pid"
    if [[ $VARIANT == after ]]; then
      assert_idempotent_state
    fi
    unit="$owner/candidate/ocpp-csms.service"
    checksum="$(sha256sum "$unit")"
    printf 'invalid staged content\n' > "$unit"
    run_timed_deploy same-schema-activation handoff "${fixture[@]}"
    test "$(sha256sum "$unit")" = "$checksum"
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
