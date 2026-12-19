"""Owner-side bounded, read-only WAL snapshot of one CSMS evidence database.

No service control, writer gate, session suspension or customer identifiers in
receipts. Caller must establish active schema identity and prevent incompatible schema
handoff for the capture. Compatible charging writers may continue under WAL
snapshot semantics; open transactions alone do not invalidate the captured DB.
This is single-resource consistency, not a coupled-store or node-wide backup
admission proof.

The timeout is one monotonic budget, including active-schema probes, copying,
verification and publication. SQLite VM work and systemctl are interruptible;
filesystem syscalls cannot be preempted here. Check at phase boundaries and
never report successful completion after expiry. If the database was already
published, finish durability handling and require reconciliation instead.

Capacity is admitted from filesystem-available blocks and inodes, not total
free blocks. Reserve live WAL headroom even on a separate staging filesystem;
budget a full pinned database and a full rollback-journal allowance before
copying. Recheck at each backup batch and before publication. This is a
conservative local admission guard, not a filesystem quota or reservation
against unrelated writers, nor a bound on arbitrary future WAL growth.

Every destination has one owner-marked staging workspace. Its creation,
capture, publication and cleanup share the destination-parent flock. After
an abrupt exit, explicit orphan recovery reclaims only recognized private
workspace files and never deletes a published database or its receipt.

A capture is not valid merely because its writable backup connection can
query it. Confirm DELETE mode, close SQLite, then verify the main file's
rollback-format header, integrity, schema and transaction boundary through
an independent immutable read-only connection with no sidecars. Bind the
digest and publication to that verified file identity.
"""
from contextlib import closing, contextmanager, nullcontext
from dataclasses import dataclass
import ctypes
import errno
import hashlib
import json
import fcntl
import os
from pathlib import Path
import sqlite3
import stat
import time

from ocpp_csms.active_storage import active_storage
from ocpp_csms.evidence import capture_staging
from ocpp_csms.owner_lock import owner_lock_path, validate_owner_lock
from ocpp_csms.schema import CURRENT_SCHEMA_VERSION, DATABASE_FILENAME



class SnapshotPublicationUncertain(OSError):
    """Database published, but timely durable completion could not be confirmed."""

    def __init__(self, proof):
        super().__init__("snapshot publication durability uncertain")
        self.proof = dict(proof)


class _Deadline:
    """A single monotonic budget shared by all phases of an operation."""

    def __init__(self, timeout, *, operation="snapshot"):
        if type(timeout) not in (int, float) or not 0 < timeout <= 30:
            raise ValueError("invalid snapshot timeout")
        self.end = time.monotonic() + timeout
        self.operation = operation

    def remaining(self):
        remaining = self.end - time.monotonic()
        if remaining <= 0:
            raise TimeoutError(f"{self.operation} deadline exceeded")
        return remaining

    def check(self, *_):
        self.remaining()

    def sqlite_progress(self):
        return int(time.monotonic() >= self.end)

    @contextmanager
    def connection(self, path, **kwargs):
        # A short busy timeout bounds lock waits; a VM handler interrupts long
        # queries (including the source scan), not just backup page copies.
        try:
            with closing(sqlite3.connect(
                    path, timeout=min(0.1, self.remaining()), **kwargs)) as db:
                db.set_progress_handler(self.sqlite_progress, 1000)
                self.check()
                yield db
            self.check()
        except sqlite3.OperationalError:
            self.check()
            raise

    def confirm_publication(self, proof):
        try:
            self.check()
        except TimeoutError as exc:
            raise SnapshotPublicationUncertain(proof) from exc


# Conservative owner-local policy, not a configuration supplied by a caller.
# A full DB-sized journal allowance covers the private SQLite destination's
# transaction; the extra margin covers metadata, sidecars and receipts.
_LIVE_FREE_BYTES = 128 * 1024 * 1024
_STAGE_MARGIN_BYTES = 16 * 1024 * 1024
_LIVE_FREE_INODES = 32
_STAGE_FREE_INODES = 8


class InsufficientSnapshotCapacity(OSError):
    """Capture deferred to preserve operational storage headroom."""

    def __init__(self, reason):
        super().__init__(errno.ENOSPC, reason)


