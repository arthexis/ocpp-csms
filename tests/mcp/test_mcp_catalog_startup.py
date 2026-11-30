"""The static MCP catalog must not initialize the live OCPP stack."""
import json
import subprocess
import sys


def test_catalog_does_not_import_live_control_stack():
    script = """
import json, sys
from ocpp_csms.mcp_provider import tools
readonly = tools()
execute = tools(enable_execute=True)
assert len(readonly) == 5
assert len(execute) > len(readonly)
assert all(t['annotations']['readOnlyHint'] for t in readonly)
assert not any(t['annotations']['readOnlyHint'] for t in execute[len(readonly):])
assert 'ocpp_csms.control' not in sys.modules
assert 'ocpp_csms.session' not in sys.modules
assert 'ocpp.v16' not in sys.modules
print(json.dumps([len(readonly), len(execute)]))
"""
    result = subprocess.run([sys.executable, "-c", script], capture_output=True,
                            text=True, check=True, timeout=15)
    assert json.loads(result.stdout)[0] == 5
