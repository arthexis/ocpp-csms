"""Read-only preflight for the dedicated Discover DHCP service."""

from __future__ import annotations

import argparse
import ipaddress
import json
from pathlib import Path
import re
import subprocess


def validate(interface, start, end, interfaces, routes):
    if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,14}", interface) or interface in {"lo", "any"}:
        raise ValueError("invalid_dhcp_interface")
    low, high = map(ipaddress.IPv4Address, (start, end))
    if not 1 <= int(high) - int(low) + 1 <= 32:
        raise ValueError("dhcp_pool_must_have_one_to_32_addresses")
    links = [link for link in interfaces if link.get("ifname") == interface]
    if len(links) != 1 or links[0].get("link_type") != "ether" or links[0].get("master"):
        raise ValueError("dhcp_requires_standalone_ethernet")
    if any(route.get("dst", "default") in {"default", "0.0.0.0/0", "::/0"} for route in routes):
        raise ValueError("dhcp_interface_has_default_route")

    def addresses(link):
        for entry in link.get("addr_info", ()):
            if entry.get("family") == "inet":
                yield ipaddress.IPv4Interface(f"{entry['local']}/{entry['prefixlen']}"), entry

    same = [addr for addr, entry in addresses(links[0])
            if entry.get("scope") == "global" and not entry.get("dynamic")
            and entry.get("valid_life_time") == 4294967295
            and low in addr.network and high in addr.network]
    if len(same) != 1:
        raise ValueError("dhcp_pool_requires_one_static_interface_subnet")
    bound = same[0].network
    if low <= bound.network_address or high >= bound.broadcast_address:
        raise ValueError("dhcp_pool_contains_network_or_broadcast")
    for link in interfaces:
        for address, _ in addresses(link):
            if low <= address.ip <= high:
                raise ValueError("dhcp_pool_contains_host_ip")
            if link.get("ifname") != interface and bound.overlaps(address.network):
                raise ValueError("dhcp_subnet_overlaps_another_interface")


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("interface")
    p.add_argument("start")
    p.add_argument("end")
    args = p.parse_args(argv)
    try:
        if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,14}", args.interface):
            raise ValueError("invalid_dhcp_interface")
        if not Path("/sys/class/net", args.interface, "device").exists() or Path("/sys/class/net", args.interface, "wireless").exists():
            raise ValueError("dhcp_requires_physical_wired_interface")
        interfaces = json.loads(subprocess.check_output(["ip", "-j", "-4", "address", "show"], timeout=5))
        routes = [
            route
            for family in ("-4", "-6")
            for route in json.loads(subprocess.check_output(
                ["ip", "-j", family, "route", "show", "table", "all", "dev", args.interface],
                timeout=5,
            ))
        ]
        validate(args.interface, args.start, args.end, interfaces, routes)
    except (ValueError, KeyError, TypeError, OSError, subprocess.SubprocessError) as exc:
        p.exit(1, f"Discover DHCP preflight failed: {exc}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
