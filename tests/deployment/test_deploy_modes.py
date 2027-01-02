"""Exercise the real deploy shell with a disposable owner lock and fake Ansible."""
import fcntl
import json
from pathlib import Path
import shutil
import subprocess
import sys
from types import SimpleNamespace

import pytest


ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def dispatch(owner_lock_env, tmp_path, copy_dispatcher):
    # No real Ansible or service mutation, even on a parser regression.
    receipt = tmp_path / "argv.jsonl"
    fake = owner_lock_env.binaries / "ansible-playbook"
    fake.write_text(
        f"#!{sys.executable}\n"
        "import fcntl, json, os, pathlib, signal, sys\n"
        "assert os.fstat(9).st_ino == os.stat(os.environ['TEST_OWNER_LOCK']).st_ino\n"
        "with open(os.environ['TEST_OWNER_LOCK']) as stream:\n"
        "    try:\n"
        "        fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)\n"
        "    except BlockingIOError:\n"
        "        pass\n"
        "    else:\n"
        "        sys.exit(88)\n"
        "receipt = pathlib.Path(os.environ['DISPATCH_RECEIPT'])\n"
        "index = len(receipt.read_text().splitlines()) if receipt.exists() else 0\n"
        "with receipt.open('a') as stream:\n"
        "    stream.write(json.dumps(sys.argv[1:]) + '\\n')\n"
        "if 'ANSIBLER_TIMING_RECEIPT' in os.environ:\n"
        "    handoff = os.environ['DISPATCH_HANDOFF']\n"
        "    value = int(handoff) if handoff.isdigit() and len(handoff) < 15 else None\n"
        "    pathlib.Path(os.environ['ANSIBLER_TIMING_RECEIPT']).write_text(json.dumps(dict(schema='ansibler/timing/v1', phase_task_ms=dict(pre_cut=1, cut=2, post_cut=3, unclassified=0), critical_ms=value, critical_status='verified' if value is not None else 'not_applicable' if not handoff else 'unverified', verified_windows=int(value is not None))))\n"
        "if os.environ['DISPATCH_SIGNAL'] == '1':\n"
        "    os.kill(os.getppid(), signal.SIGTERM)\n"
        "statuses = json.loads(os.environ['DISPATCH_STATUSES'])\n"
        "sys.exit(statuses[index] if index < len(statuses) else 89)\n"
    )
    fake.chmod(0o755)

    # Exercise ordinary-install recovery in a fake host filesystem. Only
    # literal /etc paths in the test copy are relocated; production has no
    # test hook or environment override for exposure ownership.
    host = tmp_path / "host"
    copied = copy_dispatcher(host, relocate_etc=True)
    original_paths = copy_dispatcher(tmp_path / "dispatcher")

    # A minimal PATH for testing that pruning is independent of Ansible.
    minimal = tmp_path / "prune-bin"
    minimal.mkdir()
    for name in ("dirname", "flock", "mktemp", "rm"):
        (minimal / name).symlink_to(shutil.which(name))
    for name in ("id", "python3"):
        (minimal / name).symlink_to(owner_lock_env.binaries / name)
    prune = host / "scripts/release_prune.py"
    prune.parent.mkdir()
    prune.write_text(
        "import json, os, sys\n"
        "assert os.fstat(9).st_ino == os.stat(os.environ['TEST_OWNER_LOCK']).st_ino\n"
        "print(json.dumps(sys.argv[1:]))\n"
    )

    def run(*args, statuses=(0,), handoff="", signal_parent=False, isolated=False,
            without_ansible=False):
        receipt.unlink(missing_ok=True)
        env = dict(owner_lock_env.env, DISPATCH_RECEIPT=str(receipt),
                   DISPATCH_STATUSES=json.dumps(statuses), DISPATCH_HANDOFF=handoff,
                   DISPATCH_SIGNAL="1" if signal_parent else "0")
        if without_ansible:
            env["PATH"] = str(minimal)
        result = subprocess.run(
            ["/bin/sh", str(copied if isolated else original_paths), *args],
            cwd=ROOT, env=env, capture_output=True, text=True, timeout=10,
        )
        calls = [json.loads(line) for line in receipt.read_text().splitlines()] if receipt.exists() else []
        return result, calls

    return SimpleNamespace(run=run, host=host, lock=owner_lock_env.lock)


def playbook(call):
    assert call[1:5] == ["-i", "localhost,", "-c", "local"]
    return Path(call[0]).name


def persist_exposure(host, hostname):
    record = host / "etc/ocpp-csms/exposure.toml"
    record.parent.mkdir(parents=True, exist_ok=True)
    record.write_text(f'hostname = "{hostname}"\n')


