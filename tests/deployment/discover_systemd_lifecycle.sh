#!/usr/bin/env bash
# CI-only real systemd/Ansible lifecycle on GitHub-hosted disposable VM.
# Only a dummy unaddressed ocppci0 is used; no chargers or real interface.
set -euo pipefail
[[ "$GITHUB_ACTIONS" == true && "$RUNNER_ENVIRONMENT" == github-hosted ]] || exit 2
[[ "$(id -u)" != 0 ]] || exit 2
fail() { echo "::error::$*" >&2; exit 1; }
if ip link show dev ocppci0 >/dev/null 2>&1; then
  fail "existing ocppci0 is not a disposable dummy; refusing to run"
fi
[[ ! -e /etc/systemd/system/ocpp-discover.service ]] ||
  fail "preexisting Discover unit; refusing nonfresh runner"
repo="$(git rev-parse --show-toplevel)"
export OCPP_STAGE_A_TEST_INTERFACE=ocppci0
tmp="$(mktemp -d /tmp/ocpp-stage-a.XXXXXX)"
cleanup() {
  sudo systemctl stop ocpp-discover.service >/dev/null 2>&1 || true
  sudo systemctl reset-failed ocpp-discover.service >/dev/null 2>&1 || true
  sudo ip link del ocppci0 >/dev/null 2>&1 || true
  git -C "$repo" worktree remove --force "$tmp/pre" >/dev/null 2>&1 || true
  git -C "$repo" worktree remove --force "$tmp/new" >/dev/null 2>&1 || true
  git -C "$repo" worktree remove --force "$tmp/same-schema" >/dev/null 2>&1 || true
  rm -rf "$tmp"
}
trap cleanup EXIT

sudo ip link add ocppci0 type dummy
sudo ip link set ocppci0 up
[[ -z "$(ip -o -4 addr show dev ocppci0)" ]] || fail "dummy has IPv4 address"
# The GitHub runner's iptables-nft counters change naturally as it downloads
# packages; compare deterministic rule structure, not packet/byte counters.
normalized_ruleset() {
  sudo nft -j -nn list ruleset | python3 -c '
import json,sys
def stable(x):
    if isinstance(x, list):
        return [stable(item) for item in x]
    if isinstance(x, dict):
        return {key: stable(value) for key,value in x.items()
                if key not in ("packets", "bytes", "handle")}
    return x
print(json.dumps(stable(json.load(sys.stdin)), sort_keys=True, separators=(",", ":")))
'
}
assert_no_discover_redirect() {
  if sudo nft list table ip ocpp_field_redirect >/dev/null 2>&1; then
    fail "Discover installed an unexpected live redirect table"
  fi
}
assert_no_discover_redirect
normalized_ruleset >"$tmp/nft-before"

schema_from_source() {
  python3 - "$1" <<'PY'
import ast,sys
from pathlib import Path
for n in ast.parse(Path(sys.argv[1]).read_text()).body:
    if isinstance(n,ast.Assign) and any(
        isinstance(t,ast.Name) and t.id == "CURRENT_SCHEMA_VERSION" for t in n.targets):
        print(ast.literal_eval(n.value));break
else:
    raise SystemExit("missing schema")
PY
}
csms_dir() {
  sudo systemctl show ocpp-csms.service -p ExecStart --value |
    grep -oE -- '--data-dir[ =][^ ;}]+' | head -1 | sed -E 's/^--data-dir[ =]//'
}
discover_pid() { sudo systemctl show ocpp-discover.service -p MainPID --value; }
sqlite_logical_snapshot() {
  # Baseline with an empty second argument; verify using its JSON file.
  # CSMS legitimately appends server_started/server_stopped audit records.
  python3 - "$1" "$2" <<'PY'
import json
from pathlib import Path
import sqlite3
import sys

def encode(value):
    return {"__blob__": value.hex()} if isinstance(value, bytes) else value

database = Path(sys.argv[1]).resolve(strict=True)
connection = sqlite3.connect(database.as_uri() + "?mode=ro", uri=True, timeout=5)
try:
    connection.execute("PRAGMA query_only=ON")
    if connection.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
        raise SystemExit("SQLite integrity_check failed")
    tables = [
        name for (name,) in connection.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' "
            "AND name != 'sqlite_sequence' ORDER BY name"
        )
    ]
    state = {
        "version": connection.execute("PRAGMA user_version").fetchone()[0],
        "schema": [list(row) for row in connection.execute(
            "SELECT type, name, tbl_name, sql FROM sqlite_master "
            "WHERE name != 'sqlite_sequence' ORDER BY type, name"
        )],
        "tables": {},
    }
    for name in tables:
        quoted = '"' + name.replace('"', '""') + '"'
        rows = [
            [encode(v) for v in row]
            for row in connection.execute("SELECT * FROM " + quoted)
        ]
        state["tables"][name] = sorted(
            rows, key=lambda r: json.dumps(r, sort_keys=True)
        )
