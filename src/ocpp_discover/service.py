from __future__ import annotations

import argparse
from contextlib import nullcontext
import ipaddress
import logging
from pathlib import Path

from ocpp_discover import diagnosis, direct_alias, direct_first_contact, duplicate_recovery, provisional, first_contact as discover, handoff, routed_http_runtime, wired_contact
from ocpp_csms.install_cutover import connection_markers, wait_for_reconnect

_LAB_NETWORKS = tuple(ipaddress.IPv4Network(value) for value in (
    "198.18.0.0/15",       # Benchmark / isolated test destinations
    "192.0.2.0/24",        # TEST-NET-1
    "198.51.100.0/24",     # TEST-NET-2
    "203.0.113.0/24",      # TEST-NET-3
))

_DEFAULT_PERSISTENT_DIR = "/var/lib/ocpp-discover"
_DEFAULT_RUNTIME_DIR = "/run/ocpp-discover"
_DEFAULT_BOOT_TIMEOUT = 30.0
_LOG = logging.getLogger("ocpp-discover")
_DEFERRED_REASONS = frozenset({
    "no_unresolved_arp_candidate", "ambiguous_arp_candidates",
    "no_plaintext_websocket_upgrade", "secure_or_opaque_traffic",
    "provisional_redirect_unproven",
    "charger_connection_timeout", "websocket_session_unproven",
    "already_connected_without_adaptation",
    "direct_link_unavailable", "direct_link_is_uplink", "direct_target_not_assigned",
    "direct_no_unambiguous_tcp_attempt", "ambiguous_direct_tcp_destinations",
    "direct_destination_port_in_use", "direct_charger_already_connected", "direct_port_policy_disabled",
    "direct_claim_no_repeated_arp", "direct_claim_ambiguous_arp", "direct_claim_conflict_or_probe_failed",
    "duplicate_recovery_no_confirmed_conflict", "duplicate_recovery_active_service",
    "duplicate_recovery_replacement_in_use",
})


def _validate(data_dir: str | Path, chargers: tuple[str, ...], *, timeout: float) -> tuple[str, ...]:
    connections = connection_markers(data_dir, chargers)
    ocpp = handoff._ocpp_markers(data_dir, chargers)
    missing = wait_for_reconnect(data_dir, connections, timeout=timeout)
    return missing or handoff.wait_for_fresh_ocpp(data_dir, ocpp, timeout=timeout)


def _reject_known_lab_destination(receipt: object) -> None:
    """Refuse to promote RFC test/benchmark destinations to durable field state.

    This is defense in depth, NOT physical-origin attestation or a substitute for
    an isolated synthetic runner. The service must not itself run synthetic tests.
    """
    for address in getattr(receipt, "destination_ips", ()):
        if any(ipaddress.ip_address(address) in network for network in _LAB_NETWORKS):
            raise RuntimeError("synthetic_destination_cannot_be_persisted")


def _wait_then_discover(*, data_dir: str | Path, runtime_dir: str | Path, persistent_dir: str | Path, interface: str, listen_port: int, grace_seconds: float, arp_seconds: float, tcp_seconds: float, connect_timeout: float, policy: routed_http_runtime.EffectiveRoutedHttpAuthorization | None = None, direct_pair: tuple[str, str] | None = None, duplicate_pair: tuple[str, str] | None = None) -> dict[str, object]:
    """Wait silently for first charger evidence, prove it, and promote it to durable state."""
    recovery_context = duplicate_recovery.prepare(
        persistent_dir, interface=interface, pair=direct_pair, recovery=duplicate_pair,
        data_dir=data_dir, observation_seconds=arp_seconds,
    ) if duplicate_pair is not None else nullcontext()
    with recovery_context:
        claim_context = direct_alias.prepare(
            persistent_dir, interface=interface, peer=direct_pair[0], target=direct_pair[1],
            data_dir=data_dir, observation_seconds=arp_seconds, listen_port=listen_port,
        ) if direct_pair is not None else nullcontext()
        with claim_context as target_ip:
            if direct_pair is not None:
                result = direct_first_contact.attempt(
                    interface=interface, peer_ip=direct_pair[0], target_ip=target_ip,
                    listen_port=listen_port, data_dir=data_dir, tcp_seconds=tcp_seconds,
                    connect_timeout=connect_timeout, routed_http_authorization=policy,
                )
            else:
                evidence = diagnosis.wait_for_discovery_evidence(interface, routed_http_policy=policy)
                result = discover.run_discovery(
                    data_dir=data_dir,
                    state_dir=runtime_dir,
                    interface=interface,
                    listen_port=listen_port,
                    grace_seconds=grace_seconds,
                    arp_seconds=arp_seconds,
                    tcp_seconds=tcp_seconds,
                    connect_timeout=connect_timeout,
                    initial_evidence=evidence.capture,
                    routed_http_policy=policy,
                )
            receipt = getattr(result, "receipt", None)
            charger_id = getattr(result, "charger_id", None)
            if receipt is None and charger_id and getattr(result, "status", None) == "already_connected":
                # A direct CSMS connection is not proof of a redirect. The core returned
                # before claiming an address or installing a rule; retry passively.
                raise RuntimeError("already_connected_without_adaptation")
            if receipt is None or charger_id is None:
                raise RuntimeError("discovery_did_not_produce_proven_adaptation")
            try:
                _reject_known_lab_destination(receipt)
                handoff._promote_persistent_adaptation(persistent_dir, receipt)
            except BaseException:
                if direct_pair is not None:
                    provisional.remove()
                raise
            return {"status": "discovered", "chargers": [charger_id], "result": result.to_json()}


