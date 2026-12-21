import hashlib
import importlib.util
from pathlib import Path
import socket
import struct
import sys
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

SPEC = importlib.util.spec_from_file_location(
    "charger_network_sntp", Path(__file__).resolve().parents[1] / "scripts/charger_network_sntp.py"
)
sntp = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(sntp)

# Anonymized example matching a systemd 252 NTPMessage, with the same timing
# deltas (167872 us RTT, -4131 us offset, 5230 us jitter) as the field case.
NOW = 1797844288996170626
REF = NOW - 1432 * 10**9
BASE_US = REF // 1000
MESSAGE = [
    0, 4, 4, 1, -25, 0, 30, [80, 80, 83, 0],
    BASE_US, BASE_US + 79805, BASE_US + 79805, BASE_US + 167872,
    False, 55, 5230,
]


def request(version=4, poll=0):
    # A client may use an unpredictable cookie instead of its wall clock.
    return bytes([version << 3 | 3, 0, poll, 0]) + bytes(36) + bytes.fromhex("3b80778d7072fd12")


class SntpTests(unittest.TestCase):
    def source(self):
        return sntp.source_from_message(MESSAGE, "192.0.2.1", REF)

    def test_reply_copies_originate_and_reports_measured_quality(self):
        source = self.source()
        self.assertEqual(source.root_delay_us, 167872)
        self.assertEqual(source.dispersion_us, 30 + 4131 + 5230 + 1000)
        for version, poll in ((3, 6), (4, 0), (4, 255)):
            with self.subTest(version=version, poll=poll), patch.object(sntp.time, "time_ns", return_value=NOW):
                q = request(version, poll)
                rx = NOW - 1_000_000
                reply = sntp.response(q, rx, source)
                self.assertEqual(len(reply), 48)
                self.assertEqual(reply[:3], bytes([version << 3 | 4, 2, poll]))
                self.assertEqual(reply[16:24], sntp.stamp(REF))
                self.assertEqual(reply[24:32], q[40:48])
                self.assertEqual(reply[32:40], sntp.stamp(rx))
                self.assertEqual(reply[40:48], sntp.stamp(NOW))
                delay, dispersion = struct.unpack("!iI", reply[4:12])
                expected_dispersion = (source.dispersion_us + 143200) / 10**6
                self.assertGreaterEqual(delay / 65536, 0.167872)
                self.assertLess(delay / 65536 - 0.167872, 1 / 65536)
                self.assertGreaterEqual(dispersion / 65536, expected_dispersion)
                self.assertLess(dispersion / 65536 - expected_dispersion, 1 / 65536)
                self.assertLess((delay / 2 + dispersion) / 65536, 1.5)

    def test_ipv6_upstream_reference_and_inherited_quality(self):
        message = MESSAGE.copy()
        message[3:7] = [3, -25, 120000, 20000]
        addr = "2001:db8::1"
        source = sntp.source_from_message(message, addr, REF)
        self.assertEqual(source.stratum, 4)
        self.assertEqual(source.root_delay_us, 287872)
        self.assertEqual(source.dispersion_us, 20000 + 4131 + 5230 + 1000)
        self.assertEqual(source.refid, hashlib.md5(socket.inet_pton(socket.AF_INET6, addr),
                                                   usedforsecurity=False).digest()[:4])

    def test_invalid_requests(self):
        for packet in (b"", bytes(48), bytes([0x24]) + bytes(47),
                       request(2), request()[:-1] + b"\0\0", request()[:40] + bytes(8)):
            with self.subTest(packet=packet), self.assertRaises(ValueError):
                sntp.response(packet, NOW, self.source())

    def test_invalid_upstream_evidence(self):
        for index, value in ((0, 3), (1, 2), (2, 3), (3, 0), (3, 15),
                             (5, -1), (6, -1), (8, 0), (10, BASE_US),
                             (11, BASE_US - 1), (12, True), (13, 0), (14, -1)):
            message = MESSAGE.copy()
            message[index] = value
            with self.subTest(index=index, value=value), self.assertRaises(ValueError):
                sntp.source_from_message(message, "192.0.2.1", REF)

    def test_stale_future_and_unrepresentable_source(self):
        source = self.source()
        for invalid in (
            source._replace(reference_ns=NOW - sntp.MAX_AGE_NS - 1),
            source._replace(reference_ns=NOW + 1),
            source._replace(root_delay_us=10**15),
            source._replace(dispersion_us=10**15),
        ):
            with self.subTest(source=invalid), patch.object(sntp.time, "time_ns", return_value=NOW):
                with self.assertRaises(ValueError):
                    sntp.response(request(), NOW, invalid)
        with patch.object(sntp.time, "time_ns", return_value=NOW):
            with self.assertRaises(ValueError):
                sntp.response(request(), NOW + 1, source)

    def test_status_dbus_contract(self):
        with patch.object(sntp, "property_value", side_effect=[
            True, MESSAGE, [socket.AF_INET, [192, 0, 2, 1]],
        ]) as query, patch.object(sntp.os, "stat", return_value=SimpleNamespace(st_mtime_ns=REF)), \
                patch.object(sntp.time, "time_ns", return_value=NOW):
            self.assertEqual(sntp.status(), self.source())
            self.assertEqual([c.args[3] for c in query.call_args_list],
                             ["NTPSynchronized", "NTPMessage", "ServerAddress"])

    def test_status_rejects_unsynchronized_or_changed_sample(self):
        with patch.object(sntp, "property_value", return_value=False):
            with self.assertRaisesRegex(ValueError, "unsynchronized"):
                sntp.status()
        with patch.object(sntp, "property_value", side_effect=[
            True, MESSAGE, [socket.AF_INET, [192, 0, 2, 1]],
        ]), patch.object(sntp.os, "stat", side_effect=[
            SimpleNamespace(st_mtime_ns=REF), SimpleNamespace(st_mtime_ns=REF + 1),
        ]), patch.object(sntp.time, "time_ns", return_value=NOW):
            with self.assertRaisesRegex(ValueError, "changed during sampling"):
                sntp.status()

    def test_cache_reuses_sample_but_never_reuses_failed_quality(self):
        with patch.object(sntp.time, "monotonic", return_value=10.0) as clock, \
                patch.object(sntp, "status", side_effect=[
                    self.source(), ValueError("no sync"), self.source(),
                ]) as status:
            cache = sntp.SourceCache()
            self.assertEqual(cache.read(), self.source())
            self.assertEqual(cache.read(), self.source())
            self.assertEqual(status.call_count, 1)
            clock.return_value += sntp.CACHE_SECONDS
            with self.assertRaisesRegex(ValueError, "no sync"):
                cache.read()
            with self.assertRaisesRegex(ValueError, "no sync"):
                cache.read()
            self.assertEqual(status.call_count, 2)
            clock.return_value += sntp.CACHE_SECONDS
            self.assertEqual(cache.read(), self.source())

    def test_bounded_bursts(self):
        with patch.object(sntp.time, "monotonic", return_value=10.0) as clock:
            bucket = sntp.TokenBucket()
            self.assertTrue(all(bucket.allow() for _ in range(sntp.BURST)))
            self.assertFalse(bucket.allow())
            clock.return_value += 0.5
            self.assertTrue(bucket.allow())
            self.assertFalse(bucket.allow())

    def test_kernel_timestamp_validation(self):
        valid = [(socket.SOL_SOCKET, sntp.SO_TIMESTAMPNS_NEW, sntp.TIMESPEC.pack(123, 456))]
        self.assertEqual(sntp.receive_timestamp_ns(valid), 123000000456)
        for ancillary in ([], [(socket.SOL_SOCKET, sntp.SO_TIMESTAMPNS_NEW,
                                 sntp.TIMESPEC.pack(123, 10**9))]):
            with self.assertRaises(ValueError):
                sntp.receive_timestamp_ns(ancillary)

    @unittest.skipUnless(sys.platform == "linux", "requires the Linux timestamp ABI")
    def test_queued_datagram_keeps_its_arrival_timestamp(self):
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as receiver, \
                socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sender:
            receiver.setsockopt(socket.SOL_SOCKET, sntp.SO_TIMESTAMPNS_NEW, 1)
            receiver.bind(("127.0.0.1", 0))
            receiver.settimeout(1)
            before = time.time_ns()
            sender.sendto(request(), receiver.getsockname())
            time.sleep(0.05)
            dequeue = time.time_ns()
            packet, ancillary, flags, _ = receiver.recvmsg(512, socket.CMSG_SPACE(sntp.TIMESPEC.size))
            self.assertEqual(packet, request())
            self.assertEqual(flags, 0)
            arrived = sntp.receive_timestamp_ns(ancillary)
            self.assertLessEqual(before, arrived)
            self.assertLess(arrived, dequeue)

    def test_all_four_ntp_names_are_pinned(self):
        template = (Path(__file__).resolve().parents[1] /
                    "ansible/templates/charger-network-dns.conf.j2").read_text()
        self.assertEqual(
            [line for line in template.splitlines() if ".pool.ntp.org" in line],
            [f"host-record={n}.pool.ntp.org,{{{{ charger_network_local_ip }}}},60" for n in range(4)],
        )


if __name__ == "__main__":
    unittest.main()
