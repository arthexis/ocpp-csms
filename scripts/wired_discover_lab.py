"""Run real CSMS, Discover and an OCPP 1.6 client in disposable namespaces."""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import signal
import shutil
import socket
import sqlite3
import ssl
import subprocess
import sys
import tempfile
import time

import websockets

SCRIPT = Path(__file__).resolve()
PEER = "10.74.1.2"
TARGET = "10.74.2.2"
CHARGER = "wired-lab"


def run(*args, **kwargs):
    return subprocess.run(args, check=True, text=True, **kwargs)


def ns(name, *args):
    return ("ip", "netns", "exec", name, *args)


def link(left_ns, left_dev, right_ns, right_dev):
    run("ip", "link", "add", left_dev, "netns", left_ns,
        "type", "veth", "peer", "name", right_dev, "netns", right_ns)
    run(*ns(left_ns, "ip", "link", "set", left_dev, "up"))
    run(*ns(right_ns, "ip", "link", "set", right_dev, "up"))


def address(name, device, cidr):
    run(*ns(name, "ip", "address", "add", cidr, "dev", device))


def route(name, destination, via):
    run(*ns(name, "ip", "route", "replace", destination, "via", via))


async def client(host, port, mode):
    if mode in {"tcp", "http", "tls", "ambiguous"}:
        for _ in range(30):
            for candidate in ([port, port + 1] if mode == "ambiguous" else [port]):
                try:
                    with socket.create_connection((host, candidate), timeout=0.2) as conn:
                        if mode == "http":
                            conn.sendall(b"GET / HTTP/1.1\r\nHost: lab\r\n\r\n")
                        if mode == "tls":
                            with ssl.create_default_context().wrap_socket(conn, server_hostname=host):
                                pass
                except OSError:
                    pass
            await asyncio.sleep(0.12)
        return

    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        try:
            async with websockets.connect(
                f"ws://{host}:{port}/{CHARGER}", subprotocols=["ocpp1.6"], open_timeout=2,
            ) as ws:
                assert mode != "reject", "OCPP accepted on the non-wired uplink"
                for number, (action, payload) in enumerate((
                    ("BootNotification", {"chargePointVendor": "Lab", "chargePointModel": "OCPP16"}),
                    ("StatusNotification", {"connectorId": 1, "status": "Available", "errorCode": "NoError"}),
                )):
                    await ws.send(json.dumps([2, str(number), action, payload]))
                    response = json.loads(await asyncio.wait_for(ws.recv(), 5))
                    assert response[0:2] == [3, str(number)], response
                    if number == 0:
                        assert response[2]["status"] == "Accepted", response
                print("BootNotification and connector status accepted", flush=True)
                await asyncio.sleep(7)
                return
        except (OSError, TimeoutError):
            if mode == "reject":
                return
            await asyncio.sleep(0.15)
    raise AssertionError("OCPP client did not connect")


