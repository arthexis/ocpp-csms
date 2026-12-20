"""Immutable release, dependency compatibility and writer-rollback safety contracts.

End-to-end installation fixtures are added to the existing Ansible integration
runner; these structural invariants catch unsafe refactors earlier.
"""
from pathlib import Path
from tests.support import REPO_ROOT

ROLE = REPO_ROOT / "ansible/roles/ocpp_csms"


def test_dependency_environment_is_scoped_to_immutable_release():
    defaults = (ROLE / "defaults/main.yml").read_text()
    build = (ROLE / "tasks/release_build.yml").read_text()
    prepare = (ROLE / "tasks/release_prepare.yml").read_text()
    assert 'ocpp_csms_release_venv: "{{ ocpp_csms_release_dir }}/venv"' in defaults
    assert "ocpp_csms_dependency_venv" not in defaults + build
    assert 'virtualenv: "{{ ocpp_csms_release_venv }}"' in build
    assert "ocpp_csms_dependencies.pth" not in build
    assert "runtime distribution outside immutable release" in prepare
    assert "build-system" in build and "pyproject.toml" in build
    assert "ocpp_csms_runtime_requirements" not in defaults


def test_installation_checks_wheel_requirements_before_cutover():
    build = (ROLE / "tasks/release_build.yml").read_text()
    prepare = (ROLE / "tasks/release_prepare.yml").read_text()
    main = (ROLE / "tasks/main.yml").read_text()
    install = build.split("- name: Install OCPP CSMS application wheel", 1)[1]
    assert "--no-deps" not in install
    assert prepare.index("Build missing immutable release") < prepare.index(
        "Verify release wheel dependency compatibility")
    assert "- -m\n      - pip\n      - check" in prepare
    assert main.index("import_tasks: release_prepare.yml") < main.index(
        "Perform controlled OCPP CSMS handoff")


def test_any_candidate_writer_start_blocks_automatic_rollback():
    source = (ROLE / "tasks/cutover.yml").read_text()
    mark = source.split(
        "- name: Mark candidate writer as potentially started before service start",
        1,
    )[1].split("- name: Enable and start candidate OCPP CSMS service", 1)[0]
    assert "ocpp_csms_candidate_writer_may_have_started: true" in mark
    assert "when:" not in mark
    assert "not (ocpp_csms_candidate_writer_may_have_started" in source


def test_discover_quiescence_before_writer_handoff():
    source = (ROLE / "tasks/cutover.yml").read_text()
    assert source.index("Quiesce Discover before changing CSMS schema") < source.index(
        "Stop existing OCPP CSMS service"
    )
    assert source.index("Refuse writer handoff while Discover remains active") < source.index(
        "Stop existing OCPP CSMS service"
    )
    assert "ocpp_csms_active_data_dir != ocpp_csms_storage_selection.target" in source


def test_recovery_only_restores_discover_after_old_csms_and_before_writer():
    source = (ROLE / "tasks/cutover.yml").read_text()
    rescue = source.split("  rescue:", 1)[1]
    assert rescue.index("Refuse automatic rollback after activation or writer start") < \
        rescue.index("Restart previous managed service after pre-activation failure") < \
        rescue.index("Restore prior Discover after safe pre-writer CSMS recovery")
    restore = rescue.split("Restore prior Discover after safe pre-writer CSMS recovery", 1)[1]
    restore = restore.split("- name: Report unsuccessful pre-activation handoff", 1)[0]
    assert "ocpp_csms_discover_was_active | default(false) | bool" in restore
    assert "ocpp_csms_current_state.stat.islnk | default(false)" in restore


def test_prepared_candidate_is_not_live_storage_authority():
    storage = (ROLE / "tasks/storage_plan.yml").read_text()
    assert "python" in storage and "ocpp_csms.active_storage" in storage
    assert storage.index("Resolve actual active CSMS writer directory") < storage.index(
        "Capture active storage directory for preflight and handoff"
    )
    assert "ocpp_csms_live_storage_info.active" in storage
    assert "ocpp_csms_storage_selection.active | default" not in storage
    cutover = (ROLE / "tasks/cutover.yml").read_text()
    assert "ocpp_csms_active_data_dir != ocpp_csms_storage_selection.target" in cutover
