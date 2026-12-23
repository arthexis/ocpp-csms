"""Regression coverage for the measured CSMS charger interruption window."""
import json
import shutil
import sqlite3
import subprocess
import sys
import types
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from ocpp_csms.install_cutover import (
    storage_preflight, verify_candidate_ready, verify_candidate_runtime_status, verify_handoff_storage,
)
from ocpp_csms.schema import create_current_schema, CURRENT_SCHEMA_VERSION
from tests.ansible_contract import action, argv, one_task, read_yaml, task_index
from tests.support import REPO_ROOT

CUTOVER = REPO_ROOT / "ansible/roles/ocpp_csms/tasks/cutover.yml"


def _tasks():
    return read_yaml(CUTOVER)


def _activation(tasks):
    return one_task(tasks, lambda t: "block" in t and "rescue" in t)


def _idx(tasks, name):
    return task_index(tasks, lambda t: t.get("name") == name)


def test_preflight_and_unit_staging_precede_provider_withdrawal_and_handoff():
    tasks = _tasks()
    activation = _activation(tasks)
    preflight = _idx(tasks, "Preflight selected storage as systemd service user")
    stage = _idx(tasks, "Stage root-owned systemd unit for atomic handoff")
    assert _idx(tasks, "Verify prepared storage handoff contract before interruption") < preflight
    assert preflight < _idx(tasks, "Verify candidate OCPP CSMS diagnostic CLI before interruption") < stage < tasks.index(activation)
    assert tasks[preflight]["become_user"] == "{{ ocpp_csms_service_user }}"
    assert "storage-preflight" in argv(tasks[preflight])
    copy = action(tasks[stage], "copy")
    assert copy["dest"] == "{{ ocpp_csms_service_path }}.pending"
    assert copy["owner"] == copy["group"] == "root"
    assert copy["unsafe_writes"] is False
    assert "notify" not in tasks[stage]
    assert any(action(t, "file").get("path") == copy["dest"] and
               action(t, "file").get("state") == "absent" for t in activation["always"])


def test_measured_handoff_keeps_stop_and_both_health_checks_inside_window():
    body = _activation(_tasks())["block"]
    assert task_index(body, lambda task: task.get("register") == "ocpp_csms_discover_idle") < _idx(
        body, "Start critical handoff timer") < _idx(body, "Stop existing OCPP CSMS service")
    assert _idx(body, "Enable and start candidate OCPP CSMS service") < _idx(
        body, "Verify candidate OCPP CSMS listener and application status") < _idx(
        body, "End critical handoff timer after health verification")
    health = body[_idx(body, "Verify candidate OCPP CSMS listener and application status")]
    assert "candidate-ready" in argv(health)
    assert "--listener-timeout" in argv(health) and "--status-timeout" in argv(health)


def test_one_final_service_identity_gate_and_atomic_unit_publication_after_stop():
    tasks = _tasks()
    activation = _activation(tasks)
    body = activation["block"]
    gate = _idx(body, "Verify selected storage as systemd service user")
    stop = _idx(body, "Stop existing OCPP CSMS service")
    publish = _idx(body, "Install and reload live OCPP CSMS systemd unit")
    marker = _idx(body, "Mark candidate writer as potentially started before service start")
    assert stop < gate < publish < marker
    assert body[gate]["become_user"] == "{{ ocpp_csms_service_user }}"
    assert "storage-handoff-verify" in argv(body[gate])
    assert any(arg.startswith("--expected-identity=") for arg in argv(body[gate]))
    assert not any("schema-verify" in argv(t) or action(t, "stat") for t in body[stop:marker])
    assert "Restart=always" in (CUTOVER.parents[1] / "templates/ocpp-csms.service.j2").read_text()
    shell = body[publish]["ansible.builtin.shell"]
    assert "mv -T --" in shell and ".pending" in shell and "&& systemctl daemon-reload" in shell
    assert _idx(tasks, "Preserve previous live systemd unit") < tasks.index(activation)
    assert "not (ocpp_csms_candidate_writer_may_have_started" in str(activation["rescue"][0])
    assert _idx(activation["rescue"], "Restore previous systemd unit before candidate start") > 0