finally:
    connection.close()

baseline_path = sys.argv[2]
if not baseline_path:
    print(json.dumps(state, sort_keys=True))
else:
    before = json.loads(Path(baseline_path).read_text())
    if state["version"] != before["version"] or state["schema"] != before["schema"]:
        raise SystemExit("SQLite schema/version changed during pre-writer recovery")
    if set(state["tables"]) != set(before["tables"]):
        raise SystemExit("SQLite tables changed during pre-writer recovery")
    for name in state["tables"]:
        previous = before["tables"][name]
        current = state["tables"][name]
        if name != "runtime_events":
            if current != previous:
                raise SystemExit("SQLite table mutated during pre-writer recovery: " + name)
            continue
        old_by_id = {row[0]: row for row in previous}
        new_by_id = {row[0]: row for row in current}
        if any(new_by_id.get(key) != row for key, row in old_by_id.items()):
            raise SystemExit("Prior runtime_events rows were removed or modified")
        previous_max = max(old_by_id, default=0)
        appended = [row for key, row in new_by_id.items() if key not in old_by_id]
        if any(row[0] <= previous_max or row[2] not in
               ("server_started", "server_stopped") for row in appended):
            raise SystemExit("Unexpected runtime_events written during recovery")
    print("PASS: SQLite integrity, schema and prior evidence preserved; "
          "only CSMS startup/shutdown audit events appended")
PY
}
snapshot() {
  sudo python3 - <<'PY'
from hashlib import sha256
from pathlib import Path
paths = [Path("/etc/nftables.conf")]
for root in (Path("/var/lib/ocpp-discover"), Path("/etc/ocpp-discover")):
    if root.exists():
        paths.extend(x for x in root.rglob("*") if x.is_file())
for path in sorted(paths):
    print(path, sha256(path.read_bytes()).hexdigest())
PY
}
assert_nft_unchanged() {
  assert_no_discover_redirect
  normalized_ruleset >"$tmp/nft-after"
  diff -u "$tmp/nft-before" "$tmp/nft-after" ||
    fail "kernel nftables rule structure changed in isolated CI"
}
assert_idle() {
  sudo systemctl is-active --quiet ocpp-csms.service || fail "CSMS inactive"
  [[ "$(sudo systemctl show ocpp-discover.service -p Restart --value)" == no ]] || fail "unexpected restart policy"
  [[ "$(discover_pid)" == 0 ]] || fail "Discover is running"
  python3 tests/deployment/discover_storage_contract.py
}

assert_on_demand() {
  [[ "$(sudo systemctl is-enabled ocpp-discover.service)" == static ]] || fail "commissioning enabled at boot"
  [[ "$(sudo systemctl is-active ocpp-discover.service || true)" == inactive ]] || fail "commissioning not inactive"
  [[ "$(discover_pid)" == 0 ]] || fail "resident Discover process left running"
  [[ "$(sudo systemctl show ocpp-discover.service -p Type --value)" == oneshot ]] || fail "commissioning not oneshot"
  [[ "$(sudo systemctl is-enabled ocpp-discover-restore.service)" == enabled ]] || fail "boot restoration not enabled"
  [[ "$(sudo systemctl show ocpp-csms.service -p MainPID --value)" == "$csms_pid" ]] || fail "CSMS restarted"
  assert_nft_unchanged
}

# Exercise the actual profile assertions only. No DHCP or commissioning unit
# should exist after valid or rejected profiles on this disposable runner.
cat >"$tmp/profile.yml" <<'YAML'
---
- hosts: localhost
  gather_facts: false
  tasks:
    - ansible.builtin.include_role:
        name: ocpp_discover
        tasks_from: profile
