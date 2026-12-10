from contextlib import nullcontext
from types import SimpleNamespace

import pytest

from ocpp_discover import direct_first_contact as direct, handoff, provisional, service
from tests.ocpp_discover.helpers import make_receipt

TARGET = "192.168.50.1"
PEER = "192.168.50.20"
SYN = f"12:00:00.000000 IP {PEER}.50000 > {TARGET}.8000: Flags [S], seq 1\n"


def direct_attempt(data_dir="/fixture"):
    return direct.attempt(interface="eth0", peer_ip=PEER, target_ip=TARGET, listen_port=9000,
                          data_dir=data_dir, tcp_seconds=3, connect_timeout=3)


def test_rechecks_exact_link_and_reuses_session_proof(monkeypatch):
    checks = []
    monkeypatch.setattr(direct, "_guard", lambda interface, target, **kw: checks.append((interface, target, kw)) or 44)
    monkeypatch.setattr(direct, "_bounded_tcpdump", lambda args, seconds: SYN * 2)
    monkeypatch.setattr(direct.subprocess, "run", lambda *a, **kw: SimpleNamespace(stdout=""))
    monkeypatch.setattr(direct.discover, "connected_chargers", lambda _: [])
    scopes = []
    monkeypatch.setattr(provisional, "_apply_exact", scopes.append)

    def proof(**kw):
        kw["apply_exact"]()
        return kw["candidate"]

    monkeypatch.setattr(direct.first_contact, "_run_local_syn_discovery", proof)
    assert direct_attempt().destination_port == 8000
    assert scopes == [provisional.LocalSynCandidate("eth0", PEER, TARGET, 8000, 9000)]
    assert checks == [("eth0", TARGET, {}), ("eth0", TARGET, {"expected_ifindex": 44})]


def test_occupied_port_fails_before_any_rule(monkeypatch):
    monkeypatch.setattr(direct, "_guard", lambda *a, **kw: 44)
    monkeypatch.setattr(direct, "_bounded_tcpdump", lambda *a: SYN * 2)
    monkeypatch.setattr(direct.subprocess, "run", lambda *a, **kw: SimpleNamespace(stdout="LISTEN"))
    monkeypatch.setattr(direct.first_contact, "_run_local_syn_discovery", lambda **kw: kw["apply_exact"]())
    monkeypatch.setattr(provisional, "_apply_exact", lambda *_: pytest.fail("must not apply"))
    with pytest.raises(RuntimeError, match="direct_destination_port_in_use"):
        direct_attempt()


def test_promotion_failure_cleans_direct_live_redirect(monkeypatch):
    result = SimpleNamespace(charger_id="CP1", receipt=make_receipt(captured_at="test"))
    monkeypatch.setattr(direct, "attempt", lambda **_: result)
    monkeypatch.setattr(service.direct_alias, "prepare", lambda *a, **kw: nullcontext())
    def fail(*_):
        raise RuntimeError("persistence_failed")
    monkeypatch.setattr(handoff, "_promote_persistent_adaptation", fail)
    calls = []
    monkeypatch.setattr(provisional, "remove", lambda: calls.append("remove"))
    monkeypatch.setattr(service, "_reject_known_lab_destination", lambda _: None)
    with pytest.raises(RuntimeError, match="persistence_failed"):
        service._wait_then_discover(
            data_dir="/fixture", runtime_dir="/fixture/run", persistent_dir="/fixture/state",
            interface="eth0", listen_port=9000, grace_seconds=0, arp_seconds=3,
            tcp_seconds=3, connect_timeout=3, direct_pair=(PEER, TARGET),
        )
    assert calls == ["remove"]
