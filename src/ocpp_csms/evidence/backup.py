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
"""
from contextlib import closing, contextmanager
import ctypes
import errno
import hashlib
import json
import fcntl
import pwd
import os
from pathlib import Path
import sqlite3
import stat
import tempfile
import time

from ocpp_csms.active_storage import active_storage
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
    """Serialize publication and orphan recovery, including raw captures."""
    fd = os.open(destination.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        info = os.fstat(fd)
        if info.st_uid != os.geteuid() or info.st_mode & 0o077:
            raise ValueError("private staging required")
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    finally:
        os.close(fd)


def discard_orphan_capture(destination):
    """Explicitly discard an unpublished intent; never remove a database."""
    destination = Path(destination)
    if not destination.is_absolute():
        raise ValueError("absolute path required")
    with _publication_lock(destination):
        if os.path.lexists(destination) or any(
                os.path.lexists(str(destination) + suffix)
                for suffix in ("-wal", "-shm", "-journal")):
            raise FileExistsError("published snapshot or sidecar exists")
        receipt = _receipt_path(destination)
        try:
            info = receipt.lstat()
        except FileNotFoundError:
            return False
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                or info.st_mode & 0o077 or info.st_nlink != 1):
            raise ValueError("unsafe capture receipt")
        receipt.unlink()
        _sync_directory(destination.parent)
        return True


def _publish(stage, destination, proof, *, deadline):
    deadline.check()
    with _publication_lock(destination):
        _publish_locked(stage, destination, proof, deadline=deadline)
    deadline.confirm_publication(proof)


def _publish_locked(stage, destination, proof, *, deadline):
    deadline.check()
    # Never replace an existing destination, including during recovery.
    if os.path.lexists(destination):
        raise FileExistsError("snapshot destination already exists")
    receipt = _receipt_path(destination)
    # Persist intent before publication; an orphan intent alone never proves capture.
    # Stage the receipt inside the existing private capture directory.
    # A crash during serialization cannot expose a partial final receipt.
    with tempfile.TemporaryDirectory(dir=stage.parent, prefix=".receipt-") as tmp:
        pending = Path(tmp) / "capture.json"
        fd = os.open(pending, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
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
    deadline.check()
    _rename_noreplace(stage, destination)
    try:
        # The database is now visible: never pretend that expiry means the
        # capture did not publish, and do not skip these durability steps.
        _sync_directory(destination.parent)
        _sync_directory(stage.parent)
        deadline.check()
    except OSError as exc:
        raise SnapshotPublicationUncertain(proof) from exc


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
    destination = Path(destination)
    parent = destination.parent.lstat()
    if (not destination.is_absolute() or not stat.S_ISDIR(parent.st_mode)
            or parent.st_uid != os.geteuid() or parent.st_mode & 0o077):
        raise ValueError("private staging required")
    def check_sidecars():
        if any(os.path.lexists(str(destination) + suffix)
               for suffix in ("-wal", "-shm", "-journal")):
            raise ValueError("unsafe snapshot destination sidecar")
    check_sidecars()
    deadline.check()
    fd = os.open(destination, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                or info.st_mode & 0o077 or info.st_nlink != 1):
            raise ValueError("unsafe published snapshot")
        if receipt is not None and info.st_size != recorded_size:
            raise ValueError("snapshot byte count mismatch")
        digest = hashlib.sha256()
        bytes_read = 0
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            deadline.check()
            digest.update(block)
            bytes_read += len(block)
        if bytes_read != info.st_size:
            raise ValueError("snapshot byte count changed")
        if digest.hexdigest() != expected_sha256:
            raise ValueError("snapshot digest mismatch")
        # Use the pinned inode and never create SQLite sidecars.
        uri = f"file:/proc/self/fd/{stream.fileno()}?mode=ro&immutable=1"
        with deadline.connection(uri, uri=True) as db:
            if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                raise ValueError("snapshot integrity failure")
            if db.execute("PRAGMA user_version").fetchone()[0] != CURRENT_SCHEMA_VERSION:
                raise ValueError("snapshot schema mismatch")
            count = db.execute("SELECT count(*) FROM transactions WHERE state IS NULL OR state != 'stopped'").fetchone()[0]
        current = destination.lstat()
        if (current.st_dev, current.st_ino, current.st_size, current.st_mtime_ns, current.st_ctime_ns) != (
                info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns):
            raise ValueError("published snapshot changed")
        check_sidecars()
        deadline.check()
        os.fsync(stream.fileno())
        _sync_directory(destination.parent)
    deadline.check()
    return {"status": "csms-evidence-snapshot-reconciled",
            "schema_version": CURRENT_SCHEMA_VERSION, "sha256": expected_sha256,
            "bytes": info.st_size, "open_or_uncertain_transactions": count,
            "single_database_consistent": True, "writer_admission_frozen": False,
            "active_schema_handoff_verified": False,
            "canonical_schema_handoff_verified": False, "backup_admitted": False}


def snapshot_evidence(data_dir, destination, *, timeout=10):
    return _snapshot_evidence(data_dir, destination, deadline=_Deadline(timeout))


def _snapshot_evidence(data_dir, destination, *, deadline):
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
    if os.path.lexists(destination) or os.path.lexists(_receipt_path(destination)) or any(os.path.lexists(str(destination)+s)
            for s in ("-wal","-shm","-journal")):
        raise FileExistsError("snapshot destination already exists")
    deadline.check()
    with tempfile.TemporaryDirectory(dir=destination.parent,prefix=".csms-backup-") as tmp:
        stage = Path(tmp)/"evidence.sqlite3"
        fd = os.open(stage,os.O_CREAT|os.O_EXCL|os.O_WRONLY|os.O_NOFOLLOW,0o600)
        os.close(fd)
        with deadline.connection(source.as_uri()+"?mode=ro", uri=True) as src:
            src.execute("PRAGMA query_only=ON")
            if src.execute("PRAGMA journal_mode").fetchone()[0] != "wal":
                raise ValueError("WAL required for non-disruptive capture")
            src.execute("BEGIN")
            if src.execute("PRAGMA user_version").fetchone()[0] != CURRENT_SCHEMA_VERSION:
                raise ValueError("unsupported evidence schema")
            # Read transaction fixes the snapshot. No BEGIN IMMEDIATE or
            # checkpoint on source; concurrent safety messages can commit.
            count = src.execute("SELECT count(*) FROM transactions WHERE state IS NULL OR state != 'stopped'").fetchone()[0]
            with deadline.connection(stage) as out:
                src.backup(out, pages=64, progress=deadline.check, sleep=0.01)
                src.rollback()
                deadline.check()
                out.execute("PRAGMA journal_mode=DELETE")
                if out.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                    raise ValueError("snapshot integrity failure")
                if out.execute("PRAGMA user_version").fetchone()[0] != CURRENT_SCHEMA_VERSION:
                    raise ValueError("snapshot schema mismatch")
                if out.execute("SELECT count(*) FROM transactions WHERE state IS NULL OR state != 'stopped'").fetchone()[0] != count:
                    raise ValueError("snapshot transaction boundary mismatch")
        current = source.lstat()
        if (current.st_dev,current.st_ino) != (info.st_dev,info.st_ino):
            raise ValueError("source identity changed")
        digest = hashlib.sha256()
        size = 0
        with stage.open("rb") as stream:
            for block in iter(lambda:stream.read(1024*1024),b""):
                deadline.check()
                digest.update(block)
                size += len(block)
            deadline.check()
            os.fsync(stream.fileno())
        deadline.check()
        proof = {"status":"csms-evidence-snapshot","schema_version":CURRENT_SCHEMA_VERSION,
                 "sha256":digest.hexdigest(),"bytes":size,"open_or_uncertain_transactions":count,
                 "single_database_consistent":True,"writer_admission_frozen":False,
                 "active_schema_handoff_verified":False,"backup_admitted":False}
        _publish(stage, destination, proof, deadline=deadline)
    deadline.confirm_publication(proof)
    return proof


def _owner_deploy_lock():
    home = Path(pwd.getpwuid(os.geteuid()).pw_dir)
    return home / ".local/state/ocpp-csms/deploy.lock"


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
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                or info.st_mode & 0o077 or info.st_nlink != 1):
            raise ValueError("unsafe owner deploy lock")
        fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
        def check_lock():
            named = lock.lstat()
            if (named.st_dev,named.st_ino)!=(info.st_dev,info.st_ino):
                raise ValueError("owner lock replaced")
        check_lock()
        deadline.check()
        before = active_storage(storage_root=storage_root, deadline=deadline.end)
        deadline.check()
        if before is None:
            raise ValueError("active schema unavailable")
        with tempfile.TemporaryDirectory(dir=destination.parent,prefix=".active-schema-") as tmp:
            stage = Path(tmp)/"snapshot.db"
            try:
                proof = _snapshot_evidence(before, stage, deadline=deadline)
            except SnapshotPublicationUncertain as exc:
                # An uncertain *private intermediate* is not a published
                # final destination. The enclosing staging dir is discarded.
                deadline.check()
                raise OSError("internal snapshot staging uncertain") from exc
            check_lock()
            deadline.check()
            after = active_storage(storage_root=storage_root, deadline=deadline.end)
            deadline.check()
            if after != before:
                raise ValueError("active schema changed during snapshot")
            if any(os.path.lexists(str(destination)+s) for s in ("-wal","-shm","-journal")):
                raise ValueError("unsafe snapshot destination sidecar")
            _publish(stage, destination, proof, deadline=deadline)
        deadline.confirm_publication(proof)
        return {**proof,"canonical_deploy_lock_held_during_capture":True,
                "active_schema_rechecked":True,"active_schema_handoff_verified":False,
                "canonical_schema_handoff_verified":True,
                "schema_handoff_authority":"canonical_owner_deploy_lock",
                "noncooperating_cutover_excluded":False,"backup_admitted":False}
    finally:
        os.close(fd)
