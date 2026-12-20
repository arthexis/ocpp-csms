from __future__ import annotations

import argparse
import json
from pathlib import Path

from ocpp_discover import diagnosis, direct_alias, duplicate_recovery, handoff, persistence, redirect, wired_contact

DEFAULT_PERSISTENT_DIR = Path("/var/lib/ocpp-discover")


def prepare_persistent_state_report(
    *, persistent_dir: str | Path = DEFAULT_PERSISTENT_DIR
) -> dict[str, object]:
    """Validate Discover state and report static nftables integration changes."""
    path = handoff.discovered_path(persistent_dir)
    if path.exists():
        handoff.load_discovered(persistent_dir)
        state = "preserved"
    else:
        state = "absent"
    created_ruleset, changed_include = persistence.prepare_nftables_integration()
    return {
        "state": state,
        "created_ruleset": created_ruleset,
        "changed_include": changed_include,
        "changed": created_ruleset or changed_include,
    }




def remove_persistent_state(*, persistent_dir: str | Path = DEFAULT_PERSISTENT_DIR) -> tuple[Path, ...]:
    """Remove only Discover-owned durable state and persistent nftables integration."""
    removed: list[Path] = []
    root = Path(persistent_dir).expanduser()
    if direct_alias.release(root):
        removed.append(direct_alias.claim_path(root))
    if duplicate_recovery.release(root):
        removed.append(duplicate_recovery.journal(root))
    path = handoff.discovered_path(root)
    if path.exists():
        path.unlink()
        removed.append(path)
    try:
        root.rmdir()
    except OSError:
        pass

    ruleset = persistence.DEFAULT_RULESET_PATH
    if persistence.remove_ruleset(ruleset_path=ruleset):
        removed.append(ruleset)
    persistence.remove_nftables_include()
    return tuple(removed)


def check_on_demand(*, persistent_dir, runtime_dir, require_live=False,
                    interface=None, listen_port=None, direct_pair=None, duplicate_pair=None) -> None:
    """Refuse ambiguous inherited address ownership; never remove a legacy claim."""
    if (Path(runtime_dir) / "address.json").exists():
        raise RuntimeError("legacy_address_claim_requires_migration")
    path = handoff.discovered_path(persistent_dir)
    has_journal = (direct_alias.claim_path(persistent_dir).exists()
                   or duplicate_recovery.journal(persistent_dir).exists())
    if not path.exists():
        if (has_journal or redirect.table_exists()
                or (persistence.DEFAULT_RULESET_PATH.exists()
                    and persistence.DEFAULT_RULESET_PATH.read_text() != persistence.EMPTY_RULESET)):
            raise RuntimeError("unproven_adaptation_requires_review")
        return
    receipt = handoff.load_discovered(persistent_dir)
    if ((interface is not None and receipt.interface != interface)
            or (listen_port is not None and receipt.listen_port != listen_port)):
        raise RuntimeError("commission_receipt_outside_scope")
    if has_journal:
        alias = direct_alias._read(persistent_dir)
        duplicate = duplicate_recovery._read(persistent_dir)
        if alias is not None and (interface != alias.interface
                or direct_pair not in {(alias.peer, alias.target), (alias.peer, "auto")}
                or not direct_alias._matches(alias, receipt)):
            raise RuntimeError("direct_claim_scope_changed")
        if duplicate is not None and (interface != duplicate.interface
                or duplicate_pair != (duplicate.old, duplicate.new)
                or direct_pair != (receipt.source_ip, duplicate.target)
                or not duplicate_recovery._matches(duplicate, receipt)):
            raise RuntimeError("duplicate_recovery_scope_changed")
    config = diagnosis.inspect_configuration(receipt)
    if not config.configured_matches:
        raise RuntimeError("persistent_adaptation_requires_review")
    if require_live and not config.live_table_present:
        raise RuntimeError("persistent_live_adaptation_missing")
    if config.live_table_present:
        # Legacy multi-destination or duplicate live redirects require manual
        # reconciliation; never silently adopt them when retiring the daemon.
        if len(receipt.destination_ips) != 1:
            raise RuntimeError("legacy_multi_destination_requires_review")
        wired_contact._verify_live(receipt)


