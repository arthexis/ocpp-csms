import json
from types import SimpleNamespace

import pytest

from ocpp_discover import direct_alias as alias

PEER = "192.168.50.20"
TARGET = "192.168.50.10"
MAC = "02:00:00:00:00:01"
REQUEST = (
    f"12:00:00.000000 {MAC} > ff:ff:ff:ff:ff:ff, "
    f"ethertype ARP (0x0806), length 42: ARP, Request who-has {TARGET} tell {PEER}, length 28\n"
)


@pytest.fixture
def cable(monkeypatch):
    addresses = [{"local": "192.168.50.1", "prefixlen": 24,
                  "scope": "global", "valid_life_time": 4294967295}]
    commands = []
    monkeypatch.setattr(alias.direct_first_contact, "_guard", lambda *a, **kw: 1)
    monkeypatch.setattr(alias, "_link_mac", lambda _: MAC)
    monkeypatch.setattr(alias, "_local_entries", lambda _: addresses)
    monkeypatch.setattr(alias.discover, "interface_addresses", lambda _: {r["local"] for r in addresses})
    monkeypatch.setattr(alias.discover, "host_addresses", lambda: {r["local"] for r in addresses})
    monkeypatch.setattr(alias.discover, "connected_chargers", lambda _: [])
    monkeypatch.setattr(alias.discover, "capture_arp", lambda *a: REQUEST * 2)
    monkeypatch.setattr(alias.provisional.redirect, "table_exists", lambda: False)

    def command(argv, **kwargs):
        commands.append(argv)
        if argv[:3] == ["ip", "address", "add"]:
            addresses.append({"local": TARGET, "prefixlen": 32, "label": "eth0:od"})
        if argv[:3] == ["ip", "address", "del"]:
            addresses.pop()
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(alias, "_command", command)
    return addresses, commands


def prepare(path):
    return alias.prepare(path, interface="eth0", peer=PEER, target=TARGET,
                         data_dir=path, observation_seconds=4)


def test_confirmation_failure_removes_only_labeled_alias(tmp_path, cable):
    addresses, commands = cable
    with pytest.raises(RuntimeError, match="unproven"):
        with prepare(tmp_path):
            assert json.loads(alias.claim_path(tmp_path).read_text())["target"] == TARGET
            assert addresses[-1]["label"] == "eth0:od"
            raise RuntimeError("unproven")
    assert not alias.claim_path(tmp_path).exists()
    assert [c[0] for c in commands] == ["arping", "ip", "ip"]
    assert commands[-1] == ["ip", "address", "del", f"{TARGET}/32", "dev", "eth0", "label", "eth0:od"]
    assert [a["local"] for a in addresses] == ["192.168.50.1"]


def test_proven_receipt_restores_claim_but_does_not_retarget(tmp_path, cable):
    addresses, commands = cable
    with prepare(tmp_path):
        alias.handoff.discovered_path(tmp_path).touch()
    assert alias.claim_path(tmp_path).exists()
    receipt = SimpleNamespace(interface="eth0", source_ip=PEER, destination_ips=[TARGET])
    addresses.pop()
    assert alias.reconcile_claim(tmp_path, receipt, pair=(PEER, TARGET), interface="eth0")
    assert addresses[-1]["label"] == "eth0:od"
    with pytest.raises(RuntimeError, match="scope_changed"):
        alias.reconcile_claim(tmp_path, receipt, pair=(PEER, "192.168.50.99"), interface="eth0")
    assert [c[0] for c in commands] == ["arping", "ip", "arping", "ip"]


def test_unconfirmed_arp_or_existing_owner_does_not_add_address(tmp_path, cable, monkeypatch):
    _, commands = cable
    monkeypatch.setattr(alias.discover, "capture_arp", lambda *a: REQUEST)
    with pytest.raises(RuntimeError, match="no_repeated_arp"):
        with prepare(tmp_path):
            pytest.fail("unexpected claim")
    monkeypatch.setattr(alias.discover, "capture_arp", lambda *a: REQUEST * 2)
    monkeypatch.setattr(alias, "_command", lambda *a, **kw: SimpleNamespace(returncode=1))
    with pytest.raises(RuntimeError, match="conflict_or_probe_failed"):
        with prepare(tmp_path):
            pytest.fail("unexpected claim")
    assert not commands and not alias.claim_path(tmp_path).exists()


def test_auto_target_ignores_answered_gateway_and_refuses_ambiguity(tmp_path, cable, monkeypatch):
    gateway = REQUEST.replace(TARGET, "192.168.50.254")
    reply = "12:00:00.200000 ARP, Reply 192.168.50.254 is-at 02:00:00:00:00:02, length 28\n"
    monkeypatch.setattr(alias.discover, "capture_arp", lambda *a: REQUEST * 2 + gateway * 2 + reply)
    with alias.prepare(tmp_path, interface="eth0", peer=PEER, target="auto", data_dir=tmp_path,
                       observation_seconds=4) as target:
        assert target == TARGET
    assert not alias.claim_path(tmp_path).exists()
    monkeypatch.setattr(alias.discover, "capture_arp", lambda *a: REQUEST * 2 + gateway * 2)
    with pytest.raises(RuntimeError, match="ambiguous_arp"):
        with alias.prepare(tmp_path, interface="eth0", peer=PEER, target="auto", data_dir=tmp_path,
                           observation_seconds=4):
            pytest.fail("ambiguous target must not be claimed")