def test_storage_identity_argv_roundtrip_through_ansible(tmp_path):
    """Exercise the production task argv on disposable storage, not the live service.

    Ansible core 2.14 can turn a bare rendered JSON argument into a Python
    dictionary and then stringify it with single quotes. The flagged token
    must survive the real command module unchanged through both tasks.
    """
    ansible = shutil.which("ansible-playbook")
    if ansible is None:
        pytest.skip("requires Ansible; Debian CSMS CI installs core 2.14.18")

    root = tmp_path / "schema"
    create_current_schema(root)
    archives = root / "transactions"
    archives.mkdir()
    tasks = _tasks()
    preflight = tasks[_idx(tasks, "Preflight selected storage as systemd service user")]
    body = _activation(tasks)["block"]
    gate = body[_idx(body, "Verify selected storage as systemd service user")]

    # Keep the actual command, arguments and register; strip only the role's
    # activation predicate and privilege escalation for this isolated DB.
    selected = [
        {key: value for key, value in task.items() if key not in ("become", "become_user", "when")}
        for task in (preflight, gate)
    ]
    playbook = tmp_path / "storage-roundtrip.yml"
    playbook.write_text(json.dumps([{
        "hosts": "localhost",
        "gather_facts": False,
        "vars": {
            "ocpp_csms_release_venv": str(Path(sys.executable).parent.parent),
            "ocpp_csms_service_data_dir": str(root),
            "ocpp_csms_database_path": str(root / "ocpp-csms.sqlite3"),
            "ocpp_csms_transactions_dir": str(archives),
            "ansible_python_interpreter": sys.executable,
        },
        "tasks": selected,
    }]))
    result = subprocess.run(
        [ansible, "-i", "localhost,", "-c", "local", str(playbook)],
        cwd=tmp_path, capture_output=True, text=True, timeout=60,
    )
    assert result.returncode == 0, result.stdout + result.stderr


class StorageHandoffTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "schema"
        create_current_schema(self.root)
        self.db = self.root / "ocpp-csms.sqlite3"
        self.archives = self.root / "transactions"
        self.archives.mkdir()

    def preflight(self):
        return storage_preflight(self.root, self.db, self.archives)

    def test_preflight_can_run_with_active_writer_and_final_gate_cannot(self):
        with closing(sqlite3.connect(self.db)) as conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute("INSERT INTO runtime_events (occurred_at, event) VALUES ('now', 'test')")
            identity = self.preflight()
            with self.assertRaises(sqlite3.OperationalError):
                verify_handoff_storage(self.root, self.db, self.archives, identity)
            conn.commit()
        verify_handoff_storage(self.root, self.db, self.archives, identity)
        with closing(sqlite3.connect(self.db)) as conn:
            self.assertEqual(conn.execute("SELECT event FROM runtime_events").fetchall(), [("test",)])
            self.assertEqual(conn.execute("PRAGMA journal_mode").fetchone(), ("wal",))

    def test_refuses_symlinks_wrong_path_and_replaced_database(self):
        identity = self.preflight()
        real = self.root / "real.sqlite3"
        self.db.rename(real)
        self.db.symlink_to(real)
        with self.assertRaisesRegex(RuntimeError, "cannot access database"):
            self.preflight()
        self.db.unlink()
        with self.assertRaisesRegex(RuntimeError, "paths do not match"):
            storage_preflight(self.root, real, self.archives)
        create_current_schema(self.root)
        with self.assertRaisesRegex(RuntimeError, "identity changed"):
            verify_handoff_storage(self.root, self.db, self.archives, identity)
        real_archives = self.root / "real-transactions"
        self.archives.rename(real_archives)
        self.archives.symlink_to(real_archives, target_is_directory=True)
        with self.assertRaisesRegex(RuntimeError, "cannot access archives"):
            self.preflight()

    def test_final_gate_rechecks_schema_wal_and_integrity(self):
        identity = self.preflight()
        with closing(sqlite3.connect(self.db)) as conn:
            conn.execute("PRAGMA user_version = 1")
        with self.assertRaisesRegex(RuntimeError, "schema verification failed"):
            verify_handoff_storage(self.root, self.db, self.archives, identity)
        with closing(sqlite3.connect(self.db)) as conn:
            conn.execute(f"PRAGMA user_version = {CURRENT_SCHEMA_VERSION}")
            conn.execute("PRAGMA journal_mode=DELETE")
        with self.assertRaisesRegex(RuntimeError, "WAL verification failed"):
            verify_handoff_storage(self.root, self.db, self.archives, identity)
        with closing(sqlite3.connect(self.db)) as conn:
            conn.execute("PRAGMA journal_mode=WAL")
        # Force SQLite to report integrity failure while preserving the real
        # file identity and writer lock; inspect the executed SQL separately.
        with patch("ocpp_csms.install_cutover.sqlite3.connect") as connect:
            conn = connect.return_value
            conn.execute.return_value.fetchone.side_effect = [
                (CURRENT_SCHEMA_VERSION,), ("wal",)
            ]
            conn.execute.return_value.fetchall.return_value = [("corrupt page",)]
            with self.assertRaisesRegex(RuntimeError, "integrity check failed"):
                verify_handoff_storage(self.root, self.db, self.archives, identity)
            self.assertEqual([call.args[0] for call in conn.execute.call_args_list], [
                "BEGIN IMMEDIATE", "PRAGMA user_version", "PRAGMA journal_mode", "PRAGMA integrity_check"
            ])
            conn.rollback.assert_called_once()


