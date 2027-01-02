"""Exercise passive phase instrumentation without requiring Ansible on pytest hosts."""
from __future__ import annotations

import runpy
import sys
import time
from pathlib import Path
from tests.support import REPO_ROOT
from types import ModuleType, SimpleNamespace

CALLBACK = (
    REPO_ROOT
    / "ansible/callback_plugins/task_timing.py"
)


def test_handoff_phase_reporting_includes_combined_systemd_publication_without_extra_tasks(monkeypatch):
    output = []

    class StubBase:
        def __init__(self):
            self._display = SimpleNamespace(display=output.append)

    ansible = ModuleType("ansible")
    plugins = ModuleType("ansible.plugins")
    callback = ModuleType("ansible.plugins.callback")
    callback.CallbackBase = StubBase
    monkeypatch.setitem(sys.modules, "ansible", ansible)
    monkeypatch.setitem(sys.modules, "ansible.plugins", plugins)
    monkeypatch.setitem(sys.modules, "ansible.plugins.callback", callback)
    callback_cls = runpy.run_path(str(CALLBACK))["CallbackModule"]

    clock = [0.0]
    monkeypatch.setattr(time, "monotonic", lambda: clock[0])
    plugin = callback_cls()

    def finished(name, start, elapsed, *, handler=False, skipped=False):
        task = SimpleNamespace(_uuid=name, get_name=lambda: "ocpp_csms : " + name)
        clock[0] = start
        if handler:
            plugin.v2_playbook_on_handler_task_start(task)
        else:
            plugin.v2_playbook_on_task_start(task, False)
        clock[0] += elapsed
        plugin.v2_runner_on_ok(
            SimpleNamespace(_task=task, _result={"skipped": skipped})
        )

    finished("Preflight selected storage as systemd service user", -2.0, 0.8)
    finished("Stage root-owned systemd unit for atomic handoff", -1.0, 0.8)
    finished("Stop existing OCPP CSMS service", 1.0, 0.4)
    finished("Verify selected storage as systemd service user", 2.0, 0.5)
    finished("Install and reload live OCPP CSMS systemd unit", 3.0, 1.1)
    finished("Enable and start candidate OCPP CSMS service", 6.0, 0.6)
    finished("Verify candidate OCPP CSMS listener and application status", 7.0, 0.6)
    finished("Reload systemd daemon", 8.0, 0.8, handler=True)

    assert "TIMING HANDOFF PHASE [stop] 0.40s" in output
    assert "TIMING HANDOFF PHASE [storage] 0.50s" in output
    assert "TIMING HANDOFF PHASE [systemd] 1.10s" in output
    assert "TIMING HANDOFF PHASE [startup] 0.60s" in output
    assert "TIMING HANDOFF PHASE [health] 0.60s" in output
    assert "TIMING [ocpp_csms : Reload systemd daemon] 0.80s" in output


def test_handoff_phases_ignore_skipped_stops_and_reset_between_attempts(monkeypatch):
    lines = []

    class StubBase:
        def __init__(self):
            self._display = SimpleNamespace(display=lines.append)

    ansible = ModuleType("ansible")
    plugins = ModuleType("ansible.plugins")
    callback = ModuleType("ansible.plugins.callback")
    callback.CallbackBase = StubBase
    monkeypatch.setitem(sys.modules, "ansible", ansible)
    monkeypatch.setitem(sys.modules, "ansible.plugins", plugins)
    monkeypatch.setitem(sys.modules, "ansible.plugins.callback", callback)
    instance = runpy.run_path(str(CALLBACK))["CallbackModule"]()
    clock = [0.0]
    monkeypatch.setattr(time, "monotonic", lambda: clock[0])

    def step(name, skipped=False):
        task = SimpleNamespace(_uuid=f"{name}:{len(lines)}", get_name=lambda: "ocpp_csms : " + name)
        instance.v2_playbook_on_task_start(task, False)
        clock[0] += 0.1
        instance.v2_runner_on_ok(SimpleNamespace(_task=task, _result={"skipped": skipped}))

    step("Stop existing OCPP CSMS service", skipped=True)
    step("Verify candidate OCPP CSMS listener and application status")
    assert not any("PHASE [stop]" in line for line in lines)
    step("Stop existing OCPP CSMS service")
    step("Verify candidate OCPP CSMS listener and application status")
    assert sum("PHASE [stop]" in line for line in lines) == 1


def test_failed_and_rescued_tasks_survive_without_arguments(monkeypatch):
    import json

    lines = []
    callback = ModuleType("ansible.plugins.callback")
    callback.CallbackBase = object
    monkeypatch.setitem(sys.modules, "ansible.plugins.callback", callback)
    plugin = runpy.run_path(str(CALLBACK))["CallbackModule"]()
    plugin._display = SimpleNamespace(display=lines.append)
    for name, source, fail in [
        ("Preflight all appliance runtime packages before CSMS cutover", "install", False),
        ("Build OCPP CSMS application wheel", "release_build", False),
        ("Verify selected storage as systemd service user", "cutover", True),
        ("Restart previous managed service after pre-activation failure", "cutover", False),
        ("Remove unused pending systemd unit", "cutover", False),
    ]:
        task = SimpleNamespace(_uuid=name, get_name=lambda: name, get_path=lambda: source + ".yml:4")
        plugin.v2_playbook_on_task_start(task, False)
        result = SimpleNamespace(_task=task, _result={"failed": fail, "stdout": "PRIVATE"})
        (plugin.v2_runner_on_failed if fail else plugin.v2_runner_on_ok)(result)
    plugin.v2_playbook_on_stats(None)
    phases = json.loads(lines[-1].removeprefix("OCPP_PHASES "))
    assert set(phases) == {"apt", "wheel_release", "handoff", "recovery", "cleanup"}
    assert phases["handoff"]["failed"] == phases["recovery"]["ok"] == 1
    assert all(data["elapsed_us"] >= 0 for data in phases.values())
    assert "PRIVATE" not in str(lines)


