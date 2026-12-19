"""Real deploy/prune and snapshot contenders share one effective-account lock."""
import fcntl
import json
from pathlib import Path
import subprocess

import pytest

from ocpp_csms import owner_lock
from ocpp_csms.evidence import backup
from ocpp_csms.evidence.store import EventStore


ROOT = Path(__file__).resolve().parents[2]


def test_owner_lock_is_independent_of_home_and_xdg_state(owner_lock_env, tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "xdg"))
    lock = owner_lock.prepare_owner_lock()
    assert lock == owner_lock_env.lock == backup._owner_deploy_lock()
    before = lock.stat()
    assert owner_lock.prepare_owner_lock().stat().st_ino == before.st_ino
    assert before.st_mode & 0o777 == 0o600
    assert not (owner_lock_env.caller_home / ".local/state/ocpp-csms/deploy.lock").exists()


def test_canonical_prune_refuses_held_owner_lock(owner_lock_env):
    lock = owner_lock.prepare_owner_lock()
    with lock.open("r+") as stream:
        fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        result = subprocess.run(
            ["sh", str(ROOT / "deploy.sh"), "--prune", "--dry-run"],
            cwd=ROOT, env=owner_lock_env.env, capture_output=True,
            text=True, timeout=10,
        )
    assert result.returncode == 3, result.stderr
    assert "holds the owner lock" in result.stderr
    assert not (owner_lock_env.caller_home / ".local/state/ocpp-csms/deploy.lock").exists()


def test_snapshot_excludes_real_deploy_with_overridden_home(tmp_path, owner_lock_env, monkeypatch):
    lock = owner_lock.prepare_owner_lock()
    store = EventStore(tmp_path / "source")
    staging = tmp_path / "staging"
    staging.mkdir(mode=0o700)
    attempts = []

    def active_storage(**kwargs):
        result = subprocess.run(
            ["sh", str(ROOT / "deploy.sh"), "--mcp-read-only", "gway-001", "1" * 40, "2" * 64],
            cwd=ROOT, env=owner_lock_env.env, capture_output=True, text=True, timeout=5,
        )
        attempts.append(result.returncode)
        assert "holds the owner lock" in result.stderr
        return store.data_dir

    monkeypatch.setattr(backup, "active_storage", active_storage)
    proof = backup.snapshot_active_evidence(tmp_path, staging / "snapshot.db", timeout=10)
    assert attempts == [3, 3]
    assert proof["canonical_schema_handoff_verified"]
    assert not proof["backup_admitted"]
    assert not (owner_lock_env.caller_home / ".local/state/ocpp-csms/deploy.lock").exists()
    with lock.open("r+") as stream:
        fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)


def test_prune_refuses_inherited_lock_from_overridden_home(tmp_path, owner_lock_env):
    owner_lock.prepare_owner_lock()
    alternate = owner_lock_env.caller_home / ".local/state/ocpp-csms/deploy.lock"
    alternate.parent.mkdir(parents=True)
    alternate.touch(mode=0o600)
    result = subprocess.run(
        ["sh", "-c",
         'exec 9<>"$1"; flock -n 9 || exit 98; exec python3 "$2" --owner csms --root "$3" --apply',
         "sh", str(alternate), str(ROOT / "scripts/release_prune.py"), str(tmp_path / "unused")],
        env=owner_lock_env.env, cwd=ROOT, capture_output=True, text=True, timeout=10,
    )
    assert result.returncode == 2, result.stderr
    assert "apply requires canonical deploy.sh owner lock" in result.stderr
    assert not (tmp_path / "unused").exists()


def test_prune_accepts_canonical_inherited_lock_even_with_home_override(tmp_path, owner_lock_env):
    lock = owner_lock.prepare_owner_lock()
    # An absent root is a deliberate safe inventory blocker. Reaching that
    # blocker proves canonical lock admission without touching any release.
    missing = tmp_path / "missing-root"
    result = subprocess.run(
        ["sh", "-c",
         'exec 9<>"$1"; flock -n 9 || exit 98; exec python3 "$2" --owner csms --root "$3" --apply --json',
         "sh", str(lock), str(ROOT / "scripts/release_prune.py"), str(missing)],
        env=owner_lock_env.env, cwd=ROOT, capture_output=True, text=True, timeout=10,
    )
    assert result.returncode == 1, result.stderr
    report = json.loads(result.stdout)
    assert report["status"] == "blocked"
    assert report["deleted"] == []
    assert not missing.exists()


@pytest.mark.parametrize("unsafe", ["permissions", "symlink", "hardlink"])
def test_deploy_and_snapshot_refuse_unsafe_owner_lock(tmp_path, owner_lock_env, unsafe):
    lock = owner_lock.prepare_owner_lock()
    if unsafe == "permissions":
        lock.chmod(0o644)
    elif unsafe == "symlink":
        lock.unlink()
        target = tmp_path / "target"
        target.touch(mode=0o600)
        lock.symlink_to(target)
    else:
        (tmp_path / "hardlink").hardlink_to(lock)
    with pytest.raises((ValueError, OSError)):
        owner_lock.prepare_owner_lock()
    result = subprocess.run(
        ["sh", str(ROOT / "deploy.sh"), "--prune", "--dry-run"],
        cwd=ROOT, env=owner_lock_env.env, capture_output=True, text=True, timeout=10,
    )
    assert result.returncode == 2, result.stderr
    staging = tmp_path / "staging"
    staging.mkdir(mode=0o700)
    with pytest.raises((ValueError, OSError)):
        backup.snapshot_active_evidence(tmp_path, staging / "snapshot.db")
    assert list(staging.iterdir()) == []
