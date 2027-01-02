"""Time the existing standalone controller, preserving status and interrupts."""

from __future__ import annotations

import json
import os
import signal
import stat
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic_ns
from types import FrameType


def read_receipt(path: Path) -> dict[str, object]:
    fallback: dict[str, object] = {
        "critical_ms": None,
        "critical_status": "unverified",
        "verified_windows": 0,
        "phase_task_ms": {},
    }
    try:
        if path.is_symlink() or path.stat().st_size > 4096:
            return fallback
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or data.get("schema") != "ansibler/timing/v1":
            return fallback
        phases = data.get("phase_task_ms")
        if not isinstance(phases, dict) or set(phases) != {
            "pre_cut",
            "cut",
            "post_cut",
            "unclassified",
        }:
            return fallback
        if any(type(v) is not int or v < 0 for v in phases.values()):
            return fallback
        critical = data.get("critical_ms")
        status = data.get("critical_status")
        windows = data.get("verified_windows")
        if status == "verified":
            if (
                type(critical) is not int
                or critical < 0
                or type(windows) is not int
                or windows < 1
            ):
                return fallback
        elif (
            status not in ("unverified", "not_applicable")
            or critical is not None
            or windows != 0
        ):
            return fallback
        return {
            "phase_task_ms": phases,
            "critical_ms": critical,
            "critical_status": status,
            "verified_windows": windows,
        }
    except (OSError, ValueError, TypeError):
        return fallback


def inherited_lock_fd(env: dict[str, str]) -> tuple[int, ...]:
    """Keep only an explicitly inherited caller-owned regular lock descriptor.

    The observer never opens or acquires a lock; the caller remains responsible
    for the lock contract. Existing consumers without a lock pass no fd.
    """
    raw = env.pop("ANSIBLER_INHERITED_LOCK_FD", "")
    if not raw:
        return ()
    if not raw.isascii() or not raw.isdecimal() or len(raw) > 9:
        raise ValueError("invalid inherited lock descriptor")
    fd = int(raw)
    if fd < 3 or not os.get_inheritable(fd) or not stat.S_ISREG(os.fstat(fd).st_mode):
        raise ValueError("invalid inherited lock descriptor")
    return (fd,)


def run(args: list[str]) -> int:
    started = monotonic_ns()
    root = Path(__file__).resolve().parent
    env = dict(os.environ)
    try:
        lock_fd = inherited_lock_fd(env)
    except (OSError, ValueError):
        print("Ansibler: invalid inherited lock descriptor", file=sys.stderr)
        return 2
    callback_dir = str(root / "callback_plugins")
    existing = env.get("ANSIBLE_CALLBACK_PLUGINS", "")
    env["ANSIBLE_CALLBACK_PLUGINS"] = (
        callback_dir + os.pathsep + existing if existing else callback_dir
    )
    enabled = env.get("ANSIBLE_CALLBACKS_ENABLED", "")
    callbacks = [part.strip() for part in enabled.split(",") if part.strip()]
    if "ansibler_timing" not in callbacks:
        callbacks.append("ansibler_timing")
    env["ANSIBLE_CALLBACKS_ENABLED"] = ",".join(callbacks)
    work = TemporaryDirectory(prefix="ansibler-timing-")
    receipt_path = Path(work.name).resolve() / "receipt.json"
    env["ANSIBLER_TIMING_RECEIPT"] = str(receipt_path)
    child: subprocess.Popen[bytes] | None = None
    received = 0

    def forward(signum: int, frame: FrameType | None) -> None:
        nonlocal received
        received = signum
        if child is not None:
            try:
                os.killpg(child.pid, signum)
            except ProcessLookupError:
                pass

    signals = (signal.SIGHUP, signal.SIGINT, signal.SIGTERM)
    old = {signum: signal.signal(signum, forward) for signum in signals}
    status = 1
    try:
        # The only executable is the already shipped controller wrapper.
        # This observer neither selects playbooks nor adds new deployment authority.
        child = subprocess.Popen(
            [str(root / "run-playbook.sh"), *args],
            env=env,
            start_new_session=True,
            pass_fds=lock_fd,
        )
        if received:
            forward(received, None)
        code = child.wait()
        status = 128 + received if received else 128 - code if code < 0 else code
    except OSError:
        print("Ansibler: controller launch failed", file=sys.stderr)
    finally:
        for signum, handler in old.items():
            signal.signal(signum, handler)
        elapsed = (monotonic_ns() - started) // 1_000_000
        receipt = read_receipt(receipt_path)
        work.cleanup()
        print(
            "ANSIBLER_TOTAL "
            + json.dumps(
                {
                    "schema": "ansibler/timing/v1",
                    "elapsed_ms": elapsed,
                    "exit_code": status,
                    **receipt,
                }
            ),
            flush=True,
        )
        print(
            f"Ansibler deployment finished in {elapsed / 1000:.3f}s (exit {status})", flush=True
        )
        critical = receipt["critical_ms"]
        if isinstance(critical, int):
            print(f"Ansibler critical handoff: {critical / 1000:.3f}s (verified)", flush=True)
        else:
            print(f"Ansibler critical handoff: {receipt['critical_status']}", flush=True)
    return status


if __name__ == "__main__":
    raise SystemExit(run(sys.argv[1:]))
