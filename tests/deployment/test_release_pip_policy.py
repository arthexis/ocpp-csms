"""Exercise the target-side pip environment without connecting to an index."""
import json
import os
import shutil
import subprocess
import sys

import pytest

from tests.ansible_contract import action, argv, read_yaml
from tests.support import REPO_ROOT


ROLE = REPO_ROOT / "ansible/roles/ocpp_csms"
ENV = "{{ ocpp_csms_release_pip_environment }}"


def test_only_release_package_operations_get_the_index_policy():
    tasks = read_yaml(ROLE / "tasks/release_build.yml")
    package_tasks = [t for t in tasks if action(t, "pip") or "pip" in argv(t)]
    assert len(package_tasks) == 3
    assert [t for t in tasks if t.get("environment") == ENV] == package_tasks
    assert all("timeout" not in action(t, "pip") for t in package_tasks)
    defaults = read_yaml(ROLE / "defaults/main.yml")
    assert defaults["ocpp_csms_arm64_pypi_only"] is True


def test_arm64_index_isolation_with_real_ansible_and_pip(tmp_path):
    ansible = shutil.which("ansible-playbook")
    if not ansible:
        pytest.skip("Debian CSMS CI supplies Ansible 2.14")
    cfg = tmp_path / "pip.conf"
    original = "[global]\nextra-index-url = https://piwheels.invalid/simple\n"
    cfg.write_text(original)
    defaults = read_yaml(ROLE / "defaults/main.yml")
    tasks = []
    for arch, enabled, isolated in [
        ("aarch64", True, True), ("arm64", True, True),
        ("x86_64", True, False), ("aarch64", "false", False),
    ]:
        # pip config list observes both the file and the inherited environment.
        # All hosts are synthetic. No packages are installed or downloaded.
        tasks.append({
            "name": f"Check {arch} policy {enabled}",
            "vars": {"ansible_facts": {"architecture": arch},
                     "ocpp_csms_arm64_pypi_only": enabled},
            "environment": ENV,
            "ansible.builtin.command": {"argv": [
                sys.executable, "-m", "pip", "config", "list",
            ]},
            "register": "config",
            "changed_when": False,
            "failed_when": "config.rc != 0 or " + (
                "'https://pypi.org/simple' not in config.stdout or '.invalid' in config.stdout"
                if isolated else
                "'piwheels.invalid' not in config.stdout or 'mirror.invalid' not in config.stdout"
            ),
        })
    play = tmp_path / "policy.yml"
    play.write_text(json.dumps([{
        "hosts": "all", "gather_facts": False,
        "vars": {"ansible_python_interpreter": sys.executable,
                 "ocpp_csms_release_pip_environment": defaults["ocpp_csms_release_pip_environment"]},
        "tasks": tasks,
    }]))
    env = {k: v for k, v in os.environ.items() if not k.startswith("PIP_")}
    env.update(PIP_CONFIG_FILE=str(cfg), PIP_INDEX_URL="https://mirror.invalid/simple",
               PIP_EXTRA_INDEX_URL="https://extra.invalid/simple")
    subprocess.run([ansible, "-i", "localhost,", "-c", "local", str(play)],
                   cwd=tmp_path, env=env, check=True)
    assert cfg.read_text() == original
