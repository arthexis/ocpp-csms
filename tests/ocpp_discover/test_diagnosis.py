from types import SimpleNamespace

import pytest

from ocpp_discover import diagnosis, persistence
from ocpp_discover.routed_http_policy import RoutedHttpPolicy
from tests.ocpp_discover.helpers import make_receipt
from functools import partial


receipt = partial(make_receipt, interface="enp7s0", captured_at="test")


class FakeProcess:
    def __init__(self, lines):
        self.stdout = iter(lines)
        self.stderr = SimpleNamespace(read=lambda: "")
        self.returncode = None
        self.terminated = False

    def poll(self):
        return self.returncode

    def terminate(self):
        self.terminated = True
        self.returncode = -15

    def wait(self, timeout=None):
        return self.returncode

    def kill(self):
        self.returncode = -9


def test_inspection_reports_persistent_and_live_configuration(tmp_path, monkeypatch):
    expected = receipt()
    ruleset = tmp_path / "nftables.conf"
    ruleset.write_text(persistence.render_persistent_ruleset(expected))
    monkeypatch.setattr(diagnosis.redirect, "table_exists", lambda: True)
    assert diagnosis.inspect_configuration(expected, ruleset_path=ruleset) == (True, True)


def test_inspection_reports_configuration_mismatch_without_mutation(tmp_path, monkeypatch):
    ruleset = tmp_path / "nftables.conf"
    ruleset.write_text("# different\n")
    monkeypatch.setattr(diagnosis.redirect, "table_exists", lambda: False)
    assert diagnosis.inspect_configuration(receipt(), ruleset_path=ruleset) == (False, False)


def test_passive_observation_ignores_absence(monkeypatch):
    monkeypatch.setattr(diagnosis.discover, "capture_passive_tcp", lambda interface, seconds: "")
    assert diagnosis.observe_endpoint(receipt().interface, listen_port=receipt().listen_port, seconds=1) is None


def test_passive_observation_returns_positive_endpoint_contradiction(monkeypatch):
    observed = receipt(port=9999)
    monkeypatch.setattr(diagnosis.discover, "capture_passive_tcp", lambda interface, seconds: "capture")
    monkeypatch.setattr(diagnosis.discover, "_websocket_receipt", lambda *args, **kwargs: observed)
    assert diagnosis.adaptation_identity(diagnosis.observe_endpoint(receipt().interface, listen_port=receipt().listen_port, seconds=1)) != diagnosis.adaptation_identity(receipt())


def test_same_endpoint_is_not_a_contradiction(monkeypatch):
    expected = receipt()
    monkeypatch.setattr(diagnosis.discover, "capture_passive_tcp", lambda interface, seconds: "capture")
    monkeypatch.setattr(diagnosis.discover, "_websocket_receipt", lambda *args, **kwargs: expected)
    assert diagnosis.adaptation_identity(diagnosis.observe_endpoint(expected.interface, listen_port=expected.listen_port, seconds=1)) == diagnosis.adaptation_identity(expected)


def _run_observer(monkeypatch, lines, *, expected=None, policy=None):
    process = FakeProcess(lines)
    monkeypatch.setenv("OCPP_DISCOVER_ALLOW_LOCAL_8888", "1")
    commands = []
    monkeypatch.setattr(diagnosis.shutil, "which", lambda name: "/usr/bin/tcpdump")
    monkeypatch.setattr(diagnosis.discover, "host_addresses", lambda: {"192.168.129.1", "192.168.50.1", "172.16.5.1"})
    monkeypatch.setattr(diagnosis.subprocess, "Popen", lambda command, **kwargs: commands.append(command) or process)
    evidence = diagnosis.wait_for_discovery_evidence("enp7s0", expected=expected, routed_http_policy=policy)
    return evidence, commands[0], process


def test_passive_observer_uses_one_syn_as_immediate_evidence(monkeypatch):
    line = "12:00:00.000000 IP 172.16.5.40.50000 > 172.16.5.1.8080: Flags [S], seq 1\n"
    evidence, command, process = _run_observer(monkeypatch, [line], expected=receipt())
    assert command[-1] == "arp or (tcp[tcpflags] & (tcp-syn|tcp-ack) == tcp-syn)"
    assert evidence.kind == "expected"
    assert evidence.capture == line
    assert process.terminated


def test_first_contact_requires_repeated_matching_syn(monkeypatch):
    line = "12:00:00.000000 IP 192.168.50.20.50000 > 192.168.50.1.8888: Flags [S], seq 1\n"
    with pytest.raises(RuntimeError, match="passive_observer_stopped"):
        _run_observer(monkeypatch, [line])
    evidence, _, process = _run_observer(monkeypatch, [line, line])
    assert evidence.kind == "candidate"
    assert evidence.capture == line + line
    assert process.terminated


def test_passive_observer_classifies_syn_from_replacement_charger(monkeypatch):
    line = "12:00:00.000000 IP 192.168.50.20.50000 > 192.168.50.1.8888: Flags [S], seq 1\n"
    evidence, _, _ = _run_observer(monkeypatch, [line], expected=receipt())
    assert evidence.kind == "candidate"


