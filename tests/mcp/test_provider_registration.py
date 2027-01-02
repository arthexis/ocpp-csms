"""Contract and lifecycle selection checks using an inert installed release."""
import base64
import hashlib
import json
import os
import subprocess
import sys

import pytest

from ocpp_csms.mcp_manifest import read_registration
from tests.ansible_contract import action, read_yaml, task_file
from tests.support import REPO_ROOT


def test_read_provider_declaration_matches_active_release(tmp_path):
    root = tmp_path / ".local/share/ocpp-csms"
    revision = "a" * 40
    release = root / "releases" / revision[:12]
    executable = release / "venv/bin/ocpp-csms-mcp"
    executable.parent.mkdir(parents=True)
    executable.write_bytes(b"installed fixture; never run")
    executable.chmod(0o755)
    current = root / "current"
    current.symlink_to(release)
    data = tmp_path / "ocpp-csms-data/schemas/1"
    data.mkdir(parents=True)
    result = read_registration(str(executable), revision, str(data))
    stable = str(current / "venv/bin/ocpp-csms-mcp")
    assert result["transport"] == {
        "type": "stdio", "executable": stable, "argv": [stable, "--data-dir", str(data)],
        "executable_sha256": hashlib.sha256(executable.read_bytes()).hexdigest(),
    }
    assert {tool["name"] for tool in result["tools"]} == {
        "charger_list", "charger_status", "connector_list", "transaction_list", "event_list",
    }
    assert all(tool["annotations"] == {"readOnlyHint": True, "destructiveHint": False}
               for tool in result["tools"])
    assert result["revision"] == revision
    # The pinned Remote parser is exercised in hosted CI, not deployed.
    if os.environ.get("GWAY_REMOTE_SOURCE"):
        code = ("import json,sys; from gway_remote.provider_manifest import validate; "
                "v=validate(sys.stdin.buffer.read()); "
                "assert v['read_count']==5 and v['execute_count']==0 and not v['registered']")
        subprocess.run([sys.executable, "-c", code], input=json.dumps(result).encode(),
                       env={**os.environ, "PYTHONPATH": os.environ["GWAY_REMOTE_SOURCE"]},
                       check=True, timeout=10)
        # Run the exact lifecycle from Remote's merged source on disposable
        # state. Substitute only local OS ownership/service observations, not
        # its parser, binding checks, publication, withdrawal or receipts.
        lifecycle = """
import json, sys
from pathlib import Path
from unittest.mock import patch
from gway_remote import provider_local_registration as r
home = Path(sys.argv[1])
registry = home / "registry"
registry.mkdir()
policy = home / "policy.json"
policy.write_text('{"enabled":true,"execute":false}')
raw = sys.stdin.buffer.read()
row = json.loads(raw)
exe = Path(row["transport"]["executable"]).resolve()
data = row["transport"]["argv"][2]
active = (home, 42, ("python", str(exe.with_name("ocpp-csms")), "--data-dir", data, "serve"))
with patch.object(r, "INSTALL_DIR", str(registry)), patch.object(r, "_POLICY", policy), \
     patch.object(r, "_active_service", return_value=active), patch.object(r, "_csms_home", return_value=home), \
     patch.object(r, "_trusted_directory"), patch.object(r.os, "geteuid", return_value=0), \
     patch.object(r, "_read_admin_json", side_effect=lambda path: json.loads(path.read_text())):
    assert r.register_local(raw, no_mutate=True)["changed"] is False
    result = r.register_local(raw)
    assert result["registered"] and result["changed"]
    original = (registry / "ocpp.json").read_bytes()
    assert not r.register_local(raw)["changed"]
    revision = row["revision"]
    assert r.unregister_local("ocpp", revision, no_mutate=True)["registered"]
    assert (registry / "ocpp.json").read_bytes() == original
    assert r.unregister_local("ocpp", revision)["changed"]
    assert not r.unregister_local("ocpp", revision)["changed"]
    assert not (registry / "ocpp.json").exists()
    # Same approved revision can be restored after failed handoff.
    assert r.register_local(raw)["registered"]
    assert (registry / "ocpp.json").read_bytes() == original
"""
        subprocess.run([sys.executable, "-c", lifecycle, str(tmp_path)],
                       input=json.dumps(result).encode(),
                       env={**os.environ, "PYTHONPATH": os.environ["GWAY_REMOTE_SOURCE"]},
                       check=True, timeout=10)
    alternate = tmp_path / "alternate/venv/bin"
    alternate.mkdir(parents=True)
    (alternate / "ocpp-csms-mcp").write_bytes(executable.read_bytes())
    current.unlink()
    current.symlink_to(alternate.parents[1])
    with pytest.raises(ValueError):
        read_registration(str(executable), revision, str(data))


