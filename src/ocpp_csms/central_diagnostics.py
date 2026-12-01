"""Explicit central diagnostics client using existing protected Reports credentials."""
from __future__ import annotations

import json
import math
import os
import re
import secrets
import stat
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit, urlunsplit
from urllib.request import Request, build_opener, HTTPRedirectHandler, ProxyHandler

from .diagnostic_upload import _notifications

CONFIG = Path("/etc/ocpp-reports/forwarder.toml")
ID = re.compile(r"[a-f0-9]{32}\Z")
UPLOAD_PATH = re.compile(r"/api/diagnostics/uploads/[a-f0-9]{64}/upload\.bin\Z")
SHA = re.compile(r"[a-f0-9]{64}\Z")
MAXIMUM = 100 * 1024 * 1024


class Unavailable(ValueError):
    """Safe error; never include URL, token or remote response."""


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def settings():
    try:
        import tomllib  # Reports-supported Python >=3.11; local CSMS stays 3.10 compatible.
        fd = os.open(CONFIG,os.O_RDONLY|os.O_NOFOLLOW)
        with os.fdopen(fd,"rb") as file:
            info = os.fstat(file.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o027:
                raise ValueError()
            doc = tomllib.load(file)
        data = doc["forwarder"]
        if set(doc) != {"forwarder"} or set(data) != {"source_id","token","endpoint"}:
            raise ValueError()
        if any(not isinstance(data[k],str) or not data[k].strip() for k in data):
            raise ValueError()
        u = urlsplit(data["endpoint"])
        if u.scheme != "https" or not u.hostname or u.username or u.password or u.query or u.fragment or u.path.rstrip("/") != "/api/replication":
            raise ValueError()
        return data["source_id"],data["token"],urlunsplit((u.scheme,u.netloc,"","",""))
    except (ImportError,OSError,KeyError,TypeError,ValueError):
        raise Unavailable("Central diagnostics requires authorized Reports configuration and Python 3.11+") from None


def exchange(config, method, path, payload=None):
    source, token, origin = config
    body = json.dumps(payload).encode() if payload is not None else None
    request = Request(origin+path,data=body,method=method,
                      headers={"Authorization":"Bearer "+token,"Content-Type":"application/json","Accept":"application/json"})
    try:
        # Never send the existing bearer to a redirect or ambient proxy.
        with build_opener(ProxyHandler({}),NoRedirect()).open(request,timeout=8) as response:
            raw = response.read(16385)
        if len(raw) > 16384:
            raise ValueError()
        result = json.loads(raw)
        if not isinstance(result,dict):
            raise ValueError()
        return result
    except (HTTPError,URLError,OSError,ValueError):
        raise Unavailable("Collector diagnostic request unavailable") from None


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
    record = {"id":rid,"source_id":source,"charger":charger,"destination":"collector",
              "created_at":datetime.now(timezone.utc).isoformat(),"result":"reservation_unconfirmed",
              "suggested_file":None}
    save(data_dir,record)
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
        config = settings()
        if config[0] != record["source_id"]:
            raise Unavailable("Source identity changed")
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