@dataclass(frozen=True)
class _VolumeCapacity:
    device: int
    fsid: int | None
    available_bytes: int
    available_inodes: int | None


def _volume_capacity(path):
    info = path.stat()
    volume = os.statvfs(path)
    # f_bavail and f_favail exclude blocks/inodes unavailable to this owner.
    # Some dynamically allocated filesystems report no fixed inode limit.
    if (volume.f_frsize <= 0 or not 0 <= volume.f_bavail <= volume.f_blocks
            or volume.f_files < 0
            or (volume.f_files and not 0 <= volume.f_favail <= volume.f_files)):
        raise InsufficientSnapshotCapacity("unverifiable filesystem capacity")
    return _VolumeCapacity(info.st_dev, getattr(volume, "f_fsid", None),
                           volume.f_bavail * volume.f_frsize,
                           volume.f_favail if volume.f_files else None)


def _require_capacity(volume, minimum_bytes, minimum_inodes, reason):
    if (volume.available_bytes < minimum_bytes
            or (volume.available_inodes is not None
                and volume.available_inodes < minimum_inodes)):
        raise InsufficientSnapshotCapacity(reason)


@contextmanager
def _source_copy_lock(data_dir):
    """Serialize native copies of this source without touching SQLite locks."""
    fd = os.open(data_dir, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    finally:
        os.close(fd)


class _StorageGuard:
    """One resource's live/staging space checks throughout the capture."""

    def __init__(self, source, staging_parent, deadline):
        self.source = source
        self.staging_parent = staging_parent
        self.source_device = source.lstat().st_dev
        self.staging_device = staging_parent.lstat().st_dev
        self.deadline = deadline

    def _wal_reserve(self):
        # WAL bytes already allocated are not available free space. Require
        # additional room at least as large as the observed WAL or the floor.
        try:
            wal = Path(str(self.source) + "-wal").lstat()
        except FileNotFoundError:
            return _LIVE_FREE_BYTES
        if not stat.S_ISREG(wal.st_mode) or wal.st_dev != self.source_device:
            raise InsufficientSnapshotCapacity("unverifiable live WAL capacity")
        return max(_LIVE_FREE_BYTES, wal.st_size)

    def _check(self, required_staging_bytes):
        self.deadline.check()
        live = _volume_capacity(self.source.parent)
        staging = _volume_capacity(self.staging_parent)
        if live.device != self.source_device or staging.device != self.staging_device:
            raise InsufficientSnapshotCapacity("capture filesystem identity changed")
        live_bytes = self._wal_reserve()
        # st_dev identifies ordinary shared mounts; f_fsid also catches
        # aliases/subvolumes that expose the same filesystem capacity.
        shared = (live.device == staging.device
                  or (live.fsid not in (None, 0) and live.fsid == staging.fsid))
        if shared:
            minimum = live_bytes + required_staging_bytes
            inodes = _LIVE_FREE_INODES + _STAGE_FREE_INODES
            reason = "insufficient shared live and staging storage headroom"
            _require_capacity(live, minimum, inodes, reason)
            _require_capacity(staging, minimum, inodes, reason)
        else:
            _require_capacity(live, live_bytes, _LIVE_FREE_INODES,
                              "insufficient live storage headroom")
            _require_capacity(staging, required_staging_bytes, _STAGE_FREE_INODES,
                              "insufficient snapshot staging capacity")
        self.deadline.check()

    def copying(self, snapshot_bytes, stage=None):
        # Include a full destination and a full journal allowance. Credit
        # only actual allocated blocks of private files on the staging FS,
        # never logical file sizes (which could be sparse/unallocated).
        allocated = 0
        if stage is not None:
            for suffix in ("", "-journal", "-wal", "-shm"):
                try:
                    info = Path(str(stage) + suffix).lstat()
                except FileNotFoundError:
                    continue
                if (not stat.S_ISREG(info.st_mode) or info.st_dev != self.staging_device
                        or info.st_blocks < 0):
                    raise InsufficientSnapshotCapacity("unverifiable staging allocation")
                allocated += info.st_blocks * 512
        remaining = max(0, 2 * snapshot_bytes - allocated)
        self._check(remaining + _STAGE_MARGIN_BYTES)

    @contextmanager
    def source_scan(self, db, snapshot_bytes):
        # A long source query also pins WAL pages. Poll capacity through the
        # SQLite VM handler (at most every 100 ms) without losing the shared
        # deadline or swallowing an owner-capacity failure as "interrupted".
        failure = None
        next_check = 0.0

        def progress():
            nonlocal failure, next_check
            if self.deadline.sqlite_progress():
                return 1
            now = time.monotonic()
            if now >= next_check:
                next_check = now + 0.1
                try:
                    self.copying(snapshot_bytes)
                except OSError as exc:
                    failure = exc
                    return 1
            return 0

        db.set_progress_handler(progress, 1000)
        try:
            yield
        except sqlite3.OperationalError as exc:
            if failure is not None:
                raise failure from exc
            raise
        finally:
            db.set_progress_handler(self.deadline.sqlite_progress, 1000)

    def publication(self):
        # No additional full database copy is made by rename publication.
        self._check(_STAGE_MARGIN_BYTES)


def _sync_directory(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _receipt_path(destination):
    return destination.with_name(destination.name + ".capture.json")


def _rename_noreplace(stage, destination):
    """Linux atomic publication; fail closed if unsupported by libc or filesystem."""
    libc = ctypes.CDLL(None, use_errno=True)
    rename = getattr(libc, "renameat2", None)
    if rename is None:
        raise OSError(errno.ENOSYS, "renameat2 unavailable")
    rename.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int,
                       ctypes.c_char_p, ctypes.c_uint]
    rename.restype = ctypes.c_int
    if rename(-100, os.fsencode(stage), -100, os.fsencode(destination), 1):
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error), str(destination))