def lab(directory):
    from ocpp_csms.schema import CURRENT_SCHEMA_VERSION, DATABASE_FILENAME
    from ocpp_discover.storage_contract import validate_storage

    run("mount", "--make-rprivate", "/")
    run("mount", "-t", "tmpfs", "-o", "mode=0755", "tmpfs", "/run")
    Path("/run/netns").mkdir()
    policy = Path("/run/wired-policy.json")
    policy.write_text('{"version":1,"enabled":true,"interface":"eth0"}')
    policy.chmod(0o600)
    os.environ["OCPP_CSMS_AUTH_CONFIG"] = "/etc/ocpp-csms/auth.json"
    # Namespace root is the only mapped UID. Keep tcpdump within that mapping.
    tcpdump = shutil.which("tcpdump")
    assert tcpdump
    shim = directory / "tcpdump-groups.so"
    run("cc", "-shared", "-fPIC", "-x", "c", "-o", str(shim), "-", input="""
#include <grp.h>
#include <unistd.h>
#include <errno.h>
int initgroups(const char *user, gid_t group) {
    if (getuid() == 0 && getgid() == 0 && group == 0) return 0;
    errno = EPERM;
    return -1;
}
""")
    wrapper = Path("/run/tcpdump")
    wrapper.write_text(f'#!/bin/sh\nLD_PRELOAD="{shim}" exec "{tcpdump}" -Z root "$@"\n')
    wrapper.chmod(0o755)
    os.environ["PATH"] = "/run:" + os.environ["PATH"]
    # Shadow the production nftables include only inside the disposable mount namespace.
    upper, work = directory / "etc-upper", directory / "etc-work"
    upper.mkdir()
    work.mkdir()
    run("mount", "-t", "overlay", "overlay",
        "-o", f"lowerdir=/etc,upperdir={upper},workdir={work}", "/etc")
    # Supply an empty owned directory so the lab never consumes installed policy.
    for config in ("/etc/ocpp-discover", "/etc/ocpp-csms"):
        Path(config).mkdir(exist_ok=True)
        run("mount", "-t", "tmpfs", "tmpfs", config)
    cert, key = directory / "cert.pem", directory / "key.pem"
    run("openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
        "-keyout", str(key), "-out", str(cert), "-days", "1", "-subj", "/CN=wired-lab",
        "-addext", "subjectAltName=DNS:wired-lab", capture_output=True)
    from ocpp_csms.tls_config import TLSConfig, write_config

    write_config(TLSConfig(str(cert), str(key), "wired-lab", 9443, True))
    for name in ("sim", "router", "sat", "uplink"):
        run("ip", "netns", "add", name)
        run(*ns(name, "ip", "link", "set", "lo", "up"))
    link("sim", "eth0", "router", "sim0")
    link("router", "sat0", "sat", "eth0")
    link("sat", "wifi0", "uplink", "eth0")
    address("sim", "eth0", PEER + "/24")
    address("router", "sim0", "10.74.1.1/24")
    address("router", "sat0", "10.74.2.1/24")
    address("sat", "eth0", TARGET + "/24")
    address("sat", "wifi0", "10.74.3.2/24")
    address("uplink", "eth0", "10.74.3.1/24")
    address("sat", "eth0", "fd74:2::2/64")
    address("sat", "wifi0", "fd74:3::2/64")
    address("uplink", "eth0", "fd74:3::1/64")
    run(*ns("router", "sysctl", "-qw", "net.ipv4.ip_forward=1"))
    route("sim", "default", "10.74.1.1")
    route("sat", "default", "10.74.3.1")
    route("sat", "10.74.1.0/24", "10.74.2.1")
    run(*ns("uplink", "ping", "-c", "1", "-W", "1", "10.74.3.2"), stdout=subprocess.DEVNULL)
    mac = run(*ns("router", "ip", "-j", "link", "show", "sat0"), capture_output=True).stdout
    sim_mac = run(*ns("sim", "ip", "-j", "link", "show", "eth0"), capture_output=True).stdout
    assert json.loads(mac)[0]["address"] != json.loads(sim_mac)[0]["address"]

    data = directory / "schemas" / "active"
    data.mkdir(parents=True)
    runtime = directory / "run"
    runtime.mkdir()
    server = subprocess.Popen(ns("sat", "env", "OCPP_WIRED_INTERFACE=eth0",
                                 str(Path(sys.executable).with_name("ocpp-csms")), "--data-dir", str(data), "serve"))
    children = [server]
    try:
        deadline = time.monotonic() + 8
        while True:
            assert server.poll() is None, "CSMS failed to start"
            try:
                validate_storage(data, server.pid)
                break
            except RuntimeError:
                if time.monotonic() >= deadline:
                    raise
                time.sleep(0.1)
        time.sleep(0.7)

        def launch(name, host, port, mode):
            proc = subprocess.Popen(ns(name, sys.executable, str(SCRIPT),
                                       "--client", host, str(port), mode))
            children.append(proc)
            return proc

        assert launch("uplink", "10.74.3.2", 9000, "reject").wait(timeout=5) == 0
        tls_check = (
            "import socket,ssl; "
            f"ctx=ssl.create_default_context(cafile={str(cert)!r}); "
            f"raw=socket.create_connection(({TARGET!r},9443),timeout=2); "
            "conn=ctx.wrap_socket(raw,server_hostname='wired-lab'); conn.close()"
        )
        run(*ns("sim", sys.executable, "-c", tls_check))
        rejected = subprocess.run(ns("uplink", sys.executable, "-c",
            tls_check.replace(repr(TARGET), repr("10.74.3.2"))), capture_output=True)
        assert rejected.returncode and b"ConnectionRefusedError" in rejected.stderr, rejected.stderr

        web = subprocess.Popen(ns("sat", sys.executable, "-m", "http.server", "8080",
                                  "--bind", "10.74.3.2", "--directory", str(runtime)))
        children.append(web)

        def check_management():
            run(*ns("uplink", sys.executable, "-c",
                    "from urllib.request import urlopen; "
                    "assert urlopen('http://10.74.3.2:8080',timeout=2).status==200"))

        def discover(port, status, mode="ocpp", persistent=None, origin=PEER, reason=None):
            state = persistent or Path(tempfile.mkdtemp(dir=directory))
            expression = (
                "from pathlib import Path; from ocpp_discover.service import run_service; "
                "from ocpp_discover.wired_contact import Scope; "
                f"r=run_service(data_dir={str(data)!r}, persistent_dir={str(state)!r}, "
                f"runtime_dir={str(runtime)!r}, wired_scope=Scope({origin!r},{TARGET!r},{CHARGER!r}), "
                f"policy_path=Path({str(policy)!r}), tcp_seconds=2, connect_timeout=3, max_cycles=1); "
                f"assert r['status']=={status!r}, r; "
                f"assert {reason is None!r} or r.get('reason')=={reason!r}, r; print(r)"
            )
            discovery = subprocess.Popen(ns("sat", sys.executable, "-c", expression), start_new_session=True)
            children.append(discovery)
            deadline = time.monotonic() + 5
            children_path = Path(f"/proc/{discovery.pid}/task/{discovery.pid}/children")
            while discovery.poll() is None and time.monotonic() < deadline:
                try:
                    child_ids = children_path.read_text().split()
                    if any("tcpdump" in Path(f"/proc/{child}/comm").read_text() for child in child_ids):
                        break
                except (FileNotFoundError, ProcessLookupError):
                    pass
                time.sleep(0.03)
            time.sleep(0.2)
            peer = launch("sim", TARGET, port, mode)
            assert discovery.wait(timeout=17) == 0
            assert peer.wait(timeout=16) == 0
            return state

        route("sat", "10.74.1.0/24", "10.74.3.1")
        discover(8100, "deferred", "tcp", reason="wired_contact_return_route")
        route("sat", "10.74.1.0/24", "10.74.2.1")
        address("sat", "wifi0", "10.74.2.254/24")
        discover(8100, "deferred", "tcp", reason="wired_contact_route_overlap")
        run(*ns("sat", "ip", "address", "del", "10.74.2.254/24", "dev", "wifi0"))
        run(*ns("router", "nft", "-f", "-"), input="""
table ip lab_snat {
    chain postrouting {
        type nat hook postrouting priority srcnat; policy accept;
        oifname "sat0" ip saddr 10.74.1.2 snat to 10.74.2.1
    }
}
""")
        discover(8100, "deferred", "tcp", reason="wired_contact_no_attempt")
        run(*ns("router", "nft", "delete", "table", "ip", "lab_snat"))

        direct = discover(9000, "direct")
        neighbors = json.loads(run(
            *ns("sat", "ip", "-j", "neigh", "show", "dev", "eth0"),
            capture_output=True,
        ).stdout)
        assert any(row["dst"] == "10.74.2.1" and row.get("lladdr") == json.loads(mac)[0]["address"]
                   for row in neighbors), neighbors
        assert all(row["dst"] != PEER for row in neighbors), neighbors
        assert not (direct / "discovered.json").exists()
        for port in (8000, 80):
            state = discover(port, "discovered")
            receipt = json.loads((state / "discovered.json").read_text())["receipt"]
            assert receipt["source_ip"] == PEER and receipt["destination_port"] == port, receipt
            run(*ns("sat", "nft", "delete", "table", "ip", "ocpp_field_redirect"))
            if port == 8000:
                run(*ns("sat", "nft", "-f", "/etc/ocpp-discover/nftables.conf"))
            discover(port, "persistent", persistent=state)
            run(*ns("sat", "nft", "delete", "table", "ip", "ocpp_field_redirect"))
            Path("/etc/ocpp-discover/nftables.conf").unlink()
        for mode, reason in (
            ("tcp", "provisional_redirect_unproven"),
            ("http", "provisional_redirect_unproven"),
            ("tls", "provisional_redirect_unproven"),
            ("ambiguous", "ambiguous_direct_tcp_destinations"),
        ):
            state = discover(8100, "deferred", mode, reason=reason)
            assert not (state / "discovered.json").exists()
            rules = run(*ns("sat", "nft", "list", "tables"), capture_output=True).stdout
            assert "ocpp_" not in rules, rules

        policy.write_text('{"version":1,"enabled":false,"interface":"eth0"}')
        discover(8100, "deferred", "tcp", reason="wired_contact_redirect_disabled")
        policy.write_text('{"version":1,"enabled":true,"interface":"eth0"}')

        check_management()
        # Convert the intermediate router to an L2 switch and use an on-link source.
        run(*ns("router", "ip", "link", "add", "br0", "type", "bridge"))
        for port in ("sim0", "sat0"):
            run(*ns("router", "ip", "address", "flush", "dev", port))
            run(*ns("router", "ip", "link", "set", port, "master", "br0"))
        run(*ns("router", "ip", "link", "set", "br0", "up"))
        run(*ns("sim", "ip", "address", "flush", "dev", "eth0"))
        address("sim", "eth0", "10.74.2.3/24")
        discover(9000, "direct", origin="10.74.2.3")

        with sqlite3.connect(data / DATABASE_FILENAME) as conn:
            assert conn.execute("PRAGMA user_version").fetchone()[0] == CURRENT_SCHEMA_VERSION
            rows = conn.execute("""
                SELECT s.remote_ip, e.action, COUNT(*)
                FROM discovery_sessions AS s JOIN discovery_event_sessions AS x USING (session_id)
                JOIN events AS e ON e.id = x.event_id
                WHERE e.direction = 'in' GROUP BY s.remote_ip, e.action
            """).fetchall()
        assert (PEER, "BootNotification", 5) in rows and (PEER, "StatusNotification", 5) in rows, rows
        assert ("10.74.2.3", "BootNotification", 1) in rows, rows
        address("sim", "eth0", "fd74:2::3/64")
        ipv6_data = directory / "ipv6"
        ipv6_server = subprocess.Popen(ns(
            "sat", "env", "OCPP_WIRED_INTERFACE=eth0",
            str(Path(sys.executable).with_name("ocpp-csms")), "--data-dir",
            str(ipv6_data), "serve", "--host", "::",
        ))
        children.append(ipv6_server)
        deadline = time.monotonic() + 8
        ipv6_tls = tls_check.replace(repr(TARGET), repr("fd74:2::2"))
        while time.monotonic() < deadline:
            assert ipv6_server.poll() is None
            probe = subprocess.run(ns("sim", sys.executable, "-c", ipv6_tls), capture_output=True)
            if probe.returncode == 0:
                break
            time.sleep(0.15)
        else:
            raise AssertionError(probe.stderr)
        run(*ns("sim", sys.executable, "-c",
                "import socket; socket.create_connection(('fd74:2::2',9000),2).close()"))
        for port in (9000, 9443):
            probe = subprocess.run(ns("uplink", sys.executable, "-c",
                f"import socket; socket.create_connection(('fd74:3::2',{port}),2).close()"),
                capture_output=True)
            assert probe.returncode and b"ConnectionRefusedError" in probe.stderr, probe.stderr
        print("Wired lab verified routed and shared first contact, exact persistence, rollback and uplink isolation")
    finally:
        for name in ("sim", "router", "sat", "uplink"):
            pids = run("ip", "netns", "pids", name, capture_output=True).stdout.split()
            for pid in pids:
                try:
                    os.kill(int(pid), signal.SIGTERM)
                except ProcessLookupError:
                    pass
        for proc in reversed(children):
            if proc.poll() is None:
                proc.send_signal(signal.SIGTERM)
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()


if __name__ == "__main__":
    if sys.argv[1:2] == ["--client"]:
        asyncio.run(client(sys.argv[2], int(sys.argv[3]), sys.argv[4]))
    elif sys.argv[1:2] == ["--isolated"]:
        assert os.readlink("/proc/self/ns/net") != sys.argv[2]
        assert os.readlink("/proc/self/ns/mnt") != sys.argv[3]
        with tempfile.TemporaryDirectory(prefix="ocpp-wired-lab-") as directory:
            lab(Path(directory))
    else:
        run("unshare", "-Urnm", sys.executable, str(SCRIPT), "--isolated",
            os.readlink("/proc/self/ns/net"), os.readlink("/proc/self/ns/mnt"))
