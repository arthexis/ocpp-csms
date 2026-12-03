from __future__ import annotations

import hashlib
import json
import math
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ocpp_csms.energy_query import _entry_sample, _normalized_time
from ocpp_csms.evidence.contracts import event_record
from ocpp_csms.output import json_command_result
from ocpp_csms.schema import DATABASE_FILENAME, source_id
from ocpp_csms.status import appliance_status
from ocpp_csms.status_contract import status_contract
from ocpp_csms.charger_ratings import attach_ratings
from ocpp_csms.config_history import snapshots_for_events
from ocpp_csms.transactions.contracts import transaction_item
from ocpp_csms.transactions.query import TransactionQuery
from ocpp_csms.transactions.export_metadata import transaction_export_metadata

SCHEMA = "ocpp-csms/export/v1"


def _event_rows(connection: sqlite3.Connection, *, after: int, limit: int) -> tuple[list[sqlite3.Row], bool]:
    # The optional side table is populated only at capture time. Reading an
    # older database or replaying older events keeps their exported bytes stable.
    has_diagnostic_evidence = connection.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='diagnostic_notification_evidence'"
    ).fetchone() is not None
    diagnostic_column = (", d.status AS diagnostic_status" if has_diagnostic_evidence else "")
    diagnostic_join = (" LEFT JOIN diagnostic_notification_evidence d ON d.event_id=e.id"
                       if has_diagnostic_evidence else "")
    rows = connection.execute(
        """SELECT e.id, e.received_at AS occurred_at, e.charger_id, 'ocpp' AS kind,
                  e.action, e.direction, e.transaction_id, e.id_tag, e.payload_json AS payload"""
        + diagnostic_column + " FROM events e" + diagnostic_join
        + " WHERE e.id > ? ORDER BY e.id ASC LIMIT ?",
        (after, limit + 1),
    ).fetchall()
    return rows[:limit], len(rows) > limit


# Explicitly measured channels, never an inferred kW, voltage phase, or
# charger/battery temperature identity. Units are exact OCPP 1.6J spellings.
_CHANNELS = {
    "SoC": ("soc", "Percent", 0.0, 100.0),
    "Voltage": ("voltage_v", "V", 0.0, 1_000_000.0),
    "Current.Import": ("current_import_a", "A", 0.0, 1_000_000.0),
    "Current.Offered": ("current_offered_a", "A", 0.0, 1_000_000.0),
    "Temperature": ("temperature_c", "Celsius", -273.15, 1_000.0),
}


def _sample_channels(entry: dict[str, Any]) -> dict[str, Any]:
    """Bounded, allowlisted OCPP MeterValues evidence; preserve phase as supplied.

    No unphased scalar is emitted for a phase-specific or ambiguous reading.
    Unknown measurands and noncanonical units are not interpreted.
    """
    sampled = entry.get("sampled_value")
    if not isinstance(sampled, list):
        return {}
    channels: list[dict[str, Any]] = []
    unphased: dict[str, list[float]] = {}
    for raw in sampled[:64]:
        if not isinstance(raw, dict):
            continue
        name = raw.get("measurand")
        if not isinstance(name, str) or name not in _CHANNELS:
            continue
        field, unit, minimum, maximum = _CHANNELS[name]
        if raw.get("unit") != unit:
            continue
        try:
            if isinstance(raw.get("value"), bool):
                continue
            value = float(raw["value"])
        except (TypeError, ValueError, KeyError, OverflowError):
            continue
        if not math.isfinite(value) or not minimum <= value <= maximum:
            continue
        phase = raw.get("phase")
        if phase is not None and (not isinstance(phase, str) or not 1 <= len(phase) <= 32):
            continue
        channel: dict[str, Any] = {"measurand": name, "unit": unit, "value": value}
        if phase is not None:
            channel["phase"] = phase
        for optional in ("context", "location"):
            item = raw.get(optional)
            if isinstance(item, str) and 0 < len(item) <= 64:
                channel[optional] = item
        channels.append(channel)
        if phase is None:
            unphased.setdefault(field, []).append(value)
    if not channels:
        return {}
    result: dict[str, Any] = {"meter_channels": channels}
    for field, values in unphased.items():
        # Multiple conflicting values are evidence, but not a unique scalar.
        if len(set(values)) == 1:
            result[field] = values[0]
    if "soc" in result:
        result["soc_provenance"] = "ocpp-meter-values"
    return result


