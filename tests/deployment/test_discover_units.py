"""Exercise the exact read-only gate used by Ansible, without a system bus."""
import hashlib
import importlib.util
import os
from pathlib import Path
import subprocess
from types import SimpleNamespace

import pytest

from tests.support import REPO_ROOT

ROLE = REPO_ROOT / "ansible/roles/ocpp_discover"
spec = importlib.util.spec_from_file_location("unit_probe", ROLE / "files/inspect_units.py")
probe = importlib.util.module_from_spec(spec)
spec.loader.exec_module(probe)


@pytest.mark.parametrize("fault", [
    "none", "schema", "network", "missing", "restore", "mode", "owner", "group",
    "link", "hardlink", "directory", "missing_and_link", "stale", "enabled", "dropin",
    "active", "timer", "wrong_path", "missing_property", "failed_show", "failed_verify",
])
def test_verify_live_units(tmp_path, monkeypatch, fault):
    commission, restore = [tmp_path / name for name in ("commission.service", "restore.service")]
    for unit in (commission, restore):
        unit.write_text("schema=7 interface=eth0\n")
        unit.chmod(0o644)
    digest = hashlib.sha256(commission.read_bytes()).hexdigest()
    if fault in ("missing", "missing_and_link"):
        commission.unlink()
    if fault in ("schema", "network", "restore"):
        (restore if fault == "restore" else commission).write_text({
            "schema": "schema=8 interface=eth0\n", "network": "schema=7 interface=eth1\n",
            "restore": "unexpected\n",
        }[fault])
    if fault == "mode":
        commission.chmod(0o666)
    if fault in ("link", "hardlink", "directory", "missing_and_link"):
        restore.unlink()
        if fault == "directory":
            restore.mkdir()
        elif fault == "hardlink":
            os.link(commission, restore)
        else:
            restore.symlink_to(commission)

    original = Path.lstat

    def metadata(path):
        info = original(path)
        return SimpleNamespace(st_uid=int(fault == "owner"), st_gid=int(fault == "group"),
                               st_mode=info.st_mode, st_nlink=info.st_nlink,
                               st_dev=info.st_dev, st_ino=info.st_ino)

    def show(cmd, **kwargs):
        assert cmd[:3] == ["systemctl", "show", "--all"]
        if fault == "failed_show":
            raise subprocess.CalledProcessError(1, cmd)
        state = dict(LoadState="loaded", Type="oneshot", FragmentPath=str(tmp_path / cmd[-1]),
                     NeedDaemonReload="no", UnitFileState="static" if cmd[-1] == commission.name else "enabled",
                     ActiveState="inactive", DropInPaths="")
        if cmd[-1] == commission.name:
            state["TriggeredBy"] = "ocpp-discover.timer" if fault == "timer" else ""
        state.update({
            "stale": {"NeedDaemonReload": "yes"}, "enabled": {"UnitFileState": "enabled"},
            "dropin": {"DropInPaths": "/override.conf"}, "active": {"ActiveState": "active"},
            "wrong_path": {"FragmentPath": "/run/wrong.service"},
        }.get(fault, {}))
        if fault == "missing_property":
            del state["Type"]
        return "".join(f"{key}={value}\n" for key, value in state.items())

    verified = []

    def verify(cmd, **kwargs):
        assert cmd == ["systemd-analyze", "verify", str(commission), str(restore)]
        assert kwargs["check"]
        verified.append(True)
        if fault == "failed_verify":
            raise subprocess.CalledProcessError(1, cmd)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "lstat", metadata)
        patch.setattr(subprocess, "check_output", show)
        patch.setattr(subprocess, "run", verify)
        args = (commission, restore, digest, digest)
        if fault in ("link", "hardlink", "directory", "missing_and_link"):
            with pytest.raises(SystemExit, match="unsafe Discover unit"):
                probe.inspect(*args)
        elif fault in ("failed_show", "failed_verify"):
            with pytest.raises(subprocess.CalledProcessError):
                probe.inspect(*args)
        else:
            assert probe.inspect(*args) == ("verified" if fault == "none" else "provision")
            assert bool(verified) == (fault == "none")
