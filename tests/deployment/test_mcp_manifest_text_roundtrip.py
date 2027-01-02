"""Native Ansible must transport stored JSON as text, not a Python repr."""
import base64
import json
import os
import shutil
import subprocess
import sys

import pytest

from tests.ansible_contract import action, read_yaml, walk_tasks
from tests.support import REPO_ROOT


@pytest.mark.parametrize("raw", [
    b'{ "source_id": "fixture", "argv": ["example"] }\n',
    b'{not valid JSON}\n',
])
def test_previous_manifest_text_roundtrip(tmp_path, raw):
    ansible = shutil.which("ansible-playbook")
    if ansible is None:
        pytest.skip("Debian CSMS CI provides native Ansible 2.14.18")

    # Inert fixture, never invoke a provider or change a real manifest.
    path = tmp_path / "restored.json"
    roles = REPO_ROOT / "ansible/roles/ocpp_csms/tasks"
    inputs = []
    copies = []
    for source in ("mcp_prepare.yml", "cutover.yml"):
        for task in walk_tasks(read_yaml(roles / source)):
            stdin = action(task, "command").get("stdin", "")
            content = action(task, "copy").get("content", "")
            if "ocpp_csms_mcp_previous.content" in stdin:
                inputs.append(stdin)
            if "ocpp_csms_mcp_previous.content" in content:
                copies.append(content)
    assert len(inputs) == 3
    assert len(copies) == 1

    tasks = [
        {
            "name": "Roundtrip exact prior manifest text to inert reader",
            "ansible.builtin.command": {
                "argv": [
                    sys.executable, "-c",
                    "import base64,sys; print(base64.b64encode(sys.stdin.buffer.read()).decode())",
                ],
                "stdin": expression,
                "stdin_add_newline": False,
            },
            "register": "observed",
            "changed_when": False,
            "failed_when": "observed.stdout != ocpp_csms_mcp_previous.content",
        }
        for expression in inputs
    ]
    tasks.append({
        "name": "Copy exact previous text to temporary destination",
        "ansible.builtin.copy": {"content": copies[0], "dest": str(path), "mode": "0600"},
    })
    playbook = tmp_path / "roundtrip.yml"
    playbook.write_text(json.dumps([{
        "hosts": "localhost",
        "gather_facts": False,
        "vars": {
            "ansible_python_interpreter": sys.executable,
            "ocpp_csms_mcp_previous": {"content": base64.b64encode(raw).decode()},
            "ocpp_csms_mcp_existing": {"stat": {"exists": True}},
        },
        "tasks": tasks,
    }]))
    env = dict(os.environ, HOME=str(tmp_path), ANSIBLE_REMOTE_TEMP=str(tmp_path / "remote"))
    subprocess.run(
        [ansible, "-i", "localhost,", "-c", "local", str(playbook)],
        cwd=tmp_path, env=env, check=True, timeout=40,
    )
    assert path.read_bytes() == raw
