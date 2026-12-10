"""Opt-in, journaled IPv4 recovery on the dedicated charger cable."""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import asdict, dataclass
from ipaddress import IPv4Address, IPv4Interface
import json
from pathlib import Path
import re

from ocpp_discover import direct_alias, direct_first_contact, discover, duplicate_ip, handoff, persistence, provisional


@dataclass(frozen=True)
class Change:
    interface: str
    mac: str
    old: str
    new: str
    target: str
    old_broadcast: str | None = None

    @property
    def label(self) -> str:
        return f"{self.interface}:or"


def journal(state_dir) -> Path:
    return Path(state_dir) / "duplicate-ip-recovery.json"


def _check_scope(change: Change) -> None:
    if (not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,11}", change.interface)
            or not duplicate_ip._MAC.fullmatch(change.mac)):
        raise ValueError("invalid_duplicate_recovery_scope")
    duplicate_ip.validate_replacement(change.old, change.new, change.target, set())
    if change.old_broadcast is not None:
        IPv4Address(change.old_broadcast)


def _read(state_dir) -> Change | None:
    path = journal(state_dir)
    if not path.exists():
        return None
    try:
        change = Change(**json.loads(path.read_text()))
        _check_scope(change)
        return change
    except (TypeError, ValueError) as exc:
        raise RuntimeError("invalid_duplicate_recovery_journal") from exc


def _matching_entry(change: Change, address: str, label: str) -> dict | None:
    expected = IPv4Interface(address)
    hits = [entry for entry in direct_alias._local_entries(change.interface)
            if entry.get("local") == str(expected.ip)]
    if not hits:
        return None
    if len(hits) != 1 or hits[0].get("prefixlen") != expected.network.prefixlen or hits[0].get("label") != label:
        raise RuntimeError("duplicate_recovery_address_ownership_unknown")
    return hits[0]


def _guard(change: Change) -> None:
    direct_first_contact._guard(change.interface, change.target, require_assigned=False)
    if direct_alias._link_mac(change.interface) != change.mac:
        raise RuntimeError("duplicate_recovery_interface_changed")


def _set_address(change: Change, action: str, address: str, label: str, broadcast=None) -> None:
    argv = ["ip", "address", action, address, "dev", change.interface, "label", label]
    if action == "add" and broadcast:
        argv += ["broadcast", broadcast]
    direct_alias._command(argv)


def _apply(change: Change) -> None:
    _guard(change)
    old = _matching_entry(change, change.old, change.interface)
    new = _matching_entry(change, change.new, change.label)
    if new is None:
        addr = str(IPv4Interface(change.new).ip)
        if addr in discover.host_addresses():
            raise RuntimeError("duplicate_recovery_replacement_in_use")
        probe = direct_alias._command(["arping", "-D", "-q", "-I", change.interface,
                                       "-c", "2", "-w", "3", addr], check=False)
        if probe.returncode != 0:
            raise RuntimeError("duplicate_recovery_replacement_in_use")
    _guard(change)
    # Removing a primary with secondaries can remove unrelated IPv4s on
    # Linux. Only the initial single-static-address topology is supported.
    if old is not None:
        expected = {str(IPv4Interface(change.old).ip)}
        if new is not None:
            expected.add(str(IPv4Interface(change.new).ip))
        if {e["local"] for e in direct_alias._local_entries(change.interface)} != expected:
            raise RuntimeError("duplicate_recovery_requires_single_static_address")
        if (old.get("scope") != "global" or old.get("dynamic")
                or old.get("valid_life_time") != 4294967295):
            raise RuntimeError("duplicate_recovery_requires_single_static_address")
        if new is not None:
            _set_address(change, "del", change.new, change.label)
            new = None
        _set_address(change, "del", change.old, change.interface)
    if new is None:
        if str(IPv4Interface(change.new).ip) in discover.host_addresses():
            raise RuntimeError("duplicate_recovery_replacement_in_use")
        _set_address(change, "add", change.new, change.label,
                     str(IPv4Interface(change.new).network.broadcast_address))


