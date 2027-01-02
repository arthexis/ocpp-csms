#!/usr/bin/env bash
# Shared acceptance assertions for normal deployment samples on disposable CI.
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/timing_receipts.sh"

idempotent_pid() { sudo systemctl show ocpp-csms.service -p MainPID --value; }
idempotent_data_dir() {
  sudo systemctl show ocpp-csms.service -p ExecStart --value |
    grep -oE -- '--data-dir[ =][^ ;}]+' |
    head -1 | sed -E 's/^--data-dir[ =]//'
}
idempotent_die() { echo "::error::$*" >&2; exit 1; }

# Capture durable evidence once before the measured same-revision reinstall.
capture_idempotent_state() {
  idempotent_current="$HOME/.local/share/ocpp-csms/current"
  test -L "$idempotent_current" || idempotent_die "missing current release symlink"
  idempotent_release="$(readlink -f "$idempotent_current")"
  [[ "${idempotent_release##*/}" =~ ^[0-9a-f]{12}$ ]] || idempotent_die "unexpected production release identifier"
  test ! -x "$idempotent_current/venv/bin/pytest" || idempotent_die "development dependencies in appliance release"
  idempotent_before_pid="$(idempotent_pid)"
  [[ "$idempotent_before_pid" =~ ^[1-9][0-9]*$ ]] || idempotent_die "service not running"
  idempotent_data="$(idempotent_data_dir)"
  test -d "$idempotent_data" || idempotent_die "cannot locate service storage directory"
  test -f "$idempotent_data/ocpp-csms.sqlite3" || idempotent_die "missing active SQLite database"
  python3 tests/deployment/csms_storage_contract.py
  idempotent_db_identity="$(stat -c '%d:%i' "$idempotent_data/ocpp-csms.sqlite3")"
  mkdir -p "$idempotent_data/transactions"
  idempotent_archive="$idempotent_data/transactions/ci-preservation-probe.json"
  printf '{"ci_probe":true}\n' > "$idempotent_archive"
  idempotent_archive_hash="$(sha256sum "$idempotent_archive" | cut -d' ' -f1)"
}

# The candidate may be a different staged revision. The LIVE revision must
# remain the one captured before either ordinary operation.
assert_idempotent_state() {
  test "$(readlink -f "$idempotent_current")" = "$idempotent_release" || idempotent_die "ordinary operation switched release"
  test "$(idempotent_pid)" = "$idempotent_before_pid" || idempotent_die "ordinary operation restarted service"
  test "$(idempotent_data_dir)" = "$idempotent_data" || idempotent_die "ordinary operation changed data directory"
  python3 tests/deployment/csms_storage_contract.py
  test "$(stat -c '%d:%i' "$idempotent_data/ocpp-csms.sqlite3")" = "$idempotent_db_identity" || idempotent_die "ordinary operation replaced database"
  test "$(sha256sum "$idempotent_archive" | cut -d' ' -f1)" = "$idempotent_archive_hash" || idempotent_die "ordinary operation changed archive"
}

assert_invalid_deploy_option() {
  local current="$HOME/.local/share/ocpp-csms/current" before_release before_pid
  before_release="$(readlink -f "$current")"
  before_pid="$(idempotent_pid)"
  [[ "$before_pid" =~ ^[1-9][0-9]*$ ]] || idempotent_die "service not running"
  if ./deploy.sh --nonexistent-ci-option; then
    idempotent_die "invalid deploy option unexpectedly succeeded"
  fi
  test "$(idempotent_pid)" = "$before_pid" || idempotent_die "invalid argument interrupted service"
  test "$(readlink -f "$current")" = "$before_release" || idempotent_die "invalid argument switched release"
}

# Normal no-op reinstall and staging are measured by benchmark.sh. Keep the
# standalone acceptance entry point for an isolated runner, but the recovery
# workflow invokes only the distinct invalid-option case.
if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then
  case "${1:-}" in
    --invalid-option-only) assert_invalid_deploy_option ;;
    "")
      capture_idempotent_state
      run_timed_deploy unchanged-reinstall unchanged
      assert_current_release
      assert_idempotent_state
      run_timed_deploy stage-only unchanged --stage-only
      assert_current_release
      assert_idempotent_state
      assert_invalid_deploy_option
      ;;
    *) exit 2 ;;
  esac
fi
