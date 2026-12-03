from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from ocpp_csms.schema import (
    CURRENT_SCHEMA_VERSION,
    DATABASE_FILENAME,
    create_current_schema,
    ensure_wal,
    inspect_schema,
    require_supported_schema,
)
from ocpp_csms.time import utc_now_iso


def _timestamp(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


class EventStore:
    """SQLite evidence plus small derived operational state."""

    def __init__(self, data_dir: str | Path) -> None:
        self.data_dir = Path(data_dir).expanduser()
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.path = self.data_dir / DATABASE_FILENAME
        self._initialize()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path, timeout=5)
        try:
            connection.execute("PRAGMA busy_timeout = 5000")
            connection.execute("PRAGMA synchronous = FULL")
        except BaseException:
            connection.close()
            raise
        return connection

    def _initialize(self) -> None:
        schema = inspect_schema(self.data_dir)
        if not schema.exists:
            create_current_schema(self.data_dir)
            self._ensure_session_evidence()
            return
        require_supported_schema(schema)
        ensure_wal(self.data_dir)
        self._ensure_session_evidence()

    def _ensure_session_evidence(self) -> None:
        """Additive, idempotent v8-compatible migration; historical events stay unlinked."""
        with closing(self._connect()) as connection, connection:
            connection.execute("""CREATE TABLE IF NOT EXISTS discovery_sessions (
                session_id TEXT PRIMARY KEY, charger_id TEXT NOT NULL,
                remote_ip TEXT NOT NULL, remote_port INTEGER NOT NULL,
                connected_at TEXT NOT NULL
            )""")
            connection.execute("""CREATE TABLE IF NOT EXISTS discovery_event_sessions (
                event_id INTEGER PRIMARY KEY, session_id TEXT NOT NULL,
                FOREIGN KEY(event_id) REFERENCES events(id)
            )""")
            connection.execute("CREATE INDEX IF NOT EXISTS idx_discovery_event_session ON discovery_event_sessions(session_id)")
            # Capture-time marker: old immutable event exports must never be
            # silently enriched on replay after an upgrade.
            connection.execute("""CREATE TABLE IF NOT EXISTS diagnostic_notification_evidence (
                event_id INTEGER PRIMARY KEY, status TEXT NOT NULL,
                FOREIGN KEY(event_id) REFERENCES events(id)
            )""")

    def record_session(self, session_id: str, charger_id: str, remote_ip: str, remote_port: int) -> None:
        with closing(self._connect()) as connection, connection:
            connection.execute(
                "INSERT INTO discovery_sessions VALUES (?, ?, ?, ?, ?)",
                (session_id, charger_id, remote_ip, remote_port, utc_now_iso()),
            )

    @staticmethod
    def _link_event(connection: sqlite3.Connection, event_id: int, session_id: str | None) -> None:
        if session_id is not None:
            connection.execute(
                "INSERT INTO discovery_event_sessions(event_id, session_id) VALUES (?, ?)",
                (event_id, session_id),
            )

    def record_ocpp(
        self,
        charger_id: str,
        action: str,
        payload: dict[str, Any],
        *,
        direction: str = "in",
        transaction_id: int | None = None,
        session_id: str | None = None,
    ) -> None:
        if transaction_id is None:
            try:
                transaction_id = int(payload["transaction_id"])
            except (KeyError, TypeError, ValueError):
                pass
        id_tag = payload.get("id_tag")
        charger_timestamp = payload.get("timestamp")
        with closing(self._connect()) as connection, connection:
            cursor = connection.execute(
                """
                INSERT INTO events (
                    received_at, charger_id, action, direction,
                    transaction_id, id_tag, charger_timestamp, payload_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    utc_now_iso(), charger_id, action, direction, transaction_id,
                    str(id_tag) if id_tag is not None else None,
                    str(charger_timestamp) if charger_timestamp is not None else None,
                    json.dumps(payload, sort_keys=True, ensure_ascii=False),
                ),
            )
            event_id = int(cursor.lastrowid)
            self._link_event(connection, event_id, session_id)
            if action == "DiagnosticsStatusNotification" and direction == "in":
                status = payload.get("status")
                if isinstance(status, str) and status in ("Idle", "Uploading", "Uploaded", "UploadFailed"):
                    connection.execute(
                        "INSERT INTO diagnostic_notification_evidence VALUES (?, ?)",
                        (event_id, status))

    def commit_start(self, charger_id: str, payload: dict[str, Any], *, session_id: str | None = None) -> int:
        """Commit exact retry identity and every received StartTransaction atomically."""
        canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        now = utc_now_iso()
        with closing(self._connect()) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT transaction_id FROM start_identities WHERE charger_id = ? AND payload_json = ?",
                (charger_id, canonical),
            ).fetchone()
            if row is None:
                row = connection.execute(
                    "SELECT last_id FROM transaction_allocator WHERE singleton = 1"
                ).fetchone()
                if row is None:
                    raise RuntimeError("SQLite transaction allocator is missing")
                next_id = int(row[0]) + 1
                if next_id > 2147483647:
                    raise OverflowError("OCPP transaction ID space exhausted")
                connection.execute(
                    "UPDATE transaction_allocator SET last_id = ? WHERE singleton = 1",
                    (next_id,),
                )
                connection.execute(
                    """INSERT INTO transactions (
                        transaction_id, charger_id, connector_id, id_tag,
                        meter_start, started_at, start_received_at, state, last_activity_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, 'open', ?)""",
                    (next_id, charger_id, int(payload["connector_id"]),
                     str(payload["id_tag"]), int(payload["meter_start"]),
                     str(payload["timestamp"]), now, now),
                )
                connection.execute(
                    "INSERT INTO start_identities (charger_id, payload_json, transaction_id) VALUES (?, ?, ?)",
                    (charger_id, canonical, next_id),
                )
                transaction_id = next_id
            else:
                transaction_id = int(row[0])
            cursor = connection.execute(
                """INSERT INTO events (
                    received_at, charger_id, action, direction, transaction_id,
                    id_tag, charger_timestamp, payload_json
                ) VALUES (?, ?, 'StartTransaction', 'in', ?, ?, ?, ?)""",
                (now, charger_id, transaction_id, str(payload["id_tag"]),
                 str(payload["timestamp"]), json.dumps(payload, sort_keys=True, ensure_ascii=False)),
            )
            self._link_event(connection, int(cursor.lastrowid), session_id)
        return transaction_id

    def commit_transaction_evidence(
        self, charger_id: str, action: str, payload: dict[str, Any], *, session_id: str | None = None
    ) -> None:
        """Persist incoming evidence before acknowledgment, without inventing starts."""
        if action not in {"MeterValues", "StopTransaction"}:
            raise ValueError("unsupported transaction evidence")
        transaction_id = int(payload["transaction_id"]) if payload.get("transaction_id") is not None else None
        now = utc_now_iso()
        with closing(self._connect()) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            cursor = connection.execute(
                """INSERT INTO events (
                    received_at, charger_id, action, direction, transaction_id,
                    id_tag, charger_timestamp, payload_json
                ) VALUES (?, ?, ?, 'in', ?, ?, ?, ?)""",
                (now, charger_id, action, transaction_id,
                 str(payload["id_tag"]) if payload.get("id_tag") is not None else None,
                 str(payload["timestamp"]) if payload.get("timestamp") is not None else None,
                 json.dumps(payload, sort_keys=True, ensure_ascii=False)),
            )
            self._link_event(connection, int(cursor.lastrowid), session_id)
            if transaction_id is None:
                return
            # Orphan frames remain durable events, not transaction identities.
            # Never reserve charger-supplied IDs or manufacture a start.
            if action == "MeterValues":
                connection.execute(
                    """UPDATE transactions SET last_activity_at = ?
                    WHERE transaction_id = ? AND charger_id = ?""",
                    (now, transaction_id, charger_id),
                )
            else:
                connection.execute(
                    """UPDATE transactions
                    SET meter_stop = ?, stopped_at = ?, stop_received_at = ?,
                        state = 'stopped', last_activity_at = ?
                    WHERE transaction_id = ? AND charger_id = ?
                      AND stop_received_at IS NULL""",
                    (int(payload["meter_stop"]), str(payload["timestamp"]), now, now,
                     transaction_id, charger_id),
                )


    def record_connector_status(self, charger_id: str, payload: dict[str, Any]) -> bool:
        connector_id = int(payload["connector_id"])
        status = str(payload["status"])
        received_at = utc_now_iso()
        charger_timestamp = payload.get("timestamp")
        event_timestamp = str(charger_timestamp or received_at)

        with closing(self._connect()) as connection, connection:
            row = connection.execute(
                "SELECT event_timestamp FROM connector_status WHERE charger_id = ? AND connector_id = ?",
                (charger_id, connector_id),
            ).fetchone()
            if row and _timestamp(event_timestamp) < _timestamp(str(row[0])):
                return False

            connection.execute(
                """
                INSERT INTO connector_status (
                    charger_id, connector_id, status, error_code, event_timestamp, received_at, info
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(charger_id, connector_id) DO UPDATE SET
                    status = excluded.status,
                    error_code = excluded.error_code,
                    info = excluded.info,
                    event_timestamp = excluded.event_timestamp,
                    received_at = excluded.received_at
                """,
                (
                    charger_id,
                    connector_id,
                    status,
                    str(payload["error_code"]) if payload.get("error_code") is not None else None,
                    event_timestamp,
                    received_at,
                    str(payload['info']) if payload.get('info') is not None else None,
                ),
            )
        return True


    def latest_rfid_list_version(self, charger_id: str) -> int | None:
        with closing(self._connect()) as connection, connection:
            row = connection.execute(
                """
                SELECT MAX(list_version)
                FROM rfid_lists
                WHERE charger_id = ?
                """,
                (charger_id,),
            ).fetchone()
        if not row or row[0] is None:
            return None
        return int(row[0])

    def record_rfid_list(
        self,
        charger_id: str,
        *,
        list_version: int,
        entries: list[dict[str, Any]],
        source_file: str | None,
        list_hash: str,
        verified_version: int | None,
    ) -> int:
        """Persist an RFID list only after the charger accepted SendLocalList."""
        with closing(self._connect()) as connection, connection:
            cursor = connection.execute(
                """
                INSERT INTO rfid_lists (
                    charger_id, list_version, sent_at, source_file,
                    list_hash, verified_version
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    charger_id,
                    int(list_version),
                    utc_now_iso(),
                    source_file,
                    list_hash,
                    int(verified_version) if verified_version is not None else None,
                ),
            )
            list_id = int(cursor.lastrowid)
            for entry in entries:
                connection.execute(
                    """
                    INSERT INTO rfid_list_entries (
                        list_id, rfid, name, enabled
                    ) VALUES (?, ?, ?, ?)
                    """,
                    (
                        list_id,
                        str(entry["rfid"]),
                        str(entry["name"]) if entry.get("name") is not None else None,
                        1 if bool(entry.get("enabled", True)) else 0,
                    ),
                )
        return list_id

    def record_runtime(
        self,
        event: str,
        *,
        charger_id: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        with closing(self._connect()) as connection, connection:
            connection.execute(
                """
                INSERT INTO runtime_events (occurred_at, event, charger_id, details_json)
                VALUES (?, ?, ?, ?)
                """,
                (
                    utc_now_iso(),
                    event,
                    charger_id,
                    json.dumps(details, sort_keys=True, ensure_ascii=False) if details is not None else None,
                ),
            )
