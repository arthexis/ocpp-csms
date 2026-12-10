"""Lifecycle for a single explicitly authorized, additive charger-side IPv4."""

from __future__ import annotations

from collections import Counter
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from ipaddress import IPv4Address, IPv4Interface
import json
from pathlib import Path
import re
import subprocess

from ocpp_discover import arp, direct_first_contact, discover, handoff, persistence, provisional
from ocpp_discover.direct_evidence import select_endpoint


@dataclass(frozen=True)
class Claim:
    interface: str
    peer: str
    target: str
    mac: str

    @property
    def label(self) -> str:
        return f"{self.interface}:od"


def claim_path(state_dir) -> Path:
    return Path(state_dir) / "direct-target.json"


def _command(argv, *, check=True):
    return subprocess.run(argv, text=True, capture_output=True, check=check, timeout=6)


def _link_mac(interface: str) -> str:
    return (Path("/sys/class/net") / interface / "address").read_text().strip().lower()


def _local_entries(interface: str):
    payload = json.loads(_command(["ip", "-j", "-4", "address", "show", "dev", interface]).stdout)
    return [a for link in payload for a in link.get("addr_info", []) if a.get("family") == "inet"]


def _verify_network(claim: Claim) -> None:
    direct_first_contact._guard(claim.interface, claim.target, require_assigned=False)
    if _link_mac(claim.interface) != claim.mac:
        raise RuntimeError("direct_claim_interface_changed")
    peer, target = map(IPv4Address, (claim.peer, claim.target))
    for entry in _local_entries(claim.interface):
        if entry.get("scope") != "global" or entry.get("dynamic") or entry.get("valid_life_time") != 4294967295:
            continue
        primary = IPv4Interface(f"{entry['local']}/{entry['prefixlen']}")
        subnet = primary.network
        if (primary.ip not in {peer, target} and peer in subnet and target in subnet
                and peer not in {subnet.network_address, subnet.broadcast_address}
                and target not in {subnet.network_address, subnet.broadcast_address}):
            return
    raise RuntimeError("direct_claim_requires_static_on_link_subnet")


def _owns_address(claim: Claim) -> bool:
    if _link_mac(claim.interface) != claim.mac:
        raise RuntimeError("direct_claim_interface_changed")
    return any(entry.get("local") == claim.target and entry.get("prefixlen") == 32
               and entry.get("label") == claim.label for entry in _local_entries(claim.interface))


def _add(claim: Claim) -> None:
    _verify_network(claim)
    if claim.target in discover.host_addresses():
        raise RuntimeError("direct_claim_target_already_present")
    # iputils arping -D succeeds only when no duplicate reply is received.
    probe = _command(["arping", "-D", "-q", "-I", claim.interface, "-c", "2", "-w", "3", claim.target], check=False)
    if probe.returncode != 0:
        raise RuntimeError("direct_claim_conflict_or_probe_failed")
    _verify_network(claim)
    if claim.target in discover.host_addresses():
        raise RuntimeError("direct_claim_target_already_present")
    _command(["ip", "address", "add", f"{claim.target}/32", "dev", claim.interface,
              "label", claim.label, "noprefixroute"])


def _discard(state_dir, claim: Claim) -> None:
    if _owns_address(claim):
        _command(["ip", "address", "del", f"{claim.target}/32", "dev", claim.interface, "label", claim.label])
    claim_path(state_dir).unlink(missing_ok=True)


def _read(state_dir) -> Claim | None:
    path = claim_path(state_dir)
    if not path.exists():
        return None
    try:
        value = Claim(**json.loads(path.read_text()))
        if (not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,11}", value.interface)
                or value.interface in {"lo", "any"}
                or not re.fullmatch(r"(?:[0-9a-f]{2}:){5}[0-9a-f]{2}", value.mac)
                or str(IPv4Address(value.target)) != value.target
                or str(IPv4Address(value.peer)) != value.peer or value.peer == value.target):
            raise ValueError
        return value
    except (TypeError, ValueError) as exc:
        raise RuntimeError("invalid_direct_claim") from exc


