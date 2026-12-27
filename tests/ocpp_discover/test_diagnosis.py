from functools import partial

from ocpp_discover import diagnosis, persistence
from tests.ocpp_discover.helpers import make_receipt


receipt = partial(make_receipt, interface="enp7s0", captured_at="test")


def test_inspection_reports_persistent_and_live_configuration(tmp_path, monkeypatch):
    expected = receipt()
    ruleset = tmp_path / "nftables.conf"
    ruleset.write_text(persistence.render_persistent_ruleset(expected))
    monkeypatch.setattr(diagnosis.redirect, "table_exists", lambda: True)
    assert diagnosis.inspect_configuration(expected, ruleset_path=ruleset) == (True, True)


def test_inspection_reports_configuration_mismatch_without_mutation(tmp_path, monkeypatch):
    ruleset = tmp_path / "nftables.conf"
    ruleset.write_text("# different\n")
    monkeypatch.setattr(diagnosis.redirect, "table_exists", lambda: False)
    assert diagnosis.inspect_configuration(receipt(), ruleset_path=ruleset) == (False, False)
