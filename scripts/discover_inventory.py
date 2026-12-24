"""Read-only snapshot of the standard Discover installation, using only Python 3."""
import json
import subprocess
from pathlib import Path

POLICY = Path("/etc/ocpp-discover/lifecycle-mode")
COMMON = {
    "LoadState": "loaded", "Type": "oneshot", "Restart": "no",
    "ActiveState": "inactive", "NeedDaemonReload": "no", "Result": "success",
}
UNITS = {
    "ocpp-discover.service": "disabled",
    "ocpp-discover-restore.service": "enabled",
}


def recorded_policy():
    try:
        value = POLICY.read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        return "missing"
    except (OSError, UnicodeError):
        return "unreadable"
    return value if value in ("resident", "on_demand") else "invalid"


def snapshot(unit, expected):
    try:
        result = subprocess.run(
            ["systemctl", "show", "--all", "--no-pager", "--property=" + ",".join(expected), unit],
            capture_output=True, text=True, check=True, timeout=5,
        )
    except (OSError, subprocess.SubprocessError, UnicodeError):
        return {}
    fields = {}
    for line in result.stdout.splitlines():
        key, _, value = line.partition("=")
        if key in expected:
            fields[key] = value
    return fields


def inventory():
    policy = recorded_policy()
    gaps = [] if policy == "on_demand" else ["policy"]
    units = {}
    for unit, enabled in UNITS.items():
        expected = dict(COMMON, UnitFileState=enabled,
                        FragmentPath="/etc/systemd/system/" + unit, DropInPaths="")
        observed = snapshot(unit, expected)
        units[unit] = observed
        if not observed:
            gaps.append(f"{unit}/unavailable")
            continue
        gaps.extend(f"{unit}/{key}" for key, value in expected.items()
                    if observed.get(key) != value)
    return {"policy": policy, "units": units, "review": gaps}


if __name__ == "__main__":
    report = inventory()
    print(json.dumps(report, sort_keys=True))
    raise SystemExit(1 if report["review"] else 0)
