import hashlib
import fcntl
import sqlite3
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import pytest

from ocpp_csms.evidence.store import EventStore
from ocpp_csms.evidence import backup


def test_snapshot_is_consistent_and_writers_continue(tmp_path, monkeypatch):
    store = EventStore(tmp_path / "source")
    stage = tmp_path / "stage"
    stage.mkdir(mode=0o700)
    payload = {"connector_id":1,"id_tag":"fixture","meter_start":0,
               "timestamp":"2026-12-16T00:00:00Z"}
    tx = store.commit_start("fixture",payload)
    original = backup.sqlite3.connect
    triggered = False
    # Inject a real concurrent writer after the source read transaction is
    # pinned, before backup opens the target. No service or charger is used.
    def connect(path,*args,**kwargs):
        nonlocal triggered
        if isinstance(path,Path) and path.name == "evidence.sqlite3" and not triggered:
            triggered = True
            store.commit_transaction_evidence("fixture","StopTransaction",{
                "transaction_id":tx,"meter_stop":100,"timestamp":"2026-12-16T00:01:00Z"})
        return original(path,*args,**kwargs)
    monkeypatch.setattr(backup.sqlite3,"connect",connect)
    result = backup.snapshot_evidence(store.data_dir,stage/"snapshot.db")
    assert triggered
    assert result["open_or_uncertain_transactions"] == 1
    assert not result["backup_admitted"] and not result["writer_admission_frozen"]
    with closing(original(stage/"snapshot.db")) as db:
        assert db.execute("SELECT state FROM transactions").fetchall() == [("open",)]
    with closing(original(store.path)) as db:
        assert db.execute("SELECT state FROM transactions").fetchall() == [("stopped",)]
    assert result["sha256"] == hashlib.sha256((stage/"snapshot.db").read_bytes()).hexdigest()
    with pytest.raises(FileExistsError):
        backup.snapshot_evidence(store.data_dir,stage/"snapshot.db")


def test_non_wal_and_unsafe_destination_rejected(tmp_path):
    store = EventStore(tmp_path/"source")
    stage = tmp_path/"stage"
    stage.mkdir(mode=0o700)
    with closing(sqlite3.connect(store.path)) as db:
        db.execute("PRAGMA journal_mode=DELETE")
    with pytest.raises(ValueError,match="WAL required"):
        backup.snapshot_evidence(store.data_dir,stage/"snapshot.db")
    assert not (stage/"snapshot.db").exists()
    with pytest.raises(ValueError):
        backup.snapshot_evidence(store.data_dir,stage/"snapshot.db",timeout=0)


def test_active_handoff_lock_is_held_until_publication(tmp_path, monkeypatch):
    storage = tmp_path/"storage"
    active = storage/"schemas"/str(backup.CURRENT_SCHEMA_VERSION)
    store = EventStore(active)
    stage = tmp_path/"stage"
    stage.mkdir(mode=0o700)
    lock = tmp_path/"deploy.lock"
    lock.touch(mode=0o600)
    monkeypatch.setattr(backup,"_owner_deploy_lock",lambda:lock)
    def live(**kwargs):
        with lock.open("r+") as stream:
            with pytest.raises(BlockingIOError):
                fcntl.flock(stream,fcntl.LOCK_EX|fcntl.LOCK_NB)
        return store.data_dir
    monkeypatch.setattr(backup,"active_storage",live)
    proof = backup.snapshot_active_evidence(storage,stage/"snapshot.db")
    assert not proof["active_schema_handoff_verified"]
    assert proof["canonical_schema_handoff_verified"]
    assert proof["schema_handoff_authority"] == "canonical_owner_deploy_lock"
    assert not proof["noncooperating_cutover_excluded"] and not proof["backup_admitted"]
    with lock.open("r+") as stream:
        fcntl.flock(stream,fcntl.LOCK_EX|fcntl.LOCK_NB)
        with pytest.raises(BlockingIOError):
            backup.snapshot_active_evidence(storage,stage/"second.db")
    assert not (stage/"second.db").exists()