@contextmanager
def _publication_lock(destination):
    """Serialize capture, publication and orphan recovery in a private directory."""
    fd = os.open(destination.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        info = os.fstat(fd)
        if info.st_uid != os.geteuid() or info.st_mode & 0o077:
            raise ValueError("private staging required")
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield fd
    finally:
        os.close(fd)


def _entry_stat(parent_fd, name):
    try:
        return os.stat(name, dir_fd=parent_fd, follow_symlinks=False)
    except FileNotFoundError:
        return None


def _published_or_sidecar(destination, parent_fd):
    return any(_entry_stat(parent_fd, destination.name + suffix) is not None
               for suffix in ("", "-wal", "-shm", "-journal"))


def _require_unused_destination(destination, parent_fd):
    if (_published_or_sidecar(destination, parent_fd)
            or _entry_stat(parent_fd, _receipt_path(destination).name) is not None):
        raise FileExistsError("snapshot destination already exists")
    if _entry_stat(parent_fd, capture_staging.workspace_name(destination)) is not None:
        raise FileExistsError("snapshot workspace exists; explicit orphan recovery required")


def discard_orphan_capture(destination):
    """Reclaim an inactive workspace and unpublished receipt for one destination.

    If the final database or any destination sidecar exists, preserve all
    published artifacts and the receipt; only a validated workspace may be
    reclaimed. Never publish recovered staging data.
    """
    destination = Path(destination)
    if not destination.is_absolute():
        raise ValueError("absolute path required")
    with _publication_lock(destination) as parent_fd:
        published = _published_or_sidecar(destination, parent_fd)
        receipt_name = _receipt_path(destination).name
        info = None if published else _entry_stat(parent_fd, receipt_name)
        # Validate the orphan receipt before performing any deletion.
        if info is not None and (
                not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                or info.st_mode & 0o077 or info.st_nlink != 1
                or info.st_dev != os.fstat(parent_fd).st_dev):
            raise ValueError("unsafe capture receipt")
        reclaimed = capture_staging.discard_workspace(destination, parent_fd)
        if published:
            if not reclaimed:
                raise FileExistsError("published snapshot or sidecar exists")
            return True
        if info is not None:
            current = _entry_stat(parent_fd, receipt_name)
            if current is None or (current.st_dev, current.st_ino) != (info.st_dev, info.st_ino):
                raise ValueError("capture receipt replaced")
            os.unlink(receipt_name, dir_fd=parent_fd)
            os.fsync(parent_fd)
            reclaimed = True
        return reclaimed


def _publish_locked(stage, destination, proof, *, deadline, capacity_check,
                    artifact_check=None):
    deadline.check()
    if capacity_check is not None:
        capacity_check()
    if artifact_check is not None:
        artifact_check(stage)
    _check_no_sidecars(destination)
    # Never replace an existing destination, including during recovery.
    if os.path.lexists(destination):
        raise FileExistsError("snapshot destination already exists")
    receipt = _receipt_path(destination)
    # Persist intent before publication; an orphan intent alone never proves capture.
    # The pending receipt is a recognized file in the owner workspace.
    # A crash during serialization cannot expose a partial final receipt.
    pending = stage.parent / capture_staging.PENDING_RECEIPT
    fd = os.open(pending, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(fd, "w") as stream:
            json.dump({"version": 1, "sha256": proof["sha256"],
                       "bytes": proof["bytes"]}, stream)
            stream.flush()
            deadline.check()
            os.fsync(stream.fileno())
        deadline.check()
        _rename_noreplace(pending, receipt)
        # Once the intent is visible, complete its durability handling even
        # if time expires. An orphan intent alone never proves publication.
        _sync_directory(destination.parent)
        _sync_directory(pending.parent)
    finally:
        pending.unlink(missing_ok=True)
    deadline.check()
    if capacity_check is not None:
        capacity_check()
    if artifact_check is not None:
        artifact_check(stage)
    _check_no_sidecars(destination)
    deadline.check()
    _rename_noreplace(stage, destination)
    try:
        # The database is now visible: never pretend that expiry means the
        # capture did not publish, and do not skip these durability steps.
        _sync_directory(destination.parent)
        _sync_directory(stage.parent)
        if artifact_check is not None:
            artifact_check(destination, renamed=True)
        deadline.check()
    except (OSError, ValueError) as exc:
        raise SnapshotPublicationUncertain(proof) from exc


def _check_no_sidecars(path):
    if any(os.path.lexists(str(path) + suffix)
           for suffix in ("-wal", "-shm", "-journal")):
        raise ValueError("unsafe snapshot sidecar")


def _artifact_identity(info, *, renamed=False):
    # Linux rename can update ctime. Before rename (and throughout
    # reconciliation) require ctime too; after rename require every other
    # identity/content-metadata field of the verified inode.
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns,
            None if renamed else info.st_ctime_ns, info.st_mode, info.st_uid, info.st_nlink)


def _require_current_artifact(path, verified_info, *, stream=None, renamed=False):
    _check_no_sidecars(path)
    expected = _artifact_identity(verified_info, renamed=renamed)
    if (_artifact_identity(path.lstat(), renamed=renamed) != expected
            or (stream is not None
                and _artifact_identity(os.fstat(stream.fileno()), renamed=renamed) != expected)):
        raise ValueError("verified snapshot artifact changed")


@dataclass(frozen=True)
class _StandaloneVerification:
    sha256: str
    bytes: int
    count: int
    info: os.stat_result


def _verify_standalone_snapshot(path, *, deadline, expected_count=None,
                                expected_sha256=None, expected_size=None):
    """Verify only the closed main file; never recover or create sidecars."""
    deadline.check()
    _check_no_sidecars(path)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                or info.st_mode & 0o077 or info.st_nlink != 1):
            raise ValueError("unsafe standalone snapshot file")
        if expected_size is not None and info.st_size != expected_size:
            raise ValueError("snapshot byte count mismatch")
        _require_current_artifact(path, info, stream=stream)

        # Immutable SQLite can ignore WAL data; independently demand a
        # rollback-journal main-file header (write/read versions both 1).
        header = stream.read(100)
        if len(header) != 100 or header[:16] != b"SQLite format 3\x00":
            raise ValueError("invalid snapshot SQLite header")
        if header[18:20] != b"\x01\x01":
            raise ValueError("snapshot is not standalone DELETE journal format")

        # Hash the exact descriptor that is used for the independent reopen.
        stream.seek(0)
        digest = hashlib.sha256()
        bytes_read = 0
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            deadline.check()
            digest.update(block)
            bytes_read += len(block)
        if bytes_read != info.st_size:
            raise ValueError("snapshot byte count changed")
        sha256 = digest.hexdigest()
        if expected_sha256 is not None and sha256 != expected_sha256:
            raise ValueError("snapshot digest mismatch")
        _require_current_artifact(path, info, stream=stream)

        # The writable backup connection has already been closed. The
        # immutable connection is separate, read-only and cannot create
        # or rely on a journal, WAL or shared-memory sidecar.
        uri = f"file:/proc/self/fd/{stream.fileno()}?mode=ro&immutable=1"
        with deadline.connection(uri, uri=True) as db:
            if db.execute("PRAGMA journal_mode").fetchone() != ("delete",):
                raise ValueError("snapshot is not standalone DELETE journal format")
            if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                raise ValueError("snapshot integrity failure")
            if db.execute("PRAGMA user_version").fetchone()[0] != CURRENT_SCHEMA_VERSION:
                raise ValueError("snapshot schema mismatch")
            page_count = db.execute("PRAGMA page_count").fetchone()[0]
            page_size = db.execute("PRAGMA page_size").fetchone()[0]
            if page_count <= 0 or page_size <= 0 or page_count * page_size != bytes_read:
                raise ValueError("snapshot byte count disagrees with page geometry")
            count = db.execute("SELECT count(*) FROM transactions WHERE state IS NULL OR state != 'stopped'").fetchone()[0]
            if expected_count is not None and count != expected_count:
                raise ValueError("snapshot transaction boundary mismatch")
        _require_current_artifact(path, info, stream=stream)
        deadline.check()
        os.fsync(stream.fileno())
        _require_current_artifact(path, info, stream=stream)
    deadline.check()
    return _StandaloneVerification(sha256, bytes_read, count, info)


