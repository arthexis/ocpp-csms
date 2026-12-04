"""Central diagnostics never confuse charger acknowledgement with durable receipt."""
from __future__ import annotations

import logging
import time
from types import SimpleNamespace

import pytest

from ocpp_csms import central_diagnostics as central
from ocpp_csms.cli import build_parser
from ocpp_csms.cli import charger_diagnostics as cli
from ocpp_csms.diagnostic_secrets import DiagnosticCapabilityFilter
from ocpp_csms.session.commands import SessionCommands, MissingOCPPResponse

CAP = "a"*64
PATH = "/api/diagnostics/uploads/"+CAP+"/upload.bin"
ORIGIN = "https://collector.example"
CFG = ("site-a",None,ORIGIN)


@pytest.fixture
def simulated(monkeypatch):
    monkeypatch.setattr(central,"settings",lambda:CFG)
    monkeypatch.setattr(central,"_notifications",lambda *a:[])
    state = {"calls":[],"state":"pending","expires":time.time()+7000}
    def exchange(config,method,path,payload=None):
        assert config == CFG
        state["calls"].append((method,path,payload))
        if method == "POST":
            state["id"] = payload["request_id"]
            return {"schema":"ocpp-reports/diagnostic-request/v1","source_id":CFG[0],"cp":"CP1",
                    "request_id":state["id"],"expires_at":state["expires"],"maximum":central.MAXIMUM,
                    "upload_path":PATH}
        return {"schema":"ocpp-reports/diagnostic-status/v1","source_id":CFG[0],"cp":"CP1",
                "request_id":state["id"],"expires_at":state["expires"],"state":state["state"],
                "sha256":"b"*64,"bytes":35}
    monkeypatch.setattr(central,"exchange",exchange)
    return state


def test_local_default_and_explicit_mode():
    parser,_ = build_parser()
    for op in ("request","list","status","show"):
        assert parser.parse_args(["diagnose",op]).destination == "local"
        assert parser.parse_args(["diagnose",op,"--destination","collector"]).destination == "collector"


def test_reservation_receipt_and_no_capability_persistence(tmp_path,simulated,monkeypatch):
    record,url = central.prepare(tmp_path,"CP1")
    assert url == ORIGIN+PATH
    assert CAP not in (central.records(tmp_path)/(record["id"]+".json")).read_text()
    central.record_response(tmp_path,record["id"],{"file_name":url})
    monkeypatch.setattr(central,"_notifications",lambda *a:[{"at":"now","status":"Uploaded"}])
    current = central.get_request(tmp_path,record["id"])
    assert current["result"] == "charger_uploaded"
    assert current["files"] == []
    simulated["state"]="received"
    current = central.get_request(tmp_path,record["id"])
    assert current["result"] == "received"
    assert current["files"][0]["sha256"] == "b"*64
    assert CAP not in str(current)
    assert "synthetic-permanent-token" not in str(current)


def test_reservation_retry_same_id_no_dispatch_on_failure(tmp_path,simulated,monkeypatch,capsys):
    original = central.exchange
    calls=[]
    def fail(config,method,path,payload=None):
        calls.append(payload)
        raise central.Unavailable("safe")
    monkeypatch.setattr(central,"exchange",fail)
    monkeypatch.setattr(cli,"maintenance_control",lambda *a,**k:pytest.fail("no OCPP dispatch"))
    parser,_=build_parser()
    args=parser.parse_args(["--data-dir",str(tmp_path),"diagnose","request","--cp","CP1","--destination","collector"])
    assert cli.run_https_diagnostics(args)==1
    assert len(calls)==2 and calls[0]==calls[1]
    assert "no charger request sent" in capsys.readouterr().out
    monkeypatch.setattr(central,"exchange",original)


def test_cli_collector_follow_and_status(tmp_path,simulated,monkeypatch,capsys):
    def send(data_dir,payload,**kwargs):
        assert payload["location"] == ORIGIN+PATH
        simulated["state"]="received"
        return {"file_name":ORIGIN+PATH}
    monkeypatch.setattr(cli,"maintenance_control",send)
    parser,_=build_parser()
    args=parser.parse_args(["--data-dir",str(tmp_path),"diagnose","request","--cp","CP1","--destination","collector","--follow"])
    assert cli.run_https_diagnostics(args)==0
    status=parser.parse_args(["--data-dir",str(tmp_path),"diagnose","status","--destination","collector","--json"])
    assert cli.run_https_diagnostics(status)==0
    out=capsys.readouterr().out
    assert "received" in out and CAP not in out and "synthetic-permanent-token" not in out


