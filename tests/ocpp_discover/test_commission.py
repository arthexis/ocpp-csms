"""On-demand commissioning never falls into the resident observation loop."""
from types import SimpleNamespace

import pytest

from ocpp_discover import __main__, commission, handoff, lifecycle, operator
from tests.ocpp_discover.helpers import make_receipt


@pytest.fixture
def profile(tmp_path, monkeypatch):
    data = dict(data_dir=tmp_path / "data", runtime_dir=tmp_path / "runtime",
                persistent_dir=tmp_path / "persistent", interface="ocpp-test0",
                listen_port=9100)
    monkeypatch.setattr(lifecycle, "restore_addresses", lambda **kw: pytest.fail("unexpected boot repair"))
    monkeypatch.setattr(lifecycle, "check_on_demand", lambda **kw: None)
    monkeypatch.setattr(commission.routed_http_policy, "load_policy", lambda **kw: object())
    monkeypatch.setattr(commission.routed_http_runtime, "authorize_routed_http", lambda *a: None)
    return data


def test_wired_commission_runs_exactly_one_cycle(profile, monkeypatch):
    seen = []
    monkeypatch.setattr(commission.service, "_run_wired_service",
                        lambda **kw: seen.append(kw) or {"status": "direct", "chargers": ["CP"]})
    assert commission.commission(**profile, wired_auto=True)["status"] == "direct"
    assert len(seen) == 1


def test_direct_commission_defers_without_resident_retry(profile, monkeypatch):
    seen = []
    def attempt(**kw):
        seen.append(kw)
        raise RuntimeError("direct_no_unambiguous_tcp_attempt")
    monkeypatch.setattr(commission.service, "commission_direct", attempt)
    assert commission.commission(**profile, direct_pair=("10.1.2.3", "10.1.2.4")) == {
        "status": "deferred", "reason": "direct_no_unambiguous_tcp_attempt", "chargers": [],
    }
    assert len(seen) == 1


def test_quiet_generic_capture_is_bounded_and_nonmutating(profile, monkeypatch):
    seen = []
    monkeypatch.setattr(commission.capture, "_bounded_tcpdump",
                        lambda argv, duration: seen.append((argv, duration)) or "")
    monkeypatch.setattr(commission.provisional, "local_syn_candidate", lambda *a, **kw: None)
    assert commission.commission(**profile)["status"] == "deferred"
    assert len(seen) == 1 and seen[0][1] == 15
    assert not handoff.discovered_path(profile["persistent_dir"]).exists()


@pytest.mark.parametrize("duration", [0, 31, float("nan"), float("inf")])
def test_invalid_window_fails_before_capture(profile, duration):
    with pytest.raises(ValueError, match="invalid_commission_window"):
        commission.commission(**profile, tcp_seconds=duration)


def test_existing_receipt_never_enters_infinite_passive_wait(profile, monkeypatch):
    receipt = make_receipt()
    profile["interface"], profile["listen_port"] = receipt.interface, receipt.listen_port
    handoff.persist_discovered(profile["persistent_dir"], receipt)
    monkeypatch.setattr(commission.diagnosis, "inspect_configuration",
                        lambda r: commission.diagnosis.Configuration(True, True))
    monkeypatch.setattr(commission.service, "_validate", lambda *a, **kw: ("CP7",))
    assert commission.commission(**profile)["status"] == "deferred"
    assert handoff.load_discovered(profile["persistent_dir"]) == receipt


def test_no_legacy_address_adoption(tmp_path):
    runtime = tmp_path / "run"
    runtime.mkdir()
    journal = runtime / "address.json"
    journal.write_text("legacy")
    with pytest.raises(RuntimeError, match="legacy_address_claim_requires_migration"):
        lifecycle.check_on_demand(persistent_dir=tmp_path / "state", runtime_dir=runtime)
    assert journal.read_text() == "legacy"


