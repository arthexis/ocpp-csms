"""One explicit transaction. No authority over the station or the classic ledger."""
from __future__ import annotations

import errno
import hashlib
import json
import logging
import os
import queue
import threading
import time
from pathlib import Path

from . import shadow

SEND_SECONDS = 20
ROOT = Path("/run/ocpp-shadow-arm")
ACTIONS = ("Authorize", "StartTransaction", "MeterValues", "StopTransaction")
LOG = logging.getLogger(__name__)


def configured(directory):
    station = os.getenv("OCPP_TRANSACTION_SHADOW_STATION")
    if not station or len(station) > 100 or os.getenv("OCPP_SHADOW_STATION"):
        return None
    try:
        mode = os.getenv("OCPP_TRANSACTION_SHADOW_POLICY", "csv")
        trial = Trial(station, directory, ROOT, mode)
        threading.Thread(target=trial.run, name="transaction-shadow", daemon=True).start()
        return trial
    except Exception:
        LOG.warning("Transaction shadow unavailable")
        return None


class Trial:
    def __init__(self, station, directory, root, mode="csv"):
        if mode not in ("csv", "absent-v1"):
            raise ValueError
        self.absent = mode == "absent-v1"
        self.guard = None
        self.station = station
        self.directory = directory
        self.root = root
        self.policy = Path(directory) / shadow.RFID_AUTH_FILENAME
        self.pending = queue.Queue(maxsize=32)
        self.failed = threading.Event()
        self.finished = threading.Event()
        self.auth = self.tx = None
        self.armed = threading.Event()
        self.frames = []
        self.size = self.meters = 0
        self.types = dict.fromkeys(ACTIONS, 0)

    def offer(self, session, raw=None, reply=None):
        """Only called after send or on disconnect. Never await the consumer."""
        if not self.armed.is_set() or self.finished.is_set() or self.failed.is_set():
            return
        try:
            if raw is not None and (len(raw) > 4096 or len(reply) > 4096):
                raise ValueError
            self.pending.put_nowait((session, raw, reply))
        except Exception:
            self.failed.set()

    def state(self, name):
        data = {"state": name, "counts": self.types, "pid": os.getpid()}
        path = self.root / "status.tmp"
        path.write_text(json.dumps(data) + "\n", encoding="ascii")
        path.replace(self.root / "status.json")
        LOG.info("Transaction shadow %s counts=%s", name, self.types)

    def check(self):
        if self.failed.is_set() or not (self.root / "claimed").is_file():
            raise ValueError
        if self.absent:
            self.guard.check()
        elif shadow._identity(self.policy) != self.identity:
            raise ValueError

    def run(self):
        claimed = False
        try:
            ticket = self.root / "arm"
            while not ticket.exists():
                if (self.root / "claimed").exists() or not self.root.is_dir() or self.failed.is_set():
                    return
                time.sleep(.5)
            if shadow._identity(ticket)[-1] > 401 or ticket.read_text(encoding="utf8") != self.station + "\n":
                return
            # Exclusive tombstone prevents re-arm after a crash or service restart.
            (self.root / "claimed").touch(mode=0o600, exist_ok=False)
            claimed = True
            ticket.unlink()
            if self.absent:
                from .absent_policy import AbsenceGuard
                self.guard = AbsenceGuard(self.policy)
                self.digest = "ABSENT-V1"
            else:
                self.identity = shadow._identity(self.policy)
                if not shadow.load_rfid_authorization(self.directory).valid:
                    raise ValueError
                self.digest = hashlib.sha256(self.policy.read_bytes()).hexdigest()
            self.check()
            self.armed.set()
            self.state("ARMED")
            while True:
                self.check()
                try:
                    item = self.pending.get(timeout=2)
                except queue.Empty:
                    item = None
                if self.absent:
                    self.check()
                if self.auth and time.monotonic() >= self.auth[0]:
                    self.auth = None
                if item is not None and self.observe(*item):
                    self.check()
                    self.armed.clear()
                    self.state("COMPARING")
                    self.deliver()
                    if self.absent:
                        self.check()
                    self.state("DISARMED_SENT")
                    return
                item = None
        except Exception:
            if claimed:
                try:
                    self.state("DISARMED_FAILED")
                except OSError:
                    LOG.warning("Transaction shadow stopped")
        finally:
            self.armed.clear()
            if self.guard is not None:
                self.guard.close()
            self.auth = self.tx = None
            self.frames.clear()
            while not self.pending.empty():
                self.pending.get_nowait()
            self.finished.set()

    def append(self, request, response):
        line = json.dumps([len(self.frames) + 1, self.station, request, response],
                          separators=(",", ":"), allow_nan=False).encode() + b"\n"
        self.size += len(line)
        if (len(line) > 4096 or self.size > shadow.MAX_BYTES
                or len(self.frames) >= shadow.MAX_PAIRS):
            raise ValueError
        self.types[request[2]] += 1
        self.frames.append(line)

    def observe(self, session, raw, reply):
        if raw is None:
            if self.tx and self.tx[0] == session:
                raise ValueError
            if self.auth and self.auth[1] == session:
                self.auth = None
            return False
        response = json.loads(reply)
        if response[0] == 2:
            return False
        request = json.loads(raw)
        if (request[0] != 2 or response[0] != 3 or request[1] != response[1]
                or request[2] not in ACTIONS):
            raise ValueError
        action, body = request[2:]
        if action == "Authorize":
            self.auth = None
            if not self.tx and response[2]["idTagInfo"]["status"] == "Accepted":
                self.auth = (time.monotonic() + 120, session, request, response)
            return False
        if action == "StartTransaction":
            if self.tx:
                raise ValueError
            auth, self.auth = self.auth, None
            if response[2]["idTagInfo"]["status"] != "Accepted":
                return False
            tx = response[2]["transactionId"]
            if type(tx) is not int or tx <= 0:
                raise ValueError
            self.tx = session, tx, body["connectorId"]
            if auth and auth[1] == session and auth[2][3]["idTag"] == body["idTag"]:
                self.append(*auth[2:])
            self.append(request, response)
            self.state("CAPTURING")
            return False
        if not self.tx:
            return False  # No observed accepted StartTransaction.
        if action == "MeterValues" and "transactionId" not in body:
            return False  # Unscoped telemetry.
        if (type(body["transactionId"]) is not int or self.tx[:2] != (session, body["transactionId"])
                or (action == "MeterValues" and self.tx[2] != body["connectorId"])):
            raise ValueError
        self.append(request, response)
        if action == "MeterValues":
            self.meters += 1
            return False
        if not self.meters:
            raise ValueError
        return True

    def deliver(self):
        # The isolated --live unit is started by a transient systemd.path.
        ready = self.root / "ready"
        ready.touch(mode=0o600, exist_ok=False)
        deadline = time.monotonic() + SEND_SECONDS
        fd = None
        try:
            while fd is None:
                self.check()
                if time.monotonic() >= deadline:
                    raise TimeoutError
                try:
                    fd = shadow._open()
                except OSError as exc:
                    if exc.errno not in (errno.ENOENT, errno.ENXIO):
                        raise
                    time.sleep(.05)
            ready.unlink()
            limit = min(4096, os.fpathconf(fd, "PC_PIPE_BUF"))
            for line in [f"RFID {self.digest}\n".encode(), *self.frames,
                         f"END {len(self.frames)}\n".encode()]:
                while True:
                    self.check()
                    if time.monotonic() >= deadline or len(line) > limit:
                        raise ValueError
                    try:
                        if os.write(fd, line) != len(line):
                            raise ValueError
                        break
                    except BlockingIOError:
                        time.sleep(.01)
        finally:
            if fd is not None:
                os.close(fd)
            ready.unlink(missing_ok=True)
