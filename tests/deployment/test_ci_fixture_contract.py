"""CI-only playbooks must never become supported production entrypoints."""
from tests.ansible_contract import action, one_task, read_yaml, role
from tests.support import REPO_ROOT

FIXTURES = REPO_ROOT / "tests/deployment/fixtures"
PLAYBOOKS = REPO_ROOT / "ansible/playbooks"


def test_supported_playbooks_and_ci_fixtures_are_separate():
    names = {path.name for path in PLAYBOOKS.glob("*.yml")}
    assert {"install.yml", "expose.yml", "private-diagnostics.yml", "uninstall.yml",
            "charger-network.yml", "mcp-read-registration.yml"} <= names
    assert not any(name.startswith("ci-") for name in names)
    assert {path.name for path in FIXTURES.glob("ci-discover-*.yml")} == {
        "ci-discover-isolated.yml", "ci-discover-postwriter.yml"}


def test_ci_discover_fixture_requires_explicit_isolated_environment_before_roles():
    for path in FIXTURES.glob("ci-discover-*.yml"):
        play = read_yaml(path)[0]
        tasks = play["tasks"]
        selectors = action(tasks[0], "assert")["that"]
        assert "lookup('ansible.builtin.env', 'GITHUB_ACTIONS') == 'true'" in selectors
        assert "lookup('ansible.builtin.env', 'RUNNER_ENVIRONMENT') == 'github-hosted'" in selectors
        assert "ocpp_stage_a_ci_fixture | default(false) | bool" in selectors
        assert "ocpp_csms_host == '127.0.0.1'" in selectors
        assert play["vars"]["ocpp_csms_host"] == "127.0.0.1"
        source = play["vars"]["ocpp_csms_controller_source_dir"].replace("{{ playbook_dir }}", str(path.parent))
        from pathlib import Path
        assert Path(source).resolve() == REPO_ROOT
        dummy = one_task(tasks, lambda t: action(t, "stat").get("path") == "/sys/class/net/ocppci0")
        guard = one_task(tasks, lambda t: "ci_dummy_interface.stat.exists" in action(t, "assert").get("that", []))
        csms = one_task(tasks, lambda t: role(t, "ocpp_csms"))
        assert tasks.index(dummy) < tasks.index(guard) < tasks.index(csms)