YAML
profile_check() {
  ansible-playbook "$tmp/profile.yml" -i localhost, -c local \
    -e ocpp_discover_interface=ocppci0 -e ocpp_csms_wired_interface=ocppci0 "$@"
}
reject_profile() {
  if profile_check "$@" >"$tmp/profile.log" 2>&1; then
    fail "unsafe Discover profile passed"
  fi
  grep -F 'Invalid Discover profile' "$tmp/profile.log" || { cat "$tmp/profile.log"; fail "unexpected rejection"; }
}
pool=(-e ocpp_discover_dhcp_enabled=true -e ocpp_discover_dhcp_start=10.253.57.20 -e ocpp_discover_dhcp_end=10.253.57.20)
scope='{"ocpp_discover_wired_scope":["10.253.57.20","10.253.57.1","CI-DC01"]}'
profile_check -e ocpp_discover_wired_auto=true -e ocpp_discover_dhcp_enabled=false
profile_check -e "$scope"
profile_check "${pool[@]}" -e '{"ocpp_discover_direct_pair":["10.253.57.20","auto"]}'
reject_profile "${pool[@]}" -e ocpp_discover_wired_auto=true
reject_profile "${pool[@]}" -e "$scope"
reject_profile -e ocpp_discover_dhcp_enabled=true
reject_profile -e ocpp_discover_dhcp_enabled=typo
reject_profile -e ocpp_discover_wired_auto=typo
reject_profile "${pool[@]}" -e '{"ocpp_discover_direct_pair":["10.253.57.20","10.253.57.1"],"ocpp_discover_duplicate_recovery":["10.253.57.20/24","10.253.57.31/24"]}'
[[ ! -e /etc/systemd/system/ocpp-discover.service && ! -e /etc/systemd/system/ocpp-discover-dhcp.service ]] || fail "profile validation installed units"
assert_nft_unchanged

# Fresh install defaults to static one-shot commissioning and finite restore.
ansible-playbook tests/deployment/fixtures/ci-discover-isolated.yml -i localhost, -c local -e ocpp_stage_a_ci_fixture=true
csms_pid="$(sudo systemctl show ocpp-csms.service -p MainPID --value)"
assert_on_demand
[[ "$(sudo cat /etc/ocpp-discover/lifecycle-mode)" == on_demand ]] || fail "fresh default not recorded"
[[ -z "$(sudo systemctl show ocpp-discover.service -p ExecMainStartTimestamp --value)" ]] || fail "fresh install ran commissioning"
fresh_snapshot="$(snapshot)"
# Simulate the previous disabled one-shot. Upgrade must drop its install
# target without activating commissioning or changing inherited state.
printf '\n[Install]\nWantedBy=multi-user.target\n' | sudo tee -a /etc/systemd/system/ocpp-discover.service >/dev/null
sudo systemctl daemon-reload
[[ "$(sudo systemctl is-enabled ocpp-discover.service || true)" == disabled ]] || fail "invalid upgrade fixture"
ansible-playbook tests/deployment/fixtures/ci-discover-isolated.yml -i localhost, -c local -e ocpp_stage_a_ci_fixture=true
assert_on_demand
[[ -z "$(sudo systemctl show ocpp-discover.service -p ExecMainStartTimestamp --value)" ]] || fail "upgrade ran commissioning"
[[ "$(snapshot)" == "$fresh_snapshot" ]] || fail "fresh default redeploy modified durable state"

# Refuse legacy or ambiguous state before writer activation. Restore only
# the fixture's original marker after each negative case.
reject_legacy() {
  if ansible-playbook tests/deployment/fixtures/ci-discover-isolated.yml -i localhost, -c local \
      -e ocpp_stage_a_ci_fixture=true "$@" >"$tmp/legacy.log" 2>&1; then
    fail "accepted legacy Discover state"
  fi
  grep -F 'Discover requires a qualified on-demand installation' "$tmp/legacy.log" || {
    tail -60 "$tmp/legacy.log" >&2
    fail "expected migration guard"
  }
  assert_on_demand
}
marker=/etc/ocpp-discover/lifecycle-mode
reject_legacy -e ocpp_discover_lifecycle=resident
echo resident | sudo tee "$marker" >/dev/null
reject_legacy
[[ "$(sudo cat "$marker")" == resident ]] || fail "legacy policy overwritten"
sudo rm "$marker"
reject_legacy
sudo test ! -e "$marker" || fail "legacy footprint silently adopted"
echo on_demand | sudo tee "$marker" >/dev/null
sudo chmod 0644 "$marker"
assert_idle

# Prove same-sha on-demand no-op.
old_schema="$(schema_from_source src/ocpp_csms/schema.py)"
[[ "$(csms_dir)" == "$HOME/ocpp-csms-data/schemas/$old_schema" ]] ||
  fail "initial schema mismatch"
