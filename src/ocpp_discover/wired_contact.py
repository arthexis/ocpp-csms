"""First contact for shared Ethernet and routed traffic delivered to a satellite."""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
import ipaddress
import json
import math
from pathlib import Path
import re
import socket
import subprocess

from ocpp_discover import diagnosis, direct_evidence, discover, first_contact, persistence, provisional, redirect
from ocpp_discover.capture import _bounded_tcpdump
from ocpp_discover.redirect import RedirectReceipt
from ocpp_discover.websocket import _TCP_PACKET, _tcp_blocks


@dataclass(frozen=True)
class Scope:
    peer: str
    target: str
    charger_id: str | None

    def __post_init__(self):
        direct_evidence.select_endpoint("", peer_ip=self.peer, target_ip=self.target, listen_port=9000)
        if self.charger_id is not None and (not self.charger_id or "/" in self.charger_id or "?" in self.charger_id):
            raise ValueError("invalid_wired_charger_id")

    def matches(self, receipt: RedirectReceipt, interface: str, listen_port: int) -> bool:
        from ocpp_csms.server import charge_point_id_from_path

        return (
            receipt.interface == interface and receipt.listen_port == listen_port
            and receipt.source_ip == self.peer and receipt.destination_ips == [self.target]
            and {charge_point_id_from_path(request.path) for request in receipt.requests} == {self.charger_id}
        )


def receipt_scope(receipt: RedirectReceipt) -> Scope:
    from ocpp_csms.server import charge_point_id_from_path

    if len(receipt.destination_ips) != 1 or len(receipt.requests) != 1:
        raise RuntimeError("wired_contact_persistent_mismatch")
    return Scope(receipt.source_ip, receipt.destination_ips[0],
                 charge_point_id_from_path(receipt.requests[0].path))


def interface_index(interface: str, *, ifindex: int | None = None) -> int:
    if not discover._INTERFACE.fullmatch(interface) or interface in {"any", "lo", ".", ".."} or interface.startswith("-"):
        raise ValueError("invalid_wired_contact_interface")
    link = Path("/sys/class/net") / interface
    try:
        index = socket.if_nametoindex(interface)
        wired = ((link / "type").read_text().strip() == "1"
                 and not any((link / name).exists() for name in ("wireless", "phy80211", "master")))
    except OSError:
        raise RuntimeError("wired_contact_interface_unavailable") from None
    if not wired or (ifindex is not None and index != ifindex):
        raise RuntimeError("wired_contact_interface_unavailable")
    return index


def guard(scope: Scope, interface: str, *, ifindex: int | None = None,
          redirecting: bool = False) -> int:
    index = interface_index(interface, ifindex=ifindex)
    addresses = subprocess.run(["ip", "-4", "-j", "address", "show"], check=True,
                               capture_output=True, text=True, timeout=5)
    wired = []
    other = set()
    for device in json.loads(addresses.stdout):
        assigned = [address["local"] for address in device["addr_info"]]
        if device["ifname"] == interface:
            wired = assigned
        else:
            other.update(assigned)
    if scope.target not in wired or scope.peer in other or scope.peer in wired:
        raise RuntimeError("wired_contact_addresses_unavailable")
    # Linux redirect chooses the primary ingress address for the CSMS socket.
    # Verify its return lookup as well as the original wire destination.
    sources = {scope.target, wired[0]} if redirecting else {scope.target}
    if sources & other:
        raise RuntimeError("wired_contact_route_overlap")
    for source in sorted(sources):
        routes = subprocess.run(
            ["ip", "-4", "-j", "route", "get", scope.peer, "from", source],
            capture_output=True, text=True, timeout=5,
        )
        selected = json.loads(routes.stdout) if routes.returncode == 0 else []
        if len(selected) != 1 or selected[0].get("dev") != interface:
            raise RuntimeError("wired_contact_return_route")
    routes = subprocess.run(["ip", "-4", "-j", "route", "show", "table", "all"],
                            check=True, capture_output=True, text=True, timeout=5)
    if any(hop.get("gateway") == scope.peer
           for route in json.loads(routes.stdout)
           for hop in [route, *route.get("nexthops", [])]):
        raise RuntimeError("wired_contact_gateway_source")
    return index


DEFERRED_REASONS = frozenset({
    "wired_contact_interface_unavailable", "wired_contact_addresses_unavailable",
    "wired_contact_return_route", "wired_contact_route_overlap",
    "wired_contact_redirect_disabled", "wired_contact_no_attempt",
    "wired_contact_gateway_source", "wired_contact_capture_saturated",
    "ambiguous_wired_endpoints", "ambiguous_websocket_sources",
    "ambiguous_wired_sessions", "ambiguous_charger_identity", "unexpected_wired_charger",
    "wired_contact_persistent_mismatch", "no_plaintext_websocket_upgrade",
    "direct_destination_port_in_use", "listener_unavailable", "target_listener_unavailable",
})