def reconcile_snapshot(destination, *, expected_sha256=None, timeout=10):
    """Verify a previously published artifact against trusted capture evidence.

    This does not recreate active-schema provenance or authorize backup.
    When present, the private durable capture intent must agree with any
    explicit digest. An explicit digest alone is allowed only without a receipt.
    Missing or invalid evidence fails closed.
    """
    deadline = _Deadline(timeout, operation="reconciliation")
    destination = Path(destination)
    parent = destination.parent.lstat()
    if (not destination.is_absolute() or not stat.S_ISDIR(parent.st_mode)
            or parent.st_uid != os.geteuid() or parent.st_mode & 0o077):
        raise ValueError("private staging required")
    receipt = None
    try:
        fd = os.open(_receipt_path(destination), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        if expected_sha256 is None:
            raise
    else:
        with os.fdopen(fd, "r") as stream:
            info = os.fstat(stream.fileno())
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                    or info.st_mode & 0o077 or info.st_nlink != 1 or info.st_size > 4096):
                raise ValueError("unsafe capture receipt")
            receipt = json.load(stream)
        if not isinstance(receipt, dict) or receipt.get("version") != 1:
            raise ValueError("invalid capture receipt")
        recorded_size = receipt.get("bytes")
        if type(recorded_size) is not int or recorded_size <= 0:
            raise ValueError("invalid capture receipt byte count")
        recorded = receipt.get("sha256")
        if expected_sha256 is not None and expected_sha256 != recorded:
            raise ValueError("snapshot digest mismatch: conflicting capture evidence")
        expected_sha256 = recorded
    if (not isinstance(expected_sha256, str) or len(expected_sha256) != 64
            or any(c not in "0123456789abcdef" for c in expected_sha256)):
        raise ValueError("trusted SHA-256 required")
    verified = _verify_standalone_snapshot(
        destination, deadline=deadline, expected_sha256=expected_sha256,
        expected_size=recorded_size if receipt is not None else None,
    )
    _sync_directory(destination.parent)
    _require_current_artifact(destination, verified.info)
    deadline.check()
    return {"status": "csms-evidence-snapshot-reconciled",
            "schema_version": CURRENT_SCHEMA_VERSION, "sha256": verified.sha256,
            "bytes": verified.bytes, "open_or_uncertain_transactions": verified.count,
            "single_database_consistent": True, "standalone_database_verified": True,
            "writer_admission_frozen": False,
            "active_schema_handoff_verified": False,
            "canonical_schema_handoff_verified": False, "backup_admitted": False}


