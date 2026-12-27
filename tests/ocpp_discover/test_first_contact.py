"""Only repeated, unambiguous evidence may advance to session proof."""
from types import SimpleNamespace

import pytest

from ocpp_discover import commission


SYN = "12:00:00.000000 IP 192.168.50.20.50000 > 192.168.50.1.8888: Flags [S], seq 1\n"


@pytest.mark.parametrize("capture, allowed", [
    ("", False), ("ARP, Request who-has 10.0.0.1 tell 10.0.0.2", False),
    (SYN, False), (SYN * 256, False), (SYN * 2, True),
])
def test_generic_commission_has_no_legacy_fallback(tmp_path, monkeypatch, capture, allowed):
    def unexpected(*args, **kwargs):
        pytest.fail("unexpected legacy discovery, address repair or network write")

    monkeypatch.setattr(commission.lifecycle, "restore_addresses", unexpected)
    monkeypatch.setattr(commission.discover, "run_discovery", unexpected)
    monkeypatch.setattr(commission.provisional, "apply", unexpected)
    monkeypatch.setattr(commission.handoff, "_promote_persistent_adaptation", unexpected)
    monkeypatch.setattr(commission.lifecycle.redirect, "table_exists", lambda: False)
    monkeypatch.setattr(commission.lifecycle.persistence, "DEFAULT_RULESET_PATH", tmp_path / "rules")
    monkeypatch.setattr(commission.routed_http_policy, "load_policy", lambda **kw: None)
    monkeypatch.setattr(commission.routed_http_runtime, "authorize_routed_http", lambda *a: None)
    monkeypatch.setattr(commission.capture, "_bounded_tcpdump", lambda *a: capture)
    candidate = SimpleNamespace(source_ip="192.168.50.20", destination_ip="192.168.50.1",
                                destination_port=8888)
    monkeypatch.setattr(commission.provisional, "local_syn_candidate", lambda *a, **kw: candidate)
    attempts = []

    def proof(**kwargs):
        attempts.append(kwargs["candidate"])
        raise RuntimeError("provisional_redirect_unproven")

    monkeypatch.setattr(commission.first_contact, "_run_local_syn_discovery", proof)
    result = commission.commission(data_dir=tmp_path, persistent_dir=tmp_path / "state",
                                   runtime_dir=tmp_path / "run", interface="ocpp-test0",
                                   listen_port=9100)
    assert result["status"] == "deferred"
    assert attempts == ([candidate] if allowed else [])
    assert not list(tmp_path.iterdir())
