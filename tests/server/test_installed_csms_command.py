"""Exercise the packaged console script against an isolated control endpoint."""
import asyncio
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from ocpp_csms.control import ControlServer


COMMAND = Path(sys.prefix) / "bin" / "ocpp-csms"


class _InstalledCommandSession:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []

    async def reset(self, reset_type="Soft"):
        self.calls.append(("reset", reset_type))
        return SimpleNamespace(status="Accepted")


class _InstalledCommandRegistry:
    def __init__(self, session: _InstalledCommandSession) -> None:
        self._session = session

    def session(self, charge_point_id):
        return self._session if charge_point_id == "charger-a" else None

    def connected_chargers(self):
        return ["charger-a"]

    def physical_connector_ids(self, charge_point_id):
        return []

    def active_transaction_ids(self, charge_point_id):
        return []

    def record_control_event(self, event, *, charger_id, details=None):
        return None


def test_installed_command_is_executable():
    assert COMMAND.is_file()
    assert os.access(COMMAND, os.X_OK)
    result = subprocess.run(
        [str(COMMAND), "--help"], capture_output=True, text=True, check=False,
    )
    assert result.returncode == 0, result.stderr


def test_installed_command_rejects_invalid_subcommand(tmp_path):
    result = subprocess.run(
        [str(COMMAND), "--data-dir", str(tmp_path), "not-a-csms-command"],
        cwd=tmp_path, capture_output=True, text=True, check=False,
    )
    assert result.returncode == 2


@pytest.mark.asyncio
async def test_installed_command_reaches_connected_charger_control_session(tmp_path):
    session = _InstalledCommandSession()
    async with ControlServer(_InstalledCommandRegistry(session), tmp_path / "control.sock"):
        process = await asyncio.create_subprocess_exec(
            str(COMMAND),
            "--data-dir",
            str(tmp_path),
            "reset",
            "--cp", "charger-a",
            cwd=str(tmp_path),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, stderr = await process.communicate()

    assert process.returncode == 0, stderr.decode()
    assert stdout.decode().strip() == "Accepted"
    assert session.calls == [("reset", "Soft")]