def _energy_samples(rows: list[sqlite3.Row]) -> list[dict[str, Any]]:
    samples: list[dict[str, Any]] = []
    for row in rows:
        if row["direction"] != "in" or row["action"] != "MeterValues":
            continue
        try:
            payload = json.loads(row["payload"] or "{}")
        except (json.JSONDecodeError, TypeError):
            continue
        if not isinstance(payload, dict):
            continue
        connector = payload.get("connector_id")
        try:
            connector_id = int(connector) if connector is not None else None
        except (TypeError, ValueError):
            connector_id = None
        transaction_id = row["transaction_id"]
        if transaction_id is None:
            try:
                transaction_id = int(payload["transaction_id"])
            except (KeyError, TypeError, ValueError):
                transaction_id = None
        entries = payload.get("meter_value")
        if not isinstance(entries, list):
            continue
        for sample_index, entry in enumerate(entries):
            if not isinstance(entry, dict):
                continue
            sample = _entry_sample(
                charger_id=str(row["charger_id"]),
                connector_id=connector_id,
                transaction_id=int(transaction_id) if transaction_id is not None else None,
                entry=entry,
            )
            telemetry = _sample_channels(entry)
            if sample is None and not telemetry:
                continue
            # Telemetry-only frames must not be lost merely because this
            # charger does not publish Energy.Active.Import.Register.
            at = sample.at if sample is not None else _normalized_time(entry.get("timestamp"))
            if at is None:
                continue
            samples.append(
                {
                    "source_event_id": int(row["id"]),
                    "sample_index": sample_index,
                    "at": at,
                    "charger_id": str(row["charger_id"]),
                    "connector_id": connector_id,
                    "transaction_id": int(transaction_id) if transaction_id is not None else None,
                    "power_w": sample.power_w if sample is not None else None,
                    "energy_wh": sample.energy_wh if sample is not None else None,
                    **telemetry,
                }
            )
    return samples



def _attach_status_provenance(connection: sqlite3.Connection, status: dict[str, Any]) -> None:
    """Annotate latest authoritative StatusNotification receipt, never export time."""
    desired = {(str(charger.get("id")), connector.get("id")): connector
               for charger in status.get("chargers", [])
               for connector in charger.get("connectors", [])}
    if not desired:
        return
    found = set()
    for row in connection.execute(
        "SELECT charger_id,received_at,payload_json FROM events "
        "WHERE direction='in' AND action='StatusNotification' ORDER BY id DESC"
    ):
        try:
            payload = json.loads(row["payload_json"] or "{}")
            if not isinstance(payload, dict):
                continue
            key = (str(row["charger_id"]), payload.get("connector_id"))
            if key not in desired or key in found:
                continue
            desired[key]["status_received_at"] = _utc_or_none(row["received_at"])
            found.add(key)
            if len(found) == len(desired):
                break
        except (ValueError, TypeError, json.JSONDecodeError):
            continue


def export_contract(
    data_dir: str | Path,
    *,
    after: int = 0,
    limit: int = 500,
) -> dict[str, Any]:
    """Build one cursor-addressed replication page from local CSMS state."""
    if after < 0:
        raise ValueError("--after must be zero or greater")
    if limit < 1:
        raise ValueError("--limit must be at least 1")

    database = Path(data_dir).expanduser() / DATABASE_FILENAME
    if database.exists():
        with closing(sqlite3.connect(f"file:{database}?mode=ro", uri=True)) as connection:
            connection.row_factory = sqlite3.Row
            connection.execute("BEGIN")
            rows, more = _event_rows(connection, after=after, limit=limit)
            configurations = snapshots_for_events(connection, rows)
            transactions = _transaction_snapshots(data_dir, rows, connection)
            status = status_contract(appliance_status(data_dir, connection=connection))["data"]
            _attach_status_provenance(connection, status)
    else:
        rows, more, transactions, configurations = [], False, [], []
        status = status_contract(appliance_status(data_dir))["data"]
    # Nominal ratings are operator metadata, not OCPP meter readings. They
    # accompany every export page, including an empty same-cursor refresh.
    attach_ratings(status, data_dir)
    next_cursor = int(rows[-1]["id"]) if rows else after

    data = {
        "exported_at": datetime.now(timezone.utc).isoformat(),
        "source_id": source_id(data_dir),
        "cursor": {"after": after, "next": next_cursor, "more": more},
        "events": [event_record(row) for row in rows],
        "energy": _energy_samples(rows),
        "transactions": transactions,
        "configuration_snapshots": configurations,
        "status": status,
    }
    return json_command_result(data, schema=SCHEMA)


def _utc_or_none(value: Any, *, timespec: str = "auto") -> str | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.utcoffset() is None:
        return None
    return parsed.astimezone(timezone.utc).isoformat(timespec=timespec).replace("+00:00", "Z")


def _transaction_snapshots(data_dir: str | Path, rows: list[sqlite3.Row], connection: sqlite3.Connection) -> list[dict[str, Any]]:
    transaction_ids = sorted(
        {
            int(row["transaction_id"])
            for row in rows
            if row["transaction_id"] is not None
        }
    )
    query = TransactionQuery(data_dir, connection=connection)
    transactions = []
    for transaction_id in transaction_ids:
        view = query.get(transaction_id)
        if view is not None:
            # Reporting boundaries describe when charging happened, not when
            # historical OCPP frames happened to reach this CSMS.
            item = transaction_item(view, local_time=False)
            metadata = transaction_export_metadata(view.record)
            item["started_at"] = _utc_or_none(item.get("started_at"), timespec="milliseconds")
            item["stopped_at"] = _utc_or_none(item.get("stopped_at"), timespec="milliseconds")
            item["last_activity_at"] = _utc_or_none(item.get("last_activity_at"))
            snapshot = {**item, **metadata}
            canonical = json.dumps(snapshot, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
            snapshot["revision_fingerprint"] = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
            transactions.append(snapshot)

    return transactions
