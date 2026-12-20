"""Exact-scope operator close: real WebSockets, evidence and privileged socket."""
import asyncio
import json
import os
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import websockets

from ocpp_csms.cli import build_parser
from ocpp_csms.cli.control import control_request
from ocpp_csms.control import ControlServer, dispatch_control, send_control
from ocpp_csms.evidence.store import EventStore
from ocpp_csms.server import CSMSServer
from ocpp_csms.session import ChargePointSession
from ocpp_csms.transactions.archive import TransactionArchive

CP = "fixture-A"
SID = "a" * 32
REQUEST = {"command": "close_idle_session", "charger": CP, "session_id": SID}
STATUS = {"connector_id": 1, "status": "Available", "error_code": "NoError"}


@pytest.fixture
def server(tmp_path):
    return CSMSServer("127.0.0.1", 0, TransactionArchive(tmp_path), EventStore(tmp_path))


@pytest.fixture
def session(server):
    connection = SimpleNamespace(open=True, closed=False)
    async def close(**kwargs):
        connection.open = False
        connection.closed = True
    connection.close = AsyncMock(side_effect=close)
    session = ChargePointSession(CP, connection, server.transactions, server.events, session_id=SID)
    server._active_sessions[CP] = session
    return session


@pytest.mark.parametrize("control_request_data,error", [
    ({"command": "close_idle_session", "session_id": SID}, "invalid_charger"),
    ({**REQUEST, "session_id": ""}, "invalid_session_id"),
    ({**REQUEST, "session_id": "A" * 32}, "invalid_session_id"),
    ({**REQUEST, "session_id": "b" * 32}, "session_mismatch"),
    ({**REQUEST, "charger": "other"}, "charger_not_connected"),
])
async def test_requires_exact_explicit_current_scope(server, session, control_request_data, error):
    assert await dispatch_control(server, control_request_data) == {"error": error}
    session.connection.close.assert_not_awaited()


async def test_idle_status_fail_closed(server, session):
    assert await dispatch_control(server, REQUEST) == {"error": "idle_status_unknown"}
    server.events.record_connector_status(CP, STATUS)
    # Archived Available is not current connection evidence.
    assert await dispatch_control(server, REQUEST) == {"error": "idle_status_unknown"}
    await session.on_status_notification(**STATUS)
    session.connector_status_observed_at[1] = time.monotonic() - 121
    assert await dispatch_control(server, REQUEST) == {"error": "idle_status_stale"}
    await session.on_status_notification(**{**STATUS, "status": "Preparing"})
    assert await dispatch_control(server, REQUEST) == {"error": "connector_not_available"}
    await session.on_status_notification(**STATUS)
    server.events.record_connector_status(CP, {**STATUS, "connector_id": 2})
    assert await dispatch_control(server, REQUEST) == {"error": "idle_status_unknown"}
    session.connection.close.assert_not_awaited()


async def test_open_transaction_blocks_even_with_available_status(server, session):
    await session.on_status_notification(**STATUS)
    server.events.commit_start(CP, {
        "connector_id": 1, "id_tag": "fixture", "meter_start": 1, "timestamp": "2026-01-01T00:00:00Z"
    })
    assert await dispatch_control(server, REQUEST) == {"error": "active_transaction"}
    session.connection.close.assert_not_awaited()


@pytest.mark.parametrize("attribute,value", [
    ("inbound_call_active", True), ("control_requests", 1),
])
async def test_refuses_inflight_traffic(server, session, attribute, value):
    await session.on_status_notification(**STATUS)
    setattr(session, attribute, value)
    assert await dispatch_control(server, REQUEST) == {"error": "session_busy"}
    session.connection.close.assert_not_awaited()


async def test_audit_failure_prevents_close(server, session, monkeypatch):
    await session.on_status_notification(**STATUS)
    def fail(*args, **kwargs):
        raise OSError("fixture")
    monkeypatch.setattr(server.events, "record_runtime", fail)
    assert await dispatch_control(server, REQUEST) == {"error": "session_close_audit_failed"}
    session.connection.close.assert_not_awaited()
    assert not session.qualification_closing


