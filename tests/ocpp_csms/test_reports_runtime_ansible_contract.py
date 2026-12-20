"""Guard Reports' independent runtime consumer identity at release handoff."""
from pathlib import Path

from tests.ansible_contract import action, argv, conditions, one_task, read_yaml, task_file, task_index

ROLE = Path(__file__).resolve().parents[2] / "ansible/roles/ocpp_csms/tasks"


def _contract():
    main = read_yaml(ROLE / "main.yml")
    tasks = read_yaml(ROLE / "reports_access.yml")
    check_user = one_task(tasks, lambda t: argv(t) == ["getent", "passwd", "ocpp-reports"])
    block = one_task(tasks, lambda t: "block" in t)
    repair = one_task(block["block"], lambda t: "block" in t)
    return main, check_user, block, repair


def test_reports_runtime_gate_precedes_staging_and_writer_handoff():
    main, user, block, _ = _contract()
    reports = task_index(main, lambda t: task_file(t, "reports_access.yml"))
    assert task_index(main, lambda t: task_file(t, "release_prepare.yml")) < reports
    assert reports < task_index(main, lambda t: action(t, "meta") == "end_host")
    assert reports < task_index(main, lambda t: task_file(t, "cutover.yml"))
    prepare = read_yaml(ROLE / "release_prepare.yml")
    assert any(argv(t)[-3:] == ["-m", "pip", "check"] for t in prepare)
    assert any(argv(t) == ["{{ ocpp_csms_release_command }}", "--help"] for t in prepare)
    assert "ocpp_csms_release_ready" not in str(block)
    assert conditions(block) == ["ocpp_csms_reports_account.rc == 0"]
    assert user["failed_when"] == "ocpp_csms_reports_account.rc not in [0, 2]"


def test_access_repair_is_conditional_and_scoped_to_candidate_runtime():
    _, _, block, repair = _contract()
    assert conditions(repair) == ["ocpp_csms_reports_runtime_probe.rc | default(1) != 0"]
    acl = [argv(t) for t in repair["block"] if argv(t)[:1] == ["setfacl"]]
    assert acl == [
        ["setfacl", "-m", "u:ocpp-reports:--x", "{{ ocpp_csms_release_dir }}"],
        ["setfacl", "-R", "-P", "-m", "u:ocpp-reports:rX", "{{ ocpp_csms_release_venv }}"],
    ]
    assert not any(forbidden in str(block) for forbidden in (
        "ocpp_csms_dependency_venv", "ocpp_csms_build_venv", "ocpp_csms_data_dir",
        "ansible_env.HOME", "/etc/ocpp-csms", "chmod"))


def test_probes_use_consumer_identity_and_fail_closed_after_repair():
    _, _, block, repair = _contract()
    probe = one_task(block["block"], lambda t: t.get("register") == "ocpp_csms_reports_runtime_probe")
    final = one_task(repair["block"], lambda t: t.get("become_user") == "ocpp-reports")
    for task in (probe, final):
        args = argv(task)
        assert task["become"] is True and task["become_user"] == "ocpp-reports"
        assert "import ocpp_csms, websockets" in args[2]
        assert "'--help'], check=True" in args[2]
        assert task["environment"]["PYTHONDONTWRITEBYTECODE"] == "1"
    assert probe["failed_when"] is False
    assert "failed_when" not in final
