#!/usr/bin/env bash
# Stage-only dependency isolation and incompatible wheel rejection, on disposable hosted runners.
set -euo pipefail
[[ "$GITHUB_ACTIONS" == true && "$RUNNER_ENVIRONMENT" == github-hosted ]] || exit 2
db="$(python3 "$(dirname -- "${BASH_SOURCE[0]}")/schema_database_guard.py")"
repo="$(git rev-parse --show-toplevel)"
owner="$HOME/.local/share/ocpp-csms"
before="$(readlink -f "$owner/current")"
pid="$(sudo systemctl show ocpp-csms.service -p MainPID --value)"
test -f "$db"
inode="$(stat -c '%d:%i' "$db")"
scratch="$(mktemp -d /tmp/csms-stage-isolation.XXXXXX)"
cleanup() {
  git -C "$repo" worktree remove --force "$scratch/staged" >/dev/null 2>&1 || true
  git -C "$repo" worktree remove --force "$scratch/incompatible" >/dev/null 2>&1 || true
  rm -rf "$scratch"
}
trap cleanup EXIT
git worktree add --detach "$scratch/staged" HEAD
printf '\nCI staged alternate release\n' >>"$scratch/staged/README.md"
git -C "$scratch/staged" add README.md
git -C "$scratch/staged" -c user.name="CI Fixture" -c user.email="ci@example.invalid" commit -qm "fixture: alternate release"
(cd "$scratch/staged" && ./deploy.sh --stage-only)
id="$(git -C "$scratch/staged" rev-parse --short=12 HEAD)"
candidate="$owner/releases/$id"
python3 - "$before" "$candidate" <<'PY'
from pathlib import Path
import subprocess
import sys
old, new = map(Path, sys.argv[1:])
def site(release):
    python = release / "venv/bin/python"
    paths = subprocess.check_output([str(python), "-c",
        "import sysconfig; print(sysconfig.get_paths()['purelib'])"], text=True).strip()
    location = Path(paths).resolve()
    assert location.is_relative_to((release / "venv").resolve())
    assert not (location / "ocpp_csms_dependencies.pth").exists()
    assert not (release / "dependencies").exists()
    assert not (release / "venv/bin/pytest").exists()
    subprocess.run([str(python), "-I", "-m", "pip", "check"], check=True)
    for name in ("ocpp", "ocpp_csms", "websockets"):
        imported = subprocess.check_output([str(python), "-I", "-c",
            f"import {name}; print({name}.__file__)"], text=True).strip()
        assert Path(imported).resolve().is_relative_to(location)
    return location
a, b = site(old), site(new)
assert a != b, "staged release shares a mutable dependency site with current"
def install(site, version):
    (site / "csms_ci_probe.py").write_text(f"VERSION = '{version}'\n")
    metadata = site / f"csms_ci_probe-{version}.dist-info"
    metadata.mkdir(exist_ok=True)
    (metadata / "METADATA").write_text(
        f"Metadata-Version: 2.1\nName: csms-ci-probe\nVersion: {version}\n")
install(a, "1.0")
install(b, "2.0")
for release, expected in ((old, "1.0"), (new, "2.0"), (old, "1.0")):
    actual = subprocess.check_output([str(release / "venv/bin/python"), "-c",
        "import csms_ci_probe; print(csms_ci_probe.VERSION)"], text=True).strip()
    assert actual == expected, f"dependency isolation: {release} imported {actual}, expected {expected}"
print("PASS: staged and current releases resolve independent dependency versions")
PY
# Exercise Reports ACL convergence on a reusable candidate, not the active release.
if ! getent passwd ocpp-reports >/dev/null; then
  sudo useradd --system --no-create-home ocpp-reports
fi
for ancestor in "$HOME" "$HOME/.local" "$HOME/.local/share" "$owner" "$owner/releases"; do
  setfacl -m u:ocpp-reports:--x "$ancestor"
done
chmod 0700 "$candidate/venv"
(cd "$scratch/staged" && ./deploy.sh --stage-only)
sudo -u ocpp-reports "$candidate/venv/bin/python" -I -B -c 'import ocpp_csms, websockets'
test "$(readlink -f "$owner/current")" = "$before"
test "$(sudo systemctl show ocpp-csms.service -p MainPID --value)" = "$pid"
# A reused runtime with deliberately broken wheel metadata must fail pip check.
metadata="$(find "$candidate/venv" -path '*/csms_ci_probe-2.0.dist-info/METADATA' -print -quit)"
test -f "$metadata"
cp "$metadata" "$scratch/metadata"
printf 'Requires-Dist: csms-ci-missing-dependency-428==1.0\n' >> "$metadata"
if (cd "$scratch/staged" && ./deploy.sh --stage-only) >"$scratch/reuse.log" 2>&1; then
  echo "::error::reused candidate with broken dependencies unexpectedly accepted" >&2
  exit 1
fi
cp "$scratch/metadata" "$metadata"
python3 - "$scratch/reuse.log" <<'PY'
from pathlib import Path
import sys
log = Path(sys.argv[1]).read_text()
marker = "TASK [ocpp_csms : Verify release wheel dependency compatibility before service cutover]"
assert marker in log, "pip check did not inspect reused candidate"
task = log.split(marker, 1)[1].split("\nTASK [", 1)[0]
assert "FAILED!" in task and "csms-ci-missing-dependency-428" in task, task
PY
git worktree add --detach "$scratch/incompatible" HEAD
python3 - "$scratch/incompatible/pyproject.toml" <<'PY'
from pathlib import Path
import sys
p=Path(sys.argv[1]); s=p.read_text()
assert s.count('"websockets>=12,<14"') == 1
p.write_text(s.replace('"websockets>=12,<14"', '"websockets>=999,<1000"'))
PY
git -C "$scratch/incompatible" add pyproject.toml
git -C "$scratch/incompatible" -c user.name="CI Fixture" -c user.email="ci@example.invalid" commit -qm "fixture: incompatible wheel"
if (cd "$scratch/incompatible" && ./deploy.sh --stage-only) >"$scratch/stage.log" 2>&1; then
  echo "::error::incompatible wheel unexpectedly accepted during staging" >&2
  exit 1
fi
python3 - "$scratch/stage.log" <<'PY'
from pathlib import Path
import sys

log = Path(sys.argv[1]).read_text()
marker = "TASK [ocpp_csms : Install OCPP CSMS application wheel into immutable release]"
assert marker in log, "wheel resolution task never ran"
# The wheel's actual Requires-Dist metadata drives the resolver.
task = log.split(marker, 1)[1].split("\nTASK [", 1)[0]
assert "FAILED!" in task and "websockets" in task and "999" in task, (
    "incompatible wheel was not rejected by the runtime resolver"
)
PY
test "$(readlink -f "$owner/current")" = "$before"
test "$(sudo systemctl show ocpp-csms.service -p MainPID --value)" = "$pid"
test "$(stat -c '%d:%i' "$db")" = "$inode"
sudo systemctl is-active --quiet ocpp-csms.service
echo "PASS: incompatible wheel fails closed, preserving current release and SQLite"
