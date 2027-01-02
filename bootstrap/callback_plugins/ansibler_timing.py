"""Bounded, local Ansible timing observation. No task payloads or host names."""

from __future__ import annotations

import json
import os
import stat
from dataclasses import dataclass
from pathlib import Path
from time import monotonic_ns
from typing import Any

import ansible.context as context  # type: ignore[import-untyped]
from ansible.plugins.callback import CallbackBase  # type: ignore[import-untyped]

_PHASES = ("pre_cut", "cut", "post_cut", "unclassified")
_BEGIN = "ansibler_critical_begin"
_HEALTHY = "ansibler_critical_healthy"


@dataclass
class Task:
    started_ns: int
    phase: str
    begin: bool
    healthy: bool
    check_mode: bool = False
    finished_ns: int | None = None


class Recorder:
    """Accumulate only elapsed task time and verified stop-to-health intervals."""

    def __init__(self) -> None:
        self.tasks: dict[str, Task] = {}
        self.phases = dict.fromkeys(_PHASES, 0)
        self.hosts: set[str] = set()
        self.critical_start: int | None = None
        self.critical_ns = 0
        self.windows = 0
        self.uncertain = False

    def _finish(self, task: Task) -> None:
        if task.finished_ns is not None:
            self.phases[task.phase] += max(0, task.finished_ns - task.started_ns)

    def start(self, key: str, tags: list[str], now: int, check_mode: bool = False) -> None:
        if prior := self.tasks.pop(key, None):
            self._finish(prior)
        matched = [p for p in _PHASES[:-1] if "ansibler_phase_" + p in tags]
        self.tasks[key] = Task(
            now,
            matched[0] if len(matched) == 1 else "unclassified",
            _BEGIN in tags,
            _HEALTHY in tags,
            check_mode,
        )

    def result(self, key: str, host: str, outcome: str, changed: bool, now: int) -> None:
        task = self.tasks.get(key)
        if task is None:
            return
        self.hosts.add(host)
        task.finished_ns = max(task.finished_ns or now, now)
        if task.check_mode:
            return
        if task.begin:
            if outcome == "ok" and changed:
                if self.critical_start is None:
                    self.critical_start = task.started_ns
            elif outcome in ("failed", "unreachable"):
                self.uncertain = True
        if task.healthy and outcome == "ok" and self.critical_start is not None:
            self.critical_ns += max(0, now - self.critical_start)
            self.windows += 1
            self.critical_start = None

    def receipt(self) -> dict[str, object]:
        phases = self.phases.copy()
        for task in self.tasks.values():
            if task.finished_ns is not None:
                phases[task.phase] += max(0, task.finished_ns - task.started_ns)
        # The explicit marker contract applies to local single-host playbooks.
        # Multiple hosts or incomplete/failed stop observations cannot establish
        # a verified outage. Ordinary task timings are still useful.
        invalid = (
            self.uncertain
            or self.critical_start is not None
            or len(self.hosts) > 1
            or any(
                t.begin and not t.check_mode and t.finished_ns is None
                for t in self.tasks.values()
            )
        )
        status = "unverified" if invalid else "verified" if self.windows else "not_applicable"
        return {
            "schema": "ansibler/timing/v1",
            "phase_task_ms": {key: value // 1_000_000 for key, value in phases.items()},
            "critical_ms": self.critical_ns // 1_000_000 if status == "verified" else None,
            "critical_status": status,
            "verified_windows": self.windows if status == "verified" else 0,
        }


class CallbackModule(CallbackBase):  # type: ignore[misc]
    """Notification callback; does not select, modify or execute tasks."""

    CALLBACK_VERSION = 2.0
    CALLBACK_TYPE = "aggregate"
    CALLBACK_NAME = "ansibler_timing"
    CALLBACK_NEEDS_ENABLED = True

    def __init__(self) -> None:
        super().__init__()
        self.recorder = Recorder()

    def v2_playbook_on_task_start(self, task: Any, is_conditional: bool) -> None:
        self.recorder.start(
            str(task._uuid),
            list(task.tags),
            monotonic_ns(),
            bool(getattr(task, "check_mode", False) or context.CLIARGS.get("check", False)),
        )

    def v2_playbook_on_handler_task_start(self, task: Any) -> None:
        self.v2_playbook_on_task_start(task, False)

    def _observe(self, result: Any, outcome: str) -> None:
        self.recorder.result(
            str(result._task._uuid),
            str(result._host.get_name()),
            outcome,
            result._result.get("changed") is True,
            monotonic_ns(),
        )

    def v2_runner_on_ok(self, result: Any) -> None:
        self._observe(result, "ok")

    def v2_runner_on_failed(self, result: Any, ignore_errors: bool = False) -> None:
        self._observe(result, "failed")

    def v2_runner_on_unreachable(self, result: Any) -> None:
        self._observe(result, "unreachable")

    def v2_runner_on_skipped(self, result: Any) -> None:
        self._observe(result, "skipped")

    def v2_playbook_on_stats(self, stats: Any) -> None:
        receipt = self.recorder.receipt()
        target = os.environ.get("ANSIBLER_TIMING_RECEIPT")
        if target:
            try:
                path = Path(target)
                info = path.parent.lstat()
                if (
                    not path.is_absolute()
                    or path.name != "receipt.json"
                    or path.parent.resolve(strict=True) != path.parent
                    or not stat.S_ISDIR(info.st_mode)
                    or info.st_uid != os.geteuid()
                    or stat.S_IMODE(info.st_mode) != 0o700
                ):
                    raise ValueError("invalid private timing directory")
                fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
                with os.fdopen(fd, "w", encoding="utf-8") as stream:
                    json.dump(receipt, stream, sort_keys=True)
            except (OSError, ValueError):
                # Timing is observational and cannot override execution status.
                self._display.warning("Ansibler timing receipt unavailable")
        self._display.display("ANSIBLER_PHASES " + json.dumps(receipt, sort_keys=True))
