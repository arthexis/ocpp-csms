import json

import pytest

from ocpp_discover import __main__, duplicate_ip

PI = "02:00:00:00:00:01"
CHARGER = "02:00:00:00:00:02"
THIRD = "02:00:00:00:00:03"
IP = "192.168.129.1"


def arp(sender=CHARGER, second=1, message=f"Request who-has 192.168.129.10 tell {IP}"):
    return (f"12:00:{second:02}.000000 {sender} > ff:ff:ff:ff:ff:ff, "
            f"ethertype ARP (0x0806), length 42: ARP, {message}\n")


def test_requires_repeated_foreign_claim_and_ignores_our_own_announcements():
    ordinary_probe = arp(message=f"Request who-has {IP} tell 0.0.0.0")
    own = arp(sender=PI)
    claim = arp()
    assert duplicate_ip.observe_conflict(ordinary_probe + own + claim * 2, IP, PI) == {
        "status": "single_claim_unconfirmed", "observations": 1,
    }
    assert duplicate_ip.observe_conflict(ordinary_probe + own + claim + arp(second=2), IP, PI) == {
        "status": "duplicate_ipv4_confirmed", "observations": 2,
    }


def test_conflicting_peer_claims_and_unmatched_ethernet_headers():
    forged = arp(message=f"Reply {IP} is-at {PI}")
    assert duplicate_ip.observe_conflict(forged, IP, PI)["status"] == "no_duplicate_claim_observed"
    assert duplicate_ip.observe_conflict(arp() + arp(second=2, sender=THIRD), IP, PI)["status"] == "ambiguous_duplicate_ipv4"


def test_replacement_cannot_fix_a_charger_targeting_its_own_ip():
    with pytest.raises(ValueError, match="charger_targets_its_own_address"):
        duplicate_ip.validate_replacement(IP + "/24", "192.168.129.2/24", IP, {IP})


@pytest.mark.parametrize("replacement", ["192.168.129.1/24", "192.168.129.10/24", "192.168.129.255/24", "192.168.130.2/24"])
def test_replacement_never_changes_subnet_or_overlaps_target(replacement):
    with pytest.raises(ValueError, match="distinct_unused"):
        duplicate_ip.validate_replacement(IP + "/24", replacement, "192.168.129.10", {IP})


def test_cli_reports_only_aggregate_claim_evidence(monkeypatch, capsys):
    monkeypatch.setattr(duplicate_ip.discover, "interface_addresses", lambda _: {IP})
    monkeypatch.setattr(duplicate_ip.direct_alias, "_link_mac", lambda _: PI)
    monkeypatch.setattr(duplicate_ip.discover, "capture_arp", lambda *_: arp() + arp(second=2))
    assert __main__.main(["duplicate-observe", "--interface", "eth0", "--address", IP]) == 0
    assert json.loads(capsys.readouterr().out) == {"status": "duplicate_ipv4_confirmed", "observations": 2}
