import asyncio
import json
import os
import threading
import time
from pathlib import Path

import pytest
import websockets

from ocpp_csms import transaction_shadow as arm
from ocpp_csms.evidence.store import EventStore
from ocpp_csms.persistent_wal import persistent_wal
from ocpp_csms.server import CSMSServer
from ocpp_csms.transactions.archive import TransactionArchive

START = {"connectorId": 1, "idTag": "TEST", "meterStart": 100,
         "timestamp": "2026-01-01T00:00:00Z"}
METER = {"connectorId": 1, "transactionId": 1, "meterValue": [
    {"timestamp": "2026-01-01T07:01:00Z", "sampledValue": [
        {"value": "6135", "unit": "Wh"}, {"value": "72", "measurand": "SoC", "unit": "Percent"}]}]}
STOP = {"transactionId": 1, "meterStop": 6140, "timestamp": "2026-01-01T08:02:00Z"}
ACCEPT = {"idTagInfo": {"status": "Accepted"}}


def call(trial, action, body, reply, session="s"):
    return trial.observe(session, json.dumps([2, "a", action, body]), json.dumps([3, "a", reply]))


def begin(trial):
    call(trial, "StartTransaction", START, dict(ACCEPT, transactionId=1))


def test_no_start_and_disconnect(tmp_path):
    trial = arm.Trial("LAB", tmp_path, tmp_path)
    assert not call(trial, "MeterValues", METER, {})
    assert not call(trial, "StopTransaction", STOP, {})
    assert not trial.frames
    begin(trial)
    with pytest.raises(ValueError):
        trial.observe("s", None, None)
    with pytest.raises(ValueError):
        call(trial, "MeterValues", METER, {}, "other")
    with pytest.raises(ValueError):
        call(trial, "StopTransaction", STOP, {})
    with pytest.raises(ValueError):
        call(trial, "MeterValues", dict(METER, transactionId=9), {})


def test_long_transaction_and_limits(tmp_path, monkeypatch):
    trial = arm.Trial("LAB", tmp_path, tmp_path)
    begin(trial)
    clock = time.monotonic()
    monkeypatch.setattr(arm, "time", type("Clock", (), {"monotonic": lambda: clock + 86400}))
    for _ in range(1000):
        assert not call(trial, "MeterValues", METER, {})
    assert call(trial, "StopTransaction", STOP, {})
    assert trial.meters == 1000
    with pytest.raises(ValueError):
        trial.append([2, "x"*4096, "MeterValues", METER], [3, "x", {}])
    trial.size = arm.shadow.MAX_BYTES
    with pytest.raises(ValueError):
        trial.append([2, "a", "MeterValues", METER], [3, "a", {}])


def test_queue_and_restart(tmp_path):
    trial = arm.Trial("LAB", tmp_path, tmp_path)
    trial.armed.set()
    for _ in range(33):
        trial.offer("s", "{}", "{}")
    assert trial.failed.is_set()
    assert trial.pending.qsize() == 32
    (tmp_path / "claimed").touch()
    other = arm.Trial("LAB", tmp_path, tmp_path)
    other.run()
    assert other.finished.is_set() and not other.armed.is_set()


@pytest.mark.parametrize("failure", ["pressure", "lost", "drift"])
def test_failed_delivery(tmp_path, monkeypatch, failure):
    trial = arm.Trial("LAB", tmp_path, tmp_path)
    (tmp_path / "arm").write_text("LAB\n")
    trial.policy.write_text("TEST,Example,true\n")
    r, w = os.pipe()
    os.set_blocking(w, False)
    monkeypatch.setattr(arm.shadow, "_open", lambda: w)
    if failure == "lost":
        os.close(r)
    if failure == "pressure":
        with pytest.raises(BlockingIOError):
            while True:
                os.write(w, b"x"*4096)
        monkeypatch.setattr(arm, "SEND_SECONDS", .1)
    worker = threading.Thread(target=trial.run, daemon=True)
    worker.start()
    assert trial.armed.wait(3)
    if failure == "drift":
        trial.policy.write_text("TEST,Example,false\n")
    for action, body, reply in [("StartTransaction", START, dict(ACCEPT, transactionId=1)),
                                ("MeterValues", METER, {}), ("StopTransaction", STOP, {})]:
        trial.offer("s", json.dumps([2, "a", action, body]), json.dumps([3, "a", reply]))
    worker.join(4)
    assert trial.finished.is_set()
    assert "DISARMED_FAILED" in (tmp_path / "status.json").read_text()
    if failure == "drift":
        os.close(w)
    if failure != "lost":
        os.close(r)