def test_summary_separates_verified_interval_from_handoff_task_sum(capsys):
    summarize = runpy.run_path(str(Path(__file__).with_name("phase_receipt.py")))["summarize"]
    records = [
        {"status": 0, "variant": "after", "label": label,
         "total": {"elapsed_ms": 8000, "handoff_ms": verified},
         "plays": [{"handoff": {"elapsed_us": 4000000}}]}
        for label, verified in [("upgrade", 2000), ("unchanged", None)]
    ]
    summarize(records)
    lines = capsys.readouterr().out.splitlines()
    assert "after upgrade handoff_ms 1 2000 2000 2000" in lines
    assert "after upgrade task_handoff_ms 1 4000.0 4000.0 4000.0" in lines
    assert not any("unchanged handoff_ms" in line for line in lines)


def test_configuration_source_breakdown_is_bounded_and_reconciles(monkeypatch, capsys):
    import json
    callback = ModuleType("ansible.plugins.callback")
    callback.CallbackBase = object
    monkeypatch.setitem(sys.modules, "ansible.plugins.callback", callback)
    plugin = runpy.run_path(str(CALLBACK))["CallbackModule"]()
    output = []
    plugin._display = SimpleNamespace(display=output.append)
    clock = [0.0]
    monkeypatch.setattr(time, "monotonic", lambda: clock[0])
    for path in ["ocpp_diagnostics_receiver/tasks/main.yml:49"] * 2 + [
        "ocpp_diagnostics_receiver/tasks/verify.yml:2", "secret.yml:1",
        "ocpp_diagnostics_receiver/tasks/main.yml:secret",
    ]:
        task = SimpleNamespace(_uuid=path, get_name=lambda: "PRIVATE",
                               get_path=lambda: "/private/" + path)
        plugin.v2_playbook_on_task_start(task, False)
        clock[0] += 0.125
        plugin.v2_runner_on_ok(SimpleNamespace(_task=task, _result={}))
    plugin.v2_playbook_on_stats(None)
    receipt = output[-1]
    assert all(key not in receipt for key in ("PRIVATE", "/private/", "secret"))
    phases = json.loads(receipt.removeprefix("OCPP_PHASES "))
    config = phases["configuration"]
    assert config["by_source_us"] == {"receiver:49": 250000, "socket:2": 125000, "other": 250000}
    assert sum(config["by_source_us"].values()) == config["elapsed_us"]
    summarize = runpy.run_path(str(Path(__file__).with_name("phase_receipt.py")))["summarize"]
    summarize([{"status": 0, "variant": "after", "label": "upgrade",
                "total": {"elapsed_ms": 800, "handoff_ms": None}, "plays": [phases]}])
    assert "after upgrade config_receiver_ms 1 250.0 250.0 250.0" in capsys.readouterr().out


def test_benchmark_pairs_preserve_complete_before_after_samples(capsys):
    import copy
    import pytest

    module = runpy.run_path(str(Path(__file__).with_name("phase_receipt.py")))
    labels = module["BENCHMARK_LABELS"]
    validate = module["validate_benchmark_pairs"]
    summarize = module["summarize"]

    def rows(pair, variants):
        return [
            {
                "variant": variant, "trial": pair, "label": label,
                "baseline": "a" * 40, "status": 0,
                "plays": [{"configuration": {"elapsed_us": 1000}}],
                "total": {
                    "exit_code": 0, "elapsed_ms": 8000,
                    "handoff_ms": 2000 if label in {
                        "clean-install", "same-schema-activation", "schema-advance",
                    } else None,
                },
            }
            for variant in variants for label in labels
        ]

    pairs = {"1": rows("1", ("before", "after"))}
    for r in pairs["1"]:
        if r["variant"] == "after":
            handoff = r["label"] in {"same-schema-activation", "schema-advance"}
            r["total"].update(schema="ansibler/timing/v1",
                              critical_status="verified" if handoff else "not_applicable",
                              handoff_ms=2000 if handoff else None)
    records = validate(pairs)
    assert len(records) == 10
    summarize(records)
    summary = capsys.readouterr().out
    assert "before clean-install elapsed_ms 1 8000 8000 8000" in summary
    assert "after schema-advance handoff_ms 1 2000 2000 2000" in summary

    for corrupt in ("missing", "duplicate", "misordered", "wrong-pair", "failed", "baseline", "handoff"):
        broken = copy.deepcopy(pairs)
        if corrupt == "missing":
            broken["1"].pop()
        elif corrupt == "duplicate":
            broken["1"].append(broken["1"][0])
        elif corrupt == "misordered":
            broken["1"].reverse()
        elif corrupt == "wrong-pair":
            broken["1"][0]["trial"] = "2"
        elif corrupt == "failed":
            broken["1"][0]["status"] = 1
        elif corrupt == "baseline":
            broken["1"][1]["baseline"] = "b" * 40
        else:
            broken["1"][0]["total"]["handoff_ms"] = None
        with pytest.raises(ValueError, match="benchmark"):
            validate(broken)
