from __future__ import annotations

import logging
from typing import Any

from ocpp.messages import Call
from ocpp.v16 import ChargePoint as OcppChargePoint

from .commands import SessionCommands
from .handlers import SessionHandlers
from ocpp_csms.evidence.store import EventStore
from ocpp_csms.rfid.authorization import load_rfid_authorization
from ocpp_csms.transactions.archive import TransactionArchive

LOGGER = logging.getLogger("ocpp_csms.session")


class ChargePointSession(SessionCommands, SessionHandlers, OcppChargePoint):
    """One OCPP 1.6J connection with deliberately direct, permissive handlers."""

    def __init__(
        self,
        charge_point_id: str,
        connection: Any,
        transactions: TransactionArchive,
        events: EventStore,
        session_id: str | None = None,
    ) -> None:
        super().__init__(charge_point_id, connection)
        self.transactions = transactions
        self.events = events
        self.session_id = session_id
        self.connection = connection
        # Live occupancy belongs to this connection, never to archival evidence.
        self.connector_statuses: dict[int, str] = {}
        self.connector_status_observed_at: dict[int, float] = {}
        self.inbound_call_active = False
        self.control_requests = 0
        self.qualification_closing = False

    def _record(
        self,
        action: str,
        payload: dict[str, Any],
        *,
        direction: str = "in",
        transaction_id: int | None = None,
    ) -> None:
        try:
            self.events.record_ocpp(
                self.id,
                action,
                payload,
                direction=direction,
                transaction_id=transaction_id,
                session_id=self.session_id,
            )
        except Exception:
            LOGGER.exception("frame %s", self.connection.last_frame)

    def _record_response(
        self,
        action: str,
        response: dict[str, Any],
        *,
        transaction_id: int | None = None,
    ) -> None:
        self._record(
            action,
            response,
            direction="out",
            transaction_id=transaction_id,
        )

    def _rfid_status(self, id_tag: str) -> str:
        policy = load_rfid_authorization(self.transactions.data_dir)
        if not policy.valid:
            LOGGER.error(
                "RFID authorization file %s is invalid: %s",
                policy.source,
                policy.error,
            )
        return policy.status(id_tag)

    async def _handle_call(self, msg: Call):
        self.inbound_call_active = True
        observing = getattr(self.connection, "trial", None) is not None
        if observing:
            self.connection.action = msg.action
        if msg.action in {"Authorize", "StartTransaction"}:
            # A new charging attempt invalidates prior affirmative idle proof.
            self.connector_status_observed_at.clear()
        try:
            response = await super()._handle_call(msg)
            if response is None:
                return None

            transaction_id = None
            if msg.action == "StartTransaction":
                transaction_id = int(response.payload["transactionId"])

            self._record_response(
                msg.action,
                response.payload,
                transaction_id=transaction_id,
            )
            return response
        finally:
            if observing:
                self.connection.action = None
            self.inbound_call_active = False

