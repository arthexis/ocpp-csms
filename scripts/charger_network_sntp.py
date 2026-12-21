"""Small read-only SNTP responder for an isolated charger link."""
import hashlib
import ipaddress
import json
import os
import socket
import struct
import subprocess
import sys
import time
from typing import NamedTuple

MARK = "/run/systemd/timesync/synchronized"
MAX_AGE_NS = 7200 * 10**9
TIMESYNC = "org.freedesktop.timesync1"
TIMEDATE = "org.freedesktop.timedate1"
MESSAGE_TYPE = "(uuuuittayttttbtt)"
CACHE_SECONDS = 2.0
RATE = 2.0
BURST = 8
# Linux's time64 socket timestamp ABI (not exported by all Python builds).
SO_TIMESTAMPNS_NEW = getattr(socket, "SO_TIMESTAMPNS_NEW", 64)
TIMESPEC = struct.Struct("=qq")


class Source(NamedTuple):
    stratum: int
    refid: bytes
    reference_ns: int
    root_delay_us: int
    dispersion_us: int


def stamp(ns):
    sec, frac = divmod(ns, 1_000_000_000)
    return struct.pack("!II", (sec + 2208988800) & 0xffffffff, (frac << 32) // 1_000_000_000)


def age_ns(reference_ns, now_ns):
    age = now_ns - reference_ns
    if not 0 <= age <= MAX_AGE_NS:
        raise ValueError("stale synchronization")
    return age


def property_value(service, path, interface, name, signature):
    reply = json.loads(subprocess.check_output(
        ["busctl", "--system", "--json=short", "get-property", service, path, interface, name],
        timeout=2, text=True,
    ))
    if not isinstance(reply, dict) or reply.get("type") != signature or "data" not in reply:
        raise ValueError(f"unexpected D-Bus signature for {name}")
    return reply["data"]


def source_from_message(message, address, reference_ns):
    # systemd-timesyncd exports timestamps and durations in microseconds.
    if not isinstance(message, list) or len(message) != 15:
        raise ValueError("invalid upstream NTPMessage")
    (leap, version, mode, stratum, _precision, root_delay, root_dispersion,
     _reference, t1, t2, t3, t4, ignored, count, jitter) = message
    values = (leap, version, mode, stratum, root_delay, root_dispersion,
              t1, t2, t3, t4, count, jitter)
    if any(type(value) is not int or value < 0 for value in values):
        raise ValueError("invalid upstream NTP values")
    if (leap != 0 or version not in (3, 4) or mode != 4
            or not 1 <= stratum <= 14 or ignored is not False or count == 0):
        raise ValueError("invalid or ignored upstream synchronization")
    if not all((t1, t2, t3, t4)) or t4 < t1 or t3 < t2:
        raise ValueError("invalid upstream timestamps")
    delay = (t4 - t1) - (t3 - t2)
    if delay < 0:
        raise ValueError("invalid upstream round-trip delay")
    # The absolute measured offset and jitter bound local clock error.
    offset = ((t2 - t1) + (t3 - t4))
    dispersion = root_dispersion + (abs(offset) + 1) // 2 + jitter + 1000
    addr = ipaddress.ip_address(address)
    refid = addr.packed if addr.version == 4 else hashlib.md5(addr.packed, usedforsecurity=False).digest()[:4]
    return Source(stratum + 1, refid, reference_ns, root_delay + delay, dispersion)


def status():
    if property_value(TIMEDATE, "/org/freedesktop/timedate1", TIMEDATE,
                      "NTPSynchronized", "b") is not True:
        raise ValueError("clock unsynchronized")
    ref = os.stat(MARK).st_mtime_ns
    age_ns(ref, time.time_ns())
    path = "/org/freedesktop/timesync1"
    manager = TIMESYNC + ".Manager"
    message = property_value(TIMESYNC, path, manager, "NTPMessage", MESSAGE_TYPE)
    address = property_value(TIMESYNC, path, manager, "ServerAddress", "(iay)")
    if os.stat(MARK).st_mtime_ns != ref:
        raise ValueError("upstream synchronization changed during sampling")
    if not isinstance(address, list) or len(address) != 2:
        raise ValueError("invalid upstream server address")
    family, raw = address
    if (not isinstance(raw, list)
            or (family, len(raw)) not in ((socket.AF_INET, 4), (socket.AF_INET6, 16))
            or any(type(value) is not int or not 0 <= value <= 255 for value in raw)):
        raise ValueError("invalid upstream server address family")
    return source_from_message(message, bytes(raw), ref)


def validate_request(q):
    if len(q) != 48:
        raise ValueError("invalid request length")
    version = (q[0] >> 3) & 7
    if version not in (3, 4) or q[0] & 7 != 3 or q[40:48] == bytes(8):
        raise ValueError("invalid request")
    return version


def fixed_16_16(microseconds, maximum):
    # Round uncertainty upwards, never advertise a smaller error.
    value = (microseconds * 65536 + 999999) // 1000000
    if not 0 <= value <= maximum:
        raise ValueError("upstream timing quality out of range")
    return value


def response(q, rx, source):
    version = validate_request(q)
    tx = time.time_ns()
    if tx < rx:
        raise ValueError("clock changed during request")
    # Keep the existing conservative 100 ppm aging allowance, but remove
    # the arbitrary one-second delay and dispersion floors.
    age = age_ns(source.reference_ns, tx)
    dispersion = source.dispersion_us + (age + 9_999_999) // 10_000_000
    delay = fixed_16_16(source.root_delay_us, 0x7fffffff)
    dispersion = fixed_16_16(dispersion, 0xffffffff)
    return (struct.pack("!BBBbiI4s", version << 3 | 4, source.stratum, q[2],
                        -20, delay, dispersion, source.refid)
            + stamp(source.reference_ns) + q[40:48] + stamp(rx) + stamp(tx))


class SourceCache:
    """Briefly reuse a coherent upstream sample during a request burst."""

    def __init__(self):
        self.until = None
        self.source = None
        self.error = None

    def read(self):
        now = time.monotonic()
        if self.until is None or now >= self.until:
            self.source = None
            self.error = None
            try:
                self.source = status()
            except (ValueError, OSError, subprocess.SubprocessError) as error:
                self.error = error
            self.until = time.monotonic() + CACHE_SECONDS
        if self.error is not None:
            raise ValueError(str(self.error))
        return self.source


class TokenBucket:
    def __init__(self):
        self.tokens = float(BURST)
        self.last = time.monotonic()

    def allow(self):
        now = time.monotonic()
        self.tokens = min(BURST, self.tokens + (now - self.last) * RATE)
        self.last = now
        if self.tokens < 1:
            return False
        self.tokens -= 1
        return True


def receive_timestamp_ns(ancillary):
    for level, kind, data in ancillary:
        if level == socket.SOL_SOCKET and kind == SO_TIMESTAMPNS_NEW and len(data) == TIMESPEC.size:
            sec, ns = TIMESPEC.unpack(data)
            if sec >= 0 and 0 <= ns < 10**9:
                return sec * 10**9 + ns
    raise ValueError("missing or invalid kernel receive timestamp")


def main(local, peer):
    local, peer = map(lambda x: str(ipaddress.IPv4Address(x)), (local, peer))
    cache = SourceCache()
    limits = {address: TokenBucket() for address in (peer, local)}
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        # Requests in the same burst may queue while upstream quality is
        # sampled. Use the arrival timestamp, not the later dequeue time.
        sock.setsockopt(socket.SOL_SOCKET, SO_TIMESTAMPNS_NEW, 1)
        sock.bind((local, 123))
        print("SNTP listening", local, flush=True)
        while True:
            q, ancillary, flags, sender = sock.recvmsg(512, socket.CMSG_SPACE(TIMESPEC.size))
            limiter = limits.get(sender[0])
            if limiter is None or not limiter.allow():
                continue
            try:
                if flags & (socket.MSG_TRUNC | socket.MSG_CTRUNC):
                    raise ValueError("truncated request")
                rx = receive_timestamp_ns(ancillary)
                validate_request(q)
                reply = response(q, rx, cache.read())
                sock.sendto(reply, sender)
                print(f"NTP reply peer={sender[0]} stratum={reply[1]}", flush=True)
            except (ValueError, OSError, subprocess.SubprocessError) as error:
                print(f"NTP withheld peer={sender[0]} reason={error}", flush=True)


if __name__ == "__main__":
    main(*sys.argv[1:])
