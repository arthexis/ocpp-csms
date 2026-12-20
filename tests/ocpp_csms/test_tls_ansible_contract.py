"""Verify persistent TLS state is retained and unusable credentials fail closed."""
from pathlib import Path

from tests.ansible_contract import action, argv, conditions, one_task, read_yaml, task_index

ROLE = Path(__file__).resolve().parents[2] / "ansible/roles/ocpp_csms/tasks/persistent_config.yml"


def test_tls_provisioning_does_not_overwrite_credential_content():
    tasks = read_yaml(ROLE)
    directory = one_task(tasks, lambda t: action(t, "file").get("state") == "directory")
    assert {"path": "{{ ocpp_csms_config_dir }}/tls", "mode": "0700"} in directory["loop"]
    preserve = one_task(tasks, lambda t: action(t, "file").get("state") == "file")
    args = action(preserve, "file")
    assert args["path"] == "{{ ocpp_csms_config_dir }}/tls.json"
    assert args["mode"] == "0600" and args["follow"] is False
    assert args["owner"] == "{{ ocpp_csms_service_user }}"
    assert "ocpp_csms_tls_config_stat.stat.exists | default(false)" in conditions(preserve)
    assert "ocpp_csms_tls_config_stat.stat.isreg | default(false)" in conditions(preserve)
    assert not any("ansible.builtin.copy" in task or "ansible.builtin.template" in task
                   for task in tasks)
    assert "content" not in args and "src" not in args


def test_tls_enabled_preflight_runs_as_non_root_service_user():
    tasks = read_yaml(ROLE)
    check = one_task(tasks, lambda t: t.get("register") == "ocpp_csms_tls_readiness")
    assert argv(check) == ["{{ ocpp_csms_release_command }}", "tls", "check",
                           "--ws-port", "{{ ocpp_csms_port }}"]
    assert not check.get("become", False)
    assert check["changed_when"] is False
    gate = one_task(tasks, lambda t: "ocpp_csms_tls_readiness.rc == 0" in action(t, "assert").get("that", []))
    assert "ocpp_csms_tls_enablement.stdout == 'enabled'" in conditions(gate)
    assert tasks.index(check) < tasks.index(gate)
