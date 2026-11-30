from __future__ import annotations

import asyncio
import json
import logging
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ocpp_csms.time import utc_now_iso

LOGGER = logging.getLogger(__name__)
_SAFE_NAME = re.compile(r"[^A-Za-z0-9_.-]+")
_ORIGIN_LOCAL = "local"


def default_data_dir() -> Path:
    return Path.home() / "ocpp-csms-data"


def _transaction_date(payload: dict[str, Any]) -> str:
    timestamp = payload.get("timestamp")
    if isinstance(timestamp, str):
        try:
            return datetime.fromisoformat(timestamp.replace("Z", "+00:00")).date().isoformat()
        except ValueError:
            pass
    return datetime.now(timezone.utc).date().isoformat()


def _safe_charge_point_id(charge_point_id: str) -> str:
    cleaned = _SAFE_NAME.sub("_", charge_point_id).strip("._")
    return cleaned or "charger"


class TransactionArchive:
    """Optional JSON projection of committed starts; SQLite owns subsequent evidence."""

    def __init__(self, data_dir: str | Path | None = None) -> None:
        self.data_dir = Path(data_dir).expanduser() if data_dir else default_data_dir()
        self.transactions_dir = self.data_dir / "transactions"
        self.transactions_dir.mkdir(parents=True, exist_ok=True)
        self._lock = asyncio.Lock()
        self._paths: dict[int, Path] = {}
        self._scan_existing()

    def _scan_existing(self) -> None:
        """Index existing diagnostic files without deriving transaction identity."""
        for path in self.transactions_dir.glob("*/*.json"):
            try:
                record = json.loads(path.read_text(encoding="utf-8"))
                transaction_id = int(record["transaction_id"])
            except (OSError, ValueError, TypeError, KeyError, json.JSONDecodeError):
                continue
            self._paths[transaction_id] = path

    async def diagnostic_start(
        self, charge_point_id: str, payload: dict[str, Any], transaction_id: int,
    ) -> None:
        """Optional JSON projection of a committed SQLite start; never allocate an ID."""
        async with self._lock:
            existing = self._paths.get(transaction_id)
            if existing is not None and existing.exists():
                return
            received_at = utc_now_iso()
            record = {
                "transaction_id": transaction_id,
                "origin": _ORIGIN_LOCAL,
                "charge_point_id": charge_point_id,
                "status": "open",
                "created_at": received_at,
                "updated_at": received_at,
                "id_tag": payload.get("id_tag"),
                "start": payload,
                "start_received_at": received_at,
                "meter_values": [],
                "meter_values_received_at": [],
                "stop": None,
                "stop_received_at": None,
            }
            path = self._path_for(transaction_id, charge_point_id, payload)
            self._write(path, record)
            self._paths[transaction_id] = path

    def _path_for(self, transaction_id: int, charge_point_id: str, payload: dict[str, Any]) -> Path:
        day_dir = self.transactions_dir / _transaction_date(payload)
        day_dir.mkdir(parents=True, exist_ok=True)
        return day_dir / f"{_safe_charge_point_id(charge_point_id)}-{transaction_id}.json"

    def _write(self, path: Path, record: dict[str, Any]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(path.suffix + ".tmp")
        temporary.write_text(json.dumps(record, indent=2, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8")
        os.replace(temporary, path)
