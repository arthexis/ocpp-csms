"""Idempotent, explicitly identified Collector GetDiagnostics submission.

A durable claim precedes reservation and OCPP dispatch. A crash or unknown
response is never permission to replay the command. Only a direct response
acknowledges submission; notification timing cannot do so.
"""
from __future__ import annotations

import json
import os
import re
import secrets
from datetime import datetime, timezone

from . import central_diagnostics as central

CP = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,95}\Z", re.ASCII)
SOURCE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}\Z", re.ASCII)


def _claim(data_dir, record):
    directory = central.records(data_dir)
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    target = directory / (record["id"] + ".json")
    temporary = directory / (".claim-" + secrets.token_hex(16))
    try:
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(record, stream, sort_keys=True)
            stream.flush()
            os.fsync(stream.fileno())
        try:
            os.link(temporary, target)
        except FileExistsError:
            return False
        fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
        return True
    finally:
        temporary.unlink(missing_ok=True)


def _save(data_dir, record, state):
    record["controller_state"] = state
    central.save(data_dir, record)
    fd = os.open(central.records(data_dir), os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _receipt(record):
    return {"schema": "ocpp-csms/diagnostic-submit/v1",
            "request_id": record["id"], "source_id": record["source_id"],
            "charger_id": record["charger"], "state": record["controller_state"]}


def submit(data_dir, source_id, charger, request_id, limit, dispatch):
    if (not isinstance(source_id, str) or not SOURCE.fullmatch(source_id)
            or not isinstance(charger, str) or not CP.fullmatch(charger)
            or not isinstance(request_id, str) or not central.ID.fullmatch(request_id)
            or type(limit) is not int or not 1 <= limit <= 30):
        raise ValueError("Invalid diagnostic submission")
    config = central.settings()
    source, _, origin = config
    if source != source_id:
        raise ValueError("Selected Reports source does not match this node")
    record = {"id": request_id, "source_id": source, "origin": origin,
              "charger": charger, "destination": "collector",
              "created_at": datetime.now(timezone.utc).isoformat(),
              "result": "reservation_unconfirmed", "suggested_file": None,
              "controller_limit": limit, "controller_state": "uncertain"}
    if not _claim(data_dir, record):
        previous = central.read(data_dir, request_id)
        if (previous.get("id") != request_id or previous.get("source_id") != source
                or previous.get("charger") != charger or previous.get("origin") != origin
                or previous.get("controller_limit") != limit
                or previous.get("controller_state") not in ("accepted", "rejected", "uncertain")):
            raise ValueError("Diagnostic request identity conflict")
        return _receipt(previous)
    try:
        record, location = central.reserve(data_dir, record, config)
    except (ValueError, OSError):
        # Reservation failure precedes any OCPP dispatch.
        _save(data_dir, record, "rejected")
        return _receipt(record)
    try:
        response = dispatch(data_dir, {"command": "get_diagnostics",
                            "charger": charger, "location": location,
                            "response_timeout": limit},
                            malformed="invalid GetDiagnostics response")
        if not isinstance(response, dict):
            raise ValueError("Invalid response")
    except Exception:
        # A transport exception may follow an actual send. Never expose its
        # text, never retry, and keep the reservation available for receipt.
        record["result"] = "response_unconfirmed"
        _save(data_dir, record, "uncertain")
    else:
        record["result"] = "acknowledged"
        _save(data_dir, record, "accepted")
    return _receipt(record)