def test_single_arp_request_is_not_enough(monkeypatch):
    line = "12:00:00.000000 ARP, Request who-has 10.42.0.1 tell 10.42.0.50, length 28\n"
    with pytest.raises(RuntimeError, match="passive_observer_stopped"):
        _run_observer(monkeypatch, [line])


def test_passive_observer_requires_repeated_unanswered_arp(monkeypatch):
    first = "12:00:00.000000 ARP, Request who-has 10.42.0.1 tell 10.42.0.50, length 28\n"
    second = "12:00:01.000000 ARP, Request who-has 10.42.0.1 tell 10.42.0.50, length 28\n"
    evidence, command, _ = _run_observer(monkeypatch, [first, second], expected=receipt())
    assert "arp" in command[-1]
    assert evidence.kind == "candidate"
    assert evidence.capture == first + second


def test_passive_observer_ignores_self_arp_before_qualified_candidate(monkeypatch):
    self_arp = "12:00:00.000000 ARP, Request who-has 10.42.0.50 tell 10.42.0.50, length 28\n"
    first = "12:00:01.000000 ARP, Request who-has 10.42.0.1 tell 10.42.0.50, length 28\n"
    second = "12:00:02.000000 ARP, Request who-has 10.42.0.1 tell 10.42.0.50, length 28\n"
    evidence, _, _ = _run_observer(monkeypatch, [self_arp, first, second])
    assert evidence.capture == self_arp + first + second


def test_answered_arp_never_qualifies_even_after_more_requests(monkeypatch):
    request = "12:00:00.000000 ARP, Request who-has 10.42.0.1 tell 10.42.0.50, length 28\n"
    reply = "12:00:00.500000 ARP, Reply 10.42.0.1 is-at aa:bb:cc:dd:ee:ff, length 28\n"
    with pytest.raises(RuntimeError, match="passive_observer_stopped"):
        _run_observer(monkeypatch, [request, reply, request, request])


def test_passive_observer_does_not_accept_answered_arp_but_can_accept_other_target(monkeypatch):
    request = "12:00:00.000000 ARP, Request who-has 10.42.0.1 tell 10.42.0.50, length 28\n"
    reply = "12:00:00.500000 ARP, Reply 10.42.0.1 is-at aa:bb:cc:dd:ee:ff, length 28\n"
    other1 = "12:00:01.000000 ARP, Request who-has 10.42.0.2 tell 10.42.0.50, length 28\n"
    other2 = "12:00:02.000000 ARP, Request who-has 10.42.0.2 tell 10.42.0.50, length 28\n"
    evidence, _, _ = _run_observer(monkeypatch, [request, reply, request, other1, other2])
    assert evidence.capture.endswith(other2)


def test_tcp_ack_and_payload_are_excluded_before_python(monkeypatch):
    """The BPF expression, rather than Python parsing, excludes established traffic."""
    line = "12:00:00.000000 IP 172.16.5.40.50000 > 172.16.5.1.8888: Flags [S], seq 1\n"
    _, command, _ = _run_observer(monkeypatch, [line, line])
    packet_filter = command[-1]
    assert "tcp-syn|tcp-ack" in packet_filter
    assert "== tcp-syn" in packet_filter
    assert packet_filter != "tcp or arp"


def test_first_contact_skips_ssh_and_tls_but_accepts_http(monkeypatch):
    monkeypatch.setenv('OCPP_DISCOVER_ALLOW_ROUTED_HTTP_80', '1')
    ssh = "12:00:00.000000 IP 192.168.129.184.50001 > 192.168.129.1.22: Flags [S], seq 1\n"
    tls = "12:00:01.000000 IP 192.168.129.184.50002 > 192.168.129.1.443: Flags [S], seq 1\n"
    http = "12:00:02.000000 IP 192.168.129.184.50003 > 198.18.0.1.80: Flags [S], seq 1\n"
    with pytest.raises(RuntimeError, match="passive_observer_stopped"):
        _run_observer(monkeypatch, [ssh, tls, http, http], policy=RoutedHttpPolicy(True, "enp7s0"))


def test_observer_legacy_env_never_suffices(monkeypatch):
    monkeypatch.setenv("OCPP_DISCOVER_ALLOW_ROUTED_HTTP_80", "1")
    line = "12:00:00.000000 IP 192.168.129.184.50003 > 198.18.0.1.80: Flags [S], seq 1\n"
    with pytest.raises(RuntimeError, match="passive_observer_stopped"):
        _run_observer(monkeypatch, [line, line])
    with pytest.raises(RuntimeError, match="passive_observer_stopped"):
        _run_observer(monkeypatch, [line, line], policy=RoutedHttpPolicy(True, "enp7s0"))


def test_address_conflict_probes_do_not_wake_discover(monkeypatch):
    probe = "12:00:00.000000 ARP, Request who-has 10.42.0.50 tell 0.0.0.0, length 28\n"
    ordinary = "12:00:01.000000 ARP, Request who-has 10.42.0.1 tell 10.42.0.50, length 28\n"
    evidence, _, _ = _run_observer(monkeypatch, [probe, probe, ordinary, ordinary])
    assert evidence.capture.endswith(ordinary * 2)
