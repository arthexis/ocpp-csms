"""Check the CSMS declaration against the pinned Ansibler adapter offline."""
import json
import tempfile
import unittest
from pathlib import Path

from extensions.gway.plugins.modules.provider_register import Registry, encode
from ocpp_csms.mcp_manifest import read_registration


class ProviderModuleContract(unittest.TestCase):
    def test_read_only_provider_uses_common_manifest_without_runtime_registration(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            revision = "a" * 40
            release = root / "releases" / revision[:12]
            executable = release / "venv/bin/ocpp-csms-mcp"
            executable.parent.mkdir(parents=True)
            executable.write_bytes(b"inert fixture, not executable code")
            executable.chmod(0o755)
            (root / "current").symlink_to(release)
            data = root / "data/schemas/1"
            data.mkdir(parents=True)
            declaration = read_registration(str(executable), revision, str(data))
            payload = encode(declaration, "ocpp")
            self.assertEqual(json.loads(payload), declaration)
            self.assertEqual(len(declaration["tools"]), 5)
            self.assertTrue(all(t["annotations"]["readOnlyHint"] for t in declaration["tools"]))
            # The newly merged adapter must not turn a declaration into a
            # runtime registration or exercise a device in check mode.
            fixture = root / "declarations.sqlite"
            fixture.touch()
            before = fixture.read_bytes()
            result = Registry(dict(
                backend="declaration_fixture", ledger=str(fixture), source_id="ocpp",
                state="present", generation=None, manifest=declaration,
            )).run(True)
            self.assertEqual(result, dict(changed=False, state="unchecked", runtime_registered=False))
            self.assertEqual(fixture.read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