def test_untrusted_response_does_not_redirect_or_dispatch(tmp_path,simulated,monkeypatch):
    original=central.exchange
    def exchange(*args,**kwargs):
        value=original(*args,**kwargs)
        value["upload_path"]="https://wrong.example/upload"
        return value
    monkeypatch.setattr(central,"exchange",exchange)
    with pytest.raises(central.Unavailable):
        central.prepare(tmp_path,"CP1")


@pytest.mark.asyncio
async def test_session_redacts_central_vendor_echo_and_error():
    class Session(SessionCommands):
        def __init__(self):
            self.records=[]
        def _record(self,*args,**kwargs):
            self.records.append((args,kwargs))
        async def call(self,payload):
            assert payload.location==ORIGIN+PATH
            return SimpleNamespace(file_name=CAP)
    s=Session()
    response=await s.get_diagnostics(ORIGIN+PATH)
    assert CAP not in repr(s.records) and CAP not in repr(response)
    async def fail(payload):
        raise TimeoutError(CAP)
    s.call=fail
    with pytest.raises(MissingOCPPResponse) as err:
        await s.get_diagnostics(ORIGIN+PATH)
    assert CAP not in str(err.value)


def test_log_redaction_includes_exception():
    rec=logging.LogRecord("ocpp",logging.WARNING,"",1,"%s",(ORIGIN+PATH,),None)
    DiagnosticCapabilityFilter().filter(rec)
    assert CAP not in rec.getMessage()


def test_reports_helper_uses_existing_identity_without_source_token(monkeypatch):
    import json
    calls=[]
    def run(argv,**kwargs):
        calls.append((argv,json.loads(kwargs["input"])))
        return SimpleNamespace(returncode=0,stdout=json.dumps({"source_id":"site-a","origin":ORIGIN}))
    monkeypatch.setattr(central.subprocess,"run",run)
    monkeypatch.setattr(central.os,"access",lambda *a:False)
    assert central.settings()==("site-a",None,ORIGIN)
    assert calls[0][0]==["/usr/bin/sudo","-n","-u","ocpp-reports","--","/usr/local/bin/ocpp-reports","diagnose","capability"]
    assert calls[0][1]=={"operation":"identity"}
    monkeypatch.setattr(central.os,"access",lambda *a:True)
    assert central.settings()==("site-a",None,ORIGIN)
    assert calls[1][0]==["/usr/local/bin/ocpp-reports","diagnose","capability"]


def test_controller_submit_exact_id_and_replay(tmp_path,simulated,monkeypatch,capsys):
    import json
    calls=[]
    def send(data_dir,payload,**kwargs):
        calls.append(payload)
        return {"file_name":ORIGIN+PATH}
    monkeypatch.setattr(cli,"maintenance_control",send)
    parser,_=build_parser()
    rid="c"*32
    argv=["--data-dir",str(tmp_path),"diagnose","submit","--cp","CP1",
          "--source-id","site-a","--request-id",rid,"--limit","20"]
    for _ in range(2):
        assert cli.run_https_diagnostics(parser.parse_args(argv))==0
        receipt=json.loads(capsys.readouterr().out)
        assert receipt=={"schema":"ocpp-csms/diagnostic-submit/v1","request_id":rid,
                         "source_id":"site-a","charger_id":"CP1","state":"accepted"}
    assert simulated["id"]==rid and len(calls)==1
    assert CAP not in (central.records(tmp_path)/(rid+".json")).read_text()
    assert cli.run_https_diagnostics(parser.parse_args(argv[:-1]+["21"]))==1
    assert len(calls)==1


def test_controller_submit_uncertain_never_replayed(tmp_path,simulated):
    from ocpp_csms.controller_diagnostics import submit
    calls=[]
    def fail(*args,**kwargs):
        calls.append(1)
        raise TimeoutError(CAP)
    rid="d"*32
    for _ in range(2):
        result=submit(tmp_path,"site-a","CP1",rid,20,fail)
        assert result["state"]=="uncertain" and CAP not in str(result)
    assert len(calls)==1
    with pytest.raises(ValueError):
        submit(tmp_path,"wrong","CP1",rid,20,fail)


def test_controller_submit_atomic_claim_concurrent(tmp_path,simulated):
    import threading
    from ocpp_csms.controller_diagnostics import submit
    entered=threading.Event()
    release=threading.Event()
    outcomes=[]
    calls=[]
    def send(*args,**kwargs):
        calls.append(1)
        entered.set()
        assert release.wait(5)
        return {}
    rid="e"*32
    worker=threading.Thread(target=lambda:outcomes.append(submit(tmp_path,"site-a","CP1",rid,20,send)))
    worker.start()
    try:
        assert entered.wait(5)
        assert submit(tmp_path,"site-a","CP1",rid,20,send)["state"]=="uncertain"
    finally:
        release.set()
        worker.join(5)
    assert outcomes[0]["state"]=="accepted" and len(calls)==1