def test_changed_active_schema_never_publishes(tmp_path, monkeypatch):
    store = EventStore(tmp_path/"source")
    stage = tmp_path/"stage"
    stage.mkdir(mode=0o700)
    lock = tmp_path/"deploy.lock"
    lock.touch(mode=0o600)
    monkeypatch.setattr(backup,"_owner_deploy_lock",lambda:lock)
    values = iter([store.data_dir,tmp_path/"different"])
    monkeypatch.setattr(backup,"active_storage",lambda **kwargs:next(values))
    with pytest.raises(ValueError,match="active schema changed"):
        backup.snapshot_active_evidence(tmp_path,stage/"snapshot.db")
    assert not (stage/"snapshot.db").exists()
    assert list(stage.iterdir()) == []


def test_publication_sync_failure_can_be_reconciled(tmp_path, monkeypatch):
    store = EventStore(tmp_path / "source")
    stage = tmp_path / "stage"
    stage.mkdir(mode=0o700)
    destination = stage / "snapshot.db"
    original = backup._sync_directory

    def fail(path):
        if destination.exists():
            raise OSError("injected directory sync failure")
        original(path)

    with monkeypatch.context() as patch:
        patch.setattr(backup, "_sync_directory", fail)
        with pytest.raises(backup.SnapshotPublicationUncertain) as error:
            backup.snapshot_evidence(store.data_dir, destination)
    assert destination.exists()
    expected = error.value.proof["sha256"]
    with pytest.raises(FileExistsError):
        backup.snapshot_evidence(store.data_dir, destination)
    with pytest.raises(ValueError, match="digest mismatch"):
        backup.reconcile_snapshot(destination, expected_sha256="0" * 64)
    proof = backup.reconcile_snapshot(destination)
    assert proof["sha256"] == expected
    assert proof["single_database_consistent"]
    assert not proof["canonical_schema_handoff_verified"]
    assert not proof["backup_admitted"]
    assert backup._sync_directory is original
    assert set(stage.iterdir()) == {destination, backup._receipt_path(destination)}


def test_reconciliation_rejects_sidecars(tmp_path):
    store = EventStore(tmp_path / "source")
    stage = tmp_path / "stage"
    stage.mkdir(mode=0o700)
    destination = stage / "snapshot.db"
    proof = backup.snapshot_evidence(store.data_dir, destination)
    (stage / "snapshot.db-wal").touch()
    with pytest.raises(ValueError, match="sidecar"):
        backup.reconcile_snapshot(destination, expected_sha256=proof["sha256"])


def test_active_publication_recovery_does_not_invent_handoff(tmp_path, monkeypatch):
    store = EventStore(tmp_path / "source")
    stage = tmp_path / "stage"
    stage.mkdir(mode=0o700)
    lock = tmp_path / "deploy.lock"
    lock.touch(mode=0o600)
    destination = stage / "snapshot.db"
    monkeypatch.setattr(backup, "_owner_deploy_lock", lambda: lock)
    monkeypatch.setattr(backup, "active_storage", lambda **kwargs: store.data_dir)
    original = backup._sync_directory

    def fail(path):
        if path == stage and destination.exists():
            raise OSError("injected final publication failure")
        original(path)

    with monkeypatch.context() as patch:
        patch.setattr(backup, "_sync_directory", fail)
        with pytest.raises(backup.SnapshotPublicationUncertain):
            backup.snapshot_active_evidence(tmp_path, destination)
    proof = backup.reconcile_snapshot(destination)
    assert proof["single_database_consistent"]
    assert not proof["canonical_schema_handoff_verified"]
    assert not proof["backup_admitted"]


def test_orphan_capture_intent_is_not_a_snapshot(tmp_path):
    stage = tmp_path / "stage"
    stage.mkdir(mode=0o700)
    destination = stage / "snapshot.db"
    receipt = backup._receipt_path(destination)
    receipt.write_text('{"version":1,"sha256":"' + "0" * 64 + '","bytes":1}')
    receipt.chmod(0o600)
    with pytest.raises(FileNotFoundError):
        backup.reconcile_snapshot(destination)


