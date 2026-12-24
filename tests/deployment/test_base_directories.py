"""Exercise the batched target probe with disposable staging state."""
import subprocess
import sys

from tests.ansible_contract import read_yaml
from tests.support import REPO_ROOT


def test_recheck_missing_stale_substituted_and_converged_paths(tmp_path):
    tasks = read_yaml(REPO_ROOT / "ansible/roles/ocpp_csms/tasks/release_prepare.yml")
    probe, = [t for t in tasks if t.get("register") == "ocpp_csms_base_state"]
    paths = [tmp_path / name for name in ("prefix", "storage", "releases", "builds", "candidate")]

    def inspect():
        return subprocess.run([sys.executable, "-I", "-c", probe["vars"]["inspect_directories"],
                               *paths], capture_output=True, text=True)

    assert inspect().stdout.strip() == "reconcile"
    for path in paths:
        path.mkdir()
        path.chmod(0o755)
    assert inspect().stdout.strip() == "ready"
    paths[-1].chmod(0o700)
    assert inspect().stdout.strip() == "reconcile"
    assert paths[-1].stat().st_mode & 0o777 == 0o700
    paths[-1].rmdir()
    paths[-1].symlink_to(paths[0])
    assert inspect().returncode != 0
    paths[-1].unlink()
    paths[-1].write_text("preserve")
    assert inspect().returncode != 0
    assert paths[-1].read_text() == "preserve"
