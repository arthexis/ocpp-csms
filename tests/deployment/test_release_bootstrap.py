"""Run the release task programs with disposable paths and no package index."""
import subprocess
import sys

import pytest

from tests.ansible_contract import argv, one_task, read_yaml
from tests.support import REPO_ROOT


TASKS = read_yaml(REPO_ROOT / "ansible/roles/ocpp_csms/tasks/release_build.yml")
LAYOUT = argv(one_task(TASKS, lambda t: "{{ ocpp_csms_release_dir }}" in argv(t)))
BUILD = argv(one_task(TASKS, lambda t: t.get("register") == "ocpp_csms_wheel_build"))


def reserve(root, wheels):
    return subprocess.run([sys.executable, *LAYOUT[1:4], root, root / "venv", wheels],
                          text=True, capture_output=True, timeout=10)


def test_layout_rejects_redirected_children_and_competing_release(tmp_path):
    root = tmp_path / "release"
    assert reserve(root, tmp_path / "external").returncode != 0
    assert not root.exists()
    root.mkdir()
    sentinel = root / "preserve"
    sentinel.write_text("unchanged")
    assert reserve(root, root / "wheels").returncode != 0
    assert sentinel.read_text() == "unchanged"
    assert list(root.iterdir()) == [sentinel]
    link = tmp_path / "redirect"
    link.symlink_to(root)
    assert reserve(link, link / "wheels").returncode != 0
    assert list(root.iterdir()) == [sentinel]


# Substitute just the backend and the child process inside an isolated interpreter.
# The production probe still validates actual directory entries and propagates rc.
STUB = """
from pathlib import Path
from types import SimpleNamespace
import subprocess
import sys
mode = sys.argv.pop(1)
backend = None if mode == "backend" else lambda: None
sys.modules["setuptools"] = SimpleNamespace(build_meta=SimpleNamespace(build_wheel=backend))

def run(args, stdout):
    assert args[:8] == [sys.executable, "-I", "-m", "pip", "wheel", "--no-deps",
                        "--no-build-isolation", "--wheel-dir"]
    assert stdout is sys.stderr
    directory = Path(args[-2])
    if mode == "replace":
        directory.rename(directory.with_suffix(".old"))
        directory.mkdir()
    wheel = directory / "ocpp_csms-0.1-py3-none-any.whl"
    if mode == "link":
        target = Path(args[-1]) / "external.whl"
        target.touch()
        wheel.symlink_to(target)
    elif mode == "wrong":
        (directory / "foreign.whl").touch()
    elif mode != "missing":
        wheel.touch()
    if mode == "multiple":
        (directory / "ocpp_csms-other.whl").touch()
    return SimpleNamespace(returncode=17 if mode == "failure" else 0)

subprocess.run = run
"""


@pytest.mark.parametrize("mode", [
    "ok", "backend", "link", "wrong", "missing", "multiple", "failure", "replace", "stale",
])
def test_build_only_returns_one_fresh_regular_wheel(tmp_path, mode):
    output = tmp_path / "wheels"
    output.mkdir()
    if mode == "stale":
        (output / "old.whl").touch()
    result = subprocess.run([sys.executable, "-I", "-c", STUB + BUILD[3], mode,
                             *BUILD[4:-2], output, tmp_path],
                            text=True, capture_output=True, timeout=10)
    if mode == "ok":
        assert result.returncode == 0, result.stderr
        assert result.stdout.strip() == "ocpp_csms-0.1-py3-none-any.whl"
    else:
        assert result.returncode != 0
        assert not result.stdout
        if mode == "failure":
            assert result.returncode == 17
        if mode in {"stale", "backend"}:
            assert not list(output.glob("ocpp_csms-*"))
