import json
from types import SimpleNamespace

import pytest

from ocpp_discover import duplicate_recovery as recovery

OLD = "192.168.129.20"
NEW = "192.168.129.21"
TARGET = "192.168.129.10"
PAIR = (OLD, TARGET)
ADDRESSES = (OLD + "/24", NEW + "/24")
MAC = "02:00:00:00:00:01"


def entry(ip, label="eth0"):
    return {"family": "inet", "scope": "global", "local": ip, "prefixlen": 24,
            "broadcast": "192.168.129.255", "valid_life_time": 4294967295, "label": label}


@pytest.fixture
def link(monkeypatch):
    addresses = {OLD: entry(OLD)}
    commands = []
    monkeypatch.setattr(recovery.direct_first_contact, "_guard", lambda *a, **kw: 4)
    monkeypatch.setattr(recovery.direct_alias, "_link_mac", lambda _: MAC)
    monkeypatch.setattr(recovery.direct_alias, "_local_entries", lambda _: list(addresses.values()))
    monkeypatch.setattr(recovery.discover, "host_addresses", lambda: set(addresses))
    monkeypatch.setattr(recovery.discover, "connected_chargers", lambda _: [])
    monkeypatch.setattr(recovery.provisional.redirect, "table_exists", lambda: False)
    monkeypatch.setattr(recovery.discover, "capture_arp", lambda *_: "synthetic")
    monkeypatch.setattr(recovery.duplicate_ip, "observe_conflict", lambda *_: {"status": "duplicate_ipv4_confirmed"})

    def command(argv, **kwargs):
        commands.append(argv)
        if argv[0] == "ip":
            ip = argv[3].split("/")[0]
            if argv[2] == "del":
                addresses.pop(ip)
            else:
                addresses[ip] = entry(ip, argv[argv.index("label") + 1])
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(recovery.direct_alias, "_command", command)
    return addresses, commands


def prepare(path, pair=PAIR):
    return recovery.prepare(path, interface="eth0", pair=pair,
                            recovery=ADDRESSES, data_dir=path, observation_seconds=4)


def test_rolls_back_after_a_provisional_attempt_without_proof(tmp_path, link):
    addresses, commands = link
    with pytest.raises(RuntimeError, match="unproven"):
        with prepare(tmp_path):
            assert list(addresses) == [NEW]
            assert json.loads(recovery.journal(tmp_path).read_text())["old"] == OLD + "/24"
            raise RuntimeError("unproven")
    assert list(addresses) == [OLD]
    assert not recovery.journal(tmp_path).exists()
    assert [c[:3] for c in commands] == [
        ["arping", "-D", "-q"], ["ip", "address", "del"], ["ip", "address", "add"],
        ["ip", "address", "del"], ["ip", "address", "add"],
    ]


def test_durable_recovery_replays_only_on_the_same_exact_pair(tmp_path, link):
    addresses, _ = link
    with prepare(tmp_path):
        recovery.handoff.discovered_path(tmp_path).touch()
    assert recovery.journal(tmp_path).exists()
    addresses.clear()
    addresses[OLD] = entry(OLD)
    receipt = SimpleNamespace(interface="eth0", source_ip=OLD, destination_ips=[TARGET])
    recovery.reconcile(tmp_path, receipt, interface="eth0", pair=PAIR, recovery=ADDRESSES, data_dir=tmp_path)
    assert list(addresses) == [NEW]
    with pytest.raises(RuntimeError, match="scope_changed"):
        recovery.reconcile(tmp_path, receipt, interface="eth1", pair=PAIR, recovery=ADDRESSES, data_dir=tmp_path)


def test_never_renumbers_an_active_cable_or_self_targeting_charger(tmp_path, link, monkeypatch):
    _, commands = link
    with pytest.raises(ValueError, match="targets_its_own_address"):
        with prepare(tmp_path, pair=(OLD, OLD)):
            pytest.fail("unexpected renumber")
    monkeypatch.setattr(recovery.discover, "connected_chargers", lambda _: ["CP"])
    with pytest.raises(RuntimeError, match="active_service"):
        with prepare(tmp_path):
            pytest.fail("unexpected renumber")
    assert not commands


def test_preflight_with_extra_address_refuses_to_remove_primary(tmp_path, link):
    addresses, commands = link
    addresses[TARGET] = entry(TARGET, "eth0:other")
    with pytest.raises(RuntimeError, match="single_static_address"):
        with prepare(tmp_path):
            pytest.fail("unexpected renumber")
    assert set(addresses) == {OLD, TARGET}
    assert all(c[0] == "arping" for c in commands)
    assert not recovery.journal(tmp_path).exists()
