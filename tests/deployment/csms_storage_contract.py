"""Verify the actual installed CSMS writer storage on a disposable CI runner."""
from __future__ import annotations

import os
from pathlib import Path
import subprocess

ROOT = Path.home() / "ocpp-csms-data"


def active_writer() -> Path:
    result = subprocess.run(
        ["systemctl", "show", "ocpp-csms.service", "-p", "MainPID", "--value"],
        capture_output=True, text=True, check=True,
    )
    pid = int(result.stdout.strip())
    if pid <= 0:
        raise AssertionError("no active CSMS MainPID")
    argv = [
        arg.decode() for arg in (Path("/proc") / str(pid) / "cmdline").read_bytes().split(b"\0")
        if arg
    ]
    found = [argv[i + 1] for i, token in enumerate(argv[:-1]) if token == "--data-dir"]
    if len(found) != 1 or "serve" not in argv:
        raise AssertionError("ambiguous active CSMS writer data-dir")
    return Path(found[0]).resolve(strict=True)


def main() -> None:
    active = active_writer()
    expected_schema = os.environ.get("TEST_SCHEMA")
    if expected_schema and active != ROOT / "schemas" / expected_schema:
        raise AssertionError("active CSMS schema differs from selected candidate")
    if not (active / "ocpp-csms.sqlite3").is_file():
        raise AssertionError("missing active CSMS database")
    if (ROOT / "ocpp-csms.sqlite3").exists():
        raise AssertionError("unexpected unversioned fallback database")
    print(f"PASS: live CSMS uses selected storage {active}")


if __name__ == "__main__":
    main()