async def test_close_inflight_does_not_follow_replacement(server, session):
    await session.on_status_notification(**STATUS)
    entered = asyncio.Event()
    release = asyncio.Event()
    async def close(**kwargs):
        entered.set()
        await release.wait()
        session.connection.open = False
        session.connection.closed = True
    session.connection.close = AsyncMock(side_effect=close)
    task = asyncio.create_task(dispatch_control(server, REQUEST))
    await asyncio.wait_for(entered.wait(), 2)
    try:
        assert await dispatch_control(server, REQUEST) == {"error": "session_not_open"}
        assert await dispatch_control(server, {"command": "reset", "charger": CP}) == {"error": "session_closing"}
        replacement = ChargePointSession(
            CP, SimpleNamespace(open=True, close=AsyncMock()), server.transactions, server.events,
            session_id="b" * 32,
        )
        server._active_sessions[CP] = replacement
    finally:
        release.set()
    assert await asyncio.wait_for(task, 2) == {"ok": True, "response": {"closed": True, "session_id": SID}}
    replacement.connection.close.assert_not_awaited()
    assert await dispatch_control(server, REQUEST) == {"error": "session_mismatch"}


async def test_unconfirmed_close_is_not_success(server, session):
    await session.on_status_notification(**STATUS)
    session.connection.close = AsyncMock(side_effect=OSError("fixture"))
    assert await dispatch_control(server, REQUEST) == {"error": "session_close_unconfirmed", "session_id": SID}
    session.connection.close.assert_awaited_once()


async def test_privileged_control_socket(server, session, tmp_path, monkeypatch):
    if os.getuid() == 0:
        pytest.skip("root is always authorized")
    await session.on_status_notification(**STATUS)
    monkeypatch.setattr("ocpp_csms.control.os.geteuid", lambda: os.getuid() + 20000)
    async with ControlServer(server, tmp_path / "control.sock"):
        assert await send_control(tmp_path, REQUEST) == {"error": "session_close_permission_denied"}
    session.connection.close.assert_not_awaited()


def test_cli_requires_both_identifiers():
    parser, _ = build_parser()
    for args in (["close-idle-session"], ["close-idle-session", "--cp", CP],
                 ["close-idle-session", "--session-id", SID]):
        with pytest.raises(SystemExit):
            parser.parse_args(args)
    args = parser.parse_args(["close-idle-session", "--cp", CP, "--session-id", SID])
    assert control_request(args) == REQUEST


async def test_real_websocket_close_and_fresh_reconnect(server, tmp_path):
    async def call(peer, unique_id, action, payload):
        await peer.send(json.dumps([2, unique_id, action, payload]))
        response = json.loads(await asyncio.wait_for(peer.recv(), 3))
        assert response[:2] == [3, unique_id]
        # Let the receive loop finish recording the accepted response.
        await asyncio.sleep(0)
        return response[2]

    async with ControlServer(server, tmp_path / "control.sock"):
        async with websockets.serve(server.accept, "127.0.0.1", 0, subprotocols=["ocpp1.6"]) as listener:
            endpoint = f"ws://127.0.0.1:{listener.sockets[0].getsockname()[1]}"
            async with websockets.connect(endpoint + "/" + CP, subprotocols=["ocpp1.6"]) as target:
                async with websockets.connect(endpoint + "/fixture-B", subprotocols=["ocpp1.6"]) as other:
                    await call(target, "status", "StatusNotification", {"connectorId": 1, "status": "Available", "errorCode": "NoError"})
                    await call(other, "heartbeat-b", "Heartbeat", {})
                    old_session = server.session(CP).session_id
                    other_session = server.session("fixture-B").session_id
                    request = {**REQUEST, "session_id": old_session}
                    result = await asyncio.wait_for(send_control(tmp_path, request), 5)
                    assert result == {"ok": True, "response": {"session_id": old_session, "closed": True}}
                    await asyncio.wait_for(target.wait_closed(), 5)
                    assert target.close_code == 1001
                    await call(other, "heartbeat-b2", "Heartbeat", {})
                    assert server.session("fixture-B").session_id == other_session
                    async with websockets.connect(endpoint + "/" + CP, subprotocols=["ocpp1.6"]) as fresh:
                        await call(fresh, "heartbeat-a", "Heartbeat", {})
                        assert server.session(CP).session_id != old_session
                        assert await send_control(tmp_path, request) == {"error": "session_mismatch"}
                        await call(fresh, "heartbeat-a2", "Heartbeat", {})
    with server.events._connect() as db:
        assert db.execute("SELECT count(*) FROM runtime_events WHERE event='idle_session_close_requested'").fetchone()[0] == 1
        assert db.execute("SELECT count(*) FROM runtime_events WHERE event='idle_session_closed'").fetchone()[0] == 1
        assert db.execute("SELECT count(*) FROM events WHERE action IN ('Reset', 'ChangeAvailability', 'RemoteStopTransaction')").fetchone()[0] == 0
