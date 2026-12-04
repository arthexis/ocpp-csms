"""Explicit central diagnostics client using existing protected Reports credentials."""
from __future__ import annotations

import json
import socket
import stat
from contextlib import contextmanager
from contextvars import ContextVar
import math
import os
import re
import secrets
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlencode, urlsplit

from .diagnostic_upload import _notifications

CONFIG = Path("/etc/ocpp-reports/forwarder.toml")
ID = re.compile(r"[a-f0-9]{32}\Z")
UPLOAD_PATH = re.compile(r"/api/diagnostics/uploads/[a-f0-9]{64}/upload\.bin\Z")
SHA = re.compile(r"[a-f0-9]{64}\Z")
MAXIMUM = 100 * 1024 * 1024


class Unavailable(ValueError):
    """Safe error; never include URL, token or remote response."""


REPORTS_CLI = "/usr/local/bin/ocpp-reports"


LAB_ROOT=Path("/var/lib/ocpp-controller/diagnostic-lab")
LAB_DATA=LAB_ROOT/"csms"
LAB_SOURCE="diagnostic-lab"
LAB_CP="SIM-DIAG-001"
_LAB=ContextVar("diagnostic_lab",default=False)


@contextmanager
def lab_scope(data_dir,source,cp):
    if (socket.gethostname().split(".")[0]!="gway-001" or os.geteuid()==0
            or Path(data_dir)!=LAB_DATA or source!=LAB_SOURCE or cp!=LAB_CP):
        raise Unavailable("Diagnostic lab scope unavailable")
    for directory in (LAB_ROOT.parent,LAB_ROOT,LAB_DATA):
        info=directory.lstat()
        expected=os.geteuid() if directory==LAB_DATA else 0
        mask=0o077 if directory==LAB_DATA else 0o022
        if not stat.S_ISDIR(info.st_mode) or info.st_uid!=expected or info.st_mode&mask:
            raise Unavailable("Diagnostic lab directory unavailable")
    token=_LAB.set(True)
    try:
        yield
    finally:
        _LAB.reset(token)


def helper(message):
    # Keep the long-lived source token within Reports. Where the operator
    # lacks direct config access, use only its existing sudo authorization.
    argv = [REPORTS_CLI,"diagnose","capability"]
    if _LAB.get():
        message={**message,"lab":True}
    elif not os.access(CONFIG,os.R_OK):
        argv = ["/usr/bin/sudo","-n","-u","ocpp-reports","--"]+argv
    try:
        result = subprocess.run(argv,input=json.dumps(message),text=True,
                                stdout=subprocess.PIPE,stderr=subprocess.PIPE,
                                timeout=12,check=False)
        if result.returncode or len(result.stdout)>16384:
            raise ValueError()
        value = json.loads(result.stdout)
        if not isinstance(value,dict):
            raise ValueError()
        return value
    except (OSError,subprocess.TimeoutExpired,ValueError):
        raise Unavailable("Authorized Reports diagnostic helper unavailable") from None


def settings():
    result = helper({"operation":"identity"})
    source,origin = result.get("source_id"),result.get("origin")
    if not isinstance(source,str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}",source):
        raise Unavailable("Invalid Reports source identity")
    try:
        u = urlsplit(origin)
        if not isinstance(origin,str) or u.scheme!="https" or not u.hostname or u.path or u.query or u.fragment or u.username or u.password:
            raise ValueError()
    except (TypeError,ValueError):
        raise Unavailable("Invalid Reports TLS origin") from None
    # None is intentional: CSMS never reads or holds the source bearer.
    return source,None,origin


def exchange(config,method,path,payload=None):
    source,_,origin = config
    if method=="POST" and path=="/api/diagnostics/requests" and isinstance(payload,dict):
        message = {"operation":"reserve","source_id":source,"origin":origin,
                   "request_id":payload["request_id"],"cp":payload["cp"]}
    elif method=="GET" and path.startswith("/api/diagnostics/requests/"):
        rid = urlsplit(path).path.rsplit("/",1)[-1]
        if not ID.fullmatch(rid):
            raise Unavailable("Invalid diagnostic request")
        message = {"operation":"status","source_id":source,"origin":origin,"request_id":rid}
    else:
        raise Unavailable("Invalid diagnostic helper operation")
    result = helper(message)
    if result.get("source_id")!=source or result.get("origin")!=origin or not isinstance(result.get("response"),dict):
        raise Unavailable("Reports diagnostic identity changed")
    return result["response"]


def records(data_dir):
    return Path(data_dir).expanduser()/"diagnostics-central-requests"


