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


def test_csms_runtime_packages_are_present():
    packages = action(one_task(_install(), lambda t: "ansible.builtin.apt" in t), "apt")["name"]
    assert all(package in packages for package in ("nginx", "openssl", "iproute2", "acl", "nftables"))
