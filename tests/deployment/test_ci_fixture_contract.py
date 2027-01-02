"""CI-only playbooks must never become supported production entrypoints."""
from tests.support import REPO_ROOT

FIXTURES = REPO_ROOT / "tests/deployment/fixtures"
PLAYBOOKS = REPO_ROOT / "ansible/playbooks"


def test_supported_playbooks_and_ci_fixtures_are_separate():
    names = {path.name for path in PLAYBOOKS.glob("*.yml")}
    assert {"install.yml", "expose.yml", "private-diagnostics.yml", "uninstall.yml",
            "charger-network.yml", "mcp-read-registration.yml"} <= names
    assert not any(name.startswith("ci-") for name in names)
    assert not list(FIXTURES.glob("ci-discover-*.yml"))
    assert not list((REPO_ROOT / "ansible/roles/ocpp_discover").rglob("*.yml"))