def test_controller_submit_reservation_failure_is_rejected(tmp_path,simulated,monkeypatch):
    from ocpp_csms.controller_diagnostics import submit
    def unavailable(*args,**kwargs):
        raise central.Unavailable("private")
    monkeypatch.setattr(central,"exchange",unavailable)
    def no_send(*args,**kwargs):
        pytest.fail("must not dispatch")
    for _ in range(2):
        assert submit(tmp_path,"site-a","CP1","f"*32,20,no_send)["state"]=="rejected"


def test_controller_receipt_exact_identity_and_only_collector_evidence(tmp_path,simulated,monkeypatch,capsys):
    import json
    from ocpp_csms.controller_diagnostics import submit, receipt
    rid="1"*32
    calls=[]
    def send(*args,**kwargs):
        calls.append(1)
        raise TimeoutError("private")
    assert submit(tmp_path,"site-a","CP1",rid,20,send)["state"]=="uncertain"
    monkeypatch.setattr(central,"_notifications",lambda *a:pytest.fail("no temporal inference"))
    pending=receipt(tmp_path,"site-a","CP1",rid)
    assert pending["submission_state"]=="uncertain"
    assert pending["collector_state"]=="pending" and pending["sha256"] is None
    simulated["state"]="received"
    parser,_=build_parser()
    argv=["--data-dir",str(tmp_path),"diagnose","receipt","--cp","CP1",
          "--source-id","site-a","--request-id",rid]
    assert cli.run_https_diagnostics(parser.parse_args(argv))==0
    evidence=json.loads(capsys.readouterr().out)
    assert evidence=={"schema":"ocpp-csms/diagnostic-receipt/v1","request_id":rid,
                      "source_id":"site-a","charger_id":"CP1","submission_state":"uncertain",
                      "collector_state":"received","sha256":"b"*64,"bytes":35}
    assert len(calls)==1
    for source,cp,request in (("other","CP1",rid),("site-a","CP2",rid),("site-a","CP1","2"*32)):
        with pytest.raises((ValueError,OSError)):
            receipt(tmp_path,source,cp,request)
    original=central.exchange
    for wrong in ({"request_id":"2"*32},{"cp":"CP2"},{"sha256":"invalid"},{"bytes":True}):
        def invalid(*args,**kwargs):
            return {**original(*args,**kwargs),**wrong}
        monkeypatch.setattr(central,"exchange",invalid)
        result=receipt(tmp_path,"site-a","CP1",rid)
        assert result["collector_state"]=="unavailable" and result["sha256"] is None
    def unavailable(*args,**kwargs):
        raise central.Unavailable("private-token")
    monkeypatch.setattr(central,"exchange",unavailable)
    result=receipt(tmp_path,"site-a","CP1",rid)
    assert result["collector_state"]=="unavailable" and "private" not in str(result)


@pytest.mark.parametrize("state",["expired","revoked"])
def test_controller_receipt_terminal_without_original(tmp_path,simulated,state):
    from ocpp_csms.controller_diagnostics import submit, receipt
    rid="3"*32
    submit(tmp_path,"site-a","CP1",rid,20,lambda *a,**k:{})
    simulated["state"]=state
    result=receipt(tmp_path,"site-a","CP1",rid)
    assert result["collector_state"]==state
    assert result["sha256"] is None and result["bytes"] is None


def test_native_lab_flag_requires_exact_target_before_helper(monkeypatch,tmp_path):
    parser,_=build_parser()
    monkeypatch.setattr(central,"helper",lambda *_:pytest.fail("no helper on denied scope"))
    for op in ("submit","receipt"):
        args=parser.parse_args(["--data-dir",str(tmp_path),"diagnose",op,"--cp","SIM-DIAG-001",
                                "--source-id","diagnostic-lab","--request-id","a"*32,"--lab"])
        assert cli.run_https_diagnostics(args)==1


def test_native_lab_helper_no_sudo_or_production_fallback(monkeypatch):
    import json
    calls=[]
    def run(argv,**kwargs):
        calls.append((argv,json.loads(kwargs["input"])))
        return SimpleNamespace(returncode=0,stdout=json.dumps({"source_id":"diagnostic-lab","origin":"https://127.0.0.1:49153"}))
    monkeypatch.setattr(central.subprocess,"run",run)
    monkeypatch.setattr(central.os,"access",lambda *a:pytest.fail("no production config access"))
    token=central._LAB.set(True)
    try:
        assert central.settings()==("diagnostic-lab",None,"https://127.0.0.1:49153")
    finally:
        central._LAB.reset(token)
    assert calls==[(["/usr/local/bin/ocpp-reports","diagnose","capability"],{"operation":"identity","lab":True})]