def snapshot_evidence(data_dir, destination, *, timeout=10):
    return _snapshot_evidence(data_dir, destination, deadline=_Deadline(timeout))


def _snapshot_evidence(data_dir, destination, *, deadline, before_publish=None):
    deadline.check()
    data_dir, destination = Path(data_dir), Path(destination)
    if not data_dir.is_absolute() or not destination.is_absolute():
        raise ValueError("absolute paths required")
    source = data_dir / DATABASE_FILENAME
    if data_dir.is_symlink() or destination.parent.is_symlink():
        raise ValueError("unsafe directory")
    info = source.lstat()
    parent = destination.parent.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
            or info.st_uid != os.geteuid()
            or not stat.S_ISDIR(parent.st_mode) or parent.st_uid != os.geteuid()
            or parent.st_mode & 0o077):
        raise ValueError("owner-local source and private staging required")
    proof = None
    published = False
    try:
        with _publication_lock(destination) as parent_fd:
            locked_parent = os.fstat(parent_fd)
            if (locked_parent.st_dev, locked_parent.st_ino) != (parent.st_dev, parent.st_ino):
                raise ValueError("snapshot staging parent replaced")
            _require_unused_destination(destination, parent_fd)
            guard = _StorageGuard(source, destination.parent, deadline)
            # Cheap preflight precedes creation of the durable workspace;
            # the pinned DB's exact allocation is checked in the copy.
            guard.copying(info.st_size)
            with capture_staging.capture_workspace(destination, parent_fd) as (stage, verify_workspace):
                data_info = data_dir.lstat()
                same_directory = ((data_info.st_dev, data_info.st_ino)
                                  == (locked_parent.st_dev, locked_parent.st_ino))
                # If the source and destination share the directory inode,
                # its existing publication flock is also the copy lock.
                copy_lock = nullcontext() if same_directory else _source_copy_lock(data_dir)
                proof, verified = _capture_staged_evidence(source, info, stage, guard,
                                                           deadline, copy_lock)
                if before_publish is not None:
                    before_publish()

                def verify_artifact(path, *, renamed=False):
                    verify_workspace()
                    _require_current_artifact(path, verified.info, renamed=renamed)

                verify_artifact(stage)
                if _published_or_sidecar(destination, parent_fd):
                    raise FileExistsError("snapshot destination or sidecar already exists")
                _publish_locked(stage, destination, proof, deadline=deadline,
                                capacity_check=guard.publication,
                                artifact_check=verify_artifact)
                published = True
    except (OSError, ValueError) as exc:
        # A cleanup failure after final publication is not an unpublished
        # capture. Preserve evidence and require explicit reconciliation.
        if published:
            raise SnapshotPublicationUncertain(proof) from exc
        raise
    deadline.confirm_publication(proof)
    return proof


