"""Fail-closed synthetic destination guard.

These tests do not create network namespaces or touch SQLite, nftables or nodes.
An actual replay still requires separate disposable namespace/CSMS validation.
"""
from contextlib import nullcontext
from types import SimpleNamespace

import pytest

from ocpp_discover import service


@pytest.mark.parametrize("destination", [
    "198.18.0.1", "192.0.2.15", "198.51.100.8", "203.0.113.19",
])
def test_known_lab_destinations_cannot_promote(destination, tmp_path, monkeypatch):
    receipt = SimpleNamespace(destination_ips=[destination])
    writes = []
    monkeypatch.setattr(service.handoff, "_promote_persistent_adaptation",
                        lambda *args: writes.append(args))
    monkeypatch.setattr(service.direct_alias, "prepare", lambda *a, **kw: nullcontext("10.0.0.1"))
    monkeypatch.setattr(service.provisional, "remove", lambda: None)
    monkeypatch.setattr(service.direct_first_contact, "attempt",
                        lambda **kwargs: SimpleNamespace(receipt=receipt, charger_id="EV-READY-G3",
                                                         to_json=lambda: {}))
    with pytest.raises(RuntimeError, match="synthetic_destination_cannot_be_persisted"):
        service.commission_direct(data_dir=tmp_path / "disposable-csms",
                                    direct_pair=("10.0.0.2", "10.0.0.1"),
                                    persistent_dir=tmp_path / "field",
                                    interface="eth0", listen_port=9000,
                                    arp_seconds=0, tcp_seconds=0,
                                    connect_timeout=0)
    assert writes == []
    assert not (tmp_path / "field").exists()


def test_non_lab_destination_not_promoted_without_proven_result(tmp_path, monkeypatch):
    writes = []
    monkeypatch.setattr(service.handoff, "_promote_persistent_adaptation",
                        lambda *args: writes.append(args))
    monkeypatch.setattr(service.direct_alias, "prepare", lambda *a, **kw: nullcontext("10.0.0.1"))
    monkeypatch.setattr(service.provisional, "remove", lambda: None)
    monkeypatch.setattr(service.direct_first_contact, "attempt",
                        lambda **kwargs: SimpleNamespace(receipt=None, charger_id=None))
    with pytest.raises(RuntimeError, match="discovery_did_not_produce_proven_adaptation"):
        service.commission_direct(data_dir=tmp_path, direct_pair=("10.0.0.2", "10.0.0.1"),
                                    persistent_dir=tmp_path / "field", interface="eth0",
                                    listen_port=9000, arp_seconds=0,
                                    tcp_seconds=0, connect_timeout=0)
    assert writes == []
