from __future__ import annotations

import argparse
import json
import os
import socket
import sqlite3
import stat
import subprocess
import sys
from contextlib import closing
import time
from pathlib import Path

from ocpp_csms.cutover_evidence import has_committed_ocpp_evidence
from ocpp_csms.schema_storage import plan_storage, prepare_storage
from ocpp_csms.schema import (
    CURRENT_SCHEMA_VERSION,
    DATABASE_FILENAME,
    inspect_schema,
)


def schema_action(data_dir: str | Path) -> str:
    """Return the safe cutover action for the existing database."""
    info = inspect_schema(data_dir)
    if not info.exists:
        return "create"
    if info.version == CURRENT_SCHEMA_VERSION:
        return "current"
    if info.version == 0:
        raise RuntimeError("events database is unversioned")
    if info.version is not None and info.version > CURRENT_SCHEMA_VERSION:
        raise RuntimeError(
            f"events database schema {info.version} is newer than supported {CURRENT_SCHEMA_VERSION}"
        )
    raise RuntimeError(f"events database schema {info.version} is older than required {CURRENT_SCHEMA_VERSION}; prepare a new schema database")




def _verify_schema(connection: sqlite3.Connection, *, integrity: bool) -> None:
    version = connection.execute("PRAGMA user_version").fetchone()
    if version != (CURRENT_SCHEMA_VERSION,):
        raise RuntimeError(f"schema verification failed: expected {CURRENT_SCHEMA_VERSION}, got {version}")
    mode = connection.execute("PRAGMA journal_mode").fetchone()
    if mode is None or str(mode[0]).lower() != "wal":
        raise RuntimeError(f"database WAL verification failed: {mode}")
    if integrity:
        result = connection.execute("PRAGMA integrity_check").fetchall()
        if result != [("ok",)]:
            raise RuntimeError(f"database integrity check failed: {result[:1]}")


def verify_schema_integrity(data_dir: str | Path) -> None:
    """Refuse activation if the database is not current or is damaged."""
    database = Path(data_dir).expanduser() / DATABASE_FILENAME
    if not database.exists():
        raise RuntimeError("schema verification failed: missing database")
    with closing(sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True)) as connection:
        _verify_schema(connection, integrity=True)


def _storage_identity(data_dir: Path, database: Path, archives: Path) -> dict[str, list[int]]:
    """Check actual service-user access and capture the selected inode identities."""
    if database != data_dir / DATABASE_FILENAME or archives != data_dir / "transactions":
        raise RuntimeError("storage handoff paths do not match selected data directory")
    identities = {}
    for label, path, is_dir in (
        ("data", data_dir, True), ("database", database, False), ("archives", archives, True)
    ):
        try:
            metadata = path.lstat()
        except OSError as exc:
            raise RuntimeError(f"CSMS service cannot access {label}: {path}") from exc
        mode = os.R_OK | os.W_OK | (os.X_OK if is_dir else 0)
        valid = stat.S_ISDIR(metadata.st_mode) if is_dir else stat.S_ISREG(metadata.st_mode)
        if not valid or not os.access(path, mode):
            raise RuntimeError(f"CSMS service cannot access {label}: {path}")
        identities[label] = [metadata.st_dev, metadata.st_ino]
    return identities


def storage_preflight(data_dir: Path, database: Path, archives: Path) -> dict[str, list[int]]:
    """Fail before downtime; inspect only, without contending for the writer lock."""
    identity = _storage_identity(data_dir, database, archives)
    with closing(sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True, timeout=1)) as connection:
        _verify_schema(connection, integrity=False)
    return identity