def test_atomic_publication_never_replaces_destination(tmp_path):
    source = tmp_path / "source"
    destination = tmp_path / "destination"
    source.write_bytes(b"candidate")
    destination.write_bytes(b"existing")
    with pytest.raises(FileExistsError):
        backup._rename_noreplace(source, destination)
    assert source.read_bytes() == b"candidate"
    assert destination.read_bytes() == b"existing"
    destination.unlink()
    backup._rename_noreplace(source, destination)
    assert not source.exists()
    assert destination.read_bytes() == b"candidate"
    assert destination.stat().st_nlink == 1


def test_orphan_discard_allows_retry_without_removing_snapshot(tmp_path):
    store = EventStore(tmp_path / "source")
    stage = tmp_path / "stage"
    stage.mkdir(mode=0o700)
    destination = stage / "snapshot.db"
    receipt = backup._receipt_path(destination)
    receipt.touch(mode=0o600)
    with backup._publication_lock(destination):
        with pytest.raises(BlockingIOError):
            backup.discard_orphan_capture(destination)
    assert receipt.exists()
    assert backup.discard_orphan_capture(destination)
    assert not backup.discard_orphan_capture(destination)
    proof = backup.snapshot_evidence(store.data_dir, destination)
    with pytest.raises(FileExistsError):
        backup.discard_orphan_capture(destination)
    assert backup.reconcile_snapshot(destination)["sha256"] == proof["sha256"]


def test_orphan_discard_refuses_sidecar_and_symlink(tmp_path):
    stage = tmp_path / "stage"
    stage.mkdir(mode=0o700)
    destination = stage / "snapshot.db"
    receipt = backup._receipt_path(destination)
    receipt.touch(mode=0o600)
    sidecar = stage / "snapshot.db-wal"
    sidecar.touch()
    with pytest.raises(FileExistsError):
        backup.discard_orphan_capture(destination)
    sidecar.unlink()
    receipt.unlink()
    receipt.symlink_to(stage / "missing")
    with pytest.raises(ValueError, match="unsafe capture receipt"):
        backup.discard_orphan_capture(destination)


def test_explicit_digest_cannot_bypass_capture_receipt(tmp_path):
    store = EventStore(tmp_path / "source")
    stage = tmp_path / "stage"
    stage.mkdir(mode=0o700)
    destination = stage / "snapshot.db"
    proof = backup.snapshot_evidence(store.data_dir, destination)
    expected = proof["sha256"]
    receipt = backup._receipt_path(destination)
    assert backup.reconcile_snapshot(destination, expected_sha256=expected)["sha256"] == expected
    receipt.write_text(backup.json.dumps({"version": 1, "sha256": "0" * 64, "bytes": proof["bytes"]}))
    with pytest.raises(ValueError, match="conflicting capture evidence"):
        backup.reconcile_snapshot(destination, expected_sha256=expected)
    receipt.write_text("{}")
    with pytest.raises(ValueError, match="invalid capture receipt"):
        backup.reconcile_snapshot(destination, expected_sha256=expected)
    receipt.unlink()
    assert backup.reconcile_snapshot(destination, expected_sha256=expected)["sha256"] == expected
    with pytest.raises(FileNotFoundError):
        backup.reconcile_snapshot(destination)


def test_partial_receipt_serialization_never_publishes(tmp_path, monkeypatch):
    store = EventStore(tmp_path / "source")
    stage = tmp_path / "stage"
    stage.mkdir(mode=0o700)
    destination = stage / "snapshot.db"

    def fail(value, stream):
        stream.write('{"version":')
        raise OSError("injected serialization failure")

    with monkeypatch.context() as patch:
        patch.setattr(backup.json, "dump", fail)
        with pytest.raises(OSError, match="serialization failure"):
            backup.snapshot_evidence(store.data_dir, destination)
    assert list(stage.iterdir()) == []
    proof = backup.snapshot_evidence(store.data_dir, destination)
    assert backup.reconcile_snapshot(destination)["sha256"] == proof["sha256"]


def test_receipt_publication_preserves_existing_intent(tmp_path):
    stage = tmp_path / "stage"
    stage.mkdir(mode=0o700)
    candidate = stage / "candidate.db"
    candidate.write_bytes(b"candidate")
    destination = stage / "snapshot.db"
    receipt = backup._receipt_path(destination)
    receipt.write_bytes(b"existing intent")
    receipt.chmod(0o600)
    with pytest.raises(FileExistsError):
        backup._publish(candidate, destination, {"sha256": "0" * 64, "bytes": 9},
                        deadline=backup._Deadline(10))
    assert receipt.read_bytes() == b"existing intent"
    assert candidate.exists()
    assert not destination.exists()


