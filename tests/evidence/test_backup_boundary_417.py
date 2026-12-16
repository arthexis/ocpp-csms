import hashlib
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from ocpp_csms.evidence.store import EventStore
from ocpp_csms.evidence import backup


def test_snapshot_is_consistent_and_writers_continue(tmp_path, monkeypatch):
    store = EventStore(tmp_path / "source")
    stage = tmp_path / "stage"
    stage.mkdir(mode=0o700)
    payload = {"connector_id":1,"id_tag":"fixture","meter_start":0,
               "timestamp":"2026-12-16T00:00:00Z"}
    tx = store.commit_start("fixture",payload)
    original = backup.sqlite3.connect
    triggered = False
    # Inject a real concurrent writer after the source read transaction is
    # pinned, before backup opens the target. No service or charger is used.
    def connect(path,*args,**kwargs):
        nonlocal triggered
        if isinstance(path,Path) and path.name == "evidence.sqlite3" and not triggered:
            triggered = True
            store.commit_transaction_evidence("fixture","StopTransaction",{
                "transaction_id":tx,"meter_stop":100,"timestamp":"2026-12-16T00:01:00Z"})
        return original(path,*args,**kwargs)
    monkeypatch.setattr(backup.sqlite3,"connect",connect)
    result = backup.snapshot_evidence(store.data_dir,stage/"snapshot.db")
    assert triggered
    assert result["open_or_uncertain_transactions"] == 1
    assert not result["backup_admitted"] and not result["writer_admission_frozen"]
    with closing(original(stage/"snapshot.db")) as db:
        assert db.execute("SELECT state FROM transactions").fetchall() == [("open",)]
    with closing(original(store.path)) as db:
        assert db.execute("SELECT state FROM transactions").fetchall() == [("stopped",)]
    assert result["sha256"] == hashlib.sha256((stage/"snapshot.db").read_bytes()).hexdigest()
    with pytest.raises(FileExistsError):
        backup.snapshot_evidence(store.data_dir,stage/"snapshot.db")


def test_non_wal_and_unsafe_destination_rejected(tmp_path):
    store = EventStore(tmp_path/"source")
    stage = tmp_path/"stage"
    stage.mkdir(mode=0o700)
    with closing(sqlite3.connect(store.path)) as db:
        db.execute("PRAGMA journal_mode=DELETE")
    with pytest.raises(ValueError,match="WAL required"):
        backup.snapshot_evidence(store.data_dir,stage/"snapshot.db")
    assert not (stage/"snapshot.db").exists()
    with pytest.raises(ValueError):
        backup.snapshot_evidence(store.data_dir,stage/"snapshot.db",timeout=0)