@pytest.mark.parametrize("existing", [True, False])
def test_connected_station(tmp_path, monkeypatch, existing):
    exercise_station(tmp_path, monkeypatch, existing, False)


def test_direct_start(tmp_path, monkeypatch):
    exercise_station(tmp_path, monkeypatch, True, True)


def exercise_station(tmp_path, monkeypatch, existing, absent):
    monkeypatch.delenv("OCPP_TRANSACTION_SHADOW_POLICY", raising=False)
    if absent:
        monkeypatch.setenv("OCPP_TRANSACTION_SHADOW_POLICY", "absent-v1")
    monkeypatch.setenv("OCPP_TRANSACTION_SHADOW_STATION", "LAB")
    monkeypatch.delenv("OCPP_SHADOW_STATION", raising=False)
    live = os.getenv("TRIAL_LIVE") == "1"
    root = Path("/run/ocpp-shadow-arm") if live else tmp_path / "arm-state"
    if not live:
        # Match the service's separate runtime and policy-storage directories.
        # The test itself must not flood the policy watch with status writes.
        root.mkdir(mode=0o700)
    monkeypatch.setattr(arm, "ROOT", root)
    policy = tmp_path / "rfid.csv"
    if not absent:
        policy.write_text("TEST,Example,true\nDENY,Other,false\n")
    # Both socket variants (including the real systemd/FIFO reader) use
    # isolated synthetic evidence storage. The positive transport trial
    # tests matching one transaction, not scheduler-dependent exhaustion
    # of the absence watch's bounded drain. Separate backlog/drift tests
    # still exercise the real fail-closed guard without substitution.
    evidence = tmp_path / "evidence"
    server = CSMSServer("127.0.0.1", 0, TransactionArchive(tmp_path), EventStore(evidence))
    trial = server._trial
    if not live:
        r, w = os.pipe()
        os.set_blocking(w, False)
        monkeypatch.setattr(arm.shadow, "_open", lambda: w)

    async def exchange(ws, mid, action, body):
        await ws.send(json.dumps([2, mid, action, body]))
        response = json.loads(await asyncio.wait_for(ws.recv(), 3))
        assert response[:2] == [3, mid]
        return response[2]

    async def enable():
        (root / "arm").write_text("LAB\n")
        assert await asyncio.to_thread(trial.armed.wait, 3)

    async def check():
        async with websockets.serve(server.accept, "127.0.0.1", 0, subprotocols=["ocpp1.6"]) as listener:
            url = f"ws://127.0.0.1:{listener.sockets[0].getsockname()[1]}/"
            if not existing:
                await enable()
            async with websockets.connect(url+"LAB", subprotocols=["ocpp1.6"]) as ws:
                await exchange(ws, "h", "Heartbeat", {})
                if existing:
                    await enable()
                async with websockets.connect(url+"OTHER", subprotocols=["ocpp1.6"]) as other:
                    await exchange(other, "other", "Authorize", {"idTag": "TEST"})
                assert not trial.frames and trial.auth is None
                if not absent:
                    rejected = await exchange(ws, "bad", "Authorize", {"idTag": "DENY"})
                    assert rejected["idTagInfo"]["status"] == "Blocked"
                    denied = await exchange(ws, "no", "StartTransaction", dict(START, idTag="DENY"))
                    assert denied["transactionId"] == 0
                    assert await exchange(ws, "auth", "Authorize", {"idTag": "TEST"}) == ACCEPT
                accepted = await exchange(ws, "start", "StartTransaction", START)
                tx = accepted["transactionId"]
                assert tx > 0
                await exchange(ws, "sample", "MeterValues", dict(METER, transactionId=tx))
                await exchange(ws, "stop", "StopTransaction", dict(STOP, transactionId=tx))
                assert await asyncio.to_thread(trial.finished.wait, 4)
                await exchange(ws, "later", "Heartbeat", {})

    # serve_forever normally keeps the WAL open for the whole server lifetime.
    # This lower-level socket fixture must do the same to avoid artificial
    # WAL/shm create-delete bursts under the deliberately fail-closed watcher.
    with persistent_wal(evidence):
        asyncio.run(check())
    assert "DISARMED_SENT" in (root / "status.json").read_text()
    assert not (root / "ready").exists()
    assert not trial.frames
    assert policy.exists() != absent
    assert trial.types == dict(zip(arm.ACTIONS, [int(not absent), 1, 1, 1]))
    if live:
        return
    data = os.read(r, 8192)
    os.close(r)
    if absent:
        assert data.startswith(b"RFID ABSENT-V1\n")
        assert data.endswith(b"END 3\n")
    else:
        assert data.endswith(b"END 4\n")
    rows = [json.loads(line) for line in data.splitlines()[1:-1]]
    assert [row[1] for row in rows] == ["LAB"] * (3 if absent else 4)
    assert [row[2][2] for row in rows] == list(arm.ACTIONS[int(absent):])
    assert rows[-3][3][2]["transactionId"] == rows[-2][2][3]["transactionId"] == rows[-1][2][3]["transactionId"]
    if not absent and os.environ.get("TRIAL_NATIVE"):
        import subprocess
        result = subprocess.run([os.environ["TRIAL_NATIVE"], "--paired", str(policy)],
                                input=data, capture_output=True, timeout=15, check=True)
        summary = json.loads(result.stdout)
        assert summary["seen"] == summary["matched"] == 4
        assert not (summary["different"] or summary["unsupported"] or summary["unmapped"])
        assert summary["meter_checks"] == 1
        print("native", existing, summary)