before="$(snapshot)"
pid="$(discover_pid)"
ansible-playbook tests/deployment/fixtures/ci-discover-isolated.yml -i localhost, -c local -e ocpp_stage_a_ci_fixture=true
assert_idle
[[ "$(discover_pid)" == "$pid" ]] || fail "Discover restarted in no-op redeploy"
[[ "$(snapshot)" == "$before" ]] || fail "no-op modified Discover persistent state"
assert_nft_unchanged

# Upgrade the runtime without touching either identical unit.
unit_files=(/etc/systemd/system/ocpp-discover{,-restore}.service)
unit_metadata="$(stat -c '%i %z' "${unit_files[@]}")"
old_runtime="$(readlink -e /usr/local/bin/ocpp-discover)"
git worktree add --detach "$tmp/same-schema" HEAD
git -C "$tmp/same-schema" -c user.name='Stage A CI' -c user.email='ci@example.invalid' \
    commit --allow-empty -qm 'fixture: same-schema release upgrade'
old_unit="$(sudo cat /etc/systemd/system/ocpp-discover.service)"
(cd "$tmp/same-schema" && ansible-playbook tests/deployment/fixtures/ci-discover-isolated.yml -i localhost, -c local -e ocpp_stage_a_ci_fixture=true)
assert_idle
[[ "$(sudo cat /etc/systemd/system/ocpp-discover.service)" == "$old_unit" ]] || fail "same-schema unit changed"
[[ "$(stat -c '%i %z' "${unit_files[@]}")" == "$unit_metadata" ]] || fail "unit metadata changed"
runtime="$(readlink -e /usr/local/bin/ocpp-discover)"
revision="$(git -C "$tmp/same-schema" rev-parse --short=12 HEAD)"
[[ "$runtime" != "$old_runtime" && "$runtime" == "$HOME/.local/share/ocpp-csms/releases/$revision/venv/bin/ocpp-discover" ]] ||
  fail "Discover executable did not follow the active release"
# Force drift on the same release, without changing service behavior.
sudo sha256sum "${unit_files[@]}" >"$tmp/expected-units"
echo '# unexpected local change' | sudo tee -a "${unit_files[1]}" >/dev/null
sudo chmod 0600 "${unit_files[0]}"
pid="$(discover_pid)"
(cd "$tmp/same-schema" && ansible-playbook tests/deployment/fixtures/ci-discover-isolated.yml -i localhost, -c local -e ocpp_stage_a_ci_fixture=true)
sudo sha256sum -c "$tmp/expected-units"
[[ "$(stat -c '%u:%g:%a' "${unit_files[0]}")" == 0:0:644 ]] || fail "ownership or mode drift"
assert_idle
[[ "$(discover_pid)" == "$pid" ]] || fail "same-release redeploy restarted Discover"
[[ "$(snapshot)" == "$before" ]] || fail "same-schema upgrade changed Discover persistent state"
assert_nft_unchanged

# Synthetic schema advancement in separate immutable CI-only worktree.
git worktree add --detach "$tmp/new" HEAD
python3 - "$tmp/new/src/ocpp_csms/schema.py" <<'PY'
import ast,sys
from pathlib import Path
p = Path(sys.argv[1]);s = p.read_text()
matches = [n for n in ast.parse(s).body if isinstance(n,ast.Assign)
           and any(isinstance(t,ast.Name) and t.id=="CURRENT_SCHEMA_VERSION"
                   for t in n.targets)]
assert len(matches) == 1
old = ast.literal_eval(matches[0].value)
assert isinstance(old,int) and old > 0
needle = f"CURRENT_SCHEMA_VERSION = {old}"
assert s.count(needle) == 1
p.write_text(s.replace(needle,f"CURRENT_SCHEMA_VERSION = {old+1}",1))
PY
git -C "$tmp/new" add src/ocpp_csms/schema.py
git -C "$tmp/new" -c user.name='Stage A CI' -c user.email='ci@example.invalid' \
    commit -qm 'fixture: schema increment'
new_schema="$(schema_from_source "$tmp/new/src/ocpp_csms/schema.py")"
old_unit="$(sudo cat /etc/systemd/system/ocpp-discover.service)"
[[ "$old_unit" != *"/schemas/$new_schema"* ]] || fail "unexpected new-schema Discover unit"

