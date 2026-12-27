"""Revalidation cannot replace or repair a stored endpoint."""
from types import SimpleNamespace

import pytest

from ocpp_discover import diagnosis, handoff, reconcile, wired_contact
from tests.ocpp_discover.helpers import make_receipt


def test_identity_requires_a_charger():
    receipt = SimpleNamespace(requests=[SimpleNamespace(path="/")])
    with pytest.raises(RuntimeError, match="discovered_receipt_missing_charger_identity"):
        reconcile.charger_ids(receipt)


@pytest.mark.parametrize("configured, live", [(True, False), (False, True), (False, False)])
def test_drift_blocks_wired_capture_and_repair(tmp_path, monkeypatch, configured, live):
    receipt = make_receipt()
    handoff.persist_discovered(tmp_path, receipt)
    path = handoff.discovered_path(tmp_path)
    original = path.read_bytes()

    def forbidden(*args, **kwargs):
        pytest.fail("unexpected capture or network mutation")

    monkeypatch.setattr(wired_contact, "guard", lambda *a, **kw: 1)
    monkeypatch.setattr(diagnosis, "inspect_configuration",
                        lambda r: diagnosis.Configuration(configured, live))
    monkeypatch.setattr(wired_contact.redirect, "_run_nft", forbidden)
    monkeypatch.setattr(wired_contact, "capture", forbidden)
    with pytest.raises(RuntimeError, match="wired_contact_persistent_mismatch"):
        wired_contact.observe_persistent(
            scope=wired_contact.receipt_scope(receipt), receipt=receipt,
            data_dir=tmp_path, tcp_seconds=1, connect_timeout=1,
        )
    assert path.read_bytes() == original
