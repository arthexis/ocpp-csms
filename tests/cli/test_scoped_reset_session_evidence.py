"""Schema-8 reset regression: real SQLite session links and Unix control socket."""
import asyncio
import json
import socket
import sqlite3
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from ocpp_csms.cli.appliance import initialize_storage
from ocpp_csms.cli.data import reset_live_cp, reset_test_data
from ocpp_csms.control import ControlServer, send_control
from ocpp_csms.reset_undo import undo_reset


@pytest.fixture
def evidence(tmp_path):
    root = tmp_path / "data"
    initialize_storage(str(root))
    with sqlite3.connect(root / "ocpp-csms.sqlite3") as db:
        db.execute("PRAGMA foreign_keys=ON")
        assert db.execute("PRAGMA user_version").fetchone() == (8,)
        for tx, cp in [(101, "REMOVE"), (102, "KEEP")]:
            db.execute("INSERT INTO transactions (transaction_id,charger_id,state,last_activity_at) VALUES (?,?,'stopped','2026-11-29')", (tx, cp))
            db.execute("INSERT INTO start_identities VALUES (?, '{}', ?)", (cp, tx))
            for session_id in (f"{cp}-1", f"{cp}-2"):
                db.execute("INSERT INTO discovery_sessions VALUES (?,?,'192.168.129.2',12345,'2026-11-29')", (session_id, cp))
                event = db.execute("INSERT INTO events (received_at,charger_id,action,direction,payload_json,transaction_id) VALUES ('2026-11-29',?,'BootNotification','in','{}',?)", (cp, tx)).lastrowid
                db.execute("INSERT INTO discovery_event_sessions VALUES (?,?)", (event, session_id))
        db.execute("INSERT INTO discovery_sessions VALUES ('REMOVE-unused','REMOVE','192.168.129.2',12346,'2026-11-29')")
        db.execute("UPDATE transaction_allocator SET last_id=102 WHERE singleton=1")
        db.execute("INSERT INTO runtime_events (occurred_at,event) VALUES ('2026-11-29','startup')")
    folder = root / "transactions" / "2026-11-29"
    folder.mkdir(parents=True, exist_ok=True)
    for tx, cp in [(101, "REMOVE"), (102, "KEEP")]:
        (folder / f"{tx}.json").write_text(json.dumps({"charge_point_id": cp, "transaction_id": tx}))
    return root


def snapshot(root):
    with sqlite3.connect(root / "ocpp-csms.sqlite3") as db:
        return {table: db.execute(f"SELECT * FROM {table} ORDER BY 1").fetchall()
                for table in ("events", "transactions", "discovery_sessions", "discovery_event_sessions", "start_identities", "transaction_allocator", "appliance_metadata", "runtime_events")}


def offline(root):
    with patch("ocpp_csms.cli.data.process_is_running", return_value=False), \
         patch("ocpp_csms.cli.data.subprocess.run", return_value=SimpleNamespace(returncode=3)):
        return reset_test_data(root, cp="REMOVE")


@pytest.mark.parametrize("live", [True, False])
def test_scoped_session_evidence_reset_preserves_unrelated_and_undo(evidence, live):
    before = snapshot(evidence)
    result = reset_live_cp(evidence, "REMOVE") if live else offline(evidence)
    after = snapshot(evidence)
    for table in ("events", "transactions", "discovery_sessions", "discovery_event_sessions", "start_identities"):
        assert after[table] == [row for row in before[table] if "KEEP" in row or (table == "discovery_event_sessions" and row[1].startswith("KEEP-"))]
    for table in ("transaction_allocator", "appliance_metadata", "runtime_events"):
        assert after[table] == before[table]
    with sqlite3.connect(evidence / "ocpp-csms.sqlite3") as db:
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
        assert db.execute("PRAGMA integrity_check").fetchone() == ("ok",)
    assert not (evidence / "transactions/2026-11-29/101.json").exists()
    assert (evidence / "transactions/2026-11-29/102.json").exists()
    assert Path(result["archive"]).is_file()
    with patch("ocpp_csms.reset_undo.process_is_running", return_value=False), \
         patch("ocpp_csms.reset_undo.subprocess.run", return_value=SimpleNamespace(returncode=3)):
        undo_reset(evidence, Path(result["archive"]))
    assert snapshot(evidence) == before
    assert (evidence / "transactions/2026-11-29/101.json").exists()


@pytest.mark.parametrize("live", [True, False])
def test_cross_charger_session_refused_without_mutation(evidence, live):
    with sqlite3.connect(evidence / "ocpp-csms.sqlite3") as db:
        db.execute("UPDATE discovery_event_sessions SET session_id='KEEP-1' WHERE session_id='REMOVE-1'")
    before = snapshot(evidence)
    with pytest.raises(ValueError, match="ambiguous discovery session"):
        reset_live_cp(evidence, "REMOVE") if live else offline(evidence)
    assert snapshot(evidence) == before
    assert (evidence / "transactions/2026-11-29/101.json").exists()


def test_live_open_transaction_refused(evidence):
    with sqlite3.connect(evidence / "ocpp-csms.sqlite3") as db:
        db.execute("UPDATE transactions SET state='open' WHERE charger_id='REMOVE'")
    before = snapshot(evidence)
    with pytest.raises(ValueError, match="open transaction"):
        reset_live_cp(evidence, "REMOVE")
    assert snapshot(evidence) == before


def test_offline_stale_socket_is_not_copied(evidence):
    path = evidence / "control.sock"
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as server:
        server.bind(str(path))
    result = offline(evidence)
    assert not path.exists()
    assert (Path(result["backup"]) / "control.sock").is_socket()


def test_offline_listening_socket_is_refused(evidence):
    path = evidence / "control.sock"
    before = snapshot(evidence)
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as server:
        server.bind(str(path))
        server.listen()
        with pytest.raises(ValueError, match="socket is listening"):
            offline(evidence)
    assert path.is_socket()
    assert snapshot(evidence) == before


def test_offline_unexpected_control_path_refused(evidence):
    path = evidence / "control.sock"
    path.write_text("not a socket")
    with pytest.raises(ValueError, match="unexpected control socket"):
        offline(evidence)
    assert path.read_text() == "not a socket"


@pytest.mark.asyncio
async def test_real_control_socket_sqlite_error_then_success(evidence):
    class Registry:
        def connected_chargers(self):
            return []

        async def reset_cp_data(self, cp):
            return await asyncio.to_thread(reset_live_cp, evidence, cp)

    db_path = evidence / "ocpp-csms.sqlite3"
    # A deliberately failing trigger proves SQL rollback and the error boundary.
    with sqlite3.connect(db_path) as db:
        db.execute("CREATE TRIGGER fail_reset BEFORE DELETE ON events WHEN OLD.charger_id='REMOVE' BEGIN SELECT RAISE(ABORT, 'private diagnostic'); END")
    before = snapshot(evidence)
    async with ControlServer(Registry(), evidence / "control.sock"):
        response = await send_control(evidence, {"command": "data_reset_cp", "charger": "REMOVE"})
        assert response == {"error": "data_reset_failed", "detail": "database reset failed"}
        assert snapshot(evidence) == before
        with sqlite3.connect(db_path) as db:
            db.execute("DROP TRIGGER fail_reset")
        response = await send_control(evidence, {"command": "data_reset_cp", "charger": "REMOVE"})
        assert response["ok"] is True
        assert snapshot(evidence)["transactions"] == [before["transactions"][1]]
