"""One optional, bounded session window. No replay result enters the CSMS."""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import stat
from pathlib import Path

from .rfid.authorization import RFID_AUTH_FILENAME, load_rfid_authorization

LOG = logging.getLogger(__name__)
FIFO = "/run/ocpp-blood-shadow/in"
WINDOW_SECONDS = 600
MAX_PAIRS = 4096
MAX_BYTES = 2 * 1024 * 1024


def _identity(path):
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_size > 262144:
        raise ValueError
    return info.st_dev, info.st_ino, info.st_ctime_ns, info.st_mtime_ns, info.st_size


def _open():
    import pwd
    fd = os.open(FIFO, os.O_WRONLY | os.O_NONBLOCK | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        info = os.fstat(fd)
        if (not stat.S_ISFIFO(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o620
                or info.st_uid != pwd.getpwnam("ocpp-shadow").pw_uid):
            raise ValueError
        return fd
    except Exception:
        os.close(fd)
        raise


class Window:
    def __init__(self, station, directory):
        self.station = station
        self.path = Path(directory) / RFID_AUTH_FILENAME
        self.identity = _identity(self.path)
        if not load_rfid_authorization(directory).valid:
            raise ValueError
        digest = hashlib.sha256(self.path.read_bytes()).hexdigest()
        if _identity(self.path) != self.identity:
            raise ValueError
        self.sent = self.size = 0
        self.timer = None
        self.fd = _open()
        try:
            self.limit = min(os.fpathconf(self.fd, "PC_PIPE_BUF"), 4096)
            self._write(f"RFID {digest}\n".encode())
            self.timer = asyncio.get_running_loop().call_later(WINDOW_SECONDS, self.close)
        except Exception:
            os.close(self.fd)
            raise

    def _write(self, data):
        if len(data) > self.limit or os.write(self.fd, data) != len(data):
            raise ValueError

    def pair(self, raw, reply):
        if self.fd is None:
            return
        try:
            if len(reply) > self.limit:
                raise ValueError
            response = json.loads(reply)
            if response[0] == 2:  # Independent CSMS-initiated CALL.
                return
            if len(raw) > self.limit:
                raise ValueError
            request = json.loads(raw)
            if request[0] != 2 or response[0] not in (3, 4) or response[1] != request[1]:
                raise ValueError
            if _identity(self.path) != self.identity:
                raise ValueError
            line = json.dumps([self.sent + 1, self.station, request, response],
                              ensure_ascii=True, separators=(",", ":"), allow_nan=False)
            data = line.encode() + b"\n"
            if self.size + len(data) > MAX_BYTES:
                raise ValueError
            self._write(data)
            self.size += len(data)
            self.sent += 1
            if self.sent == MAX_PAIRS:
                self.close()
        except Exception:
            self.close(False)

    def close(self, success=True):
        if self.fd is None:
            return
        if self.timer:
            self.timer.cancel()
        complete = False
        try:
            if success and self.sent and _identity(self.path) == self.identity:
                self._write(f"END {self.sent}\n".encode())
                complete = True
        except Exception:
            pass
        finally:
            try:
                os.close(self.fd)
            except OSError:
                pass
            self.fd = None
        LOG.info("Shadow producer complete=%s pairs=%d", complete, self.sent)


def start(station, directory):
    try:
        return Window(station, directory)
    except Exception:
        LOG.warning("Shadow unavailable, continuing without capture")
        return None