def verify_handoff_storage(
    data_dir: Path, database: Path, archives: Path, expected: dict[str, list[int]]
) -> None:
    """After the old writer stops, verify the final database as the service user.

    One connection checks the schema, WAL, full integrity and writer lock.
    No migration, journal-mode change, creation or committed write is allowed.
    """
    if _storage_identity(data_dir, database, archives) != expected:
        raise RuntimeError("storage identity changed since handoff preflight")
    with closing(sqlite3.connect(database.resolve().as_uri() + "?mode=rw", uri=True, timeout=1)) as connection:
        connection.execute("BEGIN IMMEDIATE")
        try:
            _verify_schema(connection, integrity=True)
            if _storage_identity(data_dir, database, archives) != expected:
                raise RuntimeError("storage identity changed during handoff verification")
        finally:
            connection.rollback()


def verify_candidate_runtime_status(data_dir: str) -> None:
    """Same application status source, without historical charger/RFID reporting."""
    from ocpp_csms.status import appliance_status

    path = Path(data_dir) / DATABASE_FILENAME
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as connection:
        connection.row_factory = sqlite3.Row
        snapshot = appliance_status(
            data_dir, connection=connection, charger_ids=(), include_rfid=False
        )
    if (
        snapshot.get("server") != "running"
        or not snapshot.get("started_at")
        or snapshot.get("database") != "ok"
        or snapshot.get("transactions") != "ok"
        or snapshot.get("schema_compiled") != CURRENT_SCHEMA_VERSION
        or snapshot.get("schema_database") != CURRENT_SCHEMA_VERSION
    ):
        raise RuntimeError("candidate application is not running with healthy current storage")


def verify_candidate_ready(
    host: str, port: int, data_dir: str, *,
    listener_timeout: float, status_timeout: float,
) -> None:
    """Wait for TCP then check the candidate runtime status.

    Use one Ansible task; preserve separate bounded listener and application
    budgets. Full diagnostic CLI output was already checked before downtime.
    """
    if listener_timeout <= 0 or status_timeout <= 0:
        raise ValueError("handoff health timeouts must be positive")
    deadline = time.monotonic() + listener_timeout
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise RuntimeError("candidate listener did not become ready")
        try:
            with socket.create_connection((host, port), timeout=min(0.2, remaining)):
                break
        except OSError:
            time.sleep(max(0.0, min(0.2, deadline - time.monotonic())))
    # Isolate the status query in the same immutable venv, with a hard
    # subprocess timeout rather than allowing a stalled diagnostic query to
    # extend the critical handoff indefinitely.
    result = subprocess.run(
        [sys.executable, "-m", "ocpp_csms.install_cutover", "candidate-runtime-status",
         "--data-dir", data_dir],
        capture_output=True, text=True, timeout=status_timeout,
    )
    if result.returncode or result.stdout.strip() != "ok":
        raise RuntimeError(f"candidate application status failed (exit {result.returncode}): "
                           f"{result.stdout.strip()[:200]}")


def connection_markers(data_dir: str | Path, expected: tuple[str, ...]) -> dict[str, int]:
    root = Path(data_dir).expanduser()
    database = root / DATABASE_FILENAME
    markers = {charger: 0 for charger in expected}
    if not expected or not database.exists():
        return markers
    with closing(sqlite3.connect(f"file:{database}?mode=ro", uri=True)) as connection:
        for charger in expected:
            row = connection.execute(
                """
                SELECT COALESCE(MAX(id), 0) FROM runtime_events
                WHERE charger_id = ? AND event = 'charger_connected'
                """,
                (charger,),
            ).fetchone()
            markers[charger] = int(row[0]) if row else 0
    return markers


def _freshly_connected(data_dir: Path, markers: dict[str, int]) -> set[str]:
    database = data_dir / DATABASE_FILENAME
    if not database.exists():
        return set()
    connected: set[str] = set()
    with closing(sqlite3.connect(f"file:{database}?mode=ro", uri=True)) as connection:
        for charger, marker in markers.items():
            row = connection.execute(
                """
                SELECT id, event FROM runtime_events
                WHERE charger_id = ? AND event IN ('charger_connected', 'charger_disconnected')
                ORDER BY id DESC LIMIT 1
                """,
                (charger,),
            ).fetchone()
            if row and int(row[0]) > marker and row[1] == "charger_connected":
                connected.add(charger)
    return connected