def _capture_staged_evidence(source, info, stage, guard, deadline, copy_lock):
    with copy_lock:
        guard.copying(info.st_size)
        with deadline.connection(source.as_uri()+"?mode=ro", uri=True) as src:
            src.execute("PRAGMA query_only=ON")
            if src.execute("PRAGMA journal_mode").fetchone()[0] != "wal":
                raise ValueError("WAL required for non-disruptive capture")
            src.execute("BEGIN")
            if src.execute("PRAGMA user_version").fetchone()[0] != CURRENT_SCHEMA_VERSION:
                raise ValueError("unsupported evidence schema")
            # The pinned logical page count includes committed WAL pages
            # not yet checkpointed into the main file.
            page_count = src.execute("PRAGMA page_count").fetchone()[0]
            page_size = src.execute("PRAGMA page_size").fetchone()[0]
            if (page_count <= 0 or not 512 <= page_size <= 65536
                    or page_size & (page_size - 1)):
                raise InsufficientSnapshotCapacity("unverifiable snapshot page geometry")
            snapshot_bytes = page_count * page_size
            guard.copying(snapshot_bytes)
            # No BEGIN IMMEDIATE or checkpoint on source; concurrent
            # safety messages can commit while the copy lock is held.
            with guard.source_scan(src, snapshot_bytes):
                count = src.execute("SELECT count(*) FROM transactions WHERE state IS NULL OR state != 'stopped'").fetchone()[0]
            guard.copying(snapshot_bytes)
            fd = os.open(stage,os.O_CREAT|os.O_EXCL|os.O_WRONLY|os.O_NOFOLLOW,0o600)
            os.close(fd)

            def copy_progress(_status, _remaining, total):
                deadline.check()
                if total > page_count:
                    raise InsufficientSnapshotCapacity("snapshot grew beyond admitted page budget")
                guard.copying(snapshot_bytes, stage)

            with deadline.connection(stage) as out:
                guard.copying(snapshot_bytes, stage)
                src.backup(out, pages=64, progress=copy_progress, sleep=0.01)
                src.rollback()
                deadline.check()
                guard.copying(snapshot_bytes, stage)
                if out.execute("PRAGMA journal_mode=DELETE").fetchone() != ("delete",):
                    raise ValueError("snapshot DELETE journal-mode conversion failed")
    current = source.lstat()
    if (current.st_dev,current.st_ino) != (info.st_dev,info.st_ino):
        raise ValueError("source identity changed")
    verified = _verify_standalone_snapshot(stage, deadline=deadline,
                                           expected_count=count, expected_size=snapshot_bytes)
    proof = {"status":"csms-evidence-snapshot","schema_version":CURRENT_SCHEMA_VERSION,
             "sha256":verified.sha256,"bytes":verified.bytes,
             "open_or_uncertain_transactions":verified.count,
             "single_database_consistent":True,"standalone_database_verified":True,
             "writer_admission_frozen":False,
             "active_schema_handoff_verified":False,"backup_admitted":False}
    return proof, verified


