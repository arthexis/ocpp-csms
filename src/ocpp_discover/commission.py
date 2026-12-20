"""One explicitly requested commissioning attempt using modern proof paths."""
from __future__ import annotations

import json
import math
from pathlib import Path
import signal
import subprocess

from ocpp_discover import (
    capture, diagnosis, discover, first_contact, handoff, lifecycle,
    provisional, reconcile, routed_http_policy, routed_http_runtime, service,
    storage_contract, wired_contact,
)


def _deferred(reason: str) -> dict[str, object]:
    return {"status": "deferred", "reason": reason, "chargers": []}


def commission(*, data_dir, runtime_dir, persistent_dir, interface, listen_port,
               grace_seconds=10.0, arp_seconds=15.0, tcp_seconds=15.0,
               connect_timeout=30.0, boot_timeout=30.0,
               direct_pair=None, duplicate_pair=None, wired_scope=None, wired_auto=False):
    """Finish after one bounded attempt; never enter the resident recovery loop."""
    for duration in (arp_seconds, tcp_seconds, connect_timeout, boot_timeout):
        if not math.isfinite(duration) or not 1 <= duration <= 30:
            raise ValueError("invalid_commission_window")
    if not math.isfinite(grace_seconds) or not 0 <= grace_seconds <= 30:
        raise ValueError("invalid_commission_grace")
    if not 1 <= listen_port <= 65535:
        raise ValueError("invalid_listen_port")
    if not discover._INTERFACE.fullmatch(interface) or interface.startswith("-") or interface in {"lo", "any"}:
        raise ValueError("invalid_interface")
    link = Path("/sys/class/net") / interface
    if any((link / name).exists() for name in ("wireless", "phy80211")):
        raise ValueError("discover_requires_wired_interface")
    if (wired_auto or wired_scope) and (direct_pair or duplicate_pair):
        raise ValueError("wired_contact_conflicts_with_direct_repair")

    lifecycle.restore_addresses(
        persistent_dir=persistent_dir, runtime_dir=runtime_dir, data_dir=data_dir,
        interface=interface, direct_pair=direct_pair, duplicate_pair=duplicate_pair,
        listen_port=listen_port,
    )
    policy = routed_http_policy.load_policy(default_interface=interface)
    if wired_auto or wired_scope is not None:
        return service._run_wired_service(
            scope=wired_scope, policy=policy, data_dir=data_dir,
            persistent_dir=persistent_dir, interface=interface, listen_port=listen_port,
            tcp_seconds=tcp_seconds, connect_timeout=connect_timeout, max_cycles=1,
        )

    if handoff.discovered_path(persistent_dir).exists():
        receipt = handoff.load_discovered(persistent_dir)
        if receipt.interface != interface or receipt.listen_port != listen_port:
            raise RuntimeError("commission_receipt_outside_scope")
        config = diagnosis.inspect_configuration(receipt)
        if not config.configured_matches or not config.live_table_present:
            raise RuntimeError("persistent_adaptation_requires_review")
        chargers = reconcile.charger_ids(receipt)
        missing = service._validate(data_dir, chargers, timeout=boot_timeout)
        if missing:
            return _deferred("fresh_connection_or_ocpp_unobserved")
        return {"status": "persistent", "chargers": list(chargers)}

    authorization = routed_http_runtime.authorize_routed_http(policy, interface)
    try:
        if direct_pair is not None:
            return service._wait_then_discover(
                data_dir=data_dir, runtime_dir=runtime_dir, persistent_dir=persistent_dir,
                interface=interface, listen_port=listen_port, grace_seconds=grace_seconds,
                arp_seconds=arp_seconds, tcp_seconds=tcp_seconds, connect_timeout=connect_timeout,
                policy=authorization, direct_pair=direct_pair, duplicate_pair=duplicate_pair,
            )
        if duplicate_pair is not None:
            raise ValueError("duplicate_recovery_requires_explicit_csms_target")
        # Generic first contact is deliberately limited to modern exact SYN proof.
        # Unresolved ARP needs an explicit direct-pair, not the legacy unowned /32.
        observed = capture._bounded_tcpdump(
            ["tcpdump", "-p", "-i", interface, "-l", "-nn", "-c", "256",
             "tcp[tcpflags] & (tcp-syn|tcp-ack) == tcp-syn"], tcp_seconds,
        )
        packets = list(discover._TCP_PACKET.finditer(observed))
        if len(packets) >= 256:
            return _deferred("commission_capture_saturated")
        candidate = provisional.local_syn_candidate(
            observed, interface=interface, listen_port=listen_port,
            routed_http_policy=authorization,
        )
        if candidate is None or sum(
            (p.group("src"), p.group("dst"), int(p.group("dst_port"))) ==
            (candidate.source_ip, candidate.destination_ip, candidate.destination_port)
            for p in packets
        ) < 2:
            return _deferred("no_repeated_supported_syn_use_wired_or_direct_profile")
        result = first_contact._run_local_syn_discovery(
            initial_evidence=observed, candidate=candidate, data_dir=data_dir,
            tcp_seconds=tcp_seconds, connect_timeout=connect_timeout,
            routed_http_authorization=authorization,
        )
        try:
            service._reject_known_lab_destination(result.receipt)
            handoff._promote_persistent_adaptation(persistent_dir, result.receipt)
        except BaseException:
            provisional.remove()
            raise
        return {"status": "discovered", "chargers": [result.charger_id]}
    except (RuntimeError, ValueError) as exc:
        if str(exc) in service._DEFERRED_REASONS or str(exc) == "ambiguous_local_syn_candidates":
            return _deferred(str(exc))
        raise