# Exercise failure inside the real CSMS cutover AFTER quiescing Discover
# and stopping the old writer, but BEFORE marking the candidate writer.
# Only a disposable fixture worktree is instrumented, never product code.
old_current="$(readlink -f "$HOME/.local/share/ocpp-csms/current")"
old_csms_unit="$(sudo sha256sum /etc/systemd/system/ocpp-csms.service | cut -d' ' -f1)"
old_discover_unit="$(sudo sha256sum /etc/systemd/system/ocpp-discover.service | cut -d' ' -f1)"
old_db="$HOME/ocpp-csms-data/schemas/$old_schema/ocpp-csms.sqlite3"
old_db_inode="$(stat -c '%d:%i' "$old_db")"
sqlite_logical_snapshot "$old_db" "" >"$tmp/old-sqlite-logical.json"
# Both managed services must be healthy before this fault is injected.
assert_idle
git worktree add --detach "$tmp/pre" "$(git -C "$tmp/new" rev-parse HEAD)"
python3 - "$tmp/pre/ansible/roles/ocpp_csms/tasks/cutover.yml" <<'PY'
from pathlib import Path
import sys
p = Path(sys.argv[1])
source = p.read_text()
anchor = "    - name: Mark candidate writer as potentially started before service start\n"
assert source.count(anchor) == 1, "unexpected CSMS cutover pre-writer anchor"
failure = (
    "    - name: Inject CI-only pre-writer failure after Discover quiesce\n"
    "      ansible.builtin.fail:\n"
    "        msg: CI_STAGE_A_PRE_WRITER_BOUNDARY\n\n"
)
p.write_text(source.replace(anchor, failure + anchor, 1))
PY
git -C "$tmp/pre" add ansible/roles/ocpp_csms/tasks/cutover.yml
git -C "$tmp/pre" -c user.name='Stage A CI' -c user.email='ci@example.invalid' \
    commit -qm 'fixture: fail pre-writer after Discover quiescence'

if (cd "$tmp/pre" && ansible-playbook tests/deployment/fixtures/ci-discover-isolated.yml \
    -i localhost, -c local -e ocpp_stage_a_ci_fixture=true) >"$tmp/prewriter.log" 2>&1; then
  fail "pre-writer fault unexpectedly succeeded"
fi
grep -F CI_STAGE_A_PRE_WRITER_BOUNDARY "$tmp/prewriter.log" >/dev/null || {
  tail -n 100 "$tmp/prewriter.log" >&2
  fail "pre-writer injection not reached"
}
grep -F 'OCPP CSMS handoff failed before activation' "$tmp/prewriter.log" >/dev/null || {
  tail -n 100 "$tmp/prewriter.log" >&2
  fail "old-CSMS recovery path did not complete"
}
# Verify both actual systemd services recovered, not just a role's YAML order.
assert_idle
[[ "$(csms_dir)" == "$HOME/ocpp-csms-data/schemas/$old_schema" ]] ||
  fail "pre-writer recovery activated the wrong schema"
[[ "$(readlink -f "$HOME/.local/share/ocpp-csms/current")" == "$old_current" ]] ||
  fail "pre-writer recovery changed the active release"
[[ "$(sudo sha256sum /etc/systemd/system/ocpp-csms.service | cut -d' ' -f1)" == "$old_csms_unit" ]] ||
  fail "pre-writer recovery changed the old CSMS unit"
[[ "$(sudo sha256sum /etc/systemd/system/ocpp-discover.service | cut -d' ' -f1)" == "$old_discover_unit" ]] ||
  fail "pre-writer recovery changed the old Discover unit"
[[ "$(stat -c '%d:%i' "$old_db")" == "$old_db_inode" ]] ||
  fail "pre-writer recovery replaced the old SQLite database"
sqlite_logical_snapshot "$old_db" "$tmp/old-sqlite-logical.json" ||
  fail "pre-writer recovery changed existing SQLite evidence or integrity"
[[ "$(snapshot)" == "$before" ]] || fail "pre-writer recovery modified Discover receipts"
assert_nft_unchanged
echo "PASS: pre-writer fault restores CSMS and preserves idle Discover, old schema, SQLite inode/prior evidence, receipts and nftables"

# Deliberately fail between successful CSMS writer handoff and Discover role.
if (cd "$tmp/new" && ansible-playbook tests/deployment/fixtures/ci-discover-postwriter.yml \
    -i localhost, -c local -e ocpp_stage_a_ci_fixture=true) >"$tmp/fault.log" 2>&1; then
  fail "postwriter fixture unexpectedly succeeded"
