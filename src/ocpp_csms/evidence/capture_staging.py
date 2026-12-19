"""Destination-scoped, crash-recoverable private evidence capture workspace.

The caller holds the destination-parent publication flock from acquisition
through cleanup. A durable marker precedes any payload allocation. Recovery
never recursively deletes, follows a symlink, or infers ownership of legacy
anonymous staging directories.
"""
from contextlib import contextmanager
import hashlib
import os
import stat


_PREFIX = ".csms-capture-v1-"
_MARKER = ".owner"
DATABASE = "evidence.sqlite3"
PENDING_RECEIPT = "capture.json.pending"
_PAYLOAD = frozenset((DATABASE, DATABASE + "-journal", DATABASE + "-wal",
                     DATABASE + "-shm", PENDING_RECEIPT))
_ALLOWED = _PAYLOAD | {_MARKER}


def workspace_name(destination):
    if destination.name.startswith(_PREFIX):
        raise ValueError("reserved capture workspace destination")
    key = hashlib.sha256(os.fsencode(destination.name)).hexdigest()
    return _PREFIX + key


def _marker_bytes(name):
    return ("ocpp-csms-evidence-capture-v1:" + name[len(_PREFIX):] + "\n").encode("ascii")


def _identity(info):
    return info.st_dev, info.st_ino


def _private_directory(info, device):
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid()
            or info.st_mode & 0o077 or info.st_dev != device):
        raise ValueError("unsafe capture workspace")


def _private_file(info, device):
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
            or info.st_mode & 0o077 or info.st_nlink != 1 or info.st_dev != device):
        raise ValueError("unsafe capture workspace entry")


def _same_entry(fd, name, info):
    current = os.stat(name, dir_fd=fd, follow_symlinks=False)
    if _identity(current) != _identity(info):
        raise ValueError("capture workspace entry replaced")


def _entries(fd, device):
    # Stop immediately at unknown entries. Never scan a recursive tree.
    entries = {}
    with os.scandir(fd) as scan:
        for entry in scan:
            if entry.name not in _ALLOWED or entry.name in entries:
                raise ValueError("unexpected capture workspace entry")
            info = entry.stat(follow_symlinks=False)
            _private_file(info, device)
            entries[entry.name] = info
    return entries


def _verify_marker(fd, name, entries):
    expected = _marker_bytes(name)
    info = entries.get(_MARKER)
    if info is None:
        if entries:
            raise ValueError("capture workspace ownership marker missing")
        # A crash immediately after mkdir may leave an empty reserved dir.
        return
    if info.st_size > len(expected):
        raise ValueError("invalid capture workspace ownership marker")
    marker = os.open(_MARKER, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW | os.O_CLOEXEC,
                     dir_fd=fd)
    try:
        current = os.fstat(marker)
        _private_file(current, info.st_dev)
        if _identity(current) != _identity(info):
            raise ValueError("capture workspace ownership marker replaced")
        with os.fdopen(marker, "rb", closefd=False) as stream:
            actual = stream.read(len(expected) + 1)
    finally:
        os.close(marker)
    if actual == expected:
        return
    # Incomplete marker creation is recoverable only before any payload
    # allocation. Do not guess ownership of a directory containing data.
    if set(entries) == {_MARKER} and expected.startswith(actual):
        return
    raise ValueError("invalid capture workspace ownership marker")


def discard_workspace(destination, parent_fd, *, expected_identity=None):
    """Reclaim only one validated, inactive private workspace, if present."""
    name = workspace_name(destination)
    parent_info = os.fstat(parent_fd)
    try:
        fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC,
                     dir_fd=parent_fd)
    except FileNotFoundError as exc:
        if expected_identity is not None:
            raise ValueError("capture workspace disappeared") from exc
        return False
    try:
        info = os.fstat(fd)
        _private_directory(info, parent_info.st_dev)
        _same_entry(parent_fd, name, info)
        if expected_identity is not None and _identity(info) != expected_identity:
            raise ValueError("capture workspace replaced")
        entries = _entries(fd, info.st_dev)
        _verify_marker(fd, name, entries)
        # Validate the complete allowlist before deleting anything. The
        # marker is removed last, after the payload deletions are durable.
        for filename in sorted(entries.keys() - {_MARKER}):
            _same_entry(fd, filename, entries[filename])
            os.unlink(filename, dir_fd=fd)
        os.fsync(fd)
        if _MARKER in entries:
            _same_entry(fd, _MARKER, entries[_MARKER])
            os.unlink(_MARKER, dir_fd=fd)
            os.fsync(fd)
        _same_entry(parent_fd, name, info)
        os.rmdir(name, dir_fd=parent_fd)
        os.fsync(parent_fd)
        return True
    finally:
        os.close(fd)


def _create_workspace(destination, parent_fd):
    name = workspace_name(destination)
    # mkdir is no-clobber. An existing workspace is never silently reused.
    os.mkdir(name, mode=0o700, dir_fd=parent_fd)
    identity = None
    try:
        fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC,
                     dir_fd=parent_fd)
        try:
            info = os.fstat(fd)
            identity = _identity(info)
            _private_directory(info, os.fstat(parent_fd).st_dev)
            _same_entry(parent_fd, name, info)
            marker = os.open(_MARKER, os.O_WRONLY | os.O_CREAT | os.O_EXCL
                             | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600, dir_fd=fd)
            with os.fdopen(marker, "wb") as stream:
                stream.write(_marker_bytes(name))
                stream.flush()
                os.fsync(stream.fileno())
            os.fsync(fd)
            os.fsync(parent_fd)
        finally:
            os.close(fd)
    except BaseException as exc:
        # Only reclaim an identity we actually opened. Otherwise leave the
        # reserved name for explicit recovery.
        if identity is not None:
            try:
                discard_workspace(destination, parent_fd, expected_identity=identity)
            except (OSError, ValueError):
                exc.add_note("capture workspace initialization cleanup incomplete")
        raise
    return destination.parent / name / DATABASE, identity


def _verify_workspace(destination, parent_fd, identity):
    parent = os.fstat(parent_fd)
    if _identity(destination.parent.lstat()) != _identity(parent):
        raise ValueError("snapshot staging parent replaced")
    name = workspace_name(destination)
    fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC,
                 dir_fd=parent_fd)
    try:
        info = os.fstat(fd)
        _private_directory(info, parent.st_dev)
        if _identity(info) != identity:
            raise ValueError("capture workspace replaced")
        _same_entry(parent_fd, name, info)
        entries = _entries(fd, info.st_dev)
        # During an active capture the complete marker is mandatory, even
        # when the initial workspace is still empty of database files.
        if _MARKER not in entries or entries[_MARKER].st_size != len(_marker_bytes(name)):
            raise ValueError("invalid capture workspace ownership marker")
        _verify_marker(fd, name, entries)
    finally:
        os.close(fd)


@contextmanager
def capture_workspace(destination, parent_fd):
    stage, identity = _create_workspace(destination, parent_fd)

    def verify():
        _verify_workspace(destination, parent_fd, identity)

    try:
        verify()
        yield stage, verify
    except BaseException as exc:
        try:
            discard_workspace(destination, parent_fd, expected_identity=identity)
        except (OSError, ValueError):
            exc.add_note("capture workspace cleanup incomplete; explicit recovery required")
        raise
    else:
        discard_workspace(destination, parent_fd, expected_identity=identity)
