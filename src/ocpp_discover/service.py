from __future__ import annotations

import argparse
from contextlib import nullcontext
import ipaddress
import json
import logging
import time
from pathlib import Path

from ocpp_discover import diagnosis, direct_alias, direct_first_contact, duplicate_recovery, provisional, first_contact as discover, handoff, reconcile, routed_http_policy, routed_http_runtime, wired_contact
from ocpp_csms.install_cutover import connection_markers, wait_for_reconnect

_LAB_NETWORKS = tuple(ipaddress.IPv4Network(value) for value in (
    "198.18.0.0/15",       # Benchmark / isolated test destinations
    "192.0.2.0/24",        # TEST-NET-1
    "198.51.100.0/24",     # TEST-NET-2
    "203.0.113.0/24",      # TEST-NET-3
))

_DEFAULT_PERSISTENT_DIR = "/var/lib/ocpp-discover"
_DEFAULT_RUNTIME_DIR = "/run/ocpp-discover"
_DEFAULT_BOOT_TIMEOUT = 180.0
_DEFAULT_DIAGNOSIS_SECONDS = 5.0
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
_MAX_PASSIVE_RETRY_SECONDS = 60.0


def _validate(data_dir: str | Path, chargers: tuple[str, ...], *, timeout: float) -> tuple[str, ...]:
    connections = connection_markers(data_dir, chargers)
    ocpp = handoff._ocpp_markers(data_dir, chargers)
    missing = wait_for_reconnect(data_dir, connections, timeout=timeout)
    return missing or handoff.wait_for_fresh_ocpp(data_dir, ocpp, timeout=timeout)


def _wait_for_recovery(data_dir: str | Path, persistent_dir: str | Path, receipt: object, *, diagnosis_seconds: float, timeout: float, allow_retarget: bool = True) -> dict[str, object]:
    chargers = reconcile.charger_ids(receipt)
    configuration = diagnosis.inspect_configuration(receipt)
    if not configuration.configured_matches:
        _LOG.error("Discover persistent nftables fragment does not match discovered adaptation")
    if not configuration.live_table_present:
        _LOG.error("Discover live nftables adaptation is absent")
    while True:
        evidence = diagnosis.wait_for_discovery_evidence(receipt.interface, expected=receipt)
        connections = connection_markers(data_dir, chargers)
        ocpp = handoff._ocpp_markers(data_dir, chargers)
        if not wait_for_reconnect(data_dir, connections, timeout=0):
            if not handoff.wait_for_fresh_ocpp(data_dir, ocpp, timeout=timeout):
                return {"status": "persistent", "chargers": list(chargers)}
            _LOG.error("charger reconnected without fresh inbound OCPP; returning to passive wait")
            continue
        candidate = diagnosis.observe_endpoint(receipt.interface, listen_port=receipt.listen_port, seconds=diagnosis_seconds)
        if candidate is None or diagnosis.adaptation_identity(candidate) == diagnosis.adaptation_identity(receipt):
            continue
        if not allow_retarget:
            _LOG.warning("Discover kept the configured direct pair; alternate endpoint observed")
            continue
        _LOG.error("positive endpoint contradiction observed after %s activity; attempting safe reconciliation", evidence.kind)
        candidate = reconcile.reconcile(data_dir=data_dir, persistent_dir=persistent_dir, expected=receipt, candidate=candidate, timeout=timeout)
        return {"status": "reconciled", "chargers": list(reconcile.charger_ids(candidate))}


def _observe_persistent(data_dir: str | Path, persistent_dir: str | Path, *, boot_timeout: float, diagnosis_seconds: float, validation_timeout: float, allow_retarget: bool = True) -> dict[str, object]:
    receipt = handoff.load_discovered(persistent_dir)
    chargers = reconcile.charger_ids(receipt)
    missing = _validate(data_dir, chargers, timeout=boot_timeout)
    if not missing:
        return {"status": "persistent", "chargers": list(chargers)}
    _LOG.error("expected charger(s) not observed during startup window: %s; persistent adaptation unchanged; entering passive offline wait", ", ".join(missing))
    return _wait_for_recovery(data_dir, persistent_dir, receipt, diagnosis_seconds=diagnosis_seconds, timeout=validation_timeout, **({"allow_retarget": False} if not allow_retarget else {}))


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


