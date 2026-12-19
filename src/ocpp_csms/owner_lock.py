"""Canonical CSMS owner deployment/prune lock (also used for evidence capture).

The effective account's passwd home is the authority, never the caller's
HOME or XDG state environment. The existing lock filename is preserved.
This is a local cooperative lock, not a global writer or service gate.
"""
from __future__ import annotations

import os
from pathlib import Path
from pwd import getpwuid
import stat
import sys


def owner_lock_path() -> Path:
    home = Path(getpwuid(os.geteuid()).pw_dir)
    if not home.is_absolute() or not home.is_dir() or home.resolve(strict=True) != home:
        raise ValueError("unsafe owner home")
    lock = home / ".local" / "state" / "ocpp-csms" / "deploy.lock"
    if lock.parent.resolve(strict=False) != lock.parent:
        raise ValueError("unsafe owner lock path")
    return lock


def validate_owner_lock(fd: int, lock: Path) -> os.stat_result:
    """Require the open descriptor to identify the safe, named owner lock."""
    info = os.fstat(fd)
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
            or info.st_mode & 0o077 or info.st_nlink != 1):
        raise ValueError("unsafe owner deploy lock")
    named = lock.lstat()
    if (named.st_dev, named.st_ino) != (info.st_dev, info.st_ino):
        raise ValueError("owner lock replaced")
    return info


def prepare_owner_lock() -> Path:
    """Create a missing lock without truncating/replacing an existing inode."""
    lock = owner_lock_path()
    lock.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if owner_lock_path() != lock:
        raise ValueError("owner lock path changed")
    fd = os.open(lock, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW
                 | os.O_NONBLOCK | os.O_CLOEXEC, 0o600)
    try:
        validate_owner_lock(fd, lock)
    finally:
        os.close(fd)
    return lock


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    try:
        if args == ["prepare"]:
            print(prepare_owner_lock())
        elif args == ["verify"]:
            validate_owner_lock(9, owner_lock_path())
        else:
            raise ValueError("expected prepare or verify")
    except (KeyError, ValueError, OSError) as exc:
        print(f"Unsafe deployment lock: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
