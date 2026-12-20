from __future__ import annotations

import argparse
import sys

from ocpp_discover import commission, dhcp_observe, direct_evidence, discover, duplicate_ip, operator, service, tls_observe


def _help_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ocpp-discover",
        description="Commission and inspect OCPP charger network adaptation.",
    )
    parser.add_argument(
        "command",
        nargs="?",
        help="status, diagnostics, commission, service, run, cleanup, dhcp-observe, direct-observe, duplicate-observe, or tls-observe",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    """Dispatch the installed OCPP Discover command surface."""
    arguments = list(sys.argv[1:] if argv is None else argv)
    if not arguments:
        _help_parser().print_help()
        return 0

    command = arguments[0]
    if command in {"status", "diagnostics"}:
        return operator.main(arguments)
    if command == "dhcp-observe":
        return dhcp_observe.main(arguments[1:])
    if command == "direct-observe":
        return direct_evidence.main(arguments[1:])
    if command == "duplicate-observe":
        return duplicate_ip.main(arguments[1:])
    if command == "tls-observe":
        return tls_observe.main(arguments[1:])
    if command == "commission":
        return commission.invoke(arguments[1:])
    if command == "service":
        return service.main(arguments[1:])
    if command in {"run", "cleanup"}:
        return discover.main(arguments)
    if command in {"-h", "--help"}:
        _help_parser().print_help()
        return 0

    print(f"Unknown command: {command}", file=sys.stderr)
    _help_parser().print_help(sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
