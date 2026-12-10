"""Port-independent candidate selection for a declared direct charger link.

This module selects a candidate for proof. It does not claim addresses,
install redirects, or treat a TCP attempt as OCPP evidence.
"""

from __future__ import annotations

import argparse
from collections import Counter
from dataclasses import dataclass
from datetime import time
from ipaddress import IPv4Address
import json
import re

from ocpp_discover.capture import _INTERFACE, _bounded_tcpdump
from ocpp_discover.websocket import _tcp_blocks


@dataclass(frozen=True)
class DirectEndpoint:
    source_ip: str
    destination_ip: str
    destination_port: int


def select_endpoint(
    capture: str,
    *,
    peer_ip: str,
    target_ip: str,
    listen_port: int,
    window_seconds: int = 30,
) -> DirectEndpoint | None:
    """Find a single repeated initial SYN endpoint for one admitted peer/target."""
    peer, target = IPv4Address(peer_ip), IPv4Address(target_ip)
    if peer == target or any(
        value.is_unspecified or value.is_loopback or value.is_multicast or int(value) == 0xffffffff
        for value in (peer, target)
    ):
        raise ValueError("direct_endpoint_requires_distinct_unicast_addresses")
    if not 1 <= listen_port <= 65535 or not 1 <= window_seconds <= 30:
        raise ValueError("invalid_direct_endpoint_limits")

    first = None
    counts: Counter[int] = Counter()
    # Captures come from the exact link; accept only initial SYN flags on
    # the metadata line, not text from the payload. No port is a protocol.
    for packet, payload in _tcp_blocks(capture):
        if (packet["src"] != str(peer) or packet["dst"] != str(target)
                or not re.match(r" Flags \[S(?:[EW]{1,2})?\],", payload)):
            continue
        port = int(packet["dst_port"])
        if not 1 <= port <= 65535 or port == listen_port:
            continue
        stamp = time.fromisoformat(packet["time"])
        seconds = stamp.hour * 3600 + stamp.minute * 60 + stamp.second + stamp.microsecond / 1e6
        if first is None:
            first = seconds
        if (seconds - first) % 86400 > window_seconds:
            continue
        counts[port] += 1
    if len(counts) > 1:
        raise ValueError("ambiguous_direct_tcp_destinations")
    for port, count in counts.items():
        if count >= 2:
            return DirectEndpoint(str(peer), str(target), port)
    return None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="ocpp-discover direct-observe",
        description="Observe initial TCP attempts for one charger peer and target without changing the network.",
    )
    parser.add_argument("--interface", required=True)
    parser.add_argument("--peer-ip", required=True, type=IPv4Address)
    parser.add_argument("--target-ip", required=True, type=IPv4Address)
    parser.add_argument("--listen-port", type=int, default=9000)
    parser.add_argument("--seconds", type=int, default=15)
    args = parser.parse_args(argv)
    options = dict(peer_ip=str(args.peer_ip), target_ip=str(args.target_ip),
                   listen_port=args.listen_port, window_seconds=args.seconds)
    try:
        if not _INTERFACE.fullmatch(args.interface) or args.interface in {"any", "lo"} or args.interface.startswith("-"):
            raise ValueError("invalid_direct_observation_interface")
        select_endpoint("", **options)
        packet_filter = (
            f"ip and src host {args.peer_ip} and dst host {args.target_ip} "
            "and tcp[tcpflags] & (tcp-syn|tcp-ack) == tcp-syn"
        )
        capture = _bounded_tcpdump(
            ["tcpdump", "-p", "-i", args.interface, "-l", "-nn", "-s", "96",
             "-c", "256", packet_filter],
            args.seconds,
        )
        result = select_endpoint(capture, **options)
    except ValueError as exc:
        if str(exc) != "ambiguous_direct_tcp_destinations":
            parser.exit(1, f"Direct observation failed: {exc}\n")
        print(json.dumps({"status": "ambiguous_tcp_endpoints"}))
        return 0
    except RuntimeError as exc:
        parser.exit(1, f"Direct observation failed: {exc}\n")
    print(json.dumps(
        {"status": "tcp_candidate_unproven", "destination_port": result.destination_port}
        if result else {"status": "no_repeated_tcp_attempt"}
    ))
    return 0
