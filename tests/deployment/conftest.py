"""Disposable effective-account homes for real shell owner-lock tests."""
import os
import sys
from types import SimpleNamespace

import pytest

from ocpp_csms import owner_lock


@pytest.fixture
def owner_lock_env(tmp_path, monkeypatch):
    # Deliberately distinct passwd and caller homes. Only the account lookup
    # is substituted; the real helper, shell entry point and kernel flock run.
    owner_home = tmp_path / "account-home"
    caller_home = tmp_path / "caller-home"
    binaries = tmp_path / "bin"
    for directory in (owner_home, caller_home, binaries):
        directory.mkdir()
    monkeypatch.setattr(owner_lock, "getpwuid",
                        lambda uid: SimpleNamespace(pw_dir=str(owner_home)))
    monkeypatch.setenv("HOME", str(caller_home))
    python = binaries / "python3"
    python.write_text(
        f"#!{sys.executable}\n"
        "import os, pwd, runpy, sys\n"
        "from pathlib import Path\n"
        "from types import SimpleNamespace\n"
        "args = sys.argv[1:]\n"
        "script = args[1:] if args[:1] == ['-I'] else args\n"
        "if script and Path(script[0]).name in ('owner_lock.py', 'release_prune.py'):\n"
        f"    pwd.getpwuid = lambda uid: SimpleNamespace(pw_dir={str(owner_home)!r})\n"
        "    sys.argv = script\n"
        "    runpy.run_path(script[0], run_name='__main__')\n"
        "else:\n"
        f"    os.execv({sys.executable!r}, [{sys.executable!r}, *args])\n"
    )
    python.chmod(0o755)

    # Existing command tests run in root-owned disposable Debian containers.
    # Never invoke real Ansible, even if an unexpected branch is entered.
    fake_id = binaries / "id"
    fake_id.write_text("#!/bin/sh\nprintf '%s\\n' 1000\n")
    fake_id.chmod(0o755)
    fake_ansible = binaries / "ansible-playbook"
    fake_ansible.write_text("#!/bin/sh\nexit 97\n")
    fake_ansible.chmod(0o755)
    lock = owner_lock.owner_lock_path()
    env = dict(os.environ, HOME=str(caller_home),
               PATH=str(binaries) + ":" + os.environ["PATH"],
               TEST_OWNER_LOCK=str(lock))
    return SimpleNamespace(home=owner_home, caller_home=caller_home,
                           lock=lock, binaries=binaries, env=env)