def _rollback(state_dir, change: Change) -> None:
    _guard(change)
    if _matching_entry(change, change.new, change.label):
        _set_address(change, "del", change.new, change.label)
    if not _matching_entry(change, change.old, change.interface):
        if str(IPv4Interface(change.old).ip) in discover.host_addresses():
            raise RuntimeError("duplicate_recovery_original_address_moved")
        _set_address(change, "add", change.old, change.interface, change.old_broadcast)
    journal(state_dir).unlink(missing_ok=True)


def _matches(change: Change, receipt) -> bool:
    return (receipt.interface, receipt.source_ip, receipt.destination_ips) == (
        change.interface, str(IPv4Interface(change.old).ip), [change.target],
    )


@contextmanager
def prepare(state_dir, *, interface, pair, recovery, data_dir, observation_seconds):
    if pair is None or pair[1] == "auto":
        raise ValueError("duplicate_recovery_requires_explicit_csms_target")
    old, new = map(IPv4Interface, recovery)
    if str(old.ip) != pair[0]:
        raise ValueError("duplicate_recovery_old_ip_must_match_charger")
    if not 1 <= observation_seconds <= 30:
        raise ValueError("invalid_duplicate_observation_window")
    if provisional.redirect.table_exists() or discover.connected_chargers(data_dir):
        raise RuntimeError("duplicate_recovery_active_service")
    direct_first_contact._guard(interface, pair[1], require_assigned=False)
    change = Change(interface, direct_alias._link_mac(interface), str(old), str(new), pair[1])
    _check_scope(change)
    existing = _matching_entry(change, change.old, change.interface)
    if existing is None:
        raise RuntimeError("duplicate_recovery_original_address_absent")
    report = duplicate_ip.observe_conflict(discover.capture_arp(interface, observation_seconds), str(old.ip), change.mac)
    if report["status"] != "duplicate_ipv4_confirmed":
        raise RuntimeError("duplicate_recovery_no_confirmed_conflict")
    if discover.connected_chargers(data_dir) or provisional.redirect.table_exists():
        raise RuntimeError("duplicate_recovery_active_service")
    change = Change(interface, change.mac, change.old, change.new, change.target, existing.get("broadcast"))
    _check_scope(change)
    path = journal(state_dir)
    if path.exists():
        raise RuntimeError("duplicate_recovery_journal_exists")
    persistence._atomic_write(path, json.dumps(asdict(change)) + "\n", mode=0o600)
    try:
        _apply(change)
        yield
    finally:
        if not handoff.discovered_path(state_dir).exists() and not provisional.redirect.table_exists():
            _rollback(state_dir, change)


def reconcile(state_dir, receipt, *, interface, pair, recovery, data_dir) -> None:
    change = _read(state_dir)
    if change is None:
        return
    if receipt is None:
        if provisional.redirect.table_exists():
            raise RuntimeError("duplicate_recovery_live_redirect_requires_review")
        _rollback(state_dir, change)
        return
    if (interface != change.interface or recovery != (change.old, change.new)
            or pair != (str(IPv4Interface(change.old).ip), change.target) or not _matches(change, receipt)):
        raise RuntimeError("duplicate_recovery_scope_changed")
    if _matching_entry(change, change.old, change.interface) is None and _matching_entry(change, change.new, change.label):
        return
    if discover.connected_chargers(data_dir):
        raise RuntimeError("duplicate_recovery_active_service")
    _apply(change)


def release(state_dir) -> bool:
    change = _read(state_dir)
    if change is None:
        return False
    if provisional.redirect.table_exists():
        raise RuntimeError("duplicate_recovery_live_redirect_requires_review")
    if handoff.discovered_path(state_dir).exists() and not _matches(change, handoff.load_discovered(state_dir)):
        raise RuntimeError("duplicate_recovery_scope_changed")
    _rollback(state_dir, change)
    return True
