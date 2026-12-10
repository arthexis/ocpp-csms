"""An opt-in, address-pair scoped first-contact path for a dedicated cable."""

from __future__ import annotations

import ipaddress
import math
from pathlib import Path
import subprocess

from ocpp_discover import direct_evidence, discover, first_contact, provisional
from ocpp_discover import routed_http_runtime
from ocpp_discover.capture import _bounded_tcpdump


def _guard(interface: str, target: str, *, expected_ifindex: int | None = None, require_assigned: bool = True) -> int:
    if not discover._INTERFACE.fullmatch(interface) or interface.startswith("-") or interface in {"any", "lo"}:
        raise ValueError("invalid_direct_contact_interface")
    if (Path("/sys/class/net") / interface / "wireless").exists():
        raise RuntimeError("direct_link_unavailable")
    link = routed_http_runtime.collect_kernel_observation(interface)
    if (not link or link.topology.kind != "ethernet" or not link.topology.physical
            or link.topology.master is not None
            or (expected_ifindex is not None and expected_ifindex != link.ifindex)):
        raise RuntimeError("direct_link_unavailable")
    for family in ("-4", "-6"):
        routes = subprocess.run(
            ["ip", family, "route", "show", "table", "all", "dev", interface],
            check=True, text=True, capture_output=True, timeout=5,
        )
        if any(line.split()[:1] in (["default"], ["0.0.0.0/0"], ["::/0"])
               for line in routes.stdout.splitlines()):
            raise RuntimeError("direct_link_is_uplink")
    if require_assigned and target not in discover.interface_addresses(interface):
        raise RuntimeError("direct_target_not_assigned")
    return link.ifindex


def attempt(
    *, interface: str, peer_ip: str, target_ip: str, listen_port: int,
    data_dir: str | Path, tcp_seconds: float, connect_timeout: float,
    routed_http_authorization: routed_http_runtime.EffectiveRoutedHttpAuthorization | None = None,
):
    """Prove one local target and one peer on the explicitly configured link."""
    peer, target = str(ipaddress.IPv4Address(peer_ip)), str(ipaddress.IPv4Address(target_ip))
    if not (math.isfinite(tcp_seconds) and 1 <= tcp_seconds <= 30
            and math.isfinite(connect_timeout) and 0 < connect_timeout <= 30):
        raise ValueError("invalid_direct_contact_timeout")
    options = dict(peer_ip=peer, target_ip=target, listen_port=listen_port,
                   window_seconds=math.ceil(tcp_seconds))
    direct_evidence.select_endpoint("", **options)
    index = _guard(interface, target)
    capture = _bounded_tcpdump(
        ["tcpdump", "-p", "-i", interface, "-l", "-nn", "-s", "96", "-c", "256",
         f"ip and src host {peer} and dst host {target} and tcp[tcpflags] & (tcp-syn|tcp-ack) == tcp-syn"],
        tcp_seconds,
    )
    selected = direct_evidence.select_endpoint(capture, **options)
    if selected is None:
        raise RuntimeError("direct_no_unambiguous_tcp_attempt")
    candidate = provisional.LocalSynCandidate(interface, peer, target, selected.destination_port, listen_port)

    def apply_exact() -> None:
        _guard(interface, target, expected_ifindex=index)
        if selected.destination_port == 80 and not routed_http_runtime.still_authorized(routed_http_authorization, interface):
            raise RuntimeError("direct_port_policy_disabled")
        listeners = subprocess.run(
            ["ss", "-H", "-ltn", "sport", "=", f":{selected.destination_port}"],
            check=True, text=True, capture_output=True, timeout=5,
        )
        if listeners.stdout.strip():
            raise RuntimeError("direct_destination_port_in_use")
        if discover.connected_chargers(data_dir):
            raise RuntimeError("direct_charger_already_connected")
        provisional._apply_exact(candidate)

    return first_contact._run_local_syn_discovery(
        initial_evidence=capture, candidate=candidate, data_dir=data_dir,
        tcp_seconds=tcp_seconds, connect_timeout=connect_timeout,
        apply_exact=apply_exact,
    )
