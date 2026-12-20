"""Guard package preflight ordering, retry policy, and cutover boundaries."""
from pathlib import Path
from tests.support import REPO_ROOT

ROOT = REPO_ROOT


def test_appliance_apt_preflight_precedes_csms_cutover():
    playbook = (ROOT / "ansible/playbooks/install.yml").read_text()
    assert playbook.index("Validate CSMS deployment before package preflight") < playbook.index("Preflight all appliance runtime packages")
    assert "tasks_from: preflight" in playbook
    assert playbook.index("Preflight all appliance runtime packages") < playbook.index("Deploy OCPP CSMS")
    assert playbook.index("Deploy OCPP CSMS") < playbook.index("Deploy OCPP Discover")
    for required in ("cache_valid_time: 3600", "retries: 3", "delay: 5", "nftables", "update_cache: true"):
        assert required in playbook


def test_roles_do_not_install_packages_after_cutover():
    for role in ("ocpp_csms", "ocpp_discover"):
        for path in (ROOT / f"ansible/roles/{role}/tasks").glob("*.yml"):
            tasks = path.read_text()
            assert "ansible.builtin.apt:" not in tasks
            assert "update_cache: true" not in tasks

def test_optional_discover_packages_share_preflight():
    playbook = (ROOT / "ansible/playbooks/install.yml").read_text()
    preflight = playbook.split("Preflight all appliance runtime packages", 1)[1].split("Deploy OCPP CSMS", 1)[0]
    assert "iputils-arping" in preflight and "ocpp_discover_direct_pair" in preflight
    assert "dnsmasq-base" in preflight and "ocpp_discover_dhcp_enabled" in preflight
