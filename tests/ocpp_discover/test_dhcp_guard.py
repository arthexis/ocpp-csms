import json
from copy import deepcopy

import pytest

from ocpp_discover import dhcp_guard
from ocpp_discover.dhcp_guard import validate


LINK = {"ifname": "eth0", "link_type": "ether", "addr_info": [
    {"family": "inet", "local": "192.168.129.1", "prefixlen": 24,
     "scope": "global", "valid_life_time": 4294967295},
]}


def test_dedicated_static_link_admits_small_pool():
    validate("eth0", "192.168.129.20", "192.168.129.40", [LINK], [{"dst": "192.168.129.0/24"}])


@pytest.mark.parametrize("start,end,error", [
    ("192.168.129.2", "192.168.129.34", "one_to_32"),
    ("192.168.129.20", "192.168.129.19", "one_to_32"),
    ("192.168.129.0", "192.168.129.5", "network_or_broadcast"),
    ("192.168.129.251", "192.168.129.255", "network_or_broadcast"),
    ("192.168.129.1", "192.168.129.5", "contains_host_ip"),
    ("192.168.130.20", "192.168.130.21", "static_interface_subnet"),
])
def test_rejects_invalid_pool(start, end, error):
    with pytest.raises(ValueError, match=error):
        validate("eth0", start, end, [LINK], [])


@pytest.mark.parametrize("route", [{"dst": "default"}, {"dst": "0.0.0.0/0"}, {"dst": "::/0"}, {"gateway": "192.168.129.254"}])
def test_rejects_uplink(route):
    with pytest.raises(ValueError, match="default_route"):
        validate("eth0", "192.168.129.20", "192.168.129.22", [LINK], [route])


def test_refuses_dhcp_acquired_address_bridge_member_and_overlap():
    link = deepcopy(LINK)
    link["addr_info"][0]["dynamic"] = True
    with pytest.raises(ValueError, match="static_interface_subnet"):
        validate("eth0", "192.168.129.20", "192.168.129.22", [link], [])
    with pytest.raises(ValueError, match="standalone_ethernet"):
        validate("eth0", "192.168.129.20", "192.168.129.22", [dict(LINK, master="br0")], [])
    other = deepcopy(LINK)
    other["ifname"] = "eth1"
    other["addr_info"][0]["local"] = "192.168.129.100"
    with pytest.raises(ValueError, match="subnet_overlaps"):
        validate("eth0", "192.168.129.20", "192.168.129.22", [LINK, other], [])


def test_static_alias_does_not_authorize_a_dhcp_client_link():
    link = deepcopy(LINK)
    link["addr_info"].append(dict(link["addr_info"][0], local="10.0.0.8", dynamic=True))
    with pytest.raises(ValueError, match="static_interface_subnet"):
        validate("eth0", "192.168.129.20", "192.168.129.22", [link], [])


@pytest.mark.parametrize("wireless", [None, "phy80211", "wireless"])
def test_guard_cli_only_reads_link_and_routes(tmp_path, monkeypatch, wireless):
    link = tmp_path / "eth0"
    (link / "device").mkdir(parents=True)
    if wireless:
        (link / wireless).touch()
    monkeypatch.setattr(dhcp_guard, "Path", lambda root, name: tmp_path / name)
    calls = []

    def read(argv, timeout):
        calls.append(argv)
        assert timeout == 5
        return json.dumps([LINK] if "address" in argv else [])

    monkeypatch.setattr(dhcp_guard.subprocess, "check_output", read)
    args = ["eth0", "192.168.129.20", "192.168.129.22"]
    if wireless:
        with pytest.raises(SystemExit) as error:
            dhcp_guard.main(args)
        assert error.value.code == 1
        assert not calls
    else:
        assert dhcp_guard.main(args) == 0
        assert calls == [["ip", "-j", "address", "show"]] + [
            ["ip", "-j", family, "route", "show", "table", "all", "dev", "eth0"]
            for family in ("-4", "-6")
        ]