@pytest.mark.parametrize("size", [None, True, 0, -1, "4096", 1.5, 1])
def test_reconciliation_rejects_invalid_or_mismatched_receipt_size(tmp_path, size):
    store = EventStore(tmp_path / "source")
    stage = tmp_path / "stage"
    stage.mkdir(mode=0o700)
    destination = stage / "snapshot.db"
    proof = backup.snapshot_evidence(store.data_dir, destination)
    receipt = backup._receipt_path(destination)
    recorded = {"version": 1, "sha256": proof["sha256"]}
    if size is not None:
        recorded["bytes"] = size
    receipt.write_text(backup.json.dumps(recorded))
    with pytest.raises(ValueError, match="byte count"):
        backup.reconcile_snapshot(destination, expected_sha256=proof["sha256"])
    recorded["bytes"] = proof["bytes"]
    receipt.write_text(backup.json.dumps(recorded))
    assert backup.reconcile_snapshot(destination)["bytes"] == destination.stat().st_size


def test_source_count_is_interrupted_by_deadline(tmp_path, monkeypatch):
    store = EventStore(tmp_path / "source")
    with closing(sqlite3.connect(store.path)) as db, db:
        db.executemany(
            "INSERT INTO transactions (transaction_id, charger_id, state, last_activity_at) "
            "VALUES (?, 'fixture', 'stopped', '2026-12-16T00:00:00Z')",
            [(i,) for i in range(1, 5001)],
        )
        db.execute("UPDATE transaction_allocator SET last_id = 5000 WHERE singleton = 1")
    stage = tmp_path / "stage"
    stage.mkdir(mode=0o700)
    destination = stage / "snapshot.db"
    clock = [100.0]
    interrupted = False
    original = sqlite3.connect

    class ExpiringSource(sqlite3.Connection):
        def execute(self, sql, *args, **kwargs):
            nonlocal interrupted
            if "SELECT count(*) FROM transactions" in sql:
                clock[0] = 106.0
                try:
                    return super().execute(sql, *args, **kwargs)
                except sqlite3.OperationalError as exc:
                    assert "interrupted" in str(exc)
                    interrupted = True
                    raise
            return super().execute(sql, *args, **kwargs)

    def connect(path, *args, **kwargs):
        if isinstance(path, str) and path.endswith("?mode=ro"):
            kwargs["factory"] = ExpiringSource
        return original(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(backup.time, "monotonic", lambda: clock[0])
        patch.setattr(backup.sqlite3, "connect", connect)
        with pytest.raises(TimeoutError, match="snapshot deadline exceeded"):
            backup.snapshot_evidence(store.data_dir, destination, timeout=5)
    assert interrupted
    assert list(stage.iterdir()) == []
    # The interrupted reader does not poison subsequent writer transactions.
    assert store.commit_start("fixture", {
        "connector_id": 1, "id_tag": "fixture", "meter_start": 0,
        "timestamp": "2026-12-16T00:00:00Z",
    }) > 0


def test_active_capture_shares_one_deadline_across_probes_and_snapshot(tmp_path, monkeypatch):
    store = EventStore(tmp_path / "source")
    stage = tmp_path / "stage"
    stage.mkdir(mode=0o700)
    destination = stage / "snapshot.db"
    lock = tmp_path / "deploy.lock"
    lock.touch(mode=0o600)
    clock = [100.0]
    seen = []
    original_snapshot = backup._snapshot_evidence

    def discover(*, storage_root, deadline):
        seen.append(deadline)
        clock[0] += 3
        return store.data_dir

    def capture(data_dir, destination, *, deadline):
        assert deadline.end == 105.0
        assert deadline.remaining() == 2.0
        return original_snapshot(data_dir, destination, deadline=deadline)

    with monkeypatch.context() as patch:
        patch.setattr(backup.time, "monotonic", lambda: clock[0])
        patch.setattr(backup, "_owner_deploy_lock", lambda: lock)
        patch.setattr(backup, "active_storage", discover)
        patch.setattr(backup, "_snapshot_evidence", capture)
        with pytest.raises(TimeoutError, match="snapshot deadline exceeded"):
            backup.snapshot_active_evidence(tmp_path, destination, timeout=5)
    assert seen == [105.0, 105.0]
    assert list(stage.iterdir()) == []
    with lock.open("r+") as stream:
        fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)


