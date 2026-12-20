"""Incoming OCPP 1.6J handler methods, inherited by the concrete session."""
from __future__ import annotations

import logging
import time
from typing import Any

from ocpp.routing import on
from ocpp.v16 import call_result
from ocpp_csms.time import utc_now_iso

# Preserve the existing operational logging namespace.
LOGGER = logging.getLogger("ocpp_csms.session")


class SessionHandlers:
    """OCPP incoming frame actions; state and recording live on ChargePointSession."""

    @on("BootNotification")
    async def on_boot_notification(self, **payload: Any) -> call_result.BootNotificationPayload:
        self._record("BootNotification", payload)
        return call_result.BootNotificationPayload(
            current_time=utc_now_iso(),
            interval=60,
            status="Accepted",
        )

    @on("Heartbeat")
    async def on_heartbeat(self, **payload: Any) -> call_result.HeartbeatPayload:
        self._record("Heartbeat", payload)
        return call_result.HeartbeatPayload(current_time=utc_now_iso())

    @on("Authorize")
    async def on_authorize(self, **payload: Any) -> call_result.AuthorizePayload:
        self._record("Authorize", payload)
        status = self._rfid_status(str(payload.get("id_tag", "")))
        return call_result.AuthorizePayload(id_tag_info={"status": status})

    @on("StatusNotification")
    async def on_status_notification(self, **payload: Any) -> call_result.StatusNotificationPayload:
        self._record("StatusNotification", payload)
        try:
            connector = int(payload["connector_id"])
            # A rejected/stale notification cannot refresh affirmative idle proof.
            self.connector_status_observed_at.pop(connector, None)
            accepted = self.events.record_connector_status(self.id, payload)
            if accepted:
                self.connector_statuses[connector] = str(payload["status"])
                if payload.get("error_code") == "NoError":
                    self.connector_status_observed_at[connector] = time.monotonic()
            else:
                LOGGER.info(
                    "ignored status %s connector %s",
                    payload.get("status"),
                    payload.get("connector_id"),
                )
        except Exception:
            LOGGER.exception("frame %s", self.connection.last_frame)
        return call_result.StatusNotificationPayload()

    @on("StartTransaction")
    async def on_start_transaction(self, **payload: Any) -> call_result.StartTransactionPayload:
        authorization = self._rfid_status(str(payload.get("id_tag", "")))
        if authorization != "Accepted":
            self._record("StartTransaction", payload, transaction_id=0)
            return call_result.StartTransactionPayload(
                transaction_id=0,
                id_tag_info={"status": authorization},
            )

        # The event, exact-retry identity, and allocation commit together.
        # Never acknowledge an uncommitted transaction or allocate from JSON.
        transaction_id = self.events.commit_start(self.id, payload, session_id=getattr(self, "session_id", None))
        try:
            await self.transactions.diagnostic_start(self.id, payload, transaction_id)
        except Exception:
            LOGGER.exception("Optional transaction JSON diagnostic failed for %s", self.id)
        return call_result.StartTransactionPayload(
            transaction_id=transaction_id,
            id_tag_info={"status": "Accepted"},
        )

    @on("StopTransaction")
    async def on_stop_transaction(self, **payload: Any) -> call_result.StopTransactionPayload:
        self.events.commit_transaction_evidence(self.id, "StopTransaction", payload, session_id=getattr(self, "session_id", None))
        return call_result.StopTransactionPayload()

    @on("MeterValues")
    async def on_meter_values(self, **payload: Any) -> call_result.MeterValuesPayload:
        self.events.commit_transaction_evidence(self.id, "MeterValues", payload, session_id=getattr(self, "session_id", None))
        return call_result.MeterValuesPayload()

    @on("DiagnosticsStatusNotification")
    async def on_diagnostics_status_notification(self, **payload: Any) -> call_result.DiagnosticsStatusNotificationPayload:
        """Preserve charger-reported diagnostic upload progress."""
        self._record("DiagnosticsStatusNotification", payload)
        return call_result.DiagnosticsStatusNotificationPayload()

    @on("FirmwareStatusNotification")
    async def on_firmware_status_notification(self, **payload: Any) -> call_result.FirmwareStatusNotificationPayload:
        """Preserve charger-reported firmware progress, including unsolicited updates."""
        self._record("FirmwareStatusNotification", payload)
        return call_result.FirmwareStatusNotificationPayload()

    @on("DataTransfer")
    async def on_data_transfer(self, **payload: Any) -> call_result.DataTransferPayload:
        """Preserve vendor evidence without executing vendor-defined operations."""
        self._record("DataTransfer", payload)
        return call_result.DataTransferPayload(status="UnknownVendorId")
