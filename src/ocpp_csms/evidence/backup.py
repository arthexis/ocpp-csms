"""Owner-side bounded, read-only WAL snapshot of one CSMS evidence database.

No service control, writer gate, session suspension or customer identifiers in
receipts. Caller must separately establish active schema identity and prevent
schema handoff for the entire capture; this is not node-wide backup admission.
"""
from contextlib import closing
import hashlib
import os
from pathlib import Path
import sqlite3
import stat
import tempfile
import time

from ocpp_csms.schema import CURRENT_SCHEMA_VERSION, DATABASE_FILENAME


def snapshot_evidence(data_dir, destination, *, timeout=10):
    if type(timeout) not in (int, float) or not 0 < timeout <= 30:
        raise ValueError("invalid snapshot timeout")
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
    if os.path.lexists(destination) or any(os.path.lexists(str(destination)+s)
            for s in ("-wal","-shm","-journal")):
        raise FileExistsError("snapshot destination already exists")
    deadline = time.monotonic() + timeout
    def progress(*_):
        if time.monotonic() >= deadline:
            raise TimeoutError("snapshot deadline exceeded")
        return 0
    with tempfile.TemporaryDirectory(dir=destination.parent,prefix=".csms-backup-") as tmp:
        stage = Path(tmp)/"evidence.sqlite3"
        fd = os.open(stage,os.O_CREAT|os.O_EXCL|os.O_WRONLY|os.O_NOFOLLOW,0o600)
        os.close(fd)
        with closing(sqlite3.connect(source.as_uri()+"?mode=ro",uri=True,timeout=0.1)) as src:
            src.execute("PRAGMA query_only=ON")
            if src.execute("PRAGMA journal_mode").fetchone()[0] != "wal":
                raise ValueError("WAL required for non-disruptive capture")
            src.execute("BEGIN")
            if src.execute("PRAGMA user_version").fetchone()[0] != CURRENT_SCHEMA_VERSION:
                raise ValueError("unsupported evidence schema")
            # Read transaction fixes the snapshot. No BEGIN IMMEDIATE or
            # checkpoint on source; concurrent safety messages can commit.
            count = src.execute("SELECT count(*) FROM transactions WHERE state IS NULL OR state != 'stopped'").fetchone()[0]
            with closing(sqlite3.connect(stage,timeout=0.1)) as out:
                src.backup(out,pages=64,progress=progress,sleep=0.01)
                src.rollback()
                out.execute("PRAGMA journal_mode=DELETE")
                out.set_progress_handler(lambda: int(time.monotonic() >= deadline),1000)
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
                progress()
                digest.update(block)
                size += len(block)
            os.fsync(stream.fileno())
        progress()
        os.link(stage,destination,follow_symlinks=False)
        stage.unlink()
        fd = os.open(destination.parent,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    return {"status":"csms-evidence-snapshot","schema_version":CURRENT_SCHEMA_VERSION,
            "sha256":digest.hexdigest(),"bytes":size,"open_or_uncertain_transactions":count,
            "single_database_consistent":True,"writer_admission_frozen":False,
            "active_schema_handoff_verified":False,"backup_admitted":False}
