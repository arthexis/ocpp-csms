#!/usr/bin/env bash
# Used only by disposable integration fixtures. Timing evidence is mandatory,
# but wall-clock performance is observational, not a flaky runner-speed gate.
phase_collector="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/phase_receipt.py"
collect_phases() {
  if [[ -n "${CSMS_EVIDENCE:-}" ]]; then
    python3 "$phase_collector" "$@"
  fi
}

run_timed_deploy() (
  set -euo pipefail
  label="$1"
  expected="$2"
  shift 2
  receipt="$(mktemp)"
  trap 'rm -f "$receipt"' EXIT
  set +e
  ./deploy.sh "$@" 2>&1 | tee "$receipt"
  statuses=("${PIPESTATUS[@]}")
  set -e
  evidence_status=0
  collect_phases "$label" "${statuses[0]}" "$receipt" || evidence_status=$?
  if (( statuses[0] )); then
    echo "::error::Deployment failed for $label" >&2
    exit "${statuses[0]}"
  fi
  test "$evidence_status" = 0
  test "${statuses[1]}" = 0
  # A historical baseline may predate the shared controller. The new
  # checkout must prove it used a compatible installed controller.
  if [[ -f bootstrap/ANSIBLER.REVISION ]]; then
    grep -qF 'Ansible controller source=installed core=' "$receipt"
  fi
  if [[ -f bootstrap/run-timed-playbook.sh ]]; then
    python3 - "$receipt" "$label" "$expected" <<'RECEIPT'
import json, sys
from pathlib import Path
receipt, label, expected = sys.argv[1:]
records = [json.loads(line.removeprefix("ANSIBLER_TOTAL "))
           for line in Path(receipt).read_text().splitlines() if line.startswith("ANSIBLER_TOTAL ")]
assert len(records) == 1
total = records[0]
assert total["schema"] == "ansibler/timing/v1" and total["exit_code"] == 0
assert type(total["elapsed_ms"]) is int and total["elapsed_ms"] >= 0
critical = expected == "handoff" and label not in {"clean-install", "reinstall-after-uninstall"}
assert total["critical_status"] == ("verified" if critical else "not_applicable")
assert (type(total["critical_ms"]) is int and total["critical_ms"] >= 0
        if critical else total["critical_ms"] is None)
RECEIPT
  else
  test "$(grep -cE '^OCPP deployment finished in [0-9]+s$' "$receipt")" = 1
  test "$(grep -cE '^OCPP critical handoff time' "$receipt")" = 1
  case "$expected" in
    handoff)
      test "$(grep -cE '^OCPP critical handoff time: [0-9]+\.[0-9]{3}s \(stop requested to verified recovery\)$' "$receipt")" = 1
      ;;
    unchanged)
      test "$(grep -cFx 'OCPP critical handoff time: n/a (no verified handoff)' "$receipt")" = 1
      ;;
    *) echo "::error::Invalid expected handoff for $label" >&2; exit 2 ;;
  esac
  fi
  echo "PASS: timing receipt $label ($expected)"
)

assert_current_release() (
  set -euo pipefail
  expected="$(git rev-parse --short=12 HEAD)"
  current="$(readlink -f "$HOME/.local/share/ocpp-csms/current")"
  test "$current" = "$HOME/.local/share/ocpp-csms/releases/$expected"
  sudo systemctl is-active --quiet ocpp-csms.service
  sudo systemctl show ocpp-csms.service -p ExecStart --value |
    grep -F -- "$current/venv/bin/ocpp-csms" >/dev/null
  /usr/local/bin/ocpp-csms status
  echo "PASS: active release and application health $expected"
)
