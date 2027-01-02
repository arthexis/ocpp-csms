"""CSMS is unconditional and no longer provisions Discover."""
from tests.ansible_contract import action, conditions, one_task, read_yaml, role
from tests.support import REPO_ROOT

PLAYBOOK = REPO_ROOT / "ansible/playbooks/install.yml"
TASKS = read_yaml(PLAYBOOK)[0]["tasks"]


def test_deploy_detects_configured_interface_without_charger_activity_probe():
    detect = one_task(TASKS, lambda t: t.get("register") == "ocpp_eth0")
    assert action(detect, "stat")["path"] == "/sys/class/net/{{ ocpp_csms_diagnostics_interface | default('eth0') }}"
    assert not conditions(detect)


def test_csms_role_is_unconditional():
    assert not conditions(one_task(TASKS, lambda t: role(t, "ocpp_csms")))


def test_install_has_no_discover_provisioning():
    source = PLAYBOOK.read_text()
    assert "ocpp_discover" not in source
    assert "ocpp-discover" not in source
    assert "ocpp_eth0.stat.exists" in source  # private diagnostics only
