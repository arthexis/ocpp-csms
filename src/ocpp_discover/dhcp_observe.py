"""Passive DHCPv4 first-contact diagnostics for the charger-facing link."""

from __future__ import annotations

import argparse
import json
import math
import re

from ocpp_discover.capture import _INTERFACE, _bounded_tcpdump

_PACKET = re.compile(r"(?m)(?=^IP(?:\s|$))")
_DIRECTION = re.compile(
    r"(?m)^\s*(?:\d{1,3}\.){4}(67|68) > (?:\d{1,3}\.){4}(67|68): "
    r"BOOTP/DHCP, (Request|Reply)\b[^\n]*\bxid 0x([0-9a-fA-F]{1,8})\b"
)
_MAC = re.compile(
    r"(?mi)^\s*Client-Ethernet-Address\s+((?:[0-9a-f]{2}:){5}[0-9a-f]{2})\s*$"
)
_KIND = re.compile(r"(?m)^\s*DHCP-Message(?: Option 53| \(53\))?, length 1: (Discover|Offer|Request|ACK|NACK|NAK)\s*$")
_MAX_SECONDS = 30
_MAX_PACKETS = 256


def summarize(capture: str) -> dict[str, int | str]:
    """Match replies to the client MAC, transaction and request phase in this sample."""
    requests: dict[tuple[str, int, str], int] = {}
    answered: set[tuple[str, int, str]] = set()
    for packet in _PACKET.split(capture):
        direction, mac, kind = (_DIRECTION.search(packet), _MAC.search(packet), _KIND.search(packet))
        if direction is None or mac is None or kind is None:
            continue
        source, destination, op, xid = direction.groups()
        client = mac[1].lower()
        transaction = int(xid, 16)
        message = kind[1]
        if (source, destination, op) == ("68", "67", "Request") and message in {"Discover", "Request"}:
            key = (client, transaction, message)
            requests[key] = requests.get(key, 0) + 1
        elif (source, destination, op) == ("67", "68", "Reply") and message in {"Offer", "ACK", "NACK", "NAK"}:
            key = (client, transaction, "Discover" if message == "Offer" else "Request")
            if key in requests:
                answered.add(key)
    repeated = sum(count >= 2 and key not in answered for key, count in requests.items())
    if repeated:
        status = "repeated_requests_without_reply"
    elif requests:
        status = "dhcp_activity_observed"
    else:
        status = "no_client_dhcp_observed"
    return {
        "status": status,
        "client_packets": sum(requests.values()),
        "request_groups_with_reply": len(answered),
        "repeated_request_groups_without_reply": repeated,
    }


def observe(interface: str, seconds: float) -> dict[str, int | str]:
    if not _INTERFACE.fullmatch(interface) or interface == "any" or interface.startswith("-"):
        raise ValueError("invalid_dhcp_observation_interface")
    if not math.isfinite(seconds) or not 0 < seconds <= _MAX_SECONDS:
        raise ValueError("invalid_dhcp_observation_window")
    capture = _bounded_tcpdump(
        ["tcpdump", "-p", "-i", interface, "-l", "-t", "-nn", "-vv", "-s", "1024",
         "-c", str(_MAX_PACKETS), "ip and udp and (port 67 and port 68)"],
        seconds,
    )
    return summarize(capture)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="ocpp-discover dhcp-observe",
        description="Report bounded DHCPv4 activity without changing network settings.",
    )
    parser.add_argument("--interface", required=True, help="Dedicated charger-facing interface")
    parser.add_argument("--seconds", type=float, default=15.0, help="Observation window (at most 30 seconds)")
    args = parser.parse_args(argv)
    try:
        result = observe(args.interface, args.seconds)
    except (ValueError, RuntimeError) as exc:
        parser.exit(1, f"DHCP observation failed: {exc}\n")
    print(json.dumps(result, sort_keys=True))
    return 0