def test_expiry_during_receipt_sync_does_not_publish_database(tmp_path, monkeypatch):
    store = EventStore(tmp_path / "source")
    stage = tmp_path / "stage"
    stage.mkdir(mode=0o700)
    destination = stage / "snapshot.db"
    clock = [100.0]
    original = backup._sync_directory

    def sync(path):
        original(path)
        if backup._receipt_path(destination).exists():
            clock[0] = 106.0

    with monkeypatch.context() as patch:
        patch.setattr(backup.time, "monotonic", lambda: clock[0])
        patch.setattr(backup, "_sync_directory", sync)
        with pytest.raises(TimeoutError, match="snapshot deadline exceeded"):
            backup.snapshot_evidence(store.data_dir, destination, timeout=5)
    assert not destination.exists()
    assert backup._receipt_path(destination).exists()
    assert backup.discard_orphan_capture(destination)
    assert list(stage.iterdir()) == []


def test_expiry_after_database_rename_requires_reconciliation(tmp_path, monkeypatch):
    store = EventStore(tmp_path / "source")
    stage = tmp_path / "stage"
    stage.mkdir(mode=0o700)
    destination = stage / "snapshot.db"
    clock = [100.0]
    synced = []
    original = backup._sync_directory

    def sync(path):
        original(path)
        if destination.exists():
            synced.append(path)
            clock[0] = 106.0

    with monkeypatch.context() as patch:
        patch.setattr(backup.time, "monotonic", lambda: clock[0])
        patch.setattr(backup, "_sync_directory", sync)
        with pytest.raises(backup.SnapshotPublicationUncertain) as error:
            backup.snapshot_evidence(store.data_dir, destination, timeout=5)
    assert isinstance(error.value.__cause__, TimeoutError)
    assert len(synced) == 2
    assert destination.exists()
    assert backup.reconcile_snapshot(destination)["sha256"] == error.value.proof["sha256"]


def test_reconciliation_cannot_report_success_after_final_sync_expires(tmp_path, monkeypatch):
    store = EventStore(tmp_path / "source")
    stage = tmp_path / "stage"
    stage.mkdir(mode=0o700)
    destination = stage / "snapshot.db"
    proof = backup.snapshot_evidence(store.data_dir, destination)
    clock = [100.0]
    original = backup._sync_directory

    def sync(path):
        original(path)
        clock[0] = 106.0

    with monkeypatch.context() as patch:
        patch.setattr(backup.time, "monotonic", lambda: clock[0])
        patch.setattr(backup, "_sync_directory", sync)
        with pytest.raises(TimeoutError, match="reconciliation deadline exceeded"):
            backup.reconcile_snapshot(destination, timeout=5)
    assert backup.reconcile_snapshot(destination)["sha256"] == proof["sha256"]


@pytest.mark.parametrize("timeout", [0, 31, True, float("nan")])
def test_active_capture_rejects_invalid_timeout_before_any_probe(tmp_path, monkeypatch, timeout):
    def unexpected():
        pytest.fail("lock resolution reached with invalid timeout")
    monkeypatch.setattr(backup, "_owner_deploy_lock", unexpected)
    with pytest.raises(ValueError, match="invalid snapshot timeout"):
        backup.snapshot_active_evidence(tmp_path, tmp_path / "snapshot.db", timeout=timeout)


def _mock_capacity(monkeypatch, available, *, inodes=1000):
    def volume(path):
        free = available() if callable(available) else available
        return backup._VolumeCapacity(path.stat().st_dev, 1, free, inodes)
    monkeypatch.setattr(backup, "_volume_capacity", volume)


