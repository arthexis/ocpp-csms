"""Run CSMS, Discover and the pinned OCPP simulator in disposable namespaces."""
from __future__ import annotations

import asyncio
import json
import os
import re
import select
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
        for _ in range(60):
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

    if mode == "reject":
        try:
            with socket.create_connection((host, port), timeout=2):
                raise AssertionError("OCPP listener reachable on the secondary uplink")
        except ConnectionRefusedError:
            return



async def simulator(host, port, qualify=False):
    from importlib.metadata import version

    from ocpp.v16 import call
    from ocpp_simulator.charger import SimulatorChargePoint
    from websockets import connect

    print("simulator client loaded", flush=True)
    assert sys.stdin.readline().strip() == "start"
    stop = asyncio.Event()
    asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, stop.set)
    url = f"ws://{host}:{port}/{CHARGER}"
    print(f"ocpp-simulator {version('ocpp-simulator')} connecting to {url}", flush=True)
    deadline = time.monotonic() + 18
    while True:
        try:
            ws = await connect(url, subprotocols=["ocpp1.6"], open_timeout=2)
            break
        except (OSError, TimeoutError):
            if time.monotonic() >= deadline:
                raise
            await asyncio.sleep(0.18)
    try:
        assert ws.subprotocol == "ocpp1.6"
        point = SimulatorChargePoint(
            CHARGER, ws, vendor="Arthexis", model="Simulator", connectors=1,
            power_kw=7.2, meter_interval=1, battery_kwh=60, initial_soc=30, seed=1,
        )
        receiver = asyncio.create_task(point.start())
        try:
            response = await asyncio.wait_for(point.boot(), 5)
            assert response.status == "Accepted"
            await asyncio.wait_for(point.call(call.StatusNotificationPayload(
                connector_id=1, error_code="NoError", status="Available",
            )), 5)
            print("BootNotification: Accepted, connector 1: Available", flush=True)
            if qualify:
                for _ in range(5):
                    reply = await asyncio.wait_for(point.call(call.HeartbeatPayload()), 5)
                    assert reply.current_time
                    await asyncio.sleep(0.15)
                print("Five Heartbeats: accepted", flush=True)
            else:
                await asyncio.wait_for(stop.wait(), 45)
        finally:
            receiver.cancel()
            await asyncio.gather(receiver, return_exceptions=True)
    finally:
        await ws.close()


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
        run("mount", "-t", "tmpfs", "-o", "mode=0755", "tmpfs", config)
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
        deadline = time.monotonic() + 30
        while not (data / "control.sock").is_socket():
            assert server.poll() is None and time.monotonic() < deadline, "CSMS failed to start"
            time.sleep(0.1)
        validate_storage(data, server.pid)

        def launch(name, host, port, mode):
            if mode in {"ocpp", "qualification"}:
                simulator_python = os.environ.get("OCPP_WIRED_LAB_SIMULATOR_PYTHON", sys.executable)
                flag = "--simulator-qualification" if mode == "qualification" else "--simulator"
                command = (simulator_python, str(SCRIPT), flag, host, str(port))
            else:
                command = (sys.executable, str(SCRIPT), "--client", host, str(port), mode)
            pipes = {"stdin": subprocess.PIPE, "stdout": subprocess.PIPE, "text": True} if mode in {"ocpp", "qualification"} else {}
            proc = subprocess.Popen(ns(name, *command), **pipes)
            children.append(proc)
            if mode in {"ocpp", "qualification"}:
                assert select.select([proc.stdout], [], [], 30)[0], "simulator imports timed out"
                assert proc.stdout.readline().strip() == "simulator client loaded"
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

        def discover(port, status, mode="ocpp", persistent=None, reason=None, test_expiry=False,
                     commissioning=False):
            state = persistent or Path(tempfile.mkdtemp(dir=directory))
            expression = (
                "from ocpp_discover.service import _run_wired_service; "
                "from ocpp_discover.routed_http_policy import load_policy; "
                f"r=_run_wired_service(data_dir={str(data)!r}, persistent_dir={str(state)!r}, "
                f"scope=None, interface='eth0', listen_port=9000, "
                f"policy=load_policy({str(policy)!r}, default_interface='eth0'), tcp_seconds=5, connect_timeout=3); "
                f"assert r['status']=={status!r}, r; "
                f"assert {reason is None!r} or r.get('reason')=={reason!r}, r; print(r)"
            )
            if commissioning:
                # Exercise the full operator path with the installed policy.
                expression = (
                    "from ocpp_discover.commission import commission; "
                    f"r=commission(data_dir={str(data)!r}, persistent_dir={str(state)!r}, "
                    f"runtime_dir={str(runtime)!r}, interface='eth0', listen_port=9000, "
                    f"wired_auto=True, tcp_seconds=5, connect_timeout=3); "
                    f"assert r['status']=={status!r}, r; print(r)"
                )
            peer = launch("sim", TARGET, port, mode) if mode == "ocpp" else None
            discovery = subprocess.Popen(ns("sat", sys.executable, "-c", expression), start_new_session=True)
            children.append(discovery)
            deadline = time.monotonic() + 20
            children_path = Path(f"/proc/{discovery.pid}/task/{discovery.pid}/children")
            while discovery.poll() is None and time.monotonic() < deadline:
                try:
                    child_ids = children_path.read_text().split()
                    if any("tcpdump" in Path(f"/proc/{child}/comm").read_text() for child in child_ids):
                        break
                except (FileNotFoundError, ProcessLookupError):
                    pass
                time.sleep(0.03)
            else:
                raise AssertionError("Discover did not start capture")
            time.sleep(0.2)
            with sqlite3.connect(data / DATABASE_FILENAME) as conn:
                cursor = conn.execute("SELECT COALESCE(MAX(id), 0) FROM events").fetchone()[0]
            if peer is None:
                peer = launch("sim", TARGET, port, mode)
            else:
                peer.stdin.write("start\n")
                peer.stdin.close()
            if test_expiry:
                probe = ns("sat", "nft", "-j", "list", "set", "ip", "ocpp_wired_probe", "peers")
                deadline = time.monotonic() + 10
                while subprocess.run(probe, capture_output=True).returncode:
                    assert discovery.poll() is None and time.monotonic() < deadline
                    time.sleep(0.1)
                discovery.send_signal(signal.SIGSTOP)
                try:
                    # A paused Discover process cannot clean up the rule.
                    # Verify the kernel expires the peer and new TCP fails.
                    deadline = time.monotonic() + 20
                    while any(item["set"].get("elem") for item in json.loads(
                            run(*probe, capture_output=True).stdout)["nftables"] if "set" in item):
                        assert time.monotonic() < deadline
                        time.sleep(0.25)
                    tcp = ("import socket; "
                           f"socket.create_connection(({TARGET!r},{port}),2).close()")
                    expired = subprocess.run(ns("sim", sys.executable, "-c", tcp), capture_output=True)
                    assert expired.returncode and b"ConnectionRefusedError" in expired.stderr, expired.stderr
                    print("Provisional peer expired while Discover was paused", flush=True)
                finally:
                    discovery.send_signal(signal.SIGCONT)
            assert discovery.wait(timeout=23) == 0
            if mode == "ocpp":
                deadline = time.monotonic() + 5
                with sqlite3.connect(data / DATABASE_FILENAME) as conn:
                    while not conn.execute(
                        "SELECT 1 FROM events WHERE id > ? AND charger_id = ? "
                        "AND direction = 'in' AND action = 'StatusNotification'", (cursor, CHARGER),
                    ).fetchone():
                        assert time.monotonic() < deadline and peer.poll() is None
                        time.sleep(0.1)
                peer.terminate()
            assert peer.wait(timeout=32) == 0
            if mode == "ocpp":
                print(peer.stdout.read(), end="", flush=True)
            return state

        def reconnect_without_discover(port, state, phase):
            # All earlier commissioning/capture children must have exited. The
            # only long-lived lab processes are CSMS and the management server.
            assert all(p.poll() is not None for p in children if p not in (server, web))
            assert server.poll() is None
            check_management()
            before = run(*ns("sat", "nft", "-s", "list", "ruleset"), capture_output=True).stdout
            receipt_path = state / "discovered.json"
            fragment = Path("/etc/ocpp-discover/nftables.conf")
            saved = tuple(p.read_bytes() if p.exists() else None for p in (receipt_path, fragment))
            with sqlite3.connect(data / DATABASE_FILENAME) as conn:
                watermark = conn.execute("SELECT COALESCE(MAX(id), 0) FROM events").fetchone()[0]
                previous = {row[0] for row in conn.execute("SELECT session_id FROM discovery_sessions")}
            # Capture only the new original ingress SYN, before destination NAT.
            ingress = subprocess.Popen(ns(
                "sat", "timeout", "20", "tcpdump", "-p", "-nn", "-l", "-i", "eth0",
                "-c", "1", f"src host {PEER} and dst host {TARGET} and dst port {port} "
                "and tcp[tcpflags] & (tcp-syn|tcp-ack) == tcp-syn",
            ), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            children.append(ingress)
            for line in ingress.stderr:
                if "listening on" in line:
                    break
            else:
                raise AssertionError("ingress capture never became ready")
            peer = launch("sim", TARGET, port, "qualification")
            peer.stdin.write("start\n")
            peer.stdin.close()
            assert peer.wait(timeout=30) == 0
            assert "Five Heartbeats: accepted" in peer.stdout.read()
            captured, errors = ingress.communicate(timeout=5)
            assert ingress.returncode == 0, errors
            match = re.search(rf"\b{re.escape(PEER)}\.(\d+) > {re.escape(TARGET)}\.{port}:",
                              captured)
            assert match, captured
            source_port = int(match.group(1))
            with sqlite3.connect(data / DATABASE_FILENAME) as conn:
                sessions = conn.execute(
                    "SELECT session_id FROM discovery_sessions WHERE charger_id = ? "
                    "AND remote_ip = ? AND remote_port = ?", (CHARGER, PEER, source_port),
                ).fetchall()
                assert len(sessions) == 1 and sessions[0][0] not in previous, sessions
                actions = conn.execute(
                    "SELECT e.action FROM events e JOIN discovery_event_sessions x ON e.id=x.event_id "
                    "WHERE x.session_id=? AND e.id>? AND e.direction='in' AND e.charger_id=? ORDER BY e.id",
                    (sessions[0][0], watermark, CHARGER),
                ).fetchall()
                assert actions == [(a,) for a in ["BootNotification", "StatusNotification"] + ["Heartbeat"] * 5], actions
            assert server.poll() is None
            assert run(*ns("sat", "nft", "-s", "list", "ruleset"), capture_output=True).stdout == before
            assert tuple(p.read_bytes() if p.exists() else None for p in (receipt_path, fragment)) == saved
            check_management()
            print(f"PASS: {phase} original TCP/{port}, fresh session and five Heartbeats "
                  "with unchanged CSMS process, rules, receipt and management", flush=True)

        route("sat", "10.74.1.0/24", "10.74.3.1")
        discover(8100, "deferred", "tcp", reason="wired_contact_return_route")
        route("sat", "10.74.1.0/24", "10.74.2.1")
        run(*ns("router", "nft", "-f", "-"), input="""
table ip lab_snat {
    chain postrouting {
        type nat hook postrouting priority srcnat; policy accept;
        oifname "sat0" ip saddr 10.74.1.2 snat to 10.74.2.1
    }
}
""")
        discover(8100, "deferred", "tcp", reason="wired_contact_gateway_source")
        run(*ns("router", "nft", "delete", "table", "ip", "lab_snat"))

        direct = discover(9000, "direct", commissioning=True)
        neighbors = json.loads(run(
            *ns("sat", "ip", "-j", "neigh", "show", "dev", "eth0"),
            capture_output=True,
        ).stdout)
        assert any(row["dst"] == "10.74.2.1" and row.get("lladdr") == json.loads(mac)[0]["address"]
                   for row in neighbors), neighbors
        assert all(row["dst"] != PEER for row in neighbors), neighbors
        assert not (direct / "discovered.json").exists()
        reconnect_without_discover(9000, direct, "direct one-shot reconnect")
        for port in (8000, 80):
            state = discover(port, "discovered", commissioning=True)
            receipt = json.loads((state / "discovered.json").read_text())["receipt"]
            assert receipt["source_ip"] == PEER and receipt["destination_port"] == port, receipt
            reconnect_without_discover(port, state, "redirected one-shot reconnect")
            # Simulate loss and boot loading of ONLY the Discover-owned table.
            # This is not a host reboot; systemd lifecycle is separately tested.
            run(*ns("sat", "nft", "delete", "table", "ip", "ocpp_field_redirect"))
            run(*ns("sat", "nft", "-f", "/etc/ocpp-discover/nftables.conf"))
            restore = (
                "from ocpp_discover.lifecycle import restore_addresses; "
                f"r=restore_addresses(persistent_dir={str(state)!r}, runtime_dir={str(runtime)!r}, "
                f"data_dir={str(data)!r}, interface='eth0', listen_port=9000, require_live=True); "
                "assert r['status']=='no_address_journal', r"
            )
            run(*ns("sat", sys.executable, "-c", restore))
            reconnect_without_discover(port, state, "boot-rule reload reconnect")
            run(*ns("sat", "nft", "delete", "table", "ip", "ocpp_field_redirect"))
            # Missing live state must halt commissioning before capture or repair.
            proof = (state / "discovered.json").read_bytes()
            check_missing = f"""
from ocpp_discover.commission import commission
try:
    commission(data_dir={str(data)!r}, persistent_dir={str(state)!r},
               runtime_dir={str(runtime)!r}, interface='eth0', listen_port=9000,
               wired_auto=True, tcp_seconds=1, connect_timeout=1)
except RuntimeError as exc:
    assert str(exc) == 'persistent_live_adaptation_missing', exc
else:
    raise AssertionError('commissioning accepted missing live state')
"""
            run(*ns("sat", sys.executable, "-c", check_missing))
            assert (state / "discovered.json").read_bytes() == proof
            assert "ocpp_field_redirect" not in run(
                *ns("sat", "nft", "list", "tables"), capture_output=True,
            ).stdout
            run(*ns("sat", "nft", "-f", "/etc/ocpp-discover/nftables.conf"))
            discover(port, "persistent", persistent=state, commissioning=True)
            run(*ns("sat", "nft", "delete", "table", "ip", "ocpp_field_redirect"))
            Path("/etc/ocpp-discover/nftables.conf").unlink()
        occupied = subprocess.Popen(ns("sat", sys.executable, "-m", "http.server", "8181",
                                       "--bind", TARGET, "--directory", str(runtime)),
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        children.append(occupied)
        occupied_check = ("from urllib.request import urlopen; "
                          f"assert urlopen('http://{TARGET}:8181',timeout=2).status==200")
        deadline = time.monotonic() + 5
        while subprocess.run(ns("sim", sys.executable, "-c", occupied_check),
                             capture_output=True).returncode:
            assert time.monotonic() < deadline and occupied.poll() is None
            time.sleep(0.1)
        discover(8181, "deferred", "http", reason="wired_contact_no_attempt")
        run(*ns("sim", sys.executable, "-c", occupied_check))

        for mode, reason in (
            ("tcp", "provisional_redirect_unproven"),
            ("http", "provisional_redirect_unproven"),
            ("tls", "provisional_redirect_unproven"),
            ("ambiguous", "ambiguous_wired_endpoints"),
        ):
            state = discover(8100, "deferred", mode, reason=reason, test_expiry=mode == "tcp")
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
        discover(9000, "direct")
        # Same connected prefix on both uplinks. Install a lab-only source rule
        # for the wired address, leaving the uplink's default route intact.
        default_before = run(*ns("sat", "ip", "route", "show", "default"), capture_output=True).stdout
        link("router", "shared0", "uplink", "shared0")
        run(*ns("router", "ip", "link", "set", "shared0", "master", "br0"))
        run(*ns("uplink", "ip", "link", "add", "br0", "type", "bridge"))
        run(*ns("uplink", "ip", "address", "flush", "dev", "eth0"))
        for port in ("eth0", "shared0"):
            run(*ns("uplink", "ip", "link", "set", port, "master", "br0"))
        run(*ns("uplink", "ip", "link", "set", "br0", "up"))
        address("uplink", "br0", "10.74.3.1/24")
        address("uplink", "br0", "fd74:3::1/64")
        address("sat", "wifi0", "10.74.2.254/24")
        run(*ns("sat", "sysctl", "-qw", "net.ipv4.conf.all.arp_ignore=1",
                "net.ipv4.conf.all.arp_announce=2"))
        run(*ns("sat", "ip", "route", "add", "table", "104", "10.74.2.0/24", "dev", "eth0", "src", TARGET))
        run(*ns("sat", "ip", "rule", "add", "pref", "104", "from", TARGET, "lookup", "104"))
        discover(9000, "direct")
        assert run(*ns("sat", "ip", "route", "show", "default"), capture_output=True).stdout == default_before
        check_management()
        run(*ns("uplink", "ip", "link", "set", "shared0", "down"))

        with sqlite3.connect(data / DATABASE_FILENAME) as conn:
            assert conn.execute("PRAGMA user_version").fetchone()[0] == CURRENT_SCHEMA_VERSION
            rows = conn.execute("""
                SELECT s.remote_ip, e.action, COUNT(*)
                FROM discovery_sessions AS s JOIN discovery_event_sessions AS x USING (session_id)
                JOIN events AS e ON e.id = x.event_id
                WHERE e.direction = 'in' GROUP BY s.remote_ip, e.action
            """).fetchall()
        assert (PEER, "BootNotification", 10) in rows and (PEER, "StatusNotification", 10) in rows, rows
        assert (PEER, "Heartbeat", 25) in rows, rows
        assert ("10.74.2.3", "BootNotification", 2) in rows, rows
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
    elif sys.argv[1:2] in (["--simulator"], ["--simulator-qualification"]):
        asyncio.run(simulator(sys.argv[2], int(sys.argv[3]), qualify=sys.argv[1] == "--simulator-qualification"))
    elif sys.argv[1:2] == ["--isolated"]:
        assert os.readlink("/proc/self/ns/net") != sys.argv[2]
        assert os.readlink("/proc/self/ns/mnt") != sys.argv[3]
        with tempfile.TemporaryDirectory(prefix="ocpp-wired-lab-") as directory:
            lab(Path(directory))
    else:
        # Root already has the privileges needed for the isolated network and
        # mount namespaces; a nested user namespace hides runner-owned venvs.
        namespace_flags = "-nm" if os.geteuid() == 0 else "-Urnm"
        run("unshare", namespace_flags, sys.executable, str(SCRIPT), "--isolated",
            os.readlink("/proc/self/ns/net"), os.readlink("/proc/self/ns/mnt"))
