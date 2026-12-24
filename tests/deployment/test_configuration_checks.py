"""Exercise the read-only configuration gates with no live services or devices."""
import os
import subprocess
import sys

import pytest

from tests.ansible_contract import action, argv, one_task, read_yaml
from tests.support import REPO_ROOT


ROLES = REPO_ROOT / "ansible/roles"
DISCOVER = read_yaml(ROLES / "ocpp_discover/tasks/main.yml")
PROBE = one_task(DISCOVER, lambda t: argv(t)[:4] == ["/usr/bin/python3", "-I", "-B", "-c"])


@pytest.mark.parametrize("fault", [
    None, "missing_interface", "missing_python", "nonexec", "directory", "missing_data",
    "symlink_data", "absent_command",
])
def test_discover_inputs(tmp_path, fault):
    interface = tmp_path / "interface"
    interface.symlink_to(tmp_path)
    runtime = tmp_path / "runtime"
    runtime.symlink_to(sys.executable)
    command = tmp_path / "command"
    command.touch(mode=0o755)
    data = tmp_path / "data"
    data.mkdir()
    if fault == "missing_interface":
        interface.unlink()
    elif fault == "missing_python":
        runtime.unlink()
    elif fault == "nonexec":
        command.chmod(0o644)
    elif fault in {"directory", "absent_command"}:
        command.unlink()
        if fault == "directory":
            command.mkdir()
    elif fault in {"missing_data", "symlink_data"}:
        data.rmdir()
        if fault == "symlink_data":
            data.symlink_to(tmp_path)

    assert argv(PROBE)[5:] == [
        "/sys/class/net/{{ ocpp_discover_interface }}", "{{ ocpp_discover_python }}",
        "{{ ocpp_discover_runtime_command }}", "{{ ocpp_discover_data_dir }}",
    ]
    result = subprocess.run([sys.executable, *argv(PROBE)[1:5], interface, runtime, command, data],
                            capture_output=True, timeout=10)
    assert (result.returncode == 0) == (fault is None)
    assert PROBE["check_mode"] is False and PROBE["changed_when"] is False
    assert "become" not in PROBE
    storage = one_task(DISCOVER, lambda t: "ocpp_discover.storage_contract" in argv(t))
    link = one_task(DISCOVER, lambda t: action(t, "file").get("state") == "link")
    assert DISCOVER.index(PROBE) < DISCOVER.index(storage) < DISCOVER.index(link)


def test_resolve_both_links_strictly_after_publication(tmp_path):
    resolve = one_task(DISCOVER, lambda t: t.get("register") == "ocpp_discover_targets")
    verify = DISCOVER[DISCOVER.index(resolve) + 1]
    assert action(verify, "assert")["that"] == [
        "ocpp_discover_targets.stdout_lines | length == 2",
        "ocpp_discover_targets.stdout_lines[0] == ocpp_discover_targets.stdout_lines[1]",
    ]
    assert argv(resolve)[-2:] == ["{{ ocpp_discover_command_path }}", "{{ ocpp_discover_runtime_command }}"]
    current = tmp_path / "current"
    current.touch()
    stable = tmp_path / "stable"
    stable.symlink_to(current)
    args = [*argv(resolve)[:-2], stable, current]
    assert subprocess.check_output(args, text=True).splitlines() == [str(current)] * 2
    stable.unlink()
    stable.touch()
    assert subprocess.check_output(args, text=True).splitlines() == [str(stable), str(current)]
    current.unlink()
    assert subprocess.run(args, capture_output=True).returncode != 0


@pytest.mark.parametrize("failure", ["none", "is-enabled", "is-active"])
def test_receiver_requires_both_systemctl_results(tmp_path, failure):
    task = read_yaml(ROLES / "ocpp_diagnostics_receiver/tasks/verify.yml")[0]
    fake = tmp_path / "systemctl"
    fake.write_text('#!/bin/sh\necho "$@"\n[ "$1" != "$FAILURE" ] || exit 17\n')
    fake.chmod(0o755)
    result = subprocess.run(["/bin/sh", "-c", action(task, "shell")], capture_output=True,
                            text=True, env=dict(os.environ, PATH=str(tmp_path), FAILURE=failure))
    assert result.returncode == (0 if failure == "none" else 17)
    expected = ["is-enabled"] if failure == "is-enabled" else ["is-enabled", "is-active"]
    assert result.stdout.splitlines() == [f"{op} ocpp-csms-diagnose.socket" for op in expected]
    assert task["become"] and not task["changed_when"]