def test_restore_proven_address_journals_in_order(tmp_path, monkeypatch):
    monkeypatch.setattr(lifecycle, "check_on_demand", lambda **kw: None)
    persistent = tmp_path / "state"
    receipt = make_receipt()
    handoff.persist_discovered(persistent, receipt)
    lifecycle.duplicate_recovery.journal(persistent).touch()
    lifecycle.direct_alias.claim_path(persistent).touch()
    seen = []
    monkeypatch.setattr(lifecycle.duplicate_recovery, "reconcile",
                        lambda *a, **kw: seen.append(("duplicate", a, kw)))
    monkeypatch.setattr(lifecycle.direct_alias, "reconcile_claim",
                        lambda *a, **kw: seen.append(("alias", a, kw)))
    result = lifecycle.restore_addresses(
        persistent_dir=persistent, runtime_dir=tmp_path, data_dir=tmp_path,
        interface=receipt.interface, direct_pair=("10.1.2.3", "10.1.2.4"),
        duplicate_pair=("10.1.2.3/24", "10.1.2.5/24"),
    )
    assert result == {"status": "restored", "alias": True, "duplicate": True}
    assert [row[0] for row in seen] == ["duplicate", "alias"]
    assert all(row[1][1] == receipt for row in seen)


def test_status_distinguishes_intentionally_inactive_tool(tmp_path, monkeypatch):
    state = {"is-active": "inactive", "is-enabled": "static", "type": "oneshot"}
    monkeypatch.setattr(operator, "_systemctl_state", lambda service, action: state[action])
    report = operator.status_report(persistent_dir=tmp_path)
    assert report["lifecycle"] == "on_demand"
    assert report["intentional_inactivity"] is True
    assert report["resident_expected"] is False


def test_operator_command_refuses_resident_unit(monkeypatch):
    monkeypatch.setattr(commission.discover, "require_root", lambda: None)
    seen = []
    monkeypatch.setattr(commission.subprocess, "run",
                        lambda argv, **kw: seen.append(argv) or SimpleNamespace(stdout="simple\n"))
    assert __main__.main(["commission"]) == 1
    assert len(seen) == 1

def test_migration_rejects_journal_outside_installed_profile(tmp_path, monkeypatch):
    persistent = tmp_path / "state"
    r = make_receipt()
    handoff.persist_discovered(persistent, r)
    lifecycle.direct_alias.claim_path(persistent).touch()
    monkeypatch.setattr(lifecycle.direct_alias, "_read", lambda path: SimpleNamespace(
        interface="other0", peer=r.source_ip, target=r.destination_ips[0],
    ))
    with pytest.raises(RuntimeError, match="direct_claim_scope_changed"):
        lifecycle.check_on_demand(
            persistent_dir=persistent, runtime_dir=tmp_path, interface=r.interface,
            direct_pair=(r.source_ip, r.destination_ips[0]),
        )
    assert handoff.load_discovered(persistent) == r


@pytest.mark.parametrize("status, expected", [("0", 0), ("3", 3), ("1", 1), ("", 1)])
def test_operator_preserves_deferred_outcome_on_successful_systemd_start(monkeypatch, status, expected):
    monkeypatch.setattr(commission.discover, "require_root", lambda: None)
    seen = []
    def systemctl(argv, **kwargs):
        seen.append(argv)
        if "Type" in argv:
            return SimpleNamespace(stdout="oneshot\n")
        if "start" in argv:
            return SimpleNamespace(returncode=0)
        assert "ExecMainStatus" in argv
        return SimpleNamespace(stdout=status + "\n")
    monkeypatch.setattr(commission.subprocess, "run", systemctl)
    assert __main__.main(["commission"]) == expected
    assert [argv[1] for argv in seen] == ["show", "start", "show"]


@pytest.mark.parametrize("wrong_field", ["interface", "listen_port"])
def test_migration_rejects_receipt_outside_installed_scope(tmp_path, wrong_field):
    persistent = tmp_path / "state"
    receipt = make_receipt()
    handoff.persist_discovered(persistent, receipt)
    scope = {"interface": receipt.interface, "listen_port": receipt.listen_port}
    scope[wrong_field] = "other0" if wrong_field == "interface" else receipt.listen_port + 1
    with pytest.raises(RuntimeError, match="commission_receipt_outside_scope"):
        lifecycle.check_on_demand(
            persistent_dir=persistent, runtime_dir=tmp_path, **scope,
        )
    assert handoff.load_discovered(persistent) == receipt