def legacy_site(host, hostname, *, managed=True):
    target = host / "etc/nginx/sites-available" / hostname
    enabled = host / "etc/nginx/sites-enabled" / hostname
    cert = host / "etc/letsencrypt/live" / hostname / "fullchain.pem"
    for path in (target, enabled, cert):
        path.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        "# No plaintext OCPP: ACME challenge only.\n"
        f"server_name {hostname};\n"
        "root /var/www/ocpp-csms-acme;\n"
        "proxy_set_header Sec-WebSocket-Protocol $http_sec_websocket_protocol;\n"
        "proxy_pass http://127.0.0.1:9000;\n"
    )
    if managed:
        enabled.symlink_to(target)
    else:
        enabled.write_text(target.read_text())
    cert.touch()


@pytest.mark.parametrize("option", [
    ("--diagnostics-port", "443"),
    ("--diagnostics-port=443",),
    ("--diagnostics-port=65535",),
])
def test_diagnostics_port_dispatch(dispatch, option):
    result, calls = dispatch.run("--diagnostics", *option)
    assert result.returncode == 0, result.stderr
    assert len(calls) == 1
    assert playbook(calls[0]) == "private-diagnostics.yml"
    assert calls[0][5:] == ["-e", f"diag_requested_port={option[-1].split('=')[-1]}"]


def test_diagnostics_without_override_dispatches_only_private_playbook(dispatch):
    result, calls = dispatch.run("--diagnostics")
    assert result.returncode == 0, result.stderr
    assert [playbook(call) for call in calls] == ["private-diagnostics.yml"]
    assert calls[0][5:] == []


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
    ("--expose=",),
    ("--expose", ""),
    ("--expose", "localhost"),
    ("--expose", "invalid..test"),
    ("--email=",),
    ("--email", "operator@example.test"),
    ("--no-certbot",),
    ("--diagnostics", "--stage-only"),
    ("--stage-only", "--diagnostics"),
    ("--uninstall", "--diagnostics"),
    ("--uninstall", "--expose=example.test"),
    ("--uninstall", "--no-private-diag-probe"),
    ("--uninstall", "--", "-e", "anything=true"),
    ("--diagnostics", "--", "-e", "anything=true"),
    ("--diagnostics", "--no-private-diag-probe"),
    ("--prune", "--apply", "--dry-run"),
    ("--prune", "--json", "--json"),
    ("--mcp-read-only", "gway-001", "1" * 40, "2" * 64, ""),
])
def test_incompatible_or_invalid_deploy_modes_do_not_dispatch(dispatch, args):
    result, calls = dispatch.run(*args)
    assert result.returncode == 2, result.stderr
    assert calls == []
    assert not dispatch.lock.exists(), "invalid CLI must not prepare the owner lock"
    assert result.stderr


def test_valid_explicit_exposure_dispatches_only_exposure_playbook(dispatch):
    persist_exposure(dispatch.host, "invalid..test")
    result, calls = dispatch.run("--expose", "example.test", "--no-certbot",
                                 "--email=operator@example.test", isolated=True)
    assert result.returncode == 0, result.stderr
    assert [playbook(call) for call in calls] == ["expose.yml"]
    assert calls[0][5:] == ["-e", "ocpp_csms_no_certbot=true", "-e",
                            "ocpp_csms_certbot_email=operator@example.test", "-e",
                            "ocpp_csms_expose=example.test"]


def test_stage_only_remains_available_without_development_mode(dispatch):
    persist_exposure(dispatch.host, "invalid..test")
    tail = ["-e", '{"x":"value with spaces *"}', "--tags", "one,two", ""]
    result, calls = dispatch.run("--stage-only", "--no-private-diag-probe", "--",
                                 *tail, isolated=True)
    assert result.returncode == 0, result.stderr
    assert [playbook(call) for call in calls] == ["install.yml"]
    assert calls[0][5:] == ["-e", "ocpp_csms_private_diag_probe=false",
                            "-e", "ocpp_csms_stage_only=true", *tail]


def test_uninstall_dispatches_only_uninstall_playbook(dispatch):
    result, calls = dispatch.run("--uninstall")
    assert result.returncode == 0, result.stderr
    assert [playbook(call) for call in calls] == ["uninstall.yml"]
    assert calls[0][5:] == []


def test_plain_install_without_exposure_preserves_arguments(dispatch):
    legacy_site(dispatch.host, "unowned.example.test", managed=False)
    tail = ["automation.ini", "-e", "literal value ?*"]
    result, calls = dispatch.run("--no-private-diag-probe", *tail, isolated=True)
    assert result.returncode == 0, result.stderr
    assert [playbook(call) for call in calls] == ["install.yml"]
    assert calls[0][5:] == ["-e", "ocpp_csms_private_diag_probe=false", *tail]
    assert "Reusing existing public exposure" not in result.stdout