def wait_for_reconnect(
    data_dir: str | Path,
    markers: dict[str, int],
    *,
    timeout: float = 30.0,
    interval: float = 0.5,
) -> tuple[str, ...]:
    """Wait for a new connected event for every charger after its baseline marker."""
    expected = set(markers)
    if not expected:
        return ()
    root = Path(data_dir).expanduser()
    deadline = time.monotonic() + timeout
    while True:
        missing = tuple(sorted(expected - _freshly_connected(root, markers)))
        if not missing:
            return ()
        if time.monotonic() >= deadline:
            return missing
        time.sleep(interval)




def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Installer cutover helpers")
    subcommands = parser.add_subparsers(dest="command", required=True)

    check = subcommands.add_parser("schema-check")
    check.add_argument("--data-dir", required=True)

    plan = subcommands.add_parser("storage-plan")
    plan.add_argument("--storage-root", required=True)
    plan.add_argument("--active-data-dir")

    prepare = subcommands.add_parser("storage-prepare")
    prepare.add_argument("--storage-root", required=True)
    prepare.add_argument("--active-data-dir")

    evidence = subcommands.add_parser("storage-evidence")
    evidence.add_argument("--data-dir", required=True)

    verify = subcommands.add_parser("schema-verify")
    verify.add_argument("--data-dir", required=True)

    for name in ("storage-preflight", "storage-handoff-verify"):
        storage = subcommands.add_parser(name)
        storage.add_argument("--data-dir", required=True, type=Path)
        storage.add_argument("--database", required=True, type=Path)
        storage.add_argument("--archives", required=True, type=Path)
        if name == "storage-handoff-verify":
            storage.add_argument("--expected-identity", required=True)

    ready = subcommands.add_parser("candidate-ready")
    ready.add_argument("--host", required=True)
    ready.add_argument("--port", required=True, type=int)
    ready.add_argument("--data-dir", required=True)
    ready.add_argument("--listener-timeout", required=True, type=float)
    ready.add_argument("--status-timeout", required=True, type=float)

    runtime = subcommands.add_parser("candidate-runtime-status")
    runtime.add_argument("--data-dir", required=True)

    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        if args.command in ("storage-plan", "storage-prepare"):
            plan = plan_storage(args.storage_root, args.active_data_dir)
            if args.command == "storage-prepare":
                prepare_storage(plan)
            print(json.dumps({"action": plan.action, "target": str(plan.target),
                              "active_schema": plan.active_schema,
                              "active": str(plan.active) if plan.active else None}, sort_keys=True))
            return 0
        if args.command == "storage-evidence":
            committed = has_committed_ocpp_evidence(args.data_dir)
            print(json.dumps({"committed_ocpp_evidence": committed}))
            return 0
        if args.command == "schema-check":
            print(schema_action(args.data_dir))
            return 0
        if args.command == "schema-verify":
            verify_schema_integrity(args.data_dir)
            print("ok")
            return 0
        if args.command == "storage-preflight":
            print(json.dumps(storage_preflight(args.data_dir, args.database, args.archives), sort_keys=True))
            return 0
        if args.command == "storage-handoff-verify":
            verify_handoff_storage(args.data_dir, args.database, args.archives, json.loads(args.expected_identity))
            print("ok")
            return 0
        if args.command == "candidate-runtime-status":
            verify_candidate_runtime_status(args.data_dir)
            print("ok")
            return 0
        if args.command == "candidate-ready":
            verify_candidate_ready(
                args.host, args.port, args.data_dir,
                listener_timeout=args.listener_timeout, status_timeout=args.status_timeout,
            )
            print("ok")
            return 0
        raise RuntimeError(f"unsupported installer command: {args.command}")
    except (RuntimeError, OSError, ValueError, sqlite3.Error, subprocess.TimeoutExpired) as exc:
        print(str(exc))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