fi
grep -F CI_STAGE_A_POST_WRITER_BOUNDARY "$tmp/fault.log" >/dev/null || {
  tail -n 80 "$tmp/fault.log" >&2
  fail "fixture failed before reaching postwriter boundary"
}
[[ "$(csms_dir)" == "$HOME/ocpp-csms-data/schemas/$new_schema" ]] ||
  fail "candidate writer not active on new schema"
sudo systemctl is-active --quiet ocpp-csms.service || fail "new CSMS inactive"
if sudo systemctl is-active --quiet ocpp-discover.service; then
  fail "Discover still active on old schema after handoff"
fi
[[ "$(sudo cat /etc/systemd/system/ocpp-discover.service)" == "$old_unit" ]] ||
  fail "postwriter fault changed Discover unit"
[[ "$(snapshot)" == "$before" ]] || fail "postwriter fault changed durable state"
assert_nft_unchanged

# The obsolete actual unit must refuse a new start via ExecStartPre.
if timeout 20s sudo systemctl start ocpp-discover.service; then
  fail "obsolete Discover unit restarted against new CSMS schema"
fi
sudo systemctl stop ocpp-discover.service || true
sudo systemctl reset-failed ocpp-discover.service || true
[[ "$(discover_pid)" == "0" ]] || fail "old Discover process remains"
[[ "$(snapshot)" == "$before" ]] || fail "negative restart changed persistent state"

# Forward repair by the normal product installer at the candidate schema.
(cd "$tmp/new" && ansible-playbook tests/deployment/fixtures/ci-discover-isolated.yml -i localhost, -c local -e ocpp_stage_a_ci_fixture=true)
[[ "$(csms_dir)" == "$HOME/ocpp-csms-data/schemas/$new_schema" ]] ||
  fail "forward repair changed CSMS schema unexpectedly"
assert_idle
[[ "$(sudo cat /etc/systemd/system/ocpp-discover.service)" == *"/schemas/$new_schema"* ]] ||
  fail "Discover unit did not advance schema"
(cd "$tmp/new" && python3 tests/deployment/discover_storage_contract.py)
[[ "$(snapshot)" == "$before" ]] || fail "forward repair changed durable state"
assert_nft_unchanged
echo "PASS: real Discover Ansible/systemd first install, restart, idempotence, old-schema fail-closed, postwriter fail-forward and persistent/network-state preservation on dummy CI ocppci0"

# On-demand selection is sticky; idle commissioning does not restart
# CSMS or alter kernel/persistent network ownership. Boot-only unit is finite.
csms_pid="$(sudo systemctl show ocpp-csms.service -p MainPID --value)"
(cd "$tmp/new" && ansible-playbook tests/deployment/fixtures/ci-discover-isolated.yml -i localhost, -c local -e ocpp_stage_a_ci_fixture=true)
assert_on_demand
on_demand_snapshot="$(snapshot)"
(cd "$tmp/new" && ansible-playbook tests/deployment/fixtures/ci-discover-isolated.yml -i localhost, -c local -e ocpp_stage_a_ci_fixture=true)
assert_on_demand
[[ "$(snapshot)" == "$on_demand_snapshot" ]] || fail "on-demand redeploy changed persistent configuration"
sudo systemctl start ocpp-discover-restore.service
[[ "$(sudo systemctl show ocpp-discover-restore.service -p MainPID --value)" == 0 ]] || fail "boot restoration left process"
# No peer on the dummy link: a bounded commissioning request must not claim success.
# The CLI preserves exit 3 while systemd treats the deferred outcome as expected,
# leaving the static unit inactive without a reset-failed or resident restart.
commission_status=0
timeout 90s sudo /usr/local/bin/ocpp-discover commission || commission_status=$?
[[ "$commission_status" == 3 ]] || fail "quiet dummy commissioning did not defer"
[[ "$(sudo systemctl show ocpp-discover.service -p ExecMainStatus --value)" == 3 ]] || fail "quiet commissioning status was lost"
assert_on_demand
(cd "$tmp/new" && ansible-playbook tests/deployment/fixtures/ci-discover-isolated.yml -i localhost, -c local -e ocpp_stage_a_ci_fixture=true)
assert_on_demand
[[ "$(snapshot)" == "$on_demand_snapshot" ]] || fail "redeploy after deferred commissioning changed persistent configuration"
echo "PASS: on-demand convergence, guarded legacy upgrades, finite boot restore and commissioning"
