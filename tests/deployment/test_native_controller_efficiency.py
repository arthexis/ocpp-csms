"""Narrow read-only inspection; preserve the actual deploy safety gates."""
import json
import os
import shutil
import subprocess

import pytest

from tests.ansible_contract import action, argv, one_task, read_yaml, walk_tasks
from tests.support import REPO_ROOT

ANSIBLE = REPO_ROOT / "ansible"
ROLE = ANSIBLE / "roles/ocpp_csms/tasks"


def test_install_facts_cover_all_used_fields_on_native_ansible(tmp_path):
    executable = shutil.which("ansible-playbook")
    if executable is None:
        pytest.skip("Debian CSMS CI supplies native Ansible 2.14")
    subsets = read_yaml(ANSIBLE / "playbooks/install.yml")[0]["gather_subset"]
    required = [
        "ansible_user_id", "ansible_user_uid", "ansible_os_family",
        "ansible_architecture", "ansible_hostname", "ansible_python",
        "ansible_pkg_mgr", "ansible_service_mgr",
    ]
    # Read only; do not apply any appliance role. Compare the consumed facts to
    # the previous default full fact gathering on this same controller/host.
    playbook = tmp_path / "facts.yml"
    playbook.write_text(json.dumps([{
        "hosts": "localhost", "gather_facts": False,
        "tasks": [
            {"ansible.builtin.setup": {}, "register": "full"},
            {"ansible.builtin.setup": {"gather_subset": subsets}, "register": "narrow"},
            {
                "ansible.builtin.assert": {
                    "that": [
                        "item in narrow.ansible_facts",
                        "narrow.ansible_facts[item] == full.ansible_facts[item]",
                    ],
                    "quiet": True,
                },
                "loop": required,
            },
            {
                "ansible.builtin.assert": {
                    "that": [
                        "('ansible_eth0' in narrow.ansible_facts) == ('ansible_eth0' in full.ansible_facts)",
                        "narrow.ansible_facts.ansible_eth0 | default({}) == full.ansible_facts.ansible_eth0 | default({})",
                    ],
                    "quiet": True,
                },
            },
        ],
    }]))
    env = dict(os.environ, HOME=str(tmp_path), ANSIBLE_REMOTE_TEMP=str(tmp_path / "remote"))
    subprocess.run([executable, "-i", "localhost,", "-c", "local", str(playbook)],
                   cwd=tmp_path, env=env, check=True, timeout=45)


def test_metadata_only_probes_do_not_calculate_unused_properties():
    optimized = {
        "ocpp_eth0", "ocpp_csms_release_directory", "ocpp_csms_tls_config_stat",
        "ocpp_csms_current_state", "ocpp_discover_lifecycle_file",
        "ocpp_discover_dhcp_installed",
    }
    integrity = {"mcp_entry", "ocpp_csms_candidate_service_state", "ocpp_csms_live_service_state"}
    observed = {}
    for source in ANSIBLE.rglob("*.yml"):
        tasks = read_yaml(source)
        if not isinstance(tasks, list) or not all(isinstance(task, dict) for task in tasks):
            continue
        for task in walk_tasks(tasks):
            for descendant in walk_tasks(task.get("tasks", [])):
                if action(descendant, "stat"):
                    observed[descendant.get("register")] = action(descendant, "stat")
            if action(task, "stat"):
                observed[task.get("register")] = action(task, "stat")
    for register in optimized:
        assert all(observed[register][key] is False
                   for key in ("get_checksum", "get_mime", "get_attributes"))
    for register in integrity:
        assert observed[register]["checksum_algorithm"] == "sha256"
        assert observed[register].get("get_checksum", True) is True


def test_combined_stable_command_probe_resolves_both_and_rejects_missing(tmp_path):
    tasks = read_yaml(ROLE / "main.yml")
    probe = one_task(tasks, lambda task: task.get("register") == "ocpp_csms_command_targets")
    assert argv(probe)[:3] == ["readlink", "-e", "--"]
    verify = one_task(tasks, lambda task: task.get("name") == "Assert stable OCPP CSMS command target")
    assert "ocpp_csms_command_targets.stdout_lines | length == 2" in action(verify, "assert")["that"]
    assert "ocpp_csms_command_targets.stdout_lines[0] == ocpp_csms_command_targets.stdout_lines[1]" in action(verify, "assert")["that"]

    installed = tmp_path / "installed"
    installed.touch()
    active = tmp_path / "active"
    stable = tmp_path / "stable"
    active.symlink_to(installed)
    stable.symlink_to(active)
    args = argv(probe)[:3] + [str(stable), str(active)]
    result = subprocess.run(args, capture_output=True, text=True, check=True)
    assert result.stdout.splitlines() == [str(installed.resolve())] * 2
    stable.unlink()
    other = tmp_path / "other"
    other.touch()
    stable.symlink_to(other)
    wrong = subprocess.run(args, capture_output=True, text=True, check=True)
    assert len(wrong.stdout.splitlines()) == 2
    assert wrong.stdout.splitlines()[0] != wrong.stdout.splitlines()[1]
    installed.unlink()
    assert subprocess.run(args, capture_output=True).returncode != 0
