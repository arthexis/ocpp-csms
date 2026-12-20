"""Run the real release ownership gate in disposable venvs without network."""
from pathlib import Path
import subprocess
import textwrap
import venv

import pytest

from tests.support import REPO_ROOT


def _probe():
    tasks = (REPO_ROOT / "ansible/roles/ocpp_csms/tasks/release_prepare.yml").read_text()
    task = tasks.split("- name: Verify immutable release owns its runtime and dependencies", 1)[1]
    return textwrap.dedent(task.split("      - |\n", 1)[1].split("\n      - ", 1)[0])


@pytest.fixture
def disposable_release(tmp_path):
    env = tmp_path / "release" / "venv"
    venv.create(env, with_pip=False)
    python = env / "bin/python"
    purelib = Path(subprocess.check_output(
        [str(python), "-I", "-c", "import sysconfig; print(sysconfig.get_path('purelib'))"],
        text=True).strip())
    for name in ("ocpp", "ocpp_csms", "websockets"):
        (purelib / name).mkdir()
        (purelib / name / "__init__.py").write_text("")
        dist = purelib / f"{name}-1.0.dist-info"
        dist.mkdir()
        (dist / "METADATA").write_text(
            f"Metadata-Version: 2.1\nName: {name}\nVersion: 1.0\n")

    def run():
        return subprocess.run([str(python), "-I", "-B", "-c", _probe(), str(env)],
                              text=True, capture_output=True, check=False, timeout=10)
    return purelib, run


def test_release_owned_modules_and_distributions_pass(disposable_release):
    _, run = disposable_release
    result = run()
    assert result.returncode == 0, result.stderr


def test_historical_dependency_link_is_not_reused(disposable_release, tmp_path):
    purelib, run = disposable_release
    (purelib / "ocpp_csms_dependencies.pth").write_text(str(tmp_path) + "\n")
    result = run()
    assert result.returncode != 0
    assert "legacy dependency indirection" in result.stderr


def test_unowned_search_path_is_rejected_even_without_external_imports(disposable_release, tmp_path):
    purelib, run = disposable_release
    outside = tmp_path / "outside"
    outside.mkdir()
    (purelib / "unowned.pth").write_text(str(outside) + "\n")
    result = run()
    assert result.returncode != 0
    assert "runtime search path outside immutable release" in result.stderr


def test_symlinked_runtime_module_is_rejected(disposable_release, tmp_path):
    purelib, run = disposable_release
    external = tmp_path / "outside"
    (purelib / "ocpp").rename(external)
    (purelib / "ocpp").symlink_to(external, target_is_directory=True)
    result = run()
    assert result.returncode != 0
    assert "runtime module outside immutable release" in result.stderr
