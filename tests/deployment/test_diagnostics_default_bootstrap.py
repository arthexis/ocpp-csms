"""Default CSMS diagnostics bootstrap and offline-private invariants."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from tests.ansible_contract import action, argv, conditions, one_task, read_yaml, role, task_file
from tests.support import REPO_ROOT

import pytest

ROOT = REPO_ROOT


def _auto_helper(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    path = ROOT / "scripts/private_diagnostics_auto.py"
    spec = importlib.util.spec_from_file_location("diag_auto_test", path)
    module = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(module)
    return module


def _install_tasks():
    return read_yaml(ROOT / "ansible/playbooks/install.yml")[0]["tasks"]


def test_regular_deploy_provisions_unix_receiver_without_public_exposure():
    install = _install_tasks()
    base = read_yaml(ROOT / "ansible/roles/ocpp_diagnostics_receiver/tasks/main.yml")
    field = read_yaml(ROOT / "ansible/tasks/private-diagnostics.yml")
    public = read_yaml(ROOT / "ansible/playbooks/expose.yml")[0]["tasks"]
    private = read_yaml(ROOT / "ansible/playbooks/private-diagnostics.yml")[0]["tasks"]
    receiver = one_task(install, lambda t: role(t, "ocpp_diagnostics_receiver"))
    assert conditions(receiver) == ["not (ocpp_csms_stage_only | default(false) | bool)"]
    assert any(role(t, "ocpp_diagnostics_receiver") for t in field)
    probe = one_task(install, lambda t: t.get("register") == "ocpp_private_diag_ready")
    assert "private_diagnostics_auto.py" in argv(probe)[1]
    assert probe["failed_when"] is False and "ocpp_eth0.stat.exists" in conditions(probe)
    configure = one_task(install, lambda t: action(t, "include_tasks").get("file") ==
                         "../tasks/private-diagnostics.yml")
    assert "ocpp_private_diag_ready.rc | default(1) == 0" in conditions(configure)
    apt = one_task(install, lambda t: "ansible.builtin.apt" in t)
    assert "nginx" in action(apt, "apt")["name"] and "openssl" in action(apt, "apt")["name"]
    assert any(t.get("register") == "ocpp_nginx_preinstalled" for t in install)
    socket = one_task(base, lambda t: action(t, "copy").get("dest", "").endswith("ocpp-csms-diagnose.socket"))
    assert "ListenStream=/run/ocpp-csms-diagnose.sock" in action(socket, "copy")["content"]
    assert "listen " not in str(base)
    refresh = one_task(install, lambda t: role(t, "ocpp_expose"))
    assert conditions(refresh) == [
        "not (ocpp_csms_stage_only | default(false) | bool)",
        "ocpp_csms_recovered_expose | default('') | length > 0",
    ]
    assert read_yaml(ROOT / "ansible/playbooks/install.yml")[0]["vars"]["ocpp_csms_expose"] == (
        "{{ ocpp_csms_recovered_expose | default('') }}"
    )
    assert install.index(refresh) > install.index(receiver)
    assert any(role(t, "ocpp_expose") for t in public)
    assert any(role(t, "ocpp_diagnostics_receiver")
               for t in read_yaml(ROOT / "ansible/roles/ocpp_expose/tasks/main.yml"))
    assert any(task_file(t, "../tasks/private-diagnostics.yml") for t in private)


@pytest.mark.parametrize("neighbor_rows,expected", [
    ([{"dst": "192.168.129.191", "lladdr": "aa:bb:cc:dd:ee:ff", "state": ["REACHABLE"]}],
     "192.168.129.191"),
    ([{"dst": "192.168.129.191", "lladdr": "aa:bb:cc:dd:ee:ff", "state": "STALE"}],
     "192.168.129.191"),
])
def test_unique_field_neighbor(monkeypatch, neighbor_rows, expected):
    auto = _auto_helper(monkeypatch)
    def output(cmd, **kwargs):
        if "addr" in cmd:
            return json.dumps([{"addr_info": [{"family": "inet", "local": "192.168.129.10",
                                              "prefixlen": 16}]}])
        return json.dumps(neighbor_rows)
    monkeypatch.setattr(auto.subprocess, "check_output", output)
    assert auto.unique_eth0_peer() == expected


@pytest.mark.parametrize("neighbor_rows", [
    [],
    [{"dst": "192.168.129.191", "state": ["FAILED"], "lladdr": "aa:bb:cc:dd:ee:ff"}],
    [{"dst": "192.168.129.191", "state": ["INCOMPLETE"]}],
    [{"dst": "192.168.129.191", "state": ["REACHABLE"], "lladdr": "aa:bb:cc:dd:ee:ff"},
     {"dst": "192.168.129.182", "state": ["REACHABLE"], "lladdr": "ee:bb:cc:dd:ee:ff"}],
])
def test_offline_or_ambiguous_neighbor_never_autopublishes(monkeypatch, neighbor_rows):
    auto = _auto_helper(monkeypatch)
    def output(cmd, **kwargs):
        if "addr" in cmd:
            return json.dumps([{"addr_info": [{"family": "inet", "local": "192.168.129.10",
                                              "prefixlen": 16}]}])
        return json.dumps(neighbor_rows)
    monkeypatch.setattr(auto.subprocess, "check_output", output)
    with pytest.raises(ValueError, match="expected exactly one charger"):
        auto.unique_eth0_peer()


def test_private_and_public_ingress_stay_independent():
    public = (ROOT / "ansible/roles/ocpp_expose/templates/ocpp-csms-site.conf.j2").read_text()
    private = (ROOT / "ansible/templates/private-diagnostics-nginx.conf.j2").read_text()
    assert "ssl_certificate /etc/letsencrypt/live/" in public
    assert "proxy_pass http://127.0.0.1:{{ ocpp_expose_upstream_port }}" in public
    assert "proxy_pass http://unix:/run/ocpp-csms-diagnose.sock:" in public
    assert "listen {{ diag_ip }}:{{ diag_port_num }} ssl;" in private
    assert "allow {{ diag_charger_ip }};" in private
    assert "proxy_pass http://127.0.0.1:9000" not in private
    refresh = one_task(_install_tasks(), lambda t: role(t, "ocpp_expose"))
    assert "ocpp_csms_recovered_expose | default('') | length > 0" in conditions(refresh)



def test_explicit_no_probe_deploy_preserves_socket_without_getconfiguration():
    tasks = _install_tasks()
    receiver = one_task(tasks, lambda t: role(t, "ocpp_diagnostics_receiver"))
    assert not any("ocpp_csms_private_diag_probe" in condition for condition in conditions(receiver))
    guard = "ocpp_csms_private_diag_probe | default(true) | bool"
    probe = one_task(tasks, lambda t: t.get("register") == "ocpp_private_diag_ready")
    configure = one_task(tasks, lambda t: action(t, "include_tasks").get("file") ==
                         "../tasks/private-diagnostics.yml")
    deferred = one_task(tasks, lambda t: "ocpp_private_diag_ready.rc | default(1) != 0" in conditions(t))
    for task in (probe, configure, deferred):
        assert guard in conditions(task)
    assert any("not (" + guard + ")" in conditions(t) for t in tasks)


def test_no_probe_is_not_accepted_with_explicit_diagnostics(owner_lock_env):
    import subprocess
    result = subprocess.run(
        ["sh", str(ROOT / "deploy.sh"), "--diagnostics", "--no-private-diag-probe"],
        env=owner_lock_env.env, cwd=ROOT,
        capture_output=True, text=True, timeout=10,
    )
    assert result.returncode == 2
    assert "Use --diagnostics" in result.stderr

def test_shared_receiver_check_and_probe_boundaries():
    install = _install_tasks()
    private = read_yaml(ROOT / "ansible/tasks/private-diagnostics.yml")
    verify = read_yaml(ROOT / "ansible/roles/ocpp_diagnostics_receiver/tasks/verify.yml")
    bootstrap = one_task(install, lambda t: role(t, "ocpp_diagnostics_receiver", "verify"))
    assert bootstrap["vars"]["ocpp_diagnostics_receiver_verify_protocol"] is False
    protocol = one_task(verify, lambda t: argv(t)[:2] == ["/usr/bin/python3", "-c"])
    assert "ocpp_diagnostics_receiver_verify_protocol | default(true) | bool" in conditions(protocol)
    helper = one_task(private, lambda t: t.get("register") == "diag_target")
    assert "private_diagnostics_auto.py" in argv(helper)[1]
    assert '"ip", "-j", "neigh"' not in str(private)
    promotion = one_task(private, lambda t: "block" in t and "rescue" in t)
    assert any(role(t, "ocpp_diagnostics_receiver", "verify") for t in promotion["block"])
    publication = one_task(private, lambda t: action(t, "copy").get("dest", "").endswith("diagnostics-https.json"))
    assert private.index(promotion) < private.index(publication)


def test_receiver_acl_and_systemd_user_share_canonical_owner():
    tasks = read_yaml(ROOT / "ansible/roles/ocpp_diagnostics_receiver/tasks/main.yml")
    directory = one_task(tasks, lambda t: action(t, "file").get("path") == "/var/lib/ocpp-csms/diagnostics")
    assert action(directory, "file")["owner"] == "{{ ocpp_csms_service_user }}"
    acl = one_task(tasks, lambda t: argv(t)[:1] == ["setfacl"])
    assert "u:{{ ocpp_csms_service_user }}:rwx,d:u:{{ ocpp_csms_service_user }}:rwx" in argv(acl)[2]
    service = one_task(tasks, lambda t: action(t, "copy").get("dest", "").endswith("ocpp-csms-diagnose.service"))
    content = action(service, "copy")["content"]
    assert "User={{ ocpp_csms_service_user }}" in content
    assert "HOME={{ ocpp_csms_service_home }}" in content
    assert "ansible_user_id" not in str(tasks)
