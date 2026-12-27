from __future__ import annotations

import math
import ipaddress
import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path

from ocpp_discover import redirect as redirect_tools
from ocpp_discover import network
from ocpp_discover.redirect import RedirectReceipt, WebSocketRequest
from ocpp_discover.models import AddressClaim, DiscoveryCandidate, DiscoveryResult
from ocpp_discover.arp import discover_candidate
from ocpp_discover.capture import _INTERFACE, _bounded_tcpdump, capture_arp, capture_tcp, capture_passive_tcp
from ocpp_discover.cli_parser import build_parser
from ocpp_discover.websocket import _TCP_PACKET, _validate_candidate, _tcp_blocks, _websocket_receipt, parse_tcp_websocket, parse_passive_websocket
from ocpp_csms.status import appliance_status

_DEFAULT_INTERFACE = "eth0"
_DEFAULT_SECONDS = 15.0
_MIN_REQUESTS = 2
_ADDRESS_STATE = "address.json"
_DISCOVERY_STATE = "discovery.json"
_REDIRECT_STATE = "redirect.json"

_MAC = re.compile(r"^[0-9a-f]{2}(?::[0-9a-f]{2}){5}$", re.IGNORECASE)



def discover(*, interface: str = _DEFAULT_INTERFACE, seconds: float = _DEFAULT_SECONDS, min_requests: int = _MIN_REQUESTS) -> DiscoveryCandidate:
    return discover_candidate(capture_arp(interface, seconds), interface=interface, min_requests=min_requests)


def require_root() -> None:
    if os.geteuid() != 0:
        raise RuntimeError("root_required")


# Forwarding entry points preserve the discovery API and test injection seams.
_require_ip = network.require_ip
_ip_error = network.ip_error
_ipv4_addresses = network.ipv4_addresses


def _run_ip(command: list[str]) -> subprocess.CompletedProcess[str]:
    _require_ip()
    return subprocess.run(command, text=True, capture_output=True, check=False)


def interface_addresses(interface: str) -> set[str]:
    return network.interface_addresses(interface, run=_run_ip)


def host_addresses() -> set[str]:
    return network.host_addresses(run=_run_ip)


def _claim_path(state_dir: str | Path) -> Path:
    return Path(state_dir).expanduser() / _ADDRESS_STATE


def load_address_claim(state_dir: str | Path) -> AddressClaim:
    path = _claim_path(state_dir)
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        interface = str(payload["interface"])
        address = str(ipaddress.ip_address(payload["address"]))
    except FileNotFoundError:
        raise RuntimeError("address_claim_not_found") from None
    except (json.JSONDecodeError, KeyError, TypeError, ValueError):
        raise RuntimeError("invalid_address_claim") from None
    if not _INTERFACE.fullmatch(interface) or ":" in address:
        raise RuntimeError("invalid_address_claim")
    return AddressClaim(interface=interface, address=address)


def cleanup_address(state_dir: str | Path) -> AddressClaim:
    require_root()
    path = _claim_path(state_dir)
    claim = load_address_claim(state_dir)
    if claim.address in interface_addresses(claim.interface):
        result = _run_ip(["ip", "address", "del", f"{claim.address}/32", "dev", claim.interface])
        if result.returncode != 0:
            raise _ip_error(result, "address_remove_failed")
    path.unlink()
    return claim



def _write_capture_log(path: str | Path, capture: str) -> None:
    """Preserve a diagnostic capture without overwriting an earlier result."""
    destination = Path(path).expanduser()
    destination.parent.mkdir(parents=True, exist_ok=True)
    try:
        with destination.open("x", encoding="utf-8") as handle:
            handle.write(capture)
    except FileExistsError:
        raise RuntimeError("capture_log_exists") from None


def discover_tcp(candidate: DiscoveryCandidate, *, listen_port: int, seconds: float = _DEFAULT_SECONDS) -> RedirectReceipt:
    return parse_tcp_websocket(capture_tcp(candidate, seconds), candidate, listen_port=listen_port)


def discover_existing_endpoint(
    *,
    interface: str,
    listen_port: int,
    seconds: float = _DEFAULT_SECONDS,
    capture_log: str | Path | None = None,
) -> RedirectReceipt | None:
    local_addresses = host_addresses()
    capture = capture_passive_tcp(interface, seconds)
    if capture_log is not None:
        _write_capture_log(capture_log, capture)
    try:
        return parse_passive_websocket(
            capture,
            interface=interface,
            local_addresses=local_addresses,
            listen_port=listen_port,
        )
    except ValueError as exc:
        if str(exc) == "no_plaintext_websocket_upgrade":
            return None
        raise


