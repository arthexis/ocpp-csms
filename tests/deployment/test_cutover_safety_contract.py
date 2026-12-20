"""Structured invariants complement the real writer-fault integration fixtures."""
from tests.ansible_contract import action, argv, conditions, one_task, read_yaml, task_file, task_index
from tests.support import REPO_ROOT

ROLE = REPO_ROOT / "ansible/roles/ocpp_csms"
WRITER = "{{ ocpp_csms_service_name }}"
DISCOVER = "ocpp-discover.service"


def _tasks(file):
    return read_yaml(ROLE / "tasks" / file)


def _activation():
    return one_task(_tasks("cutover.yml"), lambda t: "block" in t and "rescue" in t)


def _service(name, state):
    return lambda t: (action(t, "systemd_service").get("name") == name
                      and action(t, "systemd_service").get("state") == state)


def test_dependency_environment_is_scoped_to_immutable_release():
    defaults = read_yaml(ROLE / "defaults/main.yml")
    build = _tasks("release_build.yml")
    prepare = _tasks("release_prepare.yml")
    assert defaults["ocpp_csms_release_venv"] == "{{ ocpp_csms_release_dir }}/venv"
    assert "ocpp_csms_dependency_venv" not in defaults and "ocpp_csms_dependency_venv" not in str(build)
    assert "ocpp_csms_runtime_requirements" not in defaults
    assert "ocpp_csms_dependencies.pth" not in str(build)
    assert any("runtime distribution outside immutable release" in str(argv(t)) for t in prepare)
    metadata = one_task(build, lambda t: t.get("register") == "ocpp_csms_build_metadata")
    assert "build-system" in str(argv(metadata)) and "pyproject.toml" in str(argv(metadata))


def test_installation_checks_wheel_requirements_before_cutover():
    build = _tasks("release_build.yml")
    install = action(one_task(build, lambda t: action(t, "pip").get("virtualenv") ==
                              "{{ ocpp_csms_release_venv }}"), "pip")
    assert "no-deps" not in str(install)
    prepare = _tasks("release_prepare.yml")
    assert task_index(prepare, lambda t: task_file(t, "release_build.yml")) < task_index(
        prepare, lambda t: argv(t)[-3:] == ["-m", "pip", "check"])
    main = _tasks("main.yml")
    assert task_index(main, lambda t: task_file(t, "release_prepare.yml")) < task_index(
        main, lambda t: task_file(t, "cutover.yml"))


def test_any_candidate_writer_start_blocks_automatic_rollback():
    phase = _activation()
    body, rescue = phase["block"], phase["rescue"]
    marker = body[task_index(body, lambda t: action(t, "set_fact").get(
        "ocpp_csms_candidate_writer_may_have_started") is True)]
    assert "when" not in marker
    assert body.index(marker) < task_index(body, _service(WRITER, "started"))
    assert "not (ocpp_csms_candidate_writer_may_have_started" in str(action(rescue[0], "assert")["that"])


def test_discover_quiescence_before_writer_handoff():
    body = _activation()["block"]
    stop_writer = task_index(body, _service(WRITER, "stopped"))
    assert task_index(body, _service(DISCOVER, "stopped")) < stop_writer
    assert task_index(body, lambda t: "ocpp_csms_discover_stopped.rc != 0"
                      in action(t, "assert").get("that", [])) < stop_writer
    observe = one_task(body, lambda t: t.get("register") == "ocpp_csms_discover_before_switch")
    assert "ocpp_csms_active_data_dir != ocpp_csms_storage_selection.target" in conditions(observe)


def test_recovery_only_restores_discover_after_old_csms_and_before_writer():
    rescue = _activation()["rescue"]
    assert "not (ocpp_csms_candidate_writer_may_have_started" in str(action(rescue[0], "assert")["that"])
    assert 0 < task_index(rescue, _service(WRITER, "started")) < task_index(
        rescue, _service(DISCOVER, "started"))
    restore = one_task(rescue, _service(DISCOVER, "started"))
    assert "ocpp_csms_discover_was_active | default(false) | bool" in conditions(restore)
    assert "ocpp_csms_current_state.stat.islnk | default(false)" in conditions(restore)


def test_prepared_candidate_is_not_live_storage_authority():
    storage = _tasks("storage_plan.yml")
    read = task_index(storage, lambda t: "ocpp_csms.active_storage" in argv(t))
    capture = task_index(storage, lambda t: "ocpp_csms_active_data_dir" in action(t, "set_fact"))
    assert read < capture
    value = action(storage[capture], "set_fact")["ocpp_csms_active_data_dir"]
    assert "ocpp_csms_live_storage_info.active" in value
    assert "ocpp_csms_storage_selection.active" not in value
    assert "ocpp_csms_active_data_dir != ocpp_csms_storage_selection.target" in str(_activation()["block"])