def save(data_dir, record):
    directory = records(data_dir)
    directory.mkdir(mode=0o700,parents=True,exist_ok=True)
    path = directory/(record["id"]+".json")
    temp = directory/(".pending-"+secrets.token_hex(16))
    try:
        fd = os.open(temp,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
        with os.fdopen(fd,"w",encoding="utf-8") as stream:
            json.dump(record,stream,sort_keys=True)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp,path)
    finally:
        temp.unlink(missing_ok=True)


def read(data_dir, rid):
    if not ID.fullmatch(rid):
        raise Unavailable("Invalid diagnostic request")
    return json.loads((records(data_dir)/(rid+".json")).read_text())


def prepare(data_dir, charger):
    config = settings()
    source, _, origin = config
    rid = secrets.token_hex(16)
    record = {"id":rid,"source_id":source,"origin":origin,"charger":charger,"destination":"collector",
              "created_at":datetime.now(timezone.utc).isoformat(),"result":"reservation_unconfirmed",
              "suggested_file":None}
    save(data_dir,record)
    return reserve(data_dir, record, config)


def reserve(data_dir, record, config):
    """Reserve using an already durable request identity; no charger dispatch."""
    source, _, origin = config
    rid, charger = record["id"], record["charger"]
    if record["source_id"] != source or record["origin"] != origin:
        raise Unavailable("Reports identity changed")
    payload = {"source_id":source,"cp":charger,"request_id":rid}
    # Same ID on transport retry; never replay an OCPP command.
    for attempt in range(2):
        try:
            response = exchange(config,"POST","/api/diagnostics/requests",payload)
            break
        except Unavailable:
            if attempt:
                raise
    if (response.get("schema") != "ocpp-reports/diagnostic-request/v1"
            or response.get("source_id") != source or response.get("cp") != charger
            or response.get("request_id") != rid or response.get("maximum") != MAXIMUM
            or not isinstance(response.get("upload_path"),str)
            or not UPLOAD_PATH.fullmatch(response["upload_path"])):
        raise Unavailable("Collector reservation response invalid")
    expires = response.get("expires_at")
    if type(expires) not in (float,int) or not math.isfinite(expires) or not time.time() < expires <= time.time()+7320:
        raise Unavailable("Collector reservation expiration invalid")
    record.update(result="requested",expires_at=expires)
    save(data_dir,record)
    return record,origin+response["upload_path"]



def record_response(data_dir, rid, response):
    record = read(data_dir,rid)
    # A vendor response can echo the signed path. No filename is trusted.
    record["result"] = "acknowledged"
    save(data_dir,record)


def mark_timeout(data_dir,rid):
    record = read(data_dir,rid)
    record["result"] = "response_unconfirmed"
    save(data_dir,record)


def observed(data_dir,record):
    result = dict(record)
    result["files"] = []
    result["notifications"] = _notifications(data_dir,record["charger"],record["created_at"])
    if result["notifications"]:
        last = result["notifications"][-1]["status"]
        if last in ("Uploading","Uploaded","UploadFailed"):
            result["result"] = "charger_"+last.lower()
    if record.get("expires_at",float("inf")) <= time.time():
        result["result"] = "expired"
    return result


def get_request(data_dir,rid):
    record = read(data_dir,rid)
    result = observed(data_dir,record)
    try:
        config = (record["source_id"],None,record["origin"])
        response = exchange(config,"GET","/api/diagnostics/requests/"+rid+"?"+urlencode({"source_id":config[0]}))
        state = response.get("state")
        if (response.get("schema") != "ocpp-reports/diagnostic-status/v1"
                or response.get("source_id") != record["source_id"] or response.get("cp") != record["charger"]
                or response.get("request_id") != rid or state not in ("pending","received","revoked","expired")):
            raise Unavailable("Invalid Collector receipt")
        if state == "received":
            sha,size = response.get("sha256"),response.get("bytes")
            if not isinstance(sha,str) or not SHA.fullmatch(sha) or type(size) is not int or not 0 < size <= MAXIMUM:
                raise Unavailable("Invalid Collector receipt")
            result.update(result="received",files=[{"name":"upload.bin","bytes":size,"sha256":sha}])
        elif state in ("expired","revoked"):
            result["result"] = state
        result["collector_status"] = state
    except Unavailable:
        result["collector_status"] = "unavailable"
    return result


def list_requests(data_dir, *, charger=None):
    result = []
    for path in records(data_dir).glob("*.json"):
        if not ID.fullmatch(path.stem) or path.is_symlink():
            continue
        try:
            entry = read(data_dir,path.stem)
            if charger is None or entry["charger"] == charger:
                result.append(observed(data_dir,entry))
        except (OSError,ValueError,KeyError,TypeError):
            continue
    return sorted(result,key=lambda r:r["created_at"],reverse=True)
