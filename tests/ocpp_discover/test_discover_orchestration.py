import json
from types import SimpleNamespace

import pytest

from ocpp_discover import __main__, discover
from ocpp_discover.redirect import RedirectReceipt, WebSocketRequest
from ocpp_csms.evidence.store import EventStore
from ocpp_csms.runtime import write_pid


def receipt(destination="203.0.113.10"):
    return RedirectReceipt(
        interface="eth0",
        listen_port=9000,
        source_ip="192.168.129.182",
        destination_ips=[destination],
        requests=[WebSocketRequest(destination, "cloud.example", "/ocpp/CP1")],
        captured_at="discovered",
        destination_port=8888,
    )


def prepare_base(monkeypatch, *, waits=(None,), redirect_tables=(False,)):
    wait_results = iter(waits)
    table_results = iter(redirect_tables)
    monkeypatch.setattr(discover.os, "geteuid", lambda: 0)
    monkeypatch.setattr(discover, "wait_for_charger", lambda *args: next(wait_results))
    monkeypatch.setattr(discover.redirect_tools, "table_exists", lambda: next(table_results))


def test_connected_chargers_uses_live_status(monkeypatch):
    monkeypatch.setattr(
        discover,
        "appliance_status",
        lambda data_dir: {"chargers": [SimpleNamespace(charger_id="A", connected=False), SimpleNamespace(charger_id="B", connected=True)]},
    )
    assert discover.connected_chargers("/data") == ["B"]


def test_connected_chargers_ignore_previous_process_history(tmp_path):
    events = EventStore(tmp_path)
    events.record_runtime("charger_connected", charger_id="CP1")
    events.record_runtime("server_started")
    write_pid(tmp_path)

    assert discover.connected_chargers(tmp_path) == []

    events.record_runtime("charger_connected", charger_id="CP1")

    assert discover.connected_chargers(tmp_path) == ["CP1"]


def test_run_exits_during_grace_without_network_tools(tmp_path, monkeypatch):
    monkeypatch.setattr(discover.os, "geteuid", lambda: 0)
    monkeypatch.setattr(discover, "wait_for_charger", lambda *args: "CP1")
    monkeypatch.setattr(discover, "discover_existing_endpoint", lambda **kwargs: pytest.fail("TCP discovery must not run"))
    monkeypatch.setattr(discover, "discover", lambda **kwargs: pytest.fail("ARP discovery must not run"))
    monkeypatch.setattr(discover.redirect_tools, "table_exists", lambda: pytest.fail("nft must not run"))
    monkeypatch.setattr(discover.redirect_tools, "apply_redirect", lambda *args: pytest.fail("redirect mutation must not run"))

    result = discover.run_discovery(data_dir="/data", state_dir=tmp_path, grace_seconds=0)

    assert result.status == "already_connected"
    assert result.charger_id == "CP1"
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("observed", [False, True])
@pytest.mark.parametrize("flags", [[], ["--passive-diagnostic-only"], ["--existing-endpoint-only"]])
def test_run_is_passive_even_without_explicit_flags(tmp_path, monkeypatch, capsys, observed, flags):
    prepare_base(monkeypatch)
    captures = []

    def capture(**kwargs):
        captures.append(kwargs)
        return receipt("10.42.0.1") if observed else None

    def forbidden(*args, **kwargs):
        pytest.fail("unexpected ARP, address or redirect mutation")

    monkeypatch.setattr(discover, "discover_existing_endpoint", capture)
    monkeypatch.setattr(discover, "discover", forbidden)
    monkeypatch.setattr(discover, "_run_ip", forbidden)
    monkeypatch.setattr(discover.redirect_tools, "apply_redirect", forbidden)
    result = __main__.main(["run", "--data-dir", "/data", "--state-dir", str(tmp_path), *flags])
    assert result == (0 if observed else 1)
    output = capsys.readouterr().out
    if observed:
        assert json.loads(output)["status"] == "existing_endpoint_observed"
    else:
        assert "no_existing_endpoint_websocket_upgrade" in output
    assert len(captures) == 1
    assert not list(tmp_path.iterdir())


def test_force_passive_capture_bypasses_current_connection_grace(tmp_path, monkeypatch):
    existing = receipt("10.42.0.1")
    monkeypatch.setattr(discover.os, "geteuid", lambda: 0)
    monkeypatch.setattr(discover, "wait_for_charger", lambda *args: pytest.fail("grace check must not run"))
    monkeypatch.setattr(discover.redirect_tools, "table_exists", lambda: False)
    monkeypatch.setattr(discover, "discover_existing_endpoint", lambda **kwargs: existing)

    result = discover.run_discovery(
        data_dir="/data",
        state_dir=tmp_path,
        force_passive_capture=True,
    )

    assert result.status == "existing_endpoint_observed"
    assert not list(tmp_path.iterdir())


def test_stale_state_is_refused_before_new_attempt(tmp_path, monkeypatch):
    monkeypatch.setattr(discover.os, "geteuid", lambda: 0)
    (tmp_path / "address.json").write_text("{}")
    with pytest.raises(RuntimeError, match="discovery_state_exists"):
        discover.run_discovery(data_dir="/data", state_dir=tmp_path, grace_seconds=0)


def test_existing_redirect_table_is_refused_after_grace(tmp_path, monkeypatch):
    monkeypatch.setattr(discover.os, "geteuid", lambda: 0)
    monkeypatch.setattr(discover, "wait_for_charger", lambda *args: None)
    monkeypatch.setattr(discover.redirect_tools, "table_exists", lambda: True)
    with pytest.raises(RuntimeError, match="redirect_table_exists"):
        discover.run_discovery(data_dir="/data", state_dir=tmp_path, grace_seconds=0)


def test_cleanup_removes_only_owned_discovery_state(tmp_path, monkeypatch):
    (tmp_path / "address.json").write_text('{"interface":"eth0","address":"192.168.129.1"}')
    (tmp_path / "redirect.json").write_text(json.dumps(receipt().to_json()))
    (tmp_path / "discovery.json").write_text('{"phase":"connected"}')
    calls = []
    monkeypatch.setattr(discover.os, "geteuid", lambda: 0)
    monkeypatch.setattr(discover.redirect_tools, "table_exists", lambda: True)
    monkeypatch.setattr(discover.redirect_tools, "remove_redirect", lambda state_dir: calls.append("redirect") or (tmp_path / "redirect.json").unlink())
    monkeypatch.setattr(discover, "cleanup_address", lambda state_dir: calls.append("address") or (tmp_path / "address.json").unlink())

    discover.cleanup_discovery(tmp_path)

    assert calls == ["redirect", "address"]
    assert not (tmp_path / "discovery.json").exists()