@pytest.mark.parametrize("recorded", [True, False])
def test_install_refreshes_managed_exposure_only_after_success(dispatch, recorded):
    legacy_site(dispatch.host, "legacy.example.test")
    hostname = "persisted.example.test" if recorded else "legacy.example.test"
    if recorded:
        persist_exposure(dispatch.host, hostname)
    tail = ["-e", '{"example": "preserved * value"}']
    result, calls = dispatch.run("--no-private-diag-probe", "--", *tail,
                                 statuses=(0, 0), handoff="13874", isolated=True)
    assert result.returncode == 0, result.stderr
    if not recorded:
        assert [playbook(call) for call in calls] == ["install.yml"]
        assert "Reusing existing public exposure" not in result.stdout
        return
    assert [playbook(call) for call in calls] == ["install.yml"]
    assert calls[0][5:] == ["-e", f"ocpp_csms_recovered_expose={hostname}",
                            "-e", "ocpp_csms_private_diag_probe=false", *tail]
    total = json.loads(next(line.removeprefix("ANSIBLER_TOTAL ") for line in result.stdout.splitlines()
                            if line.startswith("ANSIBLER_TOTAL ")))
    assert total["critical_ms"] == 13874


def test_invalid_record_refuses_install_before_dispatch(dispatch):
    legacy_site(dispatch.host, "legacy.example.test")
    persist_exposure(dispatch.host, "invalid..test")
    result, calls = dispatch.run(isolated=True)
    assert result.returncode == 2, result.stderr
    assert calls == []
    assert "exposure" in result.stderr


@pytest.mark.parametrize("handoff,expected", [
    ("", "not_applicable"),
    ("malformed", "unverified"),
    ("9999999999999999999999", "unverified"),
    ("0008", "verified"),
])
def test_failed_install_preserves_exit_code_and_never_refreshes(dispatch, handoff, expected):
    persist_exposure(dispatch.host, "example.test")
    result, calls = dispatch.run(statuses=(7,), handoff=handoff, isolated=True)
    assert result.returncode == 7, result.stderr
    assert [playbook(call) for call in calls] == ["install.yml"]
    assert json.loads(next(line.removeprefix("ANSIBLER_TOTAL ") for line in result.stdout.splitlines() if line.startswith("ANSIBLER_TOTAL ")))["critical_status"] == expected


def test_persisted_exposure_failure_preserves_playbook_exit(dispatch):
    persist_exposure(dispatch.host, "example.test")
    result, calls = dispatch.run(statuses=(7,), isolated=True)
    assert result.returncode == 7
    assert [playbook(call) for call in calls] == ["install.yml"]
    assert calls[0][5:] == ["-e", "ocpp_csms_recovered_expose=example.test"]


def test_signal_during_install_does_not_refresh_exposure(dispatch):
    persist_exposure(dispatch.host, "example.test")
    result, calls = dispatch.run(signal_parent=True, isolated=True)
    assert result.returncode == 143, result.stderr
    assert [playbook(call) for call in calls] == ["install.yml"]


@pytest.mark.parametrize("args", [
    (), ("--stage-only",), ("--expose", "example.test"), ("--diagnostics",),
    ("--uninstall",), ("--prune", "--dry-run"),
    ("--mcp-read-only", "gway-001", "1" * 40, "2" * 64),
])
def test_all_modes_respect_held_owner_lock(dispatch, args):
    dispatch.lock.parent.mkdir(parents=True)
    dispatch.lock.touch(mode=0o600)
    with dispatch.lock.open("r+") as stream:
        fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        result, calls = dispatch.run(*args)
    assert result.returncode == 3, result.stderr
    assert calls == []
    assert "holds the owner lock" in result.stderr


@pytest.mark.parametrize("options,expected", [
    ((), ["--dry-run"]),
    (("--json",), ["--dry-run", "--json"]),
    (("--apply", "--json"), ["--apply", "--json"]),
])
def test_prune_bypasses_ansible_and_inherits_canonical_lock(dispatch, options, expected):
    result, calls = dispatch.run("--prune", *options, isolated=True, without_ansible=True)
    assert result.returncode == 0, result.stderr
    assert calls == []
    argv = json.loads(result.stdout)
    assert argv[:3] == ["--owner", "csms", "--root"]
    assert argv[3] == str(dispatch.lock.parents[3] / ".local/share/ocpp-csms")
    assert argv[4:6] == ["--cli", "/usr/local/bin/ocpp-csms"]
    assert argv[6:] == expected


def test_install_requires_ansible_but_invalid_args_do_not(dispatch):
    result, calls = dispatch.run("--stage-only", without_ansible=True)
    assert result.returncode == 1
    assert "No compatible installed Ansible controller" in result.stderr
    assert calls == []
    result, calls = dispatch.run("--expose=", without_ansible=True)
    assert result.returncode == 2
    assert calls == []


@pytest.mark.parametrize("status,receipt,verified", [(0, "", None), (7, "0008", 8), (2, "bad", None)])
def test_monotonic_total_preserves_playbook_result(dispatch, status, receipt, verified):
    result, _ = dispatch.run(statuses=(status,), handoff=receipt, isolated=True)
    assert result.returncode == status
    line, = [s for s in result.stdout.splitlines() if s.startswith("ANSIBLER_TOTAL ")]
    total = json.loads(line.split(" ", 1)[1])
    assert total["schema"] == "ansibler/timing/v1"
    assert total["elapsed_ms"] >= 0
    assert total["critical_ms"] == verified
    assert total["exit_code"] == status