def restore_addresses(*, persistent_dir, runtime_dir, data_dir, interface,
                      direct_pair=None, duplicate_pair=None, require_live=False, listen_port=None) -> dict[str, object]:
    """Restore only previously proven address journals, not discover new endpoints."""
    check_on_demand(persistent_dir=persistent_dir, runtime_dir=runtime_dir,
                    require_live=require_live, interface=interface, listen_port=listen_port,
                    direct_pair=direct_pair, duplicate_pair=duplicate_pair)
    alias = direct_alias.claim_path(persistent_dir).exists()
    duplicate = duplicate_recovery.journal(persistent_dir).exists()
    if not alias and not duplicate:
        return {"status": "no_address_journal"}
    receipt = handoff.load_discovered(persistent_dir)
    if duplicate:
        duplicate_recovery.reconcile(persistent_dir, receipt, interface=interface,
                                     pair=direct_pair, recovery=duplicate_pair, data_dir=data_dir)
    if alias:
        direct_alias.reconcile_claim(persistent_dir, receipt, pair=direct_pair, interface=interface)
    return {"status": "restored", "alias": alias, "duplicate": duplicate}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Manage OCPP Discover persistent state ownership.")
    subparsers = parser.add_subparsers(dest="command", required=True)
    prepare = subparsers.add_parser("prepare")
    prepare.add_argument("--persistent-dir", default=str(DEFAULT_PERSISTENT_DIR))
    prepare.add_argument("-j", "--json", action="store_true")
    check = subparsers.add_parser("check-on-demand")
    check.add_argument("--persistent-dir", default=str(DEFAULT_PERSISTENT_DIR))
    check.add_argument("--runtime-dir", default="/run/ocpp-discover")
    check.add_argument("--require-live", action="store_true")
    check.add_argument("--interface")
    check.add_argument("--listen-port", type=int)
    check.add_argument("--direct-pair", nargs=2)
    check.add_argument("--duplicate-recovery", nargs=2)
    restore = subparsers.add_parser("restore-addresses")
    restore.add_argument("--persistent-dir", default=str(DEFAULT_PERSISTENT_DIR))
    restore.add_argument("--runtime-dir", default="/run/ocpp-discover")
    restore.add_argument("--data-dir", required=True)
    restore.add_argument("--interface", required=True)
    restore.add_argument("--listen-port", type=int)
    restore.add_argument("--direct-pair", nargs=2)
    restore.add_argument("--duplicate-recovery", nargs=2)
    remove = subparsers.add_parser("remove")
    remove.add_argument("--persistent-dir", default=str(DEFAULT_PERSISTENT_DIR))
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.command == "prepare":
            report = prepare_persistent_state_report(persistent_dir=args.persistent_dir)
            if args.json:
                print(json.dumps(report, sort_keys=True))
            else:
                print(report["state"])
        elif args.command == "check-on-demand":
            check_on_demand(persistent_dir=args.persistent_dir, runtime_dir=args.runtime_dir,
                            require_live=args.require_live, interface=args.interface, listen_port=args.listen_port,
                            direct_pair=tuple(args.direct_pair) if args.direct_pair else None,
                            duplicate_pair=tuple(args.duplicate_recovery) if args.duplicate_recovery else None)
        elif args.command == "restore-addresses":
            report = restore_addresses(
                persistent_dir=args.persistent_dir, runtime_dir=args.runtime_dir,
                data_dir=args.data_dir, interface=args.interface,
                direct_pair=tuple(args.direct_pair) if args.direct_pair else None,
                duplicate_pair=tuple(args.duplicate_recovery) if args.duplicate_recovery else None,
                require_live=True, listen_port=args.listen_port,
            )
            print(json.dumps(report, sort_keys=True))
        else:
            remove_persistent_state(persistent_dir=args.persistent_dir)
            print("persistent discovery state removed")
    except (RuntimeError, ValueError, OSError) as exc:
        print(str(exc))
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
