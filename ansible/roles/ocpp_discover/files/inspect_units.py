"""Read-only Ansible probe. Run as the deployment user, never start a unit."""
import hashlib
import os
from pathlib import Path
import stat
import subprocess
import sys


def matches(path, digest):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise SystemExit(f"unsafe Discover unit: {path}")
    if (info.st_uid, info.st_gid, stat.S_IMODE(info.st_mode)) != (0, 0, 0o644):
        return False
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW), "rb") as stream:
        opened = os.fstat(stream.fileno())
        return (os.path.samestat(info, opened) and
                hashlib.sha256(stream.read()).hexdigest() == digest)


def loaded(path, enabled):
    expected = {
        "LoadState": "loaded", "Type": "oneshot", "FragmentPath": str(path),
        "NeedDaemonReload": "no", "UnitFileState": enabled, "ActiveState": "inactive",
        "DropInPaths": "",
    }
    if enabled == "static":
        expected["TriggeredBy"] = ""
    output = subprocess.check_output([
        "systemctl", "show", "--all", "--property=" + ",".join(expected), "--", path.name,
    ], text=True)
    actual = dict(line.split("=", 1) for line in output.splitlines())
    return actual == expected


def inspect(commission, restore, first_hash, second_hash):
    # Inspect both paths even if one is absent. Never copy onto an unsafe target.
    first = matches(commission, first_hash)
    second = matches(restore, second_hash)
    if not first or not second:
        return "provision"
    if not loaded(commission, "static") or not loaded(restore, "enabled"):
        return "provision"
    subprocess.run(["systemd-analyze", "verify", str(commission), str(restore)],
                   check=True, stdout=subprocess.DEVNULL)
    return "verified"


if __name__ == "__main__":
    print(inspect(Path(sys.argv[1]), Path(sys.argv[2]), *sys.argv[3:]))