def _configured_link_is_down(interface: str) -> bool:
    """Only defer passive observation while a present configured link is down.

    Missing/virtual interfaces cannot authorize routed HTTP but must retain
    the pre-existing ARP/local diagnosis behavior, including hermetic tests.
    """
    if not routed_http_policy._INTERFACE.fullmatch(interface):
        return False
    state = Path("/sys/class/net") / interface / "operstate"
    try:
        return state.read_text(encoding="ascii").strip() in {"down", "dormant", "lowerlayerdown"}
    except OSError:
        return False


def _run_wired_service(*, scope, policy, data_dir, persistent_dir, interface,
                       listen_port, tcp_seconds, connect_timeout, max_cycles):
    """Keep the shared/routed policy isolated from direct-cable repairs."""
    wired_contact.remove_probe()
    cycles = 0
    while True:
        cycles += 1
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
            if max_cycles is None or cycles < max_cycles:
                time.sleep(1)
        if max_cycles is not None and cycles >= max_cycles:
            return outcome


def run_service(*, data_dir: str | Path, runtime_dir: str | Path = _DEFAULT_RUNTIME_DIR, persistent_dir: str | Path = _DEFAULT_PERSISTENT_DIR, interface: str = "eth0", listen_port: int = 9000, grace_seconds: float = 10.0, arp_seconds: float = 15.0, tcp_seconds: float = 15.0, connect_timeout: float = 30.0, boot_timeout: float = _DEFAULT_BOOT_TIMEOUT, wait_interval: float = _DEFAULT_DIAGNOSIS_SECONDS, max_cycles: int | None = None, direct_pair: tuple[str, str] | None = None, duplicate_pair: tuple[str, str] | None = None, wired_scope: wired_contact.Scope | None = None, wired_auto: bool = False, policy_path: Path | None = None):
    """Continuously observe, diagnose, and reconcile the proven charger adaptation.

    ``max_cycles`` exists only to make bounded unit tests possible. Production callers
    leave it unset, so successful discovery/validation never terminates the service.
    """
    cycles = 0
    link = Path("/sys/class/net") / interface
    if any((link / name).exists() for name in ("wireless", "phy80211")):
        raise ValueError("discover_requires_wired_interface")
    policy = routed_http_policy.load_policy(**({"path": policy_path} if policy_path else {}), default_interface=interface)
    if wired_auto or wired_scope is not None:
        if direct_pair is not None or duplicate_pair is not None:
            raise ValueError("wired_contact_conflicts_with_direct_repair")
        return _run_wired_service(
            scope=wired_scope, policy=policy, data_dir=data_dir, persistent_dir=persistent_dir,
            interface=interface, listen_port=listen_port, tcp_seconds=tcp_seconds,
            connect_timeout=connect_timeout, max_cycles=max_cycles,
        )
    # An explicit operator disable overrides default-on; a pinned ifindex still
    # guards the configured physical interface at the redirect boundary.
    authorization = routed_http_runtime.authorize_routed_http(policy, interface)

    has_receipt = handoff.discovered_path(persistent_dir).exists()
    if not has_receipt and direct_alias.claim_path(persistent_dir).exists():
        direct_alias.reconcile_claim(persistent_dir)
    if duplicate_recovery.journal(persistent_dir).exists():
        duplicate_recovery.reconcile(
            persistent_dir, handoff.load_discovered(persistent_dir) if has_receipt else None,
            pair=direct_pair, interface=interface, recovery=duplicate_pair, data_dir=data_dir,
        )
    if direct_alias.claim_path(persistent_dir).exists():
        direct_alias.reconcile_claim(
            persistent_dir, handoff.load_discovered(persistent_dir) if has_receipt else None,
            pair=direct_pair, interface=interface,
        )
    if has_receipt:
        outcome = _observe_persistent(data_dir, persistent_dir, boot_timeout=boot_timeout, diagnosis_seconds=wait_interval, validation_timeout=connect_timeout, **({"allow_retarget": False} if direct_pair is not None else {}))
    else:
        retry_seconds = max(1.0, wait_interval)
        while True:
            # Link state may be down during boot. Retry the read-only interface
            # observation rather than blocking forever with no TCP/80 authority.
            # Explicit operator disable still follows the ordinary passive path.
            if policy.enabled:
                authorization = routed_http_runtime.authorize_routed_http(policy, interface)
                if authorization is None and _configured_link_is_down(interface):
                    cycles += 1
                    if max_cycles is not None and cycles >= max_cycles:
                        return {"status": "deferred", "reason": "routed_http_interface_unavailable", "chargers": []}
                    _LOG.info("Discover configured interface %s unavailable; retry in %.0fs", interface, retry_seconds)
                    time.sleep(retry_seconds)
                    retry_seconds = min(retry_seconds * 2, _MAX_PASSIVE_RETRY_SECONDS)
                    continue
            try:
                outcome = _wait_then_discover(data_dir=data_dir, runtime_dir=runtime_dir, persistent_dir=persistent_dir, interface=interface, listen_port=listen_port, grace_seconds=grace_seconds, arp_seconds=arp_seconds, tcp_seconds=tcp_seconds, connect_timeout=connect_timeout, policy=authorization, **({"direct_pair": direct_pair} if direct_pair is not None else {}), **({"duplicate_pair": duplicate_pair} if duplicate_pair is not None else {}))
                break
            except (ValueError, RuntimeError) as exc:
                reason = str(exc)
                if reason not in _DEFERRED_REASONS:
                    raise
                cycles += 1
                # Expected, inconclusive evidence is not a service failure. Never
                # adapt the network until a single endpoint has been proven.
                if max_cycles is not None and cycles >= max_cycles:
                    return {"status": "deferred", "reason": reason, "chargers": []}
                _LOG.info("Discover deferred: %s; retry in %.0fs", reason, retry_seconds)
                time.sleep(retry_seconds)
                retry_seconds = min(retry_seconds * 2, _MAX_PASSIVE_RETRY_SECONDS)

    cycles += 1
    if max_cycles is not None and cycles >= max_cycles:
        return outcome

    while True:
        receipt = handoff.load_discovered(persistent_dir)
        outcome = _wait_for_recovery(data_dir, persistent_dir, receipt, diagnosis_seconds=wait_interval, timeout=connect_timeout, **({"allow_retarget": False} if direct_pair is not None else {}))
        cycles += 1
        if max_cycles is not None and cycles >= max_cycles:
            return outcome


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m ocpp_discover service", description="Continuously observe, diagnose, and safely reconcile a persistent OCPP adaptation.")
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
    parser.add_argument("--wait-interval", type=float, default=_DEFAULT_DIAGNOSIS_SECONDS)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    logging.basicConfig(level=logging.INFO)
    try:
        outcome = run_service(data_dir=args.data_dir, runtime_dir=args.runtime_dir, persistent_dir=args.persistent_dir, interface=args.interface, listen_port=args.listen_port, grace_seconds=args.grace_seconds, arp_seconds=args.arp_seconds, tcp_seconds=args.tcp_seconds, connect_timeout=args.connect_timeout, boot_timeout=args.boot_timeout, wait_interval=args.wait_interval, direct_pair=tuple(args.direct_pair) if args.direct_pair else None, duplicate_pair=tuple(args.duplicate_recovery) if args.duplicate_recovery else None, wired_scope=wired_contact.Scope(*args.wired_scope) if args.wired_scope else None, wired_auto=args.wired_auto)
    except (RuntimeError, ValueError, OSError) as exc:
        _LOG.error("%s", exc)
        return 1
    print(json.dumps(outcome, indent=2, sort_keys=True))
    return 0