def _run_wired_service(*, scope, policy, data_dir, persistent_dir, interface,
                       listen_port, tcp_seconds, connect_timeout):
    """Keep the shared/routed policy isolated from direct-cable repairs."""
    wired_contact.remove_probe()
    try:
        if handoff.discovered_path(persistent_dir).exists():
            receipt = handoff.load_discovered(persistent_dir)
            admitted_scope = scope or wired_contact.receipt_scope(receipt)
            if (not admitted_scope.matches(receipt, interface, listen_port)
                    or not policy.authorizes(interface)):
                raise RuntimeError("wired_contact_receipt_outside_scope")
            outcome = wired_contact.observe_persistent(
                scope=admitted_scope, receipt=receipt, data_dir=data_dir, tcp_seconds=tcp_seconds,
                connect_timeout=connect_timeout,
            )
        else:
            result = wired_contact.attempt(
                scope=scope, policy=policy, data_dir=data_dir, interface=interface,
                listen_port=listen_port, tcp_seconds=tcp_seconds, connect_timeout=connect_timeout,
            )
            receipt = getattr(result, "receipt", None)
            if receipt is not None:
                try:
                    _reject_known_lab_destination(receipt)
                    handoff._promote_persistent_adaptation(
                        persistent_dir, receipt, activate=wired_contact.promote_live,
                    )
                except BaseException:
                    wired_contact.remove_probe()
                    raise
            outcome = {"status": "discovered" if receipt else "direct",
                       "chargers": [result.charger_id]}
    except (RuntimeError, ValueError) as exc:
        reason = str(exc)
        if reason not in _DEFERRED_REASONS and reason not in wired_contact.DEFERRED_REASONS:
            raise
        _LOG.info("Discover deferred: %s", reason)
        outcome = {"status": "deferred", "reason": reason, "chargers": []}
    return outcome


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="ocpp-discover commission")
    parser.add_argument("--data-dir", required=True)
    parser.add_argument("--runtime-dir", default=_DEFAULT_RUNTIME_DIR)
    parser.add_argument("--persistent-dir", default=_DEFAULT_PERSISTENT_DIR)
    parser.add_argument("--interface", default="eth0")
    parser.add_argument("--listen-port", type=int, default=9000)
    parser.add_argument("--duplicate-recovery", nargs=2, metavar=("OLD_CIDR", "NEW_CIDR"))
    parser.add_argument("--wired-auto", action="store_true")
    parser.add_argument("--wired-scope", nargs=3, metavar=("PEER_IPV4", "LOCAL_IPV4", "CHARGER_ID"))
    parser.add_argument("--direct-pair", nargs=2, metavar=("CHARGER_IPV4", "LOCAL_TARGET_IPV4"))
    parser.add_argument("--grace-seconds", type=float, default=10.0)
    parser.add_argument("--arp-seconds", type=float, default=15.0)
    parser.add_argument("--tcp-seconds", type=float, default=15.0)
    parser.add_argument("--connect-timeout", type=float, default=30.0)
    parser.add_argument("--boot-timeout", type=float, default=_DEFAULT_BOOT_TIMEOUT)
    return parser
