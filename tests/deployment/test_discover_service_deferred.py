"""A deferred commissioning attempt leaves durable state untouched."""
from unittest.mock import patch

import pytest

from ocpp_discover import commission, service


@pytest.mark.parametrize("reason", sorted(service._DEFERRED_REASONS) + ["unexpected_error"])
def test_direct_commission_only_defers_known_errors(tmp_path, reason):
    with patch.object(commission.lifecycle, "restore_addresses"), \
         patch.object(commission.routed_http_policy, "load_policy"), \
         patch.object(commission.routed_http_runtime, "authorize_routed_http"), \
         patch.object(service, "_wait_then_discover", side_effect=RuntimeError(reason)) as attempt, \
         patch.object(service.handoff, "_promote_persistent_adaptation") as promote:
        kwargs = dict(data_dir=tmp_path, runtime_dir=tmp_path / "run", persistent_dir=tmp_path / "state",
                      interface="ocpp-test0", listen_port=9000, direct_pair=("10.1.2.3", "10.1.2.4"))
        if reason == "unexpected_error":
            with pytest.raises(RuntimeError, match=reason):
                commission.commission(**kwargs)
        else:
            assert commission.commission(**kwargs) == {"status": "deferred", "reason": reason, "chargers": []}
        attempt.assert_called_once()
        promote.assert_not_called()