def capture(scope: Scope | None, interface: str, seconds: float, *,
            targets: set[str] | None = None, port: int | None = None, on_ready=None) -> str:
    if scope is not None:
        packet_filter = f"ip and src host {scope.peer} and dst host {scope.target} and tcp"
    else:
        if not targets:
            raise RuntimeError("wired_contact_addresses_unavailable")
        destinations = " or ".join(f"dst host {ipaddress.IPv4Address(ip)}" for ip in sorted(targets))
        packet_filter = f"ip and tcp and ({destinations})"
    if port is not None:
        packet_filter += f" and dst port {port}"
    limit = 1024
    observed = _bounded_tcpdump(
        ["tcpdump", "-Q", "in", "-p", "-i", interface, "-l", "-nn", "-s0", "-A",
         "-c", str(limit), packet_filter], seconds, on_ready=on_ready,
    )
    if sum(1 for _ in _TCP_PACKET.finditer(observed)) >= limit:
        raise RuntimeError("wired_contact_capture_saturated")
    return observed


_PROBE_TABLE = "ocpp_wired_probe"


def remove_probe():
    listed = redirect._run_nft(["nft", "list", "table", "ip", _PROBE_TABLE])
    if listed.returncode != 0 and "No such file" in listed.stderr:
        return
    if listed.returncode != 0:
        raise redirect._nft_error(listed, "wired_probe_list_failed")
    result = redirect._run_nft(["nft", "delete", "table", "ip", _PROBE_TABLE])
    if result.returncode:
        raise redirect._nft_error(result, "wired_probe_cleanup_failed")


def _apply_probe(candidate, seconds):
    if redirect.table_exists():
        raise RuntimeError("redirect_table_exists")
    if not redirect.listener_available(candidate.listen_port):
        raise RuntimeError("listener_unavailable")
    rules = f"""
create table ip {_PROBE_TABLE}
table ip {_PROBE_TABLE} {{
    set peers {{
        type ipv4_addr
        flags timeout
        elements = {{ {candidate.source_ip} timeout {seconds}s }}
    }}
    chain prerouting {{
        type nat hook prerouting priority dstnat; policy accept;
        iifname "{candidate.interface}" ip saddr @peers ip daddr {candidate.destination_ip} tcp dport {candidate.destination_port} redirect to :{candidate.listen_port}
    }}
}}
"""
    result = redirect._run_nft(["nft", "-f", "-"], input_text=rules)
    if result.returncode:
        raise redirect._nft_error(result, "wired_probe_install_failed")


def promote_live(receipt):
    # Replace the probe atomically, keeping established conntrack mappings.
    rules = (f"delete table ip {_PROBE_TABLE}\ncreate table ip ocpp_field_redirect\n"
             + redirect.render_ruleset(receipt))
    result = redirect._run_nft(["nft", "-f", "-"], input_text=rules)
    if result.returncode:
        raise redirect._nft_error(result, "wired_probe_promotion_failed")


def _verify_live(receipt: RedirectReceipt) -> None:
    result = redirect._run_nft(["nft", "-j", "list", "table", "ip", "ocpp_field_redirect"])
    if result.returncode:
        raise redirect._nft_error(result, "wired_live_ruleset_unavailable")
    objects = json.loads(result.stdout)["nftables"]
    chains = [item["chain"] for item in objects if "chain" in item]
    rules = [item["rule"] for item in objects if "rule" in item]

    def match(left, right):
        return {"match": {"op": "==", "left": left, "right": right}}

    expected = [
        match({"meta": {"key": "iifname"}}, receipt.interface),
        match({"payload": {"protocol": "ip", "field": "saddr"}}, receipt.source_ip),
        match({"payload": {"protocol": "ip", "field": "daddr"}}, receipt.destination_ips[0]),
        match({"payload": {"protocol": "tcp", "field": "dport"}}, receipt.destination_port),
        {"redirect": {"port": receipt.listen_port}},
    ]
    if (len(chains) != 1 or len(rules) != 1
            or chains[0].get("hook") != "prerouting" or chains[0].get("prio") != -100
            or chains[0].get("type") != "nat" or chains[0].get("policy") != "accept"
            or rules[0].get("chain") != chains[0].get("name") or rules[0].get("expr") != expected):
        raise RuntimeError("wired_contact_persistent_mismatch")


def observe_persistent(*, scope: Scope, receipt: RedirectReceipt, data_dir,
                       tcp_seconds: float, connect_timeout: float):
    index = guard(scope, receipt.interface, redirecting=True)
    config = diagnosis.inspect_configuration(receipt)
    if not config.configured_matches:
        raise RuntimeError("wired_contact_persistent_mismatch")
    if not config.live_table_present:
        if not redirect.listener_available(receipt.listen_port):
            raise RuntimeError("listener_unavailable")
        result = redirect._run_nft(
            ["nft", "-f", "-"], input_text="create table ip ocpp_field_redirect\n" + persistence.render_persistent_ruleset(receipt),
        )
        if result.returncode:
            raise redirect._nft_error(result, "wired_live_ruleset_restore_failed")
    _verify_live(receipt)
    watermark = first_contact._event_watermark(data_dir)
    observed = capture(scope, receipt.interface, tcp_seconds, port=receipt.destination_port)
    fresh = discover._websocket_receipt(
        observed, interface=receipt.interface, listen_port=receipt.listen_port,
        source_ip=scope.peer, destination_filter={scope.target},
        exact_destination_port=receipt.destination_port,
    )
    guard(scope, receipt.interface, ifindex=index, redirecting=True)
    if diagnosis.adaptation_identity(fresh) != diagnosis.adaptation_identity(receipt):
        raise RuntimeError("wired_contact_persistent_mismatch")
    charger_id = first_contact.prove_session(
        fresh, observed, data_dir, watermark, timeout=connect_timeout, expected_id=scope.charger_id,
        require_boot=False,
    )
    return {"status": "persistent", "chargers": [charger_id]}


