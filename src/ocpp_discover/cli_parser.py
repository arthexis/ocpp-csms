"""Argument parser for the OCPP Discover command-line interface."""

from __future__ import annotations

import argparse

_DEFAULT_INTERFACE = "eth0"
_DEFAULT_SECONDS = 15.0
_MIN_REQUESTS = 2


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="ocpp-discover", description="Observe a charger-facing Ethernet endpoint.")
    subparsers = parser.add_subparsers(dest="command")
    run_parser = subparsers.add_parser("run", help="Passively inspect an existing endpoint. Use commission for adaptation.")
    run_parser.add_argument("--data-dir", required=True)
    run_parser.add_argument("--state-dir", required=True)
    run_parser.add_argument("--interface", default=_DEFAULT_INTERFACE)
    run_parser.add_argument("--listen-port", type=int, default=9000)
    run_parser.add_argument("--grace-seconds", type=float, default=10.0)
    run_parser.add_argument("--tcp-seconds", type=float, default=_DEFAULT_SECONDS)
    # Older diagnostic scripts explicitly requested these now-invariant limits.
    for flag in ("--existing-endpoint-only", "--passive-diagnostic-only"):
        run_parser.add_argument(flag, action="store_true", help=argparse.SUPPRESS)
    run_parser.add_argument(
        "--force-passive-capture",
        action="store_true",
        help="Bypass the current-session grace check and begin passive capture immediately.",
    )
    run_parser.add_argument(
        "--passive-capture-log",
        help="Write the bounded passive TCP capture to a new local file for diagnosis.",
    )
    cleanup_parser = subparsers.add_parser("cleanup", help="Remove discovery-owned redirect and address state")
    cleanup_parser.add_argument("--state-dir", required=True)
    parser.add_argument("--interface", default=_DEFAULT_INTERFACE)
    parser.add_argument("--seconds", type=float, default=_DEFAULT_SECONDS)
    parser.add_argument("--min-requests", type=int, default=_MIN_REQUESTS)
    return parser


