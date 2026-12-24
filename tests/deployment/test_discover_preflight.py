"""Run the target-side existence probe with temporary paths and no privileges."""
import json
import subprocess
import sys

import pytest

from tests.ansible_contract import action, argv, one_task, read_yaml
from tests.support import REPO_ROOT


TASKS = read_yaml(REPO_ROOT / "ansible/roles/ocpp_discover/tasks/qualification.yml")
PROBE = one_task(TASKS, lambda task: task.get("register") == "ocpp_discover_footprint")


def inspect(paths):
    return subprocess.run([sys.executable, *argv(PROBE)[1:5], *paths],
                          capture_output=True, text=True, timeout=5)


def test_qualification_scope_and_policy_guards():
    assert PROBE["become"] and not PROBE["check_mode"] and not PROBE["changed_when"]
    assert argv(PROBE)[:4] == ["/usr/bin/python3", "-I", "-B", "-c"]
    assert argv(PROBE)[5:] == [
        "{{ ocpp_discover_service_path }}", "{{ ocpp_discover_persistent_dir }}",
        "{{ ocpp_discover_runtime_dir }}", "/etc/ocpp-discover/nftables.conf",
        "/etc/systemd/system/ocpp-discover-restore.service",
    ]
    marker = one_task(TASKS, lambda t: t.get("register") == "ocpp_discover_lifecycle_file")
    assert action(marker, "stat")["follow"] is False
    assert TASKS.index(PROBE) < TASKS.index(marker)
    assert any(argv(task)[:2] == ["systemctl", "show"] for task in TASKS)


@pytest.mark.parametrize("index", range(5))
def test_each_path_is_live_evidence_even_for_dangling_links(tmp_path, index):
    paths = [tmp_path / f"entry {n}" for n in range(5)]
    fresh = {"unit": False, "legacy": False}
    existing = {"unit": index == 0, "legacy": True}
    assert json.loads(inspect(paths).stdout) == fresh
    paths[index].symlink_to(tmp_path / "absent")
    assert json.loads(inspect(paths).stdout) == existing
    paths[index].unlink()
    paths[index].mkdir()
    assert json.loads(inspect(paths).stdout) == existing
    paths[index].rmdir()
    assert json.loads(inspect(paths).stdout) == fresh


def test_late_inspection_error_fails_even_with_existing_unit(tmp_path):
    unit = tmp_path / "unit"
    unit.touch()
    result = inspect([unit, tmp_path, tmp_path, tmp_path, unit / "invalid"])
    assert result.returncode != 0
    assert not result.stdout
    assert "NotADirectoryError" in result.stderr
