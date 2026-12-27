from __future__ import annotations

from pathlib import Path
from typing import NamedTuple

from ocpp_discover import persistence, redirect
from ocpp_discover.redirect import RedirectReceipt


class Configuration(NamedTuple):
    configured_matches: bool
    live_table_present: bool


def inspect_configuration(
    expected: RedirectReceipt,
    *,
    ruleset_path: str | Path = persistence.DEFAULT_RULESET_PATH,
) -> Configuration:
    """Return whether the owned persistent fragment matches and the live table exists."""
    path = Path(ruleset_path)
    configured_matches = (
        path.exists()
        and path.read_text(encoding="utf-8")
        == persistence.render_persistent_ruleset(expected)
    )
    return Configuration(configured_matches, redirect.table_exists())


def adaptation_identity(receipt: RedirectReceipt) -> tuple[object, ...]:
    requests = tuple(
        sorted(
            (request.destination_ip, request.host, request.path)
            for request in receipt.requests
        )
    )
    return (
        receipt.interface,
        receipt.source_ip,
        tuple(sorted(receipt.destination_ips)),
        receipt.destination_port,
        receipt.listen_port,
        requests,
    )
