import hashlib
from pathlib import Path
import runpy
import unittest


def page(after, ids, more=False):
    events = [{"id": n, "at": "2026-01-01T00:00:00Z", "charger_id": "fixture",
               "kind": "call", "action": "Heartbeat"} for n in ids]
    return {"schema": "ocpp-csms/export/v1", "data": {
        "source_id": "demo", "events": events, "status": {}, "energy": [],
        "transactions": [], "cursor": {"after": after, "next": ids[-1] if ids else after,
                                        "more": more}}}


SOURCE = hashlib.sha256(b"demo").hexdigest()
PROFILE = runpy.run_path(str(Path(__file__).resolve().parents[1] /
                             "recovery/group-charging-recovery.py"))
measure = PROFILE["export_witness"]


class ChargingRecovery(unittest.TestCase):
    def test_sparse_pagination(self):
        result = measure([page(0, [2], True), page(2, [6, 9])],
                         source_id="demo", recovered_head=9)
        self.assertEqual(result, dict(source=SOURCE, head=9, count=3,
                                      events="75a0cc231ba33c6cab58ff8bbcb167e7ff0b0d03a3795a34cf85074458d7ac53"))
        self.assertEqual(result, measure([page(0, [2, 6, 9])], source_id="demo", recovered_head=9))

    def test_empty_export(self):
        self.assertEqual(measure([page(0, [])], source_id="demo", recovered_head=0)["count"], 0)

    def test_invalid_stream(self):
        for pages in ([], [page(0, [2])], [page(0, [2, 2, 9])], [page(0, [9], True)],
                      [page(0, [2], True), page(3, [9])], [page(0, [9]), page(9, [])],
                      [page(0, [True, 9])]):
            self.assertRaises(ValueError, measure, pages, source_id="demo", recovered_head=9)
        self.assertRaises(ValueError, measure, [page(0, [9])], source_id="other", recovered_head=9)

    def test_logical_restore_evidence_drift(self):
        from unittest.mock import Mock

        rules = Mock()
        rules.require.side_effect = self.assertTrue
        pin = "a" * 64
        captured = dict(csms_schema=pin, databases={pin: pin}, roles=pin, globals=pin,
                        extensions=pin, source_heads={SOURCE: 9})
        witnesses = [measure([page(0, [2, 6, 9])], source_id="demo", recovered_head=9)]
        compare = PROFILE["verify_roundtrip"]
        compare(rules, captured, captured.copy(), witnesses)
        for key in ("roles", "globals", "extensions", "csms_schema", "databases", "source_heads"):
            restored = captured.copy()
            restored[key] = {"databases": {pin: "b" * 64}, "source_heads": {SOURCE: 8}}.get(key, "b" * 64)
            self.assertRaises(AssertionError, compare, rules, captured, restored, witnesses)
        self.assertRaises(AssertionError, compare, rules, captured, captured.copy(), [])
