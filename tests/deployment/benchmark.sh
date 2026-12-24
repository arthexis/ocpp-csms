#!/usr/bin/env bash
# Only on a fresh hosted runner. Never discard even the disposable databases.
set -euo pipefail
[[ ${GITHUB_ACTIONS:-} == true && ${RUNNER_ENVIRONMENT:-} == github-hosted &&
   ${GITHUB_JOB:-} == deployment_benchmark ]] || exit 2
source tests/deployment/timing_receipts.sh
owner="$HOME/.local/share/ocpp-csms"
data="$HOME/ocpp-csms-data"
scratch="$(mktemp -d)"
[[ ! -e "$owner" && ! -L "$owner" && ! -e "$data" && ! -L "$data" ]]
export VARIANT TRIAL
for sample in before-1 after-1 after-2 before-2; do
  VARIANT="${sample%-*}"
  TRIAL="${sample#*-}"
  git worktree add --detach "$scratch/$sample" HEAD
  (
    cd "$scratch/$sample"
    git config --local user.email ci@example.invalid
    git config --local user.name 'CI Fixture'
    if [[ $VARIANT == before ]]; then
      # Pin the reviewed #441 qualification in this disposable worktree only.
      # Both variants use identical release preparation and timing.
      git restore --source=4af9c6c58cb53d17bf928f57fbaa61c7e373ddaa -- \
        ansible/roles/ocpp_discover/tasks/qualification.yml
      git commit -qam 'fixture: compare preflight with separate Discover stat calls'
    fi
    run_timed_deploy clean-install handoff --no-private-diag-probe
    assert_current_release
    old="$(readlink -f "$owner/current")"
    pid="$(systemctl show ocpp-csms.service -p MainPID --value)"
    run_timed_deploy unchanged-reinstall unchanged --no-private-diag-probe
    git commit --allow-empty -qm 'fixture: same schema'
    candidate="$owner/releases/$(git rev-parse --short=12 HEAD)"
    test ! -e "$candidate"
    run_timed_deploy stage unchanged --stage-only
    test -x "$candidate/venv/bin/ocpp-csms"
    test "$(readlink -f "$owner/current")" = "$old"
    test "$(systemctl show ocpp-csms.service -p MainPID --value)" = "$pid"
    unit="$owner/candidate/ocpp-csms.service"
    checksum="$(sha256sum "$unit")"
    printf 'invalid staged content\n' > "$unit"
    run_timed_deploy same-schema-activation handoff --no-private-diag-probe
    test "$(sha256sum "$unit")" = "$checksum"
    assert_current_release
    schema="$(awk '/^CURRENT_SCHEMA_VERSION = / {print $3}' src/ocpp_csms/schema.py)"
    [[ "$schema" =~ ^[1-9][0-9]*$ ]]
    sed -i "s/^CURRENT_SCHEMA_VERSION = $schema$/CURRENT_SCHEMA_VERSION = $((schema+1))/" src/ocpp_csms/schema.py
    git commit -qam 'fixture: advance schema without staging'
    run_timed_deploy schema-advance handoff --no-private-diag-probe
    assert_current_release
    test -f "$data/schemas/$schema/ocpp-csms.sqlite3"
    test -f "$data/schemas/$((schema+1))/ocpp-csms.sqlite3"
    ./deploy.sh --uninstall
    test ! -e "$owner"
    mv "$data" "$scratch/data-$sample"
  )
done
