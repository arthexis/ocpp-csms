"""Exercise the read-only configuration gates with no live services or devices."""
import os
import subprocess
import sys

import pytest

from tests.ansible_contract import action, argv, one_task, read_yaml
from tests.support import REPO_ROOT


ROLES = REPO_ROOT / "ansible/roles"
@pytest.mark.parametrize("failure", ["none", "is-enabled", "is-active"])
def test_receiver_requires_both_systemctl_results(tmp_path, failure):
    task = read_yaml(ROLES / "ocpp_diagnostics_receiver/tasks/verify.yml")[0]
    fake = tmp_path / "systemctl"
    fake.write_text('#!/bin/sh\necho "$@"\n[ "$1" != "$FAILURE" ] || exit 17\n')
    fake.chmod(0o755)
    result = subprocess.run([sys.executable, *argv(task)[1:]], capture_output=True,
                            text=True, env=dict(os.environ, PATH=str(tmp_path), FAILURE=failure))
    assert result.returncode == (0 if failure == "none" else 17)
    expected = ["is-enabled"] if failure == "is-enabled" else ["is-enabled", "is-active"]
    assert result.stdout.splitlines() == [f"{op} ocpp-csms-diagnose.socket" for op in expected]
    assert task["become"] and not task["changed_when"]


@pytest.mark.parametrize("fault,expected", [
    ("none", "ready"), ("missing", "reconcile"), ("mode", "reconcile"),
    ("owner", "reconcile"), ("group", "reconcile"), ("masked", "reconcile"),
    ("inherited", "reconcile"), ("link", "error"), ("unreadable", "error"),
])
def test_receiver_layout(monkeypatch, capsys, fault, expected):
    import grp
    import pwd
    from types import SimpleNamespace

    tasks = read_yaml(ROLES / "ocpp_diagnostics_receiver/tasks/main.yml")
    probe = one_task(tasks, lambda t: t.get("register") == "ocpp_diagnostics_receiver_layout")
    assert all(t["when"] == "ansible_check_mode or ocpp_diagnostics_receiver_layout.stdout != 'ready'"
               for t in tasks[1:4])
    parent, upload, _ = argv(probe)[5:]

    def metadata(path):
        if path == parent:
            return SimpleNamespace(st_mode=0o40755, st_uid=0, st_gid=0)
        assert path == upload
        if fault == "missing":
            raise FileNotFoundError
        mode = {"link": 0o120777, "mode": 0o40770}.get(fault, 0o42770)
        return SimpleNamespace(st_mode=mode, st_uid=0 if fault == "owner" else 101,
                               st_gid=0 if fault == "group" else 33)

    def acl(command, **kwargs):
        assert command == ["getfacl", "-cpnE", "--", upload]
        if fault == "unreadable":
            raise subprocess.CalledProcessError(1, command)
        entries = "user:101:rwx\nmask::rwx\ndefault:user:101:rwx\ndefault:mask::rwx\n"
        if fault == "masked":
            entries = entries.replace("default:mask::rwx", "default:mask::r-x")
        return entries if fault == "inherited" else entries + "default:group:33:rwx\n"

    with monkeypatch.context() as patch:
        patch.setattr(sys, "argv", ["-c", parent, upload, "operator"])
        patch.setattr(pwd, "getpwnam", lambda user: SimpleNamespace(pw_uid=101))
        patch.setattr(grp, "getgrnam", lambda group: SimpleNamespace(gr_gid=33))
        patch.setattr(subprocess, "check_output", acl)
        patch.setattr(os, "lstat", metadata)
        if expected == "error":
            with pytest.raises((SystemExit, subprocess.CalledProcessError)):
                exec(argv(probe)[4], {})
            return
        exec(argv(probe)[4], {})
    assert capsys.readouterr().out.strip() == expected
