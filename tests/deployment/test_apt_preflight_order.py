"""Guard package preflight ordering, retry policy, and cutover boundaries."""
from tests.ansible_contract import action, argv, conditions, one_task, read_yaml, role, task_index, walk_tasks
from tests.support import REPO_ROOT


def _install():
    return read_yaml(REPO_ROOT / "ansible/playbooks/install.yml")[0]["tasks"]


def test_appliance_apt_preflight_precedes_csms_cutover():
    tasks = _install()
    pre = task_index(tasks, lambda t: role(t, "ocpp_csms", "preflight"))
    apt = task_index(tasks, lambda t: "ansible.builtin.apt" in t)
    csms = task_index(tasks, lambda t: role(t, "ocpp_csms"))
    discover = task_index(tasks, lambda t: role(t, "ocpp_discover"))
    assert pre < apt < csms < discover
    packages = action(tasks[apt], "apt")
    assert packages["cache_valid_time"] == 3600
    assert packages["update_cache"] is True
    assert "nftables" in packages["name"]
    assert tasks[apt]["retries"] == 3 and tasks[apt]["delay"] == 5
    assert tasks[apt]["until"] == tasks[apt]["register"] + " is succeeded"


def test_roles_do_not_install_packages_after_cutover():
    for name in ("ocpp_csms", "ocpp_discover"):
        for path in (REPO_ROOT / f"ansible/roles/{name}/tasks").glob("*.yml"):
            for task in walk_tasks(read_yaml(path)):
                assert "ansible.builtin.apt" not in task, path
                for key, value in task.items():
                    if key.startswith("ansible.builtin.") and isinstance(value, dict):
                        assert value.get("update_cache") is not True, path


def test_optional_discover_packages_share_preflight():
    packages = action(one_task(_install(), lambda t: "ansible.builtin.apt" in t), "apt")["name"]
    assert "iputils-arping" in packages and "ocpp_discover_direct_pair" in packages
    assert "dnsmasq-base" in packages and "ocpp_discover_dhcp_enabled" in packages


def test_dhcp_is_opt_in_and_stage_only_never_converges_discover():
    tasks = _install()
    apt = task_index(tasks, lambda t: "ansible.builtin.apt" in t)
    guard = task_index(tasks, lambda t: any("dhcp_guard.py" in arg for arg in argv(t)))
    writer = task_index(tasks, lambda t: role(t, "ocpp_csms"))
    assert apt < guard < writer
    assert tasks[guard]["changed_when"] is False
    assert "ocpp_discover_dhcp_enabled | default(false) | bool" in conditions(tasks[guard])
    stage = "not (ocpp_csms_stage_only | default(false) | bool)"
    assert stage in conditions(tasks[guard])
    assert stage in action(tasks[apt], "apt")["name"]
    assert stage in conditions(one_task(tasks, lambda t: role(t, "ocpp_discover")))
    root = REPO_ROOT / "ansible/roles/ocpp_discover"
    assert read_yaml(root / "defaults/main.yml")["ocpp_discover_dhcp_enabled"] is False
    dhcp = read_yaml(root / "tasks/dhcp.yml")
    for task in walk_tasks(dhcp):
        unit = action(task, "systemd_service")
        if unit:
            assert unit["name"] == "ocpp-discover-dhcp.service"
    assert one_task(dhcp, lambda t: "block" in t)["when"] == "ocpp_discover_dhcp_enabled | bool"