def test_playbook_uses_native_provider_for_supported_read_only_lifecycle():
    roles = REPO_ROOT / "ansible/roles/ocpp_csms/tasks"
    prepare = read_yaml(roles / "mcp_prepare.yml")
    publish = read_yaml(roles / "mcp_publish.yml")
    withdraw = read_yaml(roles / "mcp_withdraw.yml")
    cutover = read_yaml(roles / "cutover.yml")
    assert any(task_file(t, "mcp_remote_backend.yml") for t in prepare)
    assert any(task_file(t, "mcp_withdraw.yml") for t in prepare)
    assert any(task_file(t, "mcp_withdraw.yml") for task in cutover for t in task.get("block", []))
    registration = next(t for t in publish if t.get("register") == "ocpp_csms_remote_registration")
    assert registration["become"] is True
    assert action(registration, "command")["argv"] == [
        "/usr/bin/python3", "-I", "-B", "/usr/local/bin/gway-remote", "provider", "register", "-", "-j"]
    assert registration["when"] == "ocpp_csms_mcp_native_read | bool"
    legacy = [t for t in publish if action(t, "copy")]
    assert len(legacy) == 1 and legacy[0]["when"] == "not (ocpp_csms_mcp_native_read | bool)"
    removal = next(t for t in withdraw if t.get("register") == "ocpp_csms_remote_withdrawal")
    assert removal["when"] == "ocpp_csms_mcp_native_withdraw | bool"
    assert "unregister" in action(removal, "command")["argv"]
    assert "ocpp_csms_mcp_previous" in str(action(removal, "command")["argv"])
    assert any("mcp_withdraw" in str(t) for t in read_yaml(REPO_ROOT / "ansible/playbooks/uninstall.yml")[0]["tasks"])


@pytest.mark.parametrize("available,execute,deployment,expected", [
    (True, False, False, True), (False, False, False, False),
    (True, True, False, False), (True, False, True, False),
])
def test_native_selection_with_actual_ansible(tmp_path, available, execute, deployment, expected):
    import shutil
    ansible = shutil.which("ansible-playbook")
    if not ansible:
        pytest.skip("native Ansible is exercised by Debian 12 CI")
    roles = REPO_ROOT / "ansible/roles/ocpp_csms/tasks"
    prepare = next(t for t in read_yaml(roles / "mcp_prepare.yml")
                   if "ocpp_csms_mcp_native_read" in action(t, "set_fact"))
    withdraw = read_yaml(roles / "mcp_withdraw.yml")[0]
    old = {"argv": ["fixture", "--data-dir", "fixture"]}
    if execute:
        old["argv"].append("--enable-execute")
    if deployment:
        old["deployment"] = {"legacy": True}
    valid = "true" if expected else "false"
    playbook = tmp_path / "selection.json"
    playbook.write_text(json.dumps([{"hosts": "localhost", "gather_facts": False,
        "vars": {"ocpp_csms_remote_provider_available": available,
                 "ocpp_csms_mcp_effective_enabled": True,
                 "ocpp_csms_mcp_effective_execute": execute,
                 "ocpp_csms_mcp_deployment_checkout": None,
                 "ocpp_csms_mcp_candidate": {"stdout": json.dumps(old)},
                 "ocpp_csms_mcp_existing": {"stat": {"exists": True}},
                 "ocpp_csms_mcp_previous": {"content": base64.b64encode(json.dumps(old).encode()).decode()}},
        "tasks": [prepare, withdraw, {"ansible.builtin.assert": {"that": [
            f"(ocpp_csms_mcp_native_read | bool) == {valid}",
            f"(ocpp_csms_mcp_native_withdraw | bool) == {valid}"]}}]}]))
    env = {**os.environ, "HOME": str(tmp_path), "ANSIBLE_REMOTE_TEMP": str(tmp_path / "remote")}
    subprocess.run([ansible, "-i", "localhost,", "-c", "local", str(playbook)],
                   env=env, cwd=tmp_path, check=True, timeout=30, capture_output=True)


@pytest.mark.parametrize("available", [True, False])
def test_first_install_does_not_require_previous_provider(tmp_path, available):
    import shutil
    ansible = shutil.which("ansible-playbook")
    if not ansible:
        pytest.skip("native Ansible is exercised by Debian 12 CI")
    role = REPO_ROOT / "ansible/roles/ocpp_csms/tasks"
    tasks = read_yaml(role / "mcp_withdraw.yml")
    # Execute the real withdrawal task list in a disposable directory, with
    # no prior registration or prior manifest payload. Neither backend runs.
    destination = tmp_path / "never-created-registry/ocpp.json"
    tasks.append({"ansible.builtin.assert": {
        "that": ["not (ocpp_csms_mcp_native_withdraw | bool)",
                 "ocpp_csms_remote_withdrawal is skipped"]}})
    playbook = tmp_path / "first-install.json"
    playbook.write_text(json.dumps([{
        "hosts": "localhost", "gather_facts": False, "vars": {
            "ocpp_csms_remote_provider_available": available,
            "ocpp_csms_mcp_existing": {"stat": {"exists": False}},
            "ocpp_csms_mcp_manifest_path": str(destination),
        }, "tasks": tasks,
    }]))
    env = {**os.environ, "HOME": str(tmp_path), "ANSIBLE_REMOTE_TEMP": str(tmp_path / "remote")}
    result = subprocess.run([ansible, "-i", "localhost,", "-c", "local", str(playbook)],
                            env=env, cwd=tmp_path, check=True, timeout=30, capture_output=True, text=True)
    assert "changed=0" in result.stdout
    assert not destination.parent.exists()
