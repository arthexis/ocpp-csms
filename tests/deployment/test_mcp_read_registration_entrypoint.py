"""Exercise the real shell entry point without invoking Ansible or a writer."""

import json
from pathlib import Path
import subprocess

import pytest


REVISION = "1" * 40
DIGEST = "2" * 64


@pytest.fixture
def run_deploy(owner_lock_env, tmp_path, copy_dispatcher):
    deploy = copy_dispatcher(tmp_path / "dispatcher")
    fake_ansible = owner_lock_env.binaries / "ansible-playbook"
    fake_ansible.write_text(
        "#!/bin/sh\n"
        'if flock -n "$TEST_OWNER_LOCK" true; then exit 88; fi\n'
        "printf '%s\\n' \"$@\"\n"
    )
    fake_ansible.chmod(0o755)

    def invoke(*args):
        return subprocess.run(
            ["sh", str(deploy), "--mcp-read-only", *args], env=owner_lock_env.env,
            capture_output=True, text=True, check=False, timeout=10,
        )

    return invoke


def test_plan_is_repeatable_and_uses_only_standalone_playbook(run_deploy):
    argv = ("gway-002", REVISION, DIGEST)
    first, second = (run_deploy(*argv) for _ in range(2))
    assert first.returncode == second.returncode == 0
    assert first.stdout == second.stdout
    lines = first.stdout.splitlines()
    assert Path(lines[0]).name == "mcp-read-registration.yml"
    assert lines[1:6] == ["-i", "localhost,", "-c", "local", "-e"]
    assert json.loads(lines[6]) == {
        "mcp_node": "gway-002", "mcp_revision": REVISION,
        "mcp_provider_sha256": DIGEST, "mcp_apply": False,
    }


def test_apply_requires_exact_explicit_flag(run_deploy):
    res = run_deploy("gway-005", REVISION, DIGEST, "--apply")
    assert res.returncode == 0
    assert json.loads(res.stdout.splitlines()[-1])["mcp_apply"] is True


@pytest.mark.parametrize("args", [
    ("../../gway-002", REVISION, DIGEST),
    ("gway-002", REVISION[:12], DIGEST),
    ("gway-002", REVISION, DIGEST[:-1] + ";"),
    ("gway-002", REVISION, DIGEST, "--execute"),
    ("gway-002", REVISION, DIGEST, "--apply", "--stage-only"),
])
def test_rejects_inexact_inputs_without_entering_ansible(run_deploy, args):
    result = run_deploy(*args)
    assert result.returncode == 2
    assert not result.stdout
