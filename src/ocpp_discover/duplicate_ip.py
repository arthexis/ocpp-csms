"""Read-only duplicate IPv4 evidence and recovery-scope validation."""

from __future__ import annotations

import argparse
from collections import defaultdict
from ipaddress import IPv4Address, IPv4Interface
import json
import re

from ocpp_discover import arp, direct_alias, discover

_ETHERNET = re.compile(
    r"^(?P<time>\d\d:\d\d:\d\d(?:\.\d+)?)\s+"
    r"(?P<source>(?:[0-9a-f]{2}:){5}[0-9a-f]{2})\s+>",
    re.IGNORECASE,
)
_MAC = re.compile(r"(?:[0-9a-f]{2}:){5}[0-9a-f]{2}", re.IGNORECASE)


def observe_conflict(capture: str, address: str, local_mac: str) -> dict[str, str | int]:
    """A foreign MAC must actually claim our IPv4, not merely probe for it."""
    address, mac = str(IPv4Address(address)), local_mac.lower()
    if not _MAC.fullmatch(mac):
        raise ValueError("invalid_local_mac")
    samples = defaultdict(set)
    for line in capture.splitlines():
        header = _ETHERNET.match(line)
        if header is None or header["source"].lower() == mac:
            continue
        request, reply = arp._ARP_REQUEST.search(line), arp._ARP_REPLY.search(line)
        if request is not None and request["source_ip"] == address:
            samples[header["source"].lower()].add(header["time"])
        elif (reply is not None and reply["ip"] == address
              and reply["mac"].lower() == header["source"].lower()):
            samples[header["source"].lower()].add(header["time"])
    if len(samples) > 1:
        return {"status": "ambiguous_duplicate_ipv4", "observations": sum(map(len, samples.values()))}
    observations = len(next(iter(samples.values()), ()))
    return {
        "status": ("duplicate_ipv4_confirmed" if observations >= 2
                   else "single_claim_unconfirmed" if observations else "no_duplicate_claim_observed"),
        "observations": observations,
    }


def validate_replacement(current: str, replacement: str, csms_target: str,
                         local_addresses: set[str]) -> IPv4Interface:
    """Validate the requested scope, not the link's ultimate availability."""
    before = IPv4Interface(current)
    after = IPv4Interface(replacement)
    target = IPv4Address(csms_target)
    if target == before.ip:
        # The charger itself owns that address. Renumbering the Pi will
        # not make the charger send a connection for its own address.
        raise ValueError("charger_targets_its_own_address")
    if (after.network != before.network or after.ip in {before.ip, target,
            before.network.network_address, before.network.broadcast_address}
            or str(after.ip) in local_addresses):
        raise ValueError("replacement_must_be_distinct_unused_on_link_ipv4")
    return after


def main(argv=None):
    parser = argparse.ArgumentParser(prog="ocpp-discover duplicate-observe", description=__doc__)
    parser.add_argument("--interface", required=True)
    parser.add_argument("--address", type=IPv4Address, required=True)
    parser.add_argument("--seconds", type=int, default=10)
    args = parser.parse_args(argv)
    try:
        if (not discover._INTERFACE.fullmatch(args.interface)
                or args.interface.startswith("-") or args.interface in {"any", "lo"}):
            raise ValueError("invalid_duplicate_observation_interface")
        if not 1 <= args.seconds <= 30:
            raise ValueError("invalid_duplicate_observation_window")
        if str(args.address) not in discover.interface_addresses(args.interface):
            raise ValueError("duplicate_observation_requires_local_address")
        interface_mac = direct_alias._link_mac(args.interface)
        capture = discover.capture_arp(args.interface, args.seconds)
        report = observe_conflict(capture, str(args.address), interface_mac)
    except (RuntimeError, ValueError, OSError) as exc:
        parser.exit(1, f"Duplicate observation failed: {exc}\n")
    print(json.dumps(report, sort_keys=True))
    return 0
