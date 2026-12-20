"""Exercise the actual controller schema extractor and live-authority wiring."""
import subprocess
import sys
import textwrap

import pytest

from tests.support import REPO_ROOT


PREFLIGHT = REPO_ROOT / "ansible/roles/ocpp_csms/tasks/preflight.yml"


def _candidate_script():
    return textwrap.dedent(PREFLIGHT.read_text().split("      - |\n", 1)[1]
                           .split("\n      - ", 1)[0])


@pytest.mark.parametrize("version", [8, 9, 12])
def test_candidate_schema_extracted_without_importing_application(tmp_path, version):
    schema = tmp_path / "schema.py"
    schema.write_text(f"import not_installed\nCURRENT_SCHEMA_VERSION = {version}\n")
    result = subprocess.run([sys.executable, "-I", "-c", _candidate_script(), str(schema)],
                            capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == str(version)


@pytest.mark.parametrize("source", [
    "OTHER_VERSION = 8", "CURRENT_SCHEMA_VERSION = True",
    "CURRENT_SCHEMA_VERSION = 0", "CURRENT_SCHEMA_VERSION = '8'",
    "CURRENT_SCHEMA_VERSION = 8\nCURRENT_SCHEMA_VERSION = 9",
])
def test_invalid_or_ambiguous_candidate_schema_rejected(tmp_path, source):
    schema = tmp_path / "schema.py"
    schema.write_text(source)
    result = subprocess.run([sys.executable, "-I", "-c", _candidate_script(), str(schema)],
                            capture_output=True, text=True)
    assert result.returncode != 0
    assert "invalid candidate schema declaration" in result.stderr


def test_preflight_reuses_live_storage_authority_before_packages():
    text = PREFLIGHT.read_text()
    assert "delegate_to: localhost" in text
    assert "/src/ocpp_csms/active_storage.py" in text
    assert "{{ ocpp_csms_service_name }}" in text
    assert "{{ ocpp_csms_data_dir }}" in text
    assert "is none" in text
    assert "systemctl" not in text
    assert text.index("Reject retired appliance development mode") < text.index(
        "Read candidate schema version from controller checkout"
    )
    assert text.index("Resolve live schema authority") < text.index(
        "Reject schema downgrade"
    )
