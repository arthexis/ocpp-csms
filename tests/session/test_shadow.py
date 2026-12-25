import asyncio
import hashlib
import json
import os
from unittest.mock import AsyncMock

from ocpp_csms import shadow
from ocpp_csms.server import RecordedWebSocket


def test_copy_after_delivery(tmp_path, monkeypatch):
    policy = tmp_path / "rfid.csv"
    policy.write_text("001,Test,true\n")
    read, write = os.pipe()
    os.set_blocking(write, False)
    monkeypatch.setattr(shadow, "_open", lambda: write)

    async def exercise():
        socket = AsyncMock()
        conn = RecordedWebSocket(socket)
        conn.window = shadow.start("A", tmp_path)
        assert conn.window
        socket.recv.return_value = '[2,"1","Authorize",{"idTag":"001"}]'
        await conn.recv()
        await conn.send('[2,"cmd","Reset",{"type":"Soft"}]')
        assert conn.window.sent == 0
        await conn.send('[3,"1",{}]')
        socket.send.assert_awaited_with('[3,"1",{}]')
        assert conn.window.sent == 1
        conn.window.close()

    asyncio.run(exercise())
    header, pair, end = os.read(read, 4096).splitlines()
    os.close(read)
    assert header == b"RFID " + hashlib.sha256(policy.read_bytes()).hexdigest().encode()
    assert json.loads(pair)[:2] == [1, "A"]
    assert end == b"END 1"


def test_failures_never_block_classic(tmp_path, monkeypatch):
    policy = tmp_path / "rfid.csv"

    async def exercise():
        assert shadow.start("A", tmp_path) is None
        for failure in ("changed", "closed", "full", "large", "wrong"):
            policy.write_text("001,Test,true\n")
            read, write = os.pipe()
            os.set_blocking(write, False)
            monkeypatch.setattr(shadow, "_open", lambda: write)
            conn = RecordedWebSocket(AsyncMock())
            conn.window = shadow.start("A", tmp_path)
            assert conn.window
            conn.last_frame = '[2,"1","Heartbeat",{}]'
            if failure == "closed":
                os.close(read)
            elif failure == "changed":
                policy.write_text("001,Test,false\n")
            elif failure == "large":
                conn.last_frame = "X" * 5000
            elif failure == "wrong":
                conn.last_frame = '[2,"2","Heartbeat",{}]'
            else:
                try:
                    while True:
                        os.write(write, b"x"*1024)
                except BlockingIOError:
                    pass
                try:
                    while True:
                        os.write(write, b"x")
                except BlockingIOError:
                    pass
            await conn.send('[3,"1",{}]')
            conn.websocket.send.assert_awaited_once()
            assert conn.window.fd is None
            if failure != "closed":
                assert b"END " not in os.read(read, 65536)
                os.close(read)

    asyncio.run(exercise())