def main(argv=None) -> int:
    parser = service.build_parser()
    parser.prog = "ocpp-discover commission"
    parser.description = "Perform one bounded, session-proven commissioning attempt."
    parser.set_defaults(boot_timeout=30.0)
    args = parser.parse_args(argv)
    # Production invocation is managed by the existing systemd unit. Validate
    # the active database here too, so manual CLI use cannot target stale data.
    def terminate(signum, frame):
        raise SystemExit(128 + signum)
    old_handler = signal.signal(signal.SIGTERM, terminate)
    try:
        discover.require_root()
        result = subprocess.run(
            ["systemctl", "show", "ocpp-csms.service", "-p", "MainPID", "--value"],
            check=True, capture_output=True, text=True, timeout=10,
        )
        storage_contract.validate_storage(args.data_dir, int(result.stdout.strip()))
        outcome = commission(
            data_dir=args.data_dir, runtime_dir=args.runtime_dir,
            persistent_dir=args.persistent_dir, interface=args.interface,
            listen_port=args.listen_port, grace_seconds=args.grace_seconds,
            arp_seconds=args.arp_seconds, tcp_seconds=args.tcp_seconds,
            connect_timeout=args.connect_timeout, boot_timeout=args.boot_timeout,
            direct_pair=tuple(args.direct_pair) if args.direct_pair else None,
            duplicate_pair=tuple(args.duplicate_recovery) if args.duplicate_recovery else None,
            wired_auto=args.wired_auto,
            wired_scope=wired_contact.Scope(*args.wired_scope) if args.wired_scope else None,
        )
    except (RuntimeError, ValueError, OSError, subprocess.SubprocessError) as exc:
        print(json.dumps({"status": "error", "reason": str(exc)}))
        return 1
    finally:
        signal.signal(signal.SIGTERM, old_handler)
    print(json.dumps(outcome, sort_keys=True))
    return 3 if outcome["status"] == "deferred" else 0


def invoke(argv):
    """Use the managed one-shot unit: one invocation and one schema-handoff owner."""
    if argv in (["-h"], ["--help"]):
        print("usage: sudo ocpp-discover commission (requires on_demand lifecycle)")
        return 0
    if argv:
        print("Configure the commissioning profile with Ansible, not CLI overrides.")
        return 2
    try:
        discover.require_root()
        kind = subprocess.run(
            ["systemctl", "show", "ocpp-discover.service", "-p", "Type", "--value"],
            check=True, capture_output=True, text=True, timeout=10,
        )
        if kind.stdout.strip() != "oneshot":
            raise RuntimeError("commission_requires_on_demand_lifecycle")
        result = subprocess.run(["systemctl", "start", "ocpp-discover.service"], check=False)
        if result.returncode:
            return result.returncode
        # systemd treats a deferred attempt as a successful *unit lifecycle*.
        # Preserve the explicit attempt's outcome at the operator CLI boundary.
        status = subprocess.run(
            ["systemctl", "show", "ocpp-discover.service", "-p", "ExecMainStatus", "--value"],
            check=True, capture_output=True, text=True, timeout=10,
        ).stdout.strip()
        if status == "3":
            return 3
        if status == "0":
            return 0
        raise RuntimeError("unexpected_commission_exit_status")
    except (RuntimeError, OSError, subprocess.SubprocessError) as exc:
        print(str(exc))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
