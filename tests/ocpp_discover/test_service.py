"""One-shot service invariants shared by the operator and network lab."""
from types import SimpleNamespace

import pytest

from ocpp_discover import __main__, service


def test_service_command_is_retired():
    assert __main__.main(["service"]) == 2
    assert not hasattr(service, "run_service")


def test_wired_deferral_does_not_retry(tmp_path, monkeypatch):
    attempts = []

    def decline(**kwargs):
        attempts.append(kwargs)
        raise RuntimeError("wired_contact_no_attempt")

    monkeypatch.setattr(service.wired_contact, "remove_probe", lambda: pytest.fail("unowned probe deletion"))
    monkeypatch.setattr(service.wired_contact, "attempt", decline)
    result = service._run_wired_service(
        scope=None, policy=object(), data_dir=tmp_path, persistent_dir=tmp_path,
        interface="eth0", listen_port=9000, tcp_seconds=1, connect_timeout=1,
    )
    assert result == {"status": "deferred", "reason": "wired_contact_no_attempt", "chargers": []}
    assert len(attempts) == 1


def test_reconnect_alone_is_insufficient(monkeypatch):
    monkeypatch.setattr(service, "connection_markers", lambda *_: {})
    monkeypatch.setattr(service.handoff, "_ocpp_markers", lambda *_: {})
    monkeypatch.setattr(service, "wait_for_reconnect", lambda *a, **kw: ())
    monkeypatch.setattr(service.handoff, "wait_for_fresh_ocpp", lambda *a, **kw: ("CP7",))
    assert service._validate("data", ("CP7",), timeout=1) == ("CP7",)


def test_synthetic_destination_is_rejected():
    with pytest.raises(RuntimeError, match="synthetic_destination"):
        service._reject_known_lab_destination(SimpleNamespace(destination_ips=["192.0.2.1"]))