@pytest.mark.parametrize("case", ["empty", "invalid", "dangling", "missing-parent", "unsafe", "csv"])
def test_no_policy_fallback(tmp_path, case):
    parent = tmp_path / "data"
    if case != "missing-parent":
        parent.mkdir(mode=0o700)
    leaf = parent / "rfid.csv"
    if case == "empty":
        leaf.touch()
    elif case == "invalid":
        leaf.write_bytes(b"\xff")
    elif case == "dangling":
        leaf.symlink_to("missing")
    elif case == "unsafe":
        parent.chmod(0o777)
    (tmp_path / "arm").write_text("LAB\n")
    trial = arm.Trial("LAB", parent, tmp_path, "csv" if case == "csv" else "absent-v1")
    worker = threading.Thread(target=trial.run, daemon=True)
    worker.start()
    assert trial.finished.wait(3)
    assert "DISARMED_FAILED" in (tmp_path / "status.json").read_text()
    assert not trial.armed.is_set()


@pytest.mark.parametrize("case", ["transient", "replace", "watch-loss", "loader", "overflow", "backlog"])
def test_absence_drift(tmp_path, case, monkeypatch):
    from ocpp_csms import absent_policy as ap

    parent = tmp_path / "data"
    parent.mkdir(mode=0o700)
    guard = ap.AbsenceGuard(parent / "rfid.csv")
    try:
        (parent / "unrelated").touch()
        guard.check()
        if case == "transient":
            guard.policy.touch()
            guard.policy.unlink()
        elif case == "replace":
            parent.rename(tmp_path / "old")
            parent.mkdir(mode=0o700)
        elif case == "watch-loss":
            parent.rename(tmp_path / "old")
            (tmp_path / "old").rename(parent)
        elif case == "loader":
            monkeypatch.setattr(ap, "load_rfid_authorization",
                                lambda _: type("Policy", (), {"valid": True, "allow_all": False}))
        elif case == "backlog":
            # Even unrelated, valid events must fail closed when the bounded
            # drain cannot establish a quiescent watch.
            name = b"noise\0\0\0"
            monkeypatch.setattr(
                ap.os, "read",
                lambda *_: ap._EVENT.pack(guard.watch, 0x002, 0, len(name)) + name,
            )
        else:
            monkeypatch.setattr(ap.os, "read", lambda *_: ap._EVENT.pack(-1, 0x4000, 0, 0))
        with pytest.raises(ValueError):
            guard.check()
    finally:
        guard.close()


def test_drift_before_end(tmp_path, monkeypatch):
    trial = arm.Trial("LAB", tmp_path, tmp_path, "absent-v1")
    (tmp_path / "arm").write_text("LAB\n")
    r, w = os.pipe()
    monkeypatch.setattr(arm.shadow, "_open", lambda: w)
    write = os.write

    def drift(fd, data):
        n = write(fd, data)
        if fd == w and b"StopTransaction" in data:
            trial.policy.touch()
            trial.policy.unlink()
        return n

    monkeypatch.setattr(arm.os, "write", drift)
    threading.Thread(target=trial.run, daemon=True).start()
    assert trial.armed.wait(3)
    for action, body, reply in [("StartTransaction", START, dict(ACCEPT, transactionId=1)),
                                ("MeterValues", METER, {}), ("StopTransaction", STOP, {})]:
        trial.offer("s", json.dumps([2, "a", action, body]), json.dumps([3, "a", reply]))
    assert trial.finished.wait(4)
    assert "DISARMED_FAILED" in (tmp_path / "status.json").read_text()
    data = os.read(r, 8192)
    os.close(r)
    assert b"StopTransaction" in data and b"END " not in data
