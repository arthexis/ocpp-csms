"""Read charger identities from a proven receipt without retargeting it."""
from __future__ import annotations

from ocpp_discover.redirect import RedirectReceipt


def charger_ids(receipt: RedirectReceipt) -> tuple[str, ...]:
    ids = {request.path.rstrip("/").rsplit("/", 1)[-1] for request in receipt.requests}
    ids.discard("")
    if not ids:
        raise RuntimeError("discovered_receipt_missing_charger_identity")
    return tuple(sorted(ids))
