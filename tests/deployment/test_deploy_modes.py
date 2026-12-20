"""Exercise the real deploy shell with a disposable owner lock and fake Ansible."""
from pathlib import Path
import subprocess

import pytest


ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def dispatch(owner_lock_env, tmp_path):
    # Never let a parser regression enter Ansible or touch this runner's host.
    receipt = tmp_path / "argv"
    fake = owner_lock_env.binaries / "ansible-playbook"
    fake.write_text('#!/bin/sh\nprintf "%s\\n" "$@" > "$DISPATCH_RECEIPT"\n')
    fake.chmod(0o755)
    env = dict(owner_lock_env.env, DISPATCH_RECEIPT=str(receipt))

    def run(*args):
        result = subprocess.run(
            ["sh", str(ROOT / "deploy.sh"), *args],
            cwd=ROOT, env=env, capture_output=True, text=True, timeout=10,
        )
        return result, receipt.read_text().splitlines() if receipt.exists() else []
    return run


@pytest.mark.parametrize("option", [
    ("--diagnostics-port", "443"),
    ("--diagnostics-port=443",),
    ("--diagnostics-port=65535",),
])
def test_diagnostics_port_dispatch(dispatch, option):
    result, argv = dispatch("--diagnostics", *option)
    assert result.returncode == 0, result.stderr
    assert argv[0].endswith("/private-diagnostics.yml")
    assert argv[-2:] == ["-e", f"diag_requested_port={option[-1].split('=')[-1]}"]


@pytest.mark.parametrize("args", [
    ("--diagnostics", "--diagnostics-port="),
    ("--diagnostics", "--diagnostics-port", ""),
    ("--diagnostics", "--diagnostics-port=442"),
    ("--diagnostics", "--diagnostics-port=65536"),
    ("--diagnostics", "--diagnostics-port=invalid"),
    ("--diagnostics", "--diagnostics-port=443", "--diagnostics-port=444"),
    ("--diagnostics-port=443",),
    ("--expose", "example.test", "--stage-only"),
    ("--stage-only", "--expose=example.test"),
    ("--dev",),
    ("--stage-only", "--dev"),
    ("--expose", "example.test", "--dev"),
])
def test_incompatible_or_invalid_deploy_modes_do_not_dispatch(dispatch, args):
    result, argv = dispatch(*args)
    assert result.returncode == 2, result.stderr
    assert argv == []


def test_valid_explicit_exposure_dispatches_only_exposure_playbook(dispatch):
    result, argv = dispatch("--expose", "example.test", "--no-certbot")
    assert result.returncode == 0, result.stderr
    assert argv[0].endswith("/expose.yml")
    assert "ocpp_csms_expose=example.test" in argv
    assert "ocpp_csms_no_certbot=true" in argv


def test_stage_only_remains_available_without_development_mode(dispatch):
    result, argv = dispatch("--stage-only", "--no-private-diag-probe")
    assert result.returncode == 0, result.stderr
    assert argv[0].endswith("/install.yml")
    assert "ocpp_csms_stage_only=true" in argv
    assert "ocpp_csms_private_diag_probe=false" in argv
