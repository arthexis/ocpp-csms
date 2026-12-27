"""CSMS is unconditional. Live Discover provisioning follows the wired profile."""
from tests.ansible_contract import action, conditions, one_task, read_yaml, role
from tests.support import REPO_ROOT

PLAYBOOK = REPO_ROOT / "ansible/playbooks/install.yml"
TASKS = read_yaml(PLAYBOOK)[0]["tasks"]


def test_deploy_detects_configured_interface_without_charger_activity_probe():
    detect = one_task(TASKS, lambda t: t.get("register") == "ocpp_eth0")
    assert action(detect, "stat")["path"] == "/sys/class/net/{{ ocpp_discover_interface | default('eth0') }}"
    assert not conditions(detect)


def test_csms_role_is_unconditional():
    assert not conditions(one_task(TASKS, lambda t: role(t, "ocpp_csms")))


def test_discover_role_requires_the_configured_interface_and_active_release():
    assert conditions(one_task(TASKS, lambda t: role(t, "ocpp_discover"))) == [
        "ocpp_eth0.stat.exists",
        "not (ocpp_csms_stage_only | default(false) | bool)",
    ]


def test_discover_selection_does_not_require_connected_charger():
    source = PLAYBOOK.read_text()
    assert "install_preflight" not in source
    assert "connected_chargers" not in source
    assert "active_chargers" not in source
    assert "ocpp_eth0.stat.exists" in source