def _matches(claim, receipt) -> bool:
    return (receipt.interface, receipt.source_ip, receipt.destination_ips) == (
        claim.interface, claim.peer, [claim.target],
    )


def reconcile_claim(state_dir, receipt=None, *, pair=None, interface=None) -> bool:
    """Restore a proven alias after restart or clean an uncommitted attempt."""
    claim = _read(state_dir)
    if claim is None:
        return False
    if receipt is None:
        if provisional.redirect.table_exists():
            raise RuntimeError("direct_claim_live_redirect_requires_recovery")
        _discard(state_dir, claim)
        return False
    if (not _matches(claim, receipt) or pair not in {(claim.peer, claim.target), (claim.peer, "auto")}
            or interface != claim.interface):
        raise RuntimeError("direct_claim_scope_changed")
    _verify_network(claim)
    if not _owns_address(claim):
        _add(claim)
    return True


def _observed_target(capture: str, peer: str) -> str:
    replies = {m["ip"] for line in capture.splitlines() if (m := arp._ARP_REPLY.search(line))}
    requests = Counter(
        m["target_ip"] for line in capture.splitlines()
        if (m := arp._ARP_REQUEST.search(line)) and m["source_ip"] == peer
        and arp.is_peer_request(peer, m["target_ip"]) and m["target_ip"] not in replies
    )
    targets = [ip for ip, count in requests.items() if count >= 2]
    if len(targets) > 1:
        raise RuntimeError("direct_claim_ambiguous_arp")
    if not targets:
        raise RuntimeError("direct_claim_no_repeated_arp")
    return targets[0]


@contextmanager
def prepare(state_dir, *, interface, peer, target, data_dir, observation_seconds, listen_port=9000):
    """Own a temporary /32 only when the declared charger asks for that address."""
    peer = str(IPv4Address(peer))
    if not 1 <= observation_seconds <= 30:
        raise ValueError("invalid_direct_claim_observation_window")
    direct_first_contact._guard(interface, target, require_assigned=False)
    capture = None
    if target == "auto":
        capture = discover.capture_arp(interface, observation_seconds)
        target = _observed_target(capture, peer)
    select_endpoint("", peer_ip=peer, target_ip=target, listen_port=listen_port)
    if target in discover.interface_addresses(interface):
        yield target
        return
    if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,11}", interface):
        raise RuntimeError("direct_claim_interface_label_unavailable")
    if provisional.redirect.table_exists():
        raise RuntimeError("redirect_table_exists")
    if discover.connected_chargers(data_dir):
        raise RuntimeError("direct_charger_already_connected")
    claim = Claim(interface, str(IPv4Address(peer)), str(IPv4Address(target)), _link_mac(interface))
    _verify_network(claim)
    if capture is None:
        capture = discover.capture_arp(interface, observation_seconds)
    sources = [m["src_mac"].lower() for line in capture.splitlines()
               if (m := arp._ARP_REQUEST.search(line)) and m["source_ip"] == claim.peer and m["target_ip"] == claim.target]
    if len(sources) < 2 or len(set(sources)) != 1:
        raise RuntimeError("direct_claim_no_repeated_arp")
    if any(m["ip"] == claim.target for line in capture.splitlines() if (m := arp._ARP_REPLY.search(line))):
        raise RuntimeError("direct_claim_conflict_or_probe_failed")
    path = claim_path(state_dir)
    if path.exists():
        raise RuntimeError("direct_claim_already_recorded")
    persistence._atomic_write(path, json.dumps(asdict(claim)) + "\n", mode=0o600)
    try:
        _add(claim)
        yield target
    finally:
        if not handoff.discovered_path(state_dir).exists() and not provisional.redirect.table_exists():
            _discard(state_dir, claim)


def release(state_dir) -> bool:
    claim = _read(state_dir)
    if claim is None:
        return False
    if provisional.redirect.table_exists():
        raise RuntimeError("direct_claim_live_redirect_requires_recovery")
    if handoff.discovered_path(state_dir).exists() and not _matches(claim, handoff.load_discovered(state_dir)):
        raise RuntimeError("direct_claim_scope_changed")
    _discard(state_dir, claim)
    return True
