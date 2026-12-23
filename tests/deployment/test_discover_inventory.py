import json
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

SCRIPT = Path(__file__).resolve().parents[2] / "scripts/discover_inventory.py"


def show(args, **kwargs):
    unit = args[-1]
    enabled = "enabled" if unit == "ocpp-discover-restore.service" else "disabled"
    return subprocess.CompletedProcess(args, 0, stdout=(
        "LoadState=loaded\nType=oneshot\nRestart=no\nActiveState=inactive\n"
        "NeedDaemonReload=no\nResult=success\nDropInPaths=\n"
        f"FragmentPath=/etc/systemd/system/{unit}\nUnitFileState={enabled}\n"
    ))


class DiscoverInventory(unittest.TestCase):
    def run_check(self, policy="on_demand", query=show):
        import runpy
        from io import StringIO

        with (patch.object(Path, "read_text", return_value=policy,
                           side_effect=policy if isinstance(policy, Exception) else None),
              patch.object(subprocess, "run", side_effect=query) as calls,
              patch.object(sys, "stdout", new_callable=StringIO) as output,
              self.assertRaises(SystemExit) as exit_status):
            runpy.run_path(str(SCRIPT), run_name="__main__")
        self.assertEqual([call.args[0][-1] for call in calls.call_args_list],
                         ["ocpp-discover.service", "ocpp-discover-restore.service"])
        for call in calls.call_args_list:
            self.assertEqual(call.args[0][:2], ["systemctl", "show"])
            self.assertTrue(call.kwargs["check"])
            self.assertIn("--all", call.args[0])
            self.assertEqual(call.kwargs["timeout"], 5)
        result = json.loads(output.getvalue())
        self.assertEqual(exit_status.exception.code, int(bool(result["review"])))
        return result

    def test_standard_idle_pair(self):
        self.assertEqual(self.run_check("on_demand\n")["review"], [])

    def test_legacy_and_unknown_policy(self):
        for policy, recorded in [("resident", "resident"), ("", "invalid"),
                                 (FileNotFoundError(), "missing"),
                                 (PermissionError(), "unreadable")]:
            with self.subTest(policy=policy):
                result = self.run_check(policy)
                self.assertEqual(result["policy"], recorded)
                self.assertEqual(result["review"], ["policy"])

    def test_drift(self):
        for old, new in [("oneshot", "simple"), ("inactive", "active"),
                         ("disabled", "enabled"), ("enabled", "disabled"),
                         ("Restart=no", "Restart=on-failure"), ("success", "exit-code"),
                         ("loaded", "not-found"), ("Reload=no", "Reload=yes"),
                         ("DropInPaths=", "DropInPaths=/other"), ("DropInPaths=", ""),
                         ("/etc/systemd", "/usr/lib/systemd")]:
            def changed(*args, **kwargs):
                result = show(*args, **kwargs)
                result.stdout = result.stdout.replace(old, new)
                return result

            with self.subTest(change=new):
                self.assertTrue(self.run_check(query=changed)["review"])

    def test_failed_queries(self):
        for error in (FileNotFoundError(), subprocess.TimeoutExpired("systemctl", 5),
                      subprocess.CalledProcessError(1, "systemctl")):
            with self.subTest(error=error):
                self.assertTrue(self.run_check(query=error)["review"])
