"""Small read-only SNTP responder for an isolated charger link."""
import hashlib
import ipaddress
import os
import re
import socket
import struct
import subprocess
import sys
import time

MARK = "/run/systemd/timesync/synchronized"


def stamp(ns):
    sec, frac = divmod(ns, 1_000_000_000)
    return struct.pack("!II", (sec + 2208988800) & 0xffffffff, (frac << 32) // 1_000_000_000)


def status():
    env = {**os.environ, "LC_ALL": "C"}
    def query(*args):
        return subprocess.check_output(["timedatectl", *args], env=env, timeout=2, text=True).strip()
    if query("show", "-p", "NTPSynchronized", "--value") != "yes":
        raise ValueError("clock unsynchronized")
    ref = os.stat(MARK).st_mtime_ns
    age = (time.time_ns() - ref) / 1e9
    if not 0 <= age <= 7200:
        raise ValueError("stale synchronization")
    info = query("timesync-status")
    if not re.search(r"Leap:\s+normal", info):
        raise ValueError("invalid upstream leap state")
    match = re.search(r"Stratum:\s+(\d+)", info)
    if not match or not 1 <= int(match.group(1)) <= 14:
        raise ValueError("invalid upstream stratum")
    addr = ipaddress.ip_address(query("show-timesync", "-p", "ServerAddress", "--value"))
    refid = addr.packed if addr.version == 4 else hashlib.md5(addr.packed, usedforsecurity=False).digest()[:4]
    return int(match.group(1)) + 1, refid, ref, age


def response(q, rx, source):
    if len(q) != 48:
        raise ValueError("invalid request length")
    version = (q[0] >> 3) & 7
    if version not in (3, 4) or q[0] & 7 != 3 or q[40:48] == bytes(8):
        raise ValueError("invalid request")
    level, refid, ref, age = source
    return (struct.pack("!BBBbII4s", version << 3 | 4, level, min(17, max(4, q[2])),
                        -20, 1 << 16, int((1 + age * 0.0001) * 65536), refid)
            + stamp(ref) + q[40:48] + stamp(rx) + stamp(time.time_ns()))


def main(local, peer):
    local, peer = map(lambda x: str(ipaddress.IPv4Address(x)), (local, peer))
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.bind((local, 123))
        print("SNTP listening", local, flush=True)
        last_request = 0.0
        while True:
            q, sender = sock.recvfrom(512)
            rx = time.time_ns()
            if sender[0] not in (peer, local):
                continue
            now = time.monotonic()
            if now - last_request < 0.5:
                continue
            last_request = now
            try:
                reply = response(q, rx, status())
                sock.sendto(reply, sender)
                print(f"NTP reply peer={sender[0]} stratum={reply[1]}", flush=True)
            except (ValueError, OSError, subprocess.SubprocessError) as error:
                print(f"NTP withheld peer={sender[0]} reason={error}", flush=True)


if __name__ == "__main__":
    main(*sys.argv[1:])