def connected_chargers(data_dir: str | Path) -> list[str]:
    return [item.charger_id for item in appliance_status(data_dir).get("chargers", []) if item.connected]


def wait_for_charger(data_dir: str | Path, timeout: float, poll_interval: float = 0.5) -> str | None:
    if timeout < 0 or poll_interval <= 0:
        raise ValueError("invalid_wait_interval")
    deadline = time.monotonic() + timeout
    while True:
        chargers = connected_chargers(data_dir)
        if chargers:
            return chargers[0]
        if time.monotonic() >= deadline:
            return None
        time.sleep(min(poll_interval, max(0.0, deadline - time.monotonic())))


def _state_path(state_dir: str | Path) -> Path:
    return Path(state_dir).expanduser() / _DISCOVERY_STATE


def _redirect_path(state_dir: str | Path) -> Path:
    return Path(state_dir).expanduser() / _REDIRECT_STATE


def _refuse_stale_files(state_dir: str | Path) -> None:
    root = Path(state_dir).expanduser()
    if any((root / name).exists() for name in (_DISCOVERY_STATE, _ADDRESS_STATE, _REDIRECT_STATE)):
        raise RuntimeError("discovery_state_exists")


def cleanup_discovery(state_dir: str | Path) -> None:
    require_root()
    root = Path(state_dir).expanduser()
    errors: list[str] = []
    if _redirect_path(root).exists():
        try:
            if redirect_tools.table_exists():
                redirect_tools.remove_redirect(root)
            else:
                _redirect_path(root).unlink()
        except (RuntimeError, ValueError) as exc:
            errors.append(str(exc))
    if _claim_path(root).exists():
        try:
            cleanup_address(root)
        except (RuntimeError, ValueError) as exc:
            errors.append(str(exc))
    _state_path(root).unlink(missing_ok=True)
    if errors:
        raise RuntimeError("; ".join(errors))


def run_discovery(
    *,
    data_dir: str | Path,
    state_dir: str | Path,
    interface: str = _DEFAULT_INTERFACE,
    listen_port: int = 9000,
    grace_seconds: float = 10.0,
    tcp_seconds: float = _DEFAULT_SECONDS,
    poll_interval: float = 0.5,
    force_passive_capture: bool = False,
    passive_capture_log: str | Path | None = None,
) -> DiscoveryResult:
    """Observe once. Only managed commissioning can install new adaptation."""
    require_root()
    if not math.isfinite(tcp_seconds) or not 0 < tcp_seconds <= 30:
        raise ValueError("invalid_capture_window")
    if not math.isfinite(grace_seconds) or not 0 <= grace_seconds <= 30:
        raise ValueError("invalid_grace_window")
    _refuse_stale_files(state_dir)
    if not force_passive_capture:
        existing = wait_for_charger(data_dir, grace_seconds, poll_interval)
        if existing:
            return DiscoveryResult("already_connected", existing)
    if redirect_tools.table_exists():
        raise RuntimeError("redirect_table_exists")

    receipt = discover_existing_endpoint(
        interface=interface, listen_port=listen_port, seconds=tcp_seconds,
        capture_log=passive_capture_log,
    )
    if receipt is None:
        raise RuntimeError("no_existing_endpoint_websocket_upgrade")
    return DiscoveryResult("existing_endpoint_observed", None, None, receipt)


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "run":
        try:
            result = run_discovery(
                data_dir=args.data_dir,
                state_dir=args.state_dir,
                interface=args.interface,
                listen_port=args.listen_port,
                grace_seconds=args.grace_seconds,
                tcp_seconds=args.tcp_seconds,
                force_passive_capture=args.force_passive_capture,
                passive_capture_log=args.passive_capture_log,
            )
        except (RuntimeError, ValueError) as exc:
            print(str(exc))
            return 1
        print(json.dumps(result.to_json(), indent=2, sort_keys=True))
        return 0
    if args.command == "cleanup":
        try:
            cleanup_discovery(args.state_dir)
        except (RuntimeError, ValueError) as exc:
            print(str(exc))
            return 1
        print("discovery state removed")
        return 0
    try:
        candidate = discover(interface=args.interface, seconds=args.seconds, min_requests=args.min_requests)
    except (RuntimeError, ValueError) as exc:
        print(str(exc))
        return 1
    print(json.dumps(candidate.to_json(), indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
