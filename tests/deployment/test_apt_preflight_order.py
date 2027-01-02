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
    assert pre < apt < csms
    packages = action(tasks[apt], "apt")
    assert packages["cache_valid_time"] == 3600
    assert packages["update_cache"] is True
    assert "nftables" in packages["name"]
    assert tasks[apt]["retries"] == 3 and tasks[apt]["delay"] == 5
    assert tasks[apt]["until"] == tasks[apt]["register"] + " is succeeded"


def test_roles_do_not_install_packages_after_cutover():
    for name in ("ocpp_csms", "ocpp_diagnostics_receiver"):
        for path in (REPO_ROOT / f"ansible/roles/{name}/tasks").glob("*.yml"):
            for task in walk_tasks(read_yaml(path)):
                assert "ansible.builtin.apt" not in task, path
                for key, value in task.items():
                    if key.startswith("ansible.builtin.") and isinstance(value, dict):
                        assert value.get("update_cache") is not True, path


def test_discover_only_packages_and_role_are_no_longer_installed():
    packages = action(one_task(_install(), lambda t: "ansible.builtin.apt" in t), "apt")["name"]
    assert all(package not in packages for package in ("tcpdump", "iputils-arping", "dnsmasq-base"))
    assert all(not role(t, "ocpp_discover") for t in walk_tasks(_install()))
    assert all(package in packages for package in ("nginx", "openssl", "iproute2", "acl", "nftables"))


def test_csms_install_and_uninstall_do_not_manage_legacy_units_or_network():
    pre = read_yaml(REPO_ROOT / "ansible/roles/ocpp_csms/tasks/preflight.yml")
    check = one_task(pre, lambda t: t.get("register") == "ocpp_csms_legacy_discover")
    assert argv(check)[:2] == ["systemctl", "show"]
    assert check["changed_when"] is False
    assert "LoadState=not-found" in check["failed_when"]
    assert "ActiveState=inactive" in check["failed_when"]
    assert not any(role(t, "ocpp_discover") for t in walk_tasks(pre))
    uninstall = read_yaml(REPO_ROOT / "ansible/playbooks/uninstall.yml")[0]
    assert all("discover" not in name for name in uninstall["vars"]["ocpp_uninstall_units"])
    guard = one_task(uninstall["tasks"], lambda t: t.get("register") == "ocpp_uninstall_legacy_unit")
    assert argv(guard)[:2] == ["systemctl", "show"]
    assert guard["changed_when"] is False
    assert "LoadState=not-found" in guard["failed_when"]
    assert uninstall["tasks"].index(guard) < task_index(
        uninstall["tasks"], lambda t: action(t, "stat").get("path") == "{{ ocpp_uninstall_private_site }}")
    for task in walk_tasks(uninstall["tasks"]):
        if task is guard:
            continue
        assert "ocpp-discover" not in str(task)
        assert "ocpp_discover" not in str(task)
        assert "ocpp_field_redirect" not in str(task)
