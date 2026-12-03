"""Exercise the real shell entry point without invoking Ansible or a writer."""

import json
import os
from pathlib import Path
import subprocess

import pytest


DEPLOY = Path(__file__).resolve().parents[2] / "deploy.sh"
REVISION = "1" * 40
DIGEST = "2" * 64


@pytest.fixture
def run_deploy(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    binaries = tmp_path / "bin"
    binaries.mkdir()
    fake_id = binaries / "id"
    fake_id.write_text("#!/bin/sh\nprintf '%s\\n' 1000\n")
    fake_id.chmod(0o755)
    fake_ansible = binaries / "ansible-playbook"
    fake_ansible.write_text(
        "#!/bin/sh\n"
        'if flock -n "$HOME/.local/state/ocpp-csms/deploy.lock" true; then exit 88; fi\n'
        "printf '%s\\n' \"$@\"\n"
    )
    fake_ansible.chmod(0o755)
    env = dict(os.environ, HOME=str(home), PATH=str(binaries) + ":" + os.environ["PATH"])

    def invoke(*args):
        return subprocess.run(
            ["sh", str(DEPLOY), "--mcp-read-only", *args], env=env,
            capture_output=True, text=True, check=False,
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