def test_capacity_uses_owner_available_blocks_and_inodes(tmp_path, monkeypatch):
    monkeypatch.setattr(backup.os, "statvfs", lambda path: SimpleNamespace(
        f_frsize=4096, f_bavail=2, f_bfree=1000, f_blocks=1000,
        f_files=100, f_favail=1, f_ffree=80, f_fsid=42,
    ))
    capacity = backup._volume_capacity(tmp_path)
    assert capacity.available_bytes == 8192
    assert capacity.available_inodes == 1


def test_shared_low_capacity_defers_before_opening_sqlite(tmp_path, monkeypatch):
    store = EventStore(tmp_path / "source")
    staging = tmp_path / "staging"
    staging.mkdir(mode=0o700)
    needed = (backup._LIVE_FREE_BYTES + backup._STAGE_MARGIN_BYTES
              + 2 * store.path.stat().st_size)
    _mock_capacity(monkeypatch, needed - 1)

    def unexpected(*args, **kwargs):
        pytest.fail("SQLite opened before initial capacity admission")
    monkeypatch.setattr(backup.sqlite3, "connect", unexpected)
    with pytest.raises(backup.InsufficientSnapshotCapacity, match="shared live and staging"):
        backup.snapshot_evidence(store.data_dir, staging / "snapshot.db")
    assert list(staging.iterdir()) == []


def test_shared_low_inode_capacity_defers_capture(tmp_path, monkeypatch):
    store = EventStore(tmp_path / "source")
    staging = tmp_path / "staging"
    staging.mkdir(mode=0o700)
    _mock_capacity(monkeypatch, 10**12,
                   inodes=backup._LIVE_FREE_INODES + backup._STAGE_FREE_INODES - 1)
    with pytest.raises(backup.InsufficientSnapshotCapacity, match="storage headroom"):
        backup.snapshot_evidence(store.data_dir, staging / "snapshot.db")
    assert list(staging.iterdir()) == []


def test_pinned_page_budget_includes_uncheckpointed_wal_pages(tmp_path, monkeypatch):
    store = EventStore(tmp_path / "source")
    staging = tmp_path / "staging"
    staging.mkdir(mode=0o700)
    # Keep the real WAL open and prohibit automatic checkpointing on this
    # fixture's writer. Its committed database grows beyond the main file.
    with closing(sqlite3.connect(store.path)) as writer:
        writer.execute("PRAGMA wal_autocheckpoint=0")
        writer.execute("CREATE TABLE disposable_wal_growth (payload BLOB)")
        writer.execute("INSERT INTO disposable_wal_growth VALUES (zeroblob(1048576))")
        writer.commit()
        main_bytes = store.path.stat().st_size
        logical_bytes = (writer.execute("PRAGMA page_size").fetchone()[0]
                         * writer.execute("PRAGMA page_count").fetchone()[0])
        assert logical_bytes > main_bytes
        wal_bytes = Path(str(store.path) + "-wal").stat().st_size
        live_reserve = max(backup._LIVE_FREE_BYTES, wal_bytes)
        _mock_capacity(monkeypatch, live_reserve + backup._STAGE_MARGIN_BYTES + 2 * main_bytes)
        with pytest.raises(backup.InsufficientSnapshotCapacity, match="shared live and staging"):
            backup.snapshot_evidence(store.data_dir, staging / "snapshot.db")
        assert list(staging.iterdir()) == []
        writer.execute("INSERT INTO disposable_wal_growth VALUES (zeroblob(16))")
        writer.commit()


@pytest.mark.parametrize("separate,live_ok,stage_ok,expected", [
    (True, False, True, "live storage"),
    (True, True, False, "staging capacity"),
    (False, True, True, "shared live and staging"),
    (True, True, True, None),
])
def test_capacity_distinguishes_shared_and_separate_volume_pools(
        tmp_path, monkeypatch, separate, live_ok, stage_ok, expected):
    store = EventStore(tmp_path / "source")
    staging = tmp_path / "staging"
    staging.mkdir(mode=0o700)
    guard = backup._StorageGuard(store.path, staging, backup._Deadline(10))
    # Simulate a second device without creating a privileged mount.
    guard.staging_device = guard.source_device + 1
    size = store.path.stat().st_size
    live_available = backup._LIVE_FREE_BYTES if live_ok else backup._LIVE_FREE_BYTES - 1
    staging_required = 2 * size + backup._STAGE_MARGIN_BYTES
    stage_available = staging_required if stage_ok else staging_required - 1

    def volume(path):
        if path == store.data_dir:
            return backup._VolumeCapacity(guard.source_device, 1, live_available, 1000)
        return backup._VolumeCapacity(guard.staging_device, 2 if separate else 1,
                                      stage_available, 1000)

    monkeypatch.setattr(backup, "_volume_capacity", volume)
    if expected:
        with pytest.raises(backup.InsufficientSnapshotCapacity, match=expected):
            guard.copying(size)
    else:
        guard.copying(size)


