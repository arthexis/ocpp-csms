from ocpp_discover import handoff, lifecycle
from ocpp_discover.redirect import RedirectReceipt, WebSocketRequest


def receipt():
    return RedirectReceipt(interface="enp2s0", listen_port=9100, source_ip="172.16.5.40", destination_ips=["172.16.5.1"], requests=[WebSocketRequest("172.16.5.1", "172.16.5.1:8080", "/ocpp/CP7")], captured_at="2026-10-05T00:00:00+00:00", destination_port=8080)


def test_prepare_reports_absent_without_creating_state(tmp_path, monkeypatch):
    persistent = tmp_path / "persistent"
    monkeypatch.setattr(
        lifecycle.persistence,
        "prepare_nftables_integration",
        lambda: (False, False),
    )
    assert lifecycle.prepare_persistent_state_report(persistent_dir=persistent)["state"] == "absent"
    assert not persistent.exists()


def test_prepare_preserves_valid_discovered_receipt(tmp_path, monkeypatch):
    persistent = tmp_path / "persistent"
    handoff.persist_discovered(persistent, receipt())
    monkeypatch.setattr(
        lifecycle.persistence,
        "prepare_nftables_integration",
        lambda: (False, False),
    )
    assert lifecycle.prepare_persistent_state_report(persistent_dir=persistent)["state"] == "preserved"
    assert handoff.load_discovered(persistent) == receipt()


def test_prepare_report_exposes_static_integration_changes(tmp_path, monkeypatch):
    persistent = tmp_path / "persistent"
    monkeypatch.setattr(
        lifecycle.persistence,
        "prepare_nftables_integration",
        lambda: (True, False),
    )

    assert lifecycle.prepare_persistent_state_report(persistent_dir=persistent) == {
        "state": "absent",
        "created_ruleset": True,
        "changed_include": False,
        "changed": True,
    }


def test_prepare_report_is_unchanged_when_static_integration_is_converged(
    tmp_path, monkeypatch
):
    persistent = tmp_path / "persistent"
    monkeypatch.setattr(
        lifecycle.persistence,
        "prepare_nftables_integration",
        lambda: (False, False),
    )

    report = lifecycle.prepare_persistent_state_report(persistent_dir=persistent)
    assert report["state"] == "absent"
    assert report["changed"] is False


def test_remove_deletes_only_discovered_receipt_from_state_dir(tmp_path, monkeypatch):
    persistent = tmp_path / "persistent"
    handoff.persist_discovered(persistent, receipt())
    unrelated = persistent / "operator-note.txt"
    unrelated.write_text("keep\n")
    monkeypatch.setattr(lifecycle.persistence, "remove_ruleset", lambda **kwargs: False)
    monkeypatch.setattr(lifecycle.persistence, "remove_nftables_include", lambda **kwargs: False)
    removed = lifecycle.remove_persistent_state(persistent_dir=persistent)
    assert removed == (handoff.discovered_path(persistent),)
    assert unrelated.read_text() == "keep\n"


def test_remove_is_idempotent_when_discovered_receipt_is_absent(tmp_path, monkeypatch):
    monkeypatch.setattr(lifecycle.persistence, "remove_ruleset", lambda **kwargs: False)
    monkeypatch.setattr(lifecycle.persistence, "remove_nftables_include", lambda **kwargs: False)
    assert lifecycle.remove_persistent_state(persistent_dir=tmp_path / "persistent") == ()


def test_default_persistent_namespace_belongs_to_discover():
    assert str(lifecycle.DEFAULT_PERSISTENT_DIR) == "/var/lib/ocpp-discover"
    assert handoff.discovered_path() == lifecycle.DEFAULT_PERSISTENT_DIR / "discovered.json"
