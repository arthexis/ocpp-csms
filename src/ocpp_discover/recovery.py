"""Discover's read-only recovery decision for an optional durable adaptation."""
from pathlib import Path
import os
import stat

from . import direct_alias, duplicate_recovery, handoff, persistence


def _stamp(path):
    if path.parent.resolve(strict=False) != path.parent:
        raise ValueError("unsafe_discover_parent")
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError("unsafe_discover_state")
    return (info.st_dev, info.st_ino, info.st_ctime_ns, info.st_size)


def _observe(state, runtime, rules):
    receipt = handoff.discovered_path(state)
    paths = [receipt, direct_alias.claim_path(state), duplicate_recovery.journal(state),
             rules, runtime / "address.json", handoff.redirect_path(runtime),
             handoff.receipt_path(runtime)]
    return tuple(_stamp(path) for path in paths)


def _empty_rules(path, stamp):
    if stamp is None:
        return True
    data = persistence.EMPTY_RULESET.encode()
    if stamp[-1] != len(data):
        return False
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(fd)
        if (info.st_dev, info.st_ino, info.st_ctime_ns, info.st_size) != stamp:
            raise ValueError("discover_state_changed")
        return stream.read(len(data)+1)==data


def inspect_recovery(*, persistent_dir, runtime_dir, receipt_expected, live_table):
    """Classify without commissioning, creating state or modifying networking.

    The site supplies its bounded read-only observation of the Discover table
    and explicit role expectation. None means that prior intent is unknown.
    """
    if receipt_expected is not None and type(receipt_expected) is not bool:
        raise ValueError("invalid_discover_expectation")
    state, runtime = Path(persistent_dir), Path(runtime_dir)
    rules = persistence.DEFAULT_RULESET_PATH
    before = _observe(state,runtime,rules)
    receipt, alias, duplicate, config, *transitions = before
    if alias or duplicate or any(transitions):
        raise ValueError("discover_additional_ownership_state")
    if receipt:
        if receipt_expected is False:
            raise ValueError("unexpected_discover_adaptation")
        handoff.validate_discovered_redirect(handoff.load_discovered(state))
        decision = "receipt-required"
    else:
        if receipt_expected is True:
            raise ValueError("required_discover_receipt_missing")
        if not _empty_rules(rules,config) or live_table() is not False:
            raise ValueError("unproven_discover_adaptation")
        decision = "unconfigured" if receipt_expected is False else "absence-unconfirmed"
    if before != _observe(state,runtime,rules):
        raise ValueError("discover_state_changed")
    return decision


def verify_unconfigured_copy(root):
    """Validate the standard offline layout only. Never inspect the live host."""
    root = Path(root)
    if root == Path("/") or root.resolve(strict=True)!=root or not root.is_dir():
        raise ValueError("isolated_root_required")
    state = root/"var/lib/ocpp-discover"
    runtime = root/"run/ocpp-discover"
    rules = root/"etc/ocpp-discover/nftables.conf"
    before = _observe(state,runtime,rules)
    receipt, alias, duplicate, config, *transitions = before
    if (receipt or alias or duplicate or any(transitions) or not _empty_rules(rules,config)
            or before != _observe(state,runtime,rules)):
        raise ValueError("unexpected_discover_adaptation")
    return True
