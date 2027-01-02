"""Exercise the actual controller schema extractor and live-authority wiring."""
import subprocess
import sys

import pytest

from tests.ansible_contract import action, argv, one_task, read_yaml, task_index
from tests.support import REPO_ROOT


PREFLIGHT = REPO_ROOT / "ansible/roles/ocpp_csms/tasks/preflight.yml"


def _candidate_script():
    tasks = read_yaml(PREFLIGHT)
    task = one_task(tasks, lambda t: t.get("register") == "ocpp_csms_preflight_candidate_schema")
    return argv(task)[argv(task).index("-c") + 1]


@pytest.mark.parametrize("version", [8, 9, 12])
def test_candidate_schema_extracted_without_importing_application(tmp_path, version):
    schema = tmp_path / "schema.py"
    schema.write_text(f"import not_installed\nCURRENT_SCHEMA_VERSION = {version}\n")
    result = subprocess.run([sys.executable, "-I", "-c", _candidate_script(), str(schema)],
                            capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == str(version)


@pytest.mark.parametrize("source", [
    "OTHER_VERSION = 8", "CURRENT_SCHEMA_VERSION = True",
    "CURRENT_SCHEMA_VERSION = 0", "CURRENT_SCHEMA_VERSION = '8'",
    "CURRENT_SCHEMA_VERSION = 8\nCURRENT_SCHEMA_VERSION = 9",
])
def test_invalid_or_ambiguous_candidate_schema_rejected(tmp_path, source):
    schema = tmp_path / "schema.py"
    schema.write_text(source)
    result = subprocess.run([sys.executable, "-I", "-c", _candidate_script(), str(schema)],
                            capture_output=True, text=True)
    assert result.returncode != 0
    assert "invalid candidate schema declaration" in result.stderr


def test_preflight_reuses_live_storage_authority_before_packages():
    tasks = read_yaml(PREFLIGHT)
    candidate = one_task(tasks, lambda t: t.get("register") == "ocpp_csms_preflight_candidate_schema")
    live = one_task(tasks, lambda t: t.get("register") == "ocpp_csms_preflight_active")
    assert candidate["delegate_to"] == "localhost"
    assert "/src/ocpp_csms/active_storage.py" in argv(live)[3]
    assert argv(live)[4:] == ["--service", "{{ ocpp_csms_service_name }}",
                             "--storage-root", "{{ ocpp_csms_data_dir }}"]
    service_checks = [t for t in tasks if "systemctl" in str(argv(t))]
    assert len(service_checks) == 1
    assert service_checks[0]["register"] == "ocpp_csms_legacy_discover"
    assert argv(service_checks[0])[:2] == ["systemctl", "show"]
    assert set(service_checks[0]["loop"]) == {"ocpp-discover.service", "ocpp-discover-restore.service"}
    retired = task_index(tasks, lambda t: action(t, "assert").get("that") == "ocpp_csms_dev is not defined")
    gate = task_index(tasks, lambda t: "ocpp_csms_preflight_active.stdout" in str(action(t, "assert")))
    assert retired < tasks.index(candidate) < tasks.index(live) < gate
    assert "is none" in str(action(tasks[gate], "assert")["that"])