def _port_occupied(port: int) -> bool:
    listeners = subprocess.run(
        ["ss", "-H", "-ltn", "sport", "=", f":{port}"],
        check=True, text=True, capture_output=True, timeout=5,
    )
    return bool(listeners.stdout.strip())


def _automatic_endpoint(observed, targets, local_addresses, listen_port):
    endpoints = Counter()
    for packet, payload in _tcp_blocks(observed):
        if not re.match(r" Flags \[S(?:[EW]{1,2})?\],", payload):
            continue
        peer, target = packet["src"], packet["dst"]
        port = int(packet["dst_port"])
        if (target not in targets or peer in local_addresses or
                port in {22, 443, listen_port} or not 1 <= port <= 65535):
            continue
        try:
            direct_evidence.select_endpoint("", peer_ip=peer, target_ip=target, listen_port=listen_port)
        except ValueError:
            continue
        endpoints[peer, target, port] += 1
    if not endpoints:
        raise RuntimeError("wired_contact_no_attempt")
    listeners = subprocess.run(["ss", "-H", "-ltn"], check=True, text=True,
                               capture_output=True, timeout=5)
    occupied = {line.split()[3].rsplit(":", 1)[-1] for line in listeners.stdout.splitlines()}
    candidates = [endpoint for endpoint in endpoints if str(endpoint[2]) not in occupied]
    if len(candidates) > 1:
        raise RuntimeError("ambiguous_wired_endpoints")
    if candidates and endpoints[candidates[0]] >= 2:
        return candidates[0]
    raise RuntimeError("wired_contact_no_attempt")


def attempt(*, scope: Scope | None, interface: str, listen_port: int, data_dir,
            tcp_seconds: float, connect_timeout: float, policy):
    if not (1 <= tcp_seconds <= 30 and 0 < connect_timeout <= 30):
        raise ValueError("invalid_wired_contact_timeout")
    index = interface_index(interface)
    targets = discover.interface_addresses(interface)
    if scope is not None:
        guard(scope, interface, ifindex=index)
        targets = {scope.target}
    if not targets:
        raise RuntimeError("wired_contact_addresses_unavailable")
    watermark = first_contact._event_watermark(data_dir)
    observed = capture(scope, interface, tcp_seconds, targets=targets)
    try:
        direct = discover._websocket_receipt(
            observed, interface=interface, listen_port=listen_port,
            source_ip=scope.peer if scope else None, destination_filter=targets,
            exact_destination_port=listen_port,
        )
    except ValueError as exc:
        if str(exc) != "no_plaintext_websocket_upgrade":
            raise
    else:
        guard(scope or receipt_scope(direct), interface, ifindex=index)
        charger_id = first_contact.prove_session(
            direct, observed, data_dir, watermark, timeout=connect_timeout,
            expected_id=scope.charger_id if scope else None, strict_wired=True,
        )
        return discover.DiscoveryResult("connected", charger_id, None, None)

    if scope is None:
        peer, target, port = _automatic_endpoint(observed, targets, discover.host_addresses(), listen_port)
        scope = Scope(peer, target, None)
    else:
        selected = direct_evidence.select_endpoint(
            observed, peer_ip=scope.peer, target_ip=scope.target,
            listen_port=listen_port, window_seconds=math.ceil(tcp_seconds),
        )
        if selected is None:
            raise RuntimeError("wired_contact_no_attempt")
        port = selected.destination_port
    if port in {22, 443} or not policy.authorizes(interface):
        raise RuntimeError("wired_contact_redirect_disabled")
    candidate = provisional.LocalSynCandidate(interface, scope.peer, scope.target, port, listen_port)

    def apply_exact():
        guard(scope, interface, ifindex=index, redirecting=True)
        if _port_occupied(port):
            raise RuntimeError("direct_destination_port_in_use")
        _apply_probe(candidate, math.ceil(tcp_seconds + 2 * connect_timeout + 5))

    result = first_contact._run_local_syn_discovery(
        candidate=candidate, data_dir=data_dir,
        tcp_seconds=tcp_seconds, connect_timeout=connect_timeout,
        apply_exact=apply_exact, remove_exact=remove_probe, expected_id=scope.charger_id,
        strict_wired=True,
        capture_proof=lambda device, seconds, ready: capture(scope, device, seconds, port=port, on_ready=ready),
    )
    try:
        guard(scope, interface, ifindex=index, redirecting=True)
    except BaseException:
        remove_probe()
        raise
    return result