class CandidateReadinessTests(unittest.TestCase):
    def ready(self):
        verify_candidate_ready("127.0.0.1", 9000, "/schema",
                               listener_timeout=1, status_timeout=3)

    def test_listener_then_runtime_status(self):
        with patch("ocpp_csms.install_cutover.socket.create_connection") as connect, \
             patch("ocpp_csms.install_cutover.subprocess.run") as run, \
             patch("ocpp_csms.install_cutover.time.sleep"):
            connect.side_effect = [ConnectionRefusedError(), MagicMock()]
            run.return_value = subprocess.CompletedProcess([], 0, "ok\n", "")
            self.ready()
            self.assertEqual(connect.call_count, 2)
            run.assert_called_once_with(
                [sys.executable, "-m", "ocpp_csms.install_cutover", "candidate-runtime-status", "--data-dir", "/schema"],
                capture_output=True, text=True, timeout=3,
            )

    def test_listener_without_valid_status_fails_closed(self):
        with patch("ocpp_csms.install_cutover.socket.create_connection"), \
             patch("ocpp_csms.install_cutover.subprocess.run") as run:
            for result in (subprocess.CompletedProcess([], 1, "candidate not ready", ""),
                           subprocess.CompletedProcess([], 0, "{}", "")):
                run.return_value = result
                with self.assertRaises(RuntimeError):
                    self.ready()
            run.side_effect = subprocess.TimeoutExpired("status", 3)
            with self.assertRaises(subprocess.TimeoutExpired):
                self.ready()

    def test_listener_timeout_does_not_run_status(self):
        with patch("ocpp_csms.install_cutover.socket.create_connection", side_effect=ConnectionRefusedError()), \
             patch("ocpp_csms.install_cutover.time.monotonic", side_effect=[0, 0.1, 0.2, 1.1]), \
             patch("ocpp_csms.install_cutover.time.sleep"), \
             patch("ocpp_csms.install_cutover.subprocess.run") as run:
            with self.assertRaisesRegex(RuntimeError, "listener did not become ready"):
                self.ready()
            run.assert_not_called()


class CandidateRuntimeStatusTests(unittest.TestCase):
    def test_lightweight_readiness_uses_actual_status_source_without_history(self):
        with tempfile.TemporaryDirectory() as tmp:
            create_current_schema(tmp)
            status = MagicMock()
            module = types.ModuleType("ocpp_csms.status")
            module.appliance_status = status
            healthy = {"server": "running", "started_at": "now", "database": "ok",
                       "transactions": "ok", "schema_compiled": CURRENT_SCHEMA_VERSION,
                       "schema_database": CURRENT_SCHEMA_VERSION}
            with patch.dict(sys.modules, {"ocpp_csms.status": module}):
                status.return_value = healthy
                verify_candidate_runtime_status(tmp)
                self.assertEqual(status.call_args.kwargs["charger_ids"], ())
                self.assertIs(status.call_args.kwargs["include_rfid"], False)
                for invalid in ({"server": "stopped"}, {"started_at": None}, {"database": "error"},
                                {"transactions": "missing"}, {"schema_database": 1}):
                    status.return_value = healthy | invalid
                    with self.assertRaisesRegex(RuntimeError, "not running with healthy current storage"):
                        verify_candidate_runtime_status(tmp)