def _owner_deploy_lock():
    return owner_lock_path()


def snapshot_active_evidence(storage_root, destination, *, timeout=10):
    """Hold the canonical owner deploy/prune lock across active-schema capture.

    This covers the canonical cooperating shell installer, not arbitrary
    service-manager or direct Ansible actions. Never stop the service.
    The receipt explicitly scopes handoff verification to that authority.
    """
    deadline = _Deadline(timeout)
    destination = Path(destination)
    parent = destination.parent.lstat()
    if (not destination.is_absolute() or not stat.S_ISDIR(parent.st_mode)
            or parent.st_uid != os.geteuid() or parent.st_mode & 0o077):
        raise ValueError("private staging required")
    if os.path.lexists(destination) or os.path.lexists(_receipt_path(destination)):
        raise FileExistsError("snapshot destination already exists")
    lock = _owner_deploy_lock()
    if lock.parent.resolve(strict=True) != lock.parent:
        raise ValueError("unsafe owner lock path")
    fd = os.open(lock, os.O_RDWR|os.O_NOFOLLOW|os.O_NONBLOCK|os.O_CLOEXEC)
    try:
        validate_owner_lock(fd, lock)
        fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
        def check_lock():
            validate_owner_lock(fd, lock)
        check_lock()
        deadline.check()
        before = active_storage(storage_root=storage_root, deadline=deadline.end)
        deadline.check()
        if before is None:
            raise ValueError("active schema unavailable")
        def verify_active_schema():
            check_lock()
            deadline.check()
            after = active_storage(storage_root=storage_root, deadline=deadline.end)
            deadline.check()
            if after != before:
                raise ValueError("active schema changed during snapshot")

        # One workspace and one final publication, not an intermediate
        # published copy nested inside a second anonymous temporary tree.
        proof = _snapshot_evidence(before, destination, deadline=deadline,
                                   before_publish=verify_active_schema)
        return {**proof,"canonical_deploy_lock_held_during_capture":True,
                "active_schema_rechecked":True,"active_schema_handoff_verified":False,
                "canonical_schema_handoff_verified":True,
                "schema_handoff_authority":"canonical_owner_deploy_lock",
                "noncooperating_cutover_excluded":False,"backup_admitted":False}
    finally:
        os.close(fd)
