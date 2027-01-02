"""Exercise the shared benchmark assertions, using disposable local files."""
import os
import subprocess

import pytest

from tests.support import REPO_ROOT


@pytest.mark.parametrize(
    ("mutation", "expected"),
    [("", 0), ("pid", 1), ("db", 1), ("archive", 1), ("release", 1)],
)
def test_measured_ordinary_sample_checks_live_state(tmp_path, mutation, expected):
    root = tmp_path / ".local/share/ocpp-csms"
    release = root / "releases/0123456789ab"
    release.mkdir(parents=True)
    (root / "current").symlink_to(release)
    storage = tmp_path / "data"
    storage.mkdir()
    database = storage / "ocpp-csms.sqlite3"
    database.write_bytes(b"fixture")
    script = """
set -euo pipefail
source tests/deployment/idempotent_deployment.sh
idempotent_pid() { printf '%s' "$fixture_pid"; }
idempotent_data_dir() { printf '%s' "$HOME/data"; }
python3() { test "$*" = tests/deployment/csms_storage_contract.py; }
fixture_pid=42
capture_idempotent_state
case "$1" in
  pid) fixture_pid=43 ;;
  db) mv "$HOME/data/ocpp-csms.sqlite3" "$HOME/data/old"; touch "$HOME/data/ocpp-csms.sqlite3" ;;
  archive) printf 'different' > "$idempotent_archive" ;;
  release) mkdir "$HOME/alternate"; ln -sfn "$HOME/alternate" "$idempotent_current" ;;
esac
assert_idempotent_state
"""
    result = subprocess.run(
        ["bash", "-c", script, "fixture", mutation],
        cwd=REPO_ROOT,
        env={**os.environ, "HOME": str(tmp_path)},
        capture_output=True, text=True, check=False,
    )
    assert result.returncode == expected, result.stdout + result.stderr
    if expected:
        assert "::error::ordinary operation" in result.stderr
