import pytest

from ocpp_discover import recovery


def observe(root, monkeypatch, expected=False, live=lambda:False):
    monkeypatch.setattr(recovery.persistence,"DEFAULT_RULESET_PATH",root/"etc/ocpp-discover/nftables.conf")
    return recovery.inspect_recovery(persistent_dir=root/"var/lib/ocpp-discover",
        runtime_dir=root/"run/ocpp-discover",receipt_expected=expected,live_table=live)


def test_empty_is_not_history(tmp_path,monkeypatch):
    assert observe(tmp_path,monkeypatch,None)=="absence-unconfirmed"
    assert observe(tmp_path,monkeypatch)=="unconfigured"
    with pytest.raises(ValueError,match="required_discover_receipt_missing"):
        observe(tmp_path,monkeypatch,True)
    assert recovery.verify_unconfigured_copy(tmp_path)
    assert list(tmp_path.iterdir())==[]


@pytest.mark.parametrize("file",[
    "run/ocpp-discover/redirect.json","run/ocpp-discover/handoff-endpoint.json",
    "var/lib/ocpp-discover/direct-target.json","var/lib/ocpp-discover/duplicate-ip-recovery.json",
    "var/lib/ocpp-discover/discovered.json","run/ocpp-discover/address.json","etc/ocpp-discover/nftables.conf"])
def test_contradiction(tmp_path,monkeypatch,file):
    path = tmp_path/file
    path.parent.mkdir(parents=True)
    path.write_bytes(b"existing")
    with pytest.raises(ValueError):
        observe(tmp_path,monkeypatch)
    with pytest.raises(ValueError):
        recovery.verify_unconfigured_copy(tmp_path)
    assert path.read_bytes()==b"existing"


def test_ruleset_and_uncertainty(tmp_path,monkeypatch):
    path = tmp_path/"etc/ocpp-discover/nftables.conf"
    path.parent.mkdir(parents=True)
    path.write_text(recovery.persistence.EMPTY_RULESET)
    assert observe(tmp_path,monkeypatch)=="unconfigured"
    assert recovery.verify_unconfigured_copy(tmp_path)
    for live in (True,None):
        with pytest.raises(ValueError):
            observe(tmp_path,monkeypatch,live=lambda:live)
    def drift():
        path.write_bytes(b"changed")
        return False
    with pytest.raises(ValueError,match="state_changed"):
        observe(tmp_path,monkeypatch,live=drift)


def test_broken_link_not_absent(tmp_path,monkeypatch):
    path = tmp_path/"var/lib/ocpp-discover/discovered.json"
    path.parent.mkdir(parents=True)
    path.symlink_to(tmp_path/"missing")
    with pytest.raises(ValueError):
        observe(tmp_path,monkeypatch)
