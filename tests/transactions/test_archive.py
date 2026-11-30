"""JSON archive is a best-effort diagnostic projection, not a transaction authority."""
import json

import pytest

from ocpp_csms.transactions.archive import TransactionArchive
from ocpp_csms.evidence.store import EventStore
from ocpp_csms.transactions.query import TransactionQuery


START = {"connector_id": 1, "id_tag": "card", "meter_start": 100, "timestamp": "2026-10-03T10:00:00Z"}


def records(root):
    return [json.loads(path.read_text(encoding="utf-8"))
            for path in (root / "transactions").glob("*/*.json")]


@pytest.mark.asyncio
async def test_diagnostic_start_uses_sqlite_assigned_id(tmp_path):
    archive = TransactionArchive(tmp_path)
    await archive.diagnostic_start("charger-a", START, 225)
    assert len(records(tmp_path)) == 1
    assert records(tmp_path)[0]["transaction_id"] == 225
    assert records(tmp_path)[0]["start"] == START


@pytest.mark.asyncio
async def test_diagnostic_start_is_idempotent_across_restart(tmp_path):
    await TransactionArchive(tmp_path).diagnostic_start("charger-a", START, 225)
    await TransactionArchive(tmp_path).diagnostic_start("charger-a", START, 225)
    assert len(records(tmp_path)) == 1


def test_unknown_transaction_does_not_create_archive(tmp_path):
    store = EventStore(tmp_path)
    store.commit_transaction_evidence("charger-a", "MeterValues", {"transaction_id": 225, "meter_value": []})
    store.commit_transaction_evidence("charger-a", "StopTransaction", {"transaction_id": 225, "meter_stop": 200, "timestamp": "2026-10-03T10:10:00Z"})
    assert records(tmp_path) == []
    assert TransactionQuery(tmp_path).get(225) is None


@pytest.mark.asyncio
async def test_matching_evidence_updates_sqlite_not_diagnostic(tmp_path):
    store = EventStore(tmp_path)
    tx = store.commit_start("charger-a", START)
    await TransactionArchive(tmp_path).diagnostic_start("charger-a", START, tx)
    original = records(tmp_path)[0]
    store.commit_transaction_evidence("charger-a", "MeterValues", {"transaction_id": tx, "connector_id": 1, "meter_value": []})
    store.commit_transaction_evidence("charger-a", "StopTransaction", {"transaction_id": tx, "meter_stop": 200, "timestamp": "2026-10-03T10:10:00Z"})
    assert records(tmp_path)[0] == original
    assert TransactionQuery(tmp_path).get(tx).record["stop"]["meter_stop"] == 200


@pytest.mark.asyncio
async def test_conflicting_diagnostic_evidence_does_not_mutate_record(tmp_path):
    store = EventStore(tmp_path)
    tx = store.commit_start("charger-a", START)
    await TransactionArchive(tmp_path).diagnostic_start("charger-a", START, tx)
    original = records(tmp_path)[0]
    store.commit_transaction_evidence("charger-b", "StopTransaction", {"transaction_id": tx, "meter_stop": 200, "timestamp": "2026-10-03T10:10:00Z"})
    assert records(tmp_path)[0] == original
    assert TransactionQuery(tmp_path).get(tx).record["stop"] is None