def test_live_reserve_adapts_to_observed_wal_growth(tmp_path, monkeypatch):
    store = EventStore(tmp_path / "source")
    staging = tmp_path / "staging"
    staging.mkdir(mode=0o700)
    with closing(sqlite3.connect(store.path)) as writer:
        writer.execute("PRAGMA wal_autocheckpoint=0")
        writer.execute("CREATE TABLE disposable_wal_growth (payload BLOB)")
        writer.execute("INSERT INTO disposable_wal_growth VALUES (zeroblob(1048576))")
        writer.commit()
        wal_bytes = Path(str(store.path) + "-wal").stat().st_size
        # Exercise the growth-based branch without allocating a huge fixture.
        monkeypatch.setattr(backup, "_LIVE_FREE_BYTES", 4096)
        size = store.path.stat().st_size
        available = backup._LIVE_FREE_BYTES + backup._STAGE_MARGIN_BYTES + 2 * size
        assert wal_bytes > backup._LIVE_FREE_BYTES
        _mock_capacity(monkeypatch, available)
        with pytest.raises(backup.InsufficientSnapshotCapacity, match="shared live and staging"):
            backup.snapshot_evidence(store.data_dir, staging / "snapshot.db")
    assert list(staging.iterdir()) == []


def test_copy_aborts_on_capacity_drop_during_real_backup_batch(tmp_path, monkeypatch):
    store = EventStore(tmp_path / "source")
    with closing(sqlite3.connect(store.path)) as db, db:
        db.execute("CREATE TABLE disposable_copy_growth (payload BLOB)")
        db.execute("INSERT INTO disposable_copy_growth VALUES (zeroblob(1048576))")
    staging = tmp_path / "staging"
    staging.mkdir(mode=0o700)
    dropped = False
    original = sqlite3.connect

    class CapacityDroppingSource(sqlite3.Connection):
        def backup(self, target, *, pages, progress, sleep):
            def after_batch(status, remaining, total):
                nonlocal dropped
                assert pages == 64
                assert remaining > 0 and total > pages
                dropped = True
                progress(status, remaining, total)
            return super().backup(target, pages=pages, progress=after_batch, sleep=sleep)

    def connect(path, *args, **kwargs):
        if isinstance(path, str) and path.endswith("?mode=ro"):
            kwargs["factory"] = CapacityDroppingSource
        return original(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        _mock_capacity(patch, lambda: backup._LIVE_FREE_BYTES - 1 if dropped else 10**12)
        patch.setattr(backup.sqlite3, "connect", connect)
        with pytest.raises(backup.InsufficientSnapshotCapacity, match="shared live and staging"):
            backup.snapshot_evidence(store.data_dir, staging / "snapshot.db")
    assert dropped
    assert list(staging.iterdir()) == []
    assert store.commit_start("fixture", {
        "connector_id": 1, "id_tag": "fixture", "meter_start": 0,
        "timestamp": "2026-12-16T00:00:00Z",
    }) > 0
    assert backup.snapshot_evidence(store.data_dir, staging / "retry.db")["single_database_consistent"]


def test_capacity_drop_after_receipt_sync_prevents_publication(tmp_path, monkeypatch):
    store = EventStore(tmp_path / "source")
    staging = tmp_path / "staging"
    staging.mkdir(mode=0o700)
    destination = staging / "snapshot.db"
    original = backup._sync_directory
    dropped = False

    def sync(path):
        nonlocal dropped
        original(path)
        if backup._receipt_path(destination).exists():
            dropped = True

    with monkeypatch.context() as patch:
        _mock_capacity(patch, lambda: backup._LIVE_FREE_BYTES - 1 if dropped else 10**12)
        patch.setattr(backup, "_sync_directory", sync)
        with pytest.raises(backup.InsufficientSnapshotCapacity, match="storage headroom"):
            backup.snapshot_evidence(store.data_dir, destination)
    assert not destination.exists()
    assert backup._receipt_path(destination).exists()
    assert backup.discard_orphan_capture(destination)
    assert list(staging.iterdir()) == []


def test_active_capture_rechecks_capacity_before_outer_publication(tmp_path, monkeypatch):
    store = EventStore(tmp_path / "source")
    staging = tmp_path / "staging"
    staging.mkdir(mode=0o700)
    lock = tmp_path / "deploy.lock"
    lock.touch(mode=0o600)
    probes = []

    def active(**kwargs):
        probes.append(True)
        return store.data_dir

    monkeypatch.setattr(backup, "_owner_deploy_lock", lambda: lock)
    monkeypatch.setattr(backup, "active_storage", active)
    _mock_capacity(monkeypatch,
                   lambda: backup._LIVE_FREE_BYTES - 1 if len(probes) > 1 else 10**12)
    with pytest.raises(backup.InsufficientSnapshotCapacity, match="storage headroom"):
        backup.snapshot_active_evidence(tmp_path, staging / "snapshot.db")
    assert len(probes) == 2
    assert list(staging.iterdir()) == []


def test_source_copy_lock_defers_competing_snapshot_but_not_writer(tmp_path):
    store = EventStore(tmp_path / "source")
    staging = tmp_path / "staging"
    staging.mkdir(mode=0o700)
    destination = staging / "snapshot.db"
    with backup._source_copy_lock(store.data_dir):
        with pytest.raises(BlockingIOError):
            backup.snapshot_evidence(store.data_dir, destination)
        assert store.commit_start("fixture", {
            "connector_id": 1, "id_tag": "fixture", "meter_start": 0,
            "timestamp": "2026-12-16T00:00:00Z",
        }) > 0
    assert list(staging.iterdir()) == []
    assert backup.snapshot_evidence(store.data_dir, destination)["open_or_uncertain_transactions"] == 1


def test_capacity_drop_interrupts_pinned_source_scan(tmp_path, monkeypatch):
    store = EventStore(tmp_path / "source")
    with closing(sqlite3.connect(store.path)) as db, db:
        db.executemany(
            "INSERT INTO transactions (transaction_id, charger_id, state, last_activity_at) "
            "VALUES (?, 'fixture', 'stopped', '2026-12-16T00:00:00Z')",
            [(i,) for i in range(1, 5001)],
        )
        db.execute("UPDATE transaction_allocator SET last_id = 5000 WHERE singleton = 1")
    staging = tmp_path / "staging"
    staging.mkdir(mode=0o700)
    dropped = False
    interrupted = False
    original = sqlite3.connect

    class CapacityDroppingScan(sqlite3.Connection):
        def execute(self, sql, *args, **kwargs):
            nonlocal dropped, interrupted
            if "SELECT count(*) FROM transactions" in sql:
                dropped = True
                try:
                    return super().execute(sql, *args, **kwargs)
                except sqlite3.OperationalError as exc:
                    assert "interrupted" in str(exc)
                    interrupted = True
                    raise
            return super().execute(sql, *args, **kwargs)

    def connect(path, *args, **kwargs):
        if isinstance(path, str) and path.endswith("?mode=ro"):
            kwargs["factory"] = CapacityDroppingScan
        return original(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        _mock_capacity(patch, lambda: backup._LIVE_FREE_BYTES - 1 if dropped else 10**12)
        patch.setattr(backup.sqlite3, "connect", connect)
        with pytest.raises(backup.InsufficientSnapshotCapacity, match="storage headroom"):
            backup.snapshot_evidence(store.data_dir, staging / "snapshot.db")
    assert dropped and interrupted
    assert list(staging.iterdir()) == []
    assert store.commit_start("fixture", {
        "connector_id": 1, "id_tag": "fixture", "meter_start": 0,
        "timestamp": "2026-12-16T00:00:00Z",
    }) > 0
