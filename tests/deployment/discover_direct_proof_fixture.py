"""Peer and server roles for the hosted, private-network first-contact fixture."""

import asyncio
from dataclasses import replace
from functools import partial
import json
from pathlib import Path
import subprocess
import sys
from unittest.mock import patch

import websockets
from websockets.exceptions import WebSocketException

from ocpp_discover import direct_alias, direct_first_contact, discover, duplicate_recovery, handoff, provisional, service


async def peer(target, port, mode):
    deadline = asyncio.get_running_loop().time() + 38
    while asyncio.get_running_loop().time() < deadline:
        try:
            if mode.endswith("non_ocpp"):
                _, writer = await asyncio.open_connection(target, port)
                writer.write(b"GET / HTTP/1.1\r\nHost: test.invalid\r\nConnection: close\r\n\r\n")
                await writer.drain()
                writer.close()
                await writer.wait_closed()
                await asyncio.sleep(0.2)
                continue
            async with websockets.connect(
                f"ws://{target}:{port}/CI-DC01", subprotocols=["ocpp1.6"], open_timeout=1,
            ) as ws:
                await ws.send(json.dumps([
                    2, "initial", "BootNotification", {"chargePointVendor": "Fixture", "chargePointModel": "CI"},
                ]))
                reply = json.loads(await asyncio.wait_for(ws.recv(), 3))
                assert reply[:2] == [3, "initial"], reply
                await asyncio.sleep(8)
                return
        except (OSError, asyncio.TimeoutError, WebSocketException):
            await asyncio.sleep(0.2)
    raise RuntimeError("simulated charger did not complete the expected connection")


def prove(root, interface, target, charger, mode):
    root = Path(root)
    real_observe = direct_first_contact.routed_http_runtime.collect_kernel_observation

    def veth_observation(name):
        value = real_observe(name)
        # The production physical-link admission stays intact. The fixture
        # substitutes only the virtual link's kernel topology; route,
        # address, socket, nftables, OCPP and SQLite operations remain real.
        if value is None:
            from ocpp_discover.routed_http_runtime import KernelObservation
            from ocpp_discover.routed_http_topology import InterfaceTopology
            link = Path("/sys/class/net") / name
            if name != interface or (link / "type").read_text().strip() != "1":
                raise RuntimeError("fixture_link_not_ethernet")
            value = KernelObservation(name, int((link / "ifindex").read_text()),
                                      InterfaceTopology(name, True, "ethernet", False, None, (), (), True, True))
        return replace(value, topology=replace(value.topology, physical=True))

    state = root / "state"
    ruleset = root / "isolated.nft"
    recovering = mode.startswith("duplicate_")
    pair = (charger, target if recovering else "auto")
    replacement = (f"{charger}/24", "10.253.57.31/24") if recovering else None
    if recovering:
        assert charger in discover.interface_addresses(interface)
        assert not duplicate_recovery.journal(state).exists()
    assert not handoff.discovered_path(state).exists()
    assert not direct_alias.claim_path(state).exists()
    assert target not in discover.interface_addresses(interface)
    assert not provisional.redirect.table_exists()
    with patch.object(direct_first_contact.routed_http_runtime, "collect_kernel_observation", veth_observation), patch.object(
        handoff, "_promote_persistent_adaptation",
        partial(handoff._promote_persistent_adaptation, ruleset_path=ruleset),
    ):
        if mode.endswith("non_ocpp"):
            try:
                service._wait_then_discover(
                    data_dir=root / "csms", runtime_dir=root / "runtime", persistent_dir=state,
                    interface=interface, listen_port=9000, grace_seconds=0, arp_seconds=4,
                    tcp_seconds=3, connect_timeout=3, direct_pair=pair, duplicate_pair=replacement,
                )
            except RuntimeError as exc:
                assert str(exc) == "provisional_redirect_unproven", exc
            else:
                raise AssertionError("ordinary HTTP was accepted as OCPP")
            assert not provisional.redirect.table_exists()
            assert not ruleset.exists()
            assert not handoff.discovered_path(state).exists()
            assert target not in discover.interface_addresses(interface)
            assert not direct_alias.claim_path(state).exists()
            if recovering:
                assert charger in discover.interface_addresses(interface)
                assert "10.253.57.31" not in discover.interface_addresses(interface)
                assert not duplicate_recovery.journal(state).exists()
            return
        result = service._wait_then_discover(
            data_dir=root / "csms", runtime_dir=root / "runtime", persistent_dir=state,
            interface=interface, listen_port=9000, grace_seconds=0, arp_seconds=4,
            tcp_seconds=3, connect_timeout=3, direct_pair=pair, duplicate_pair=replacement,
        )
        assert result["chargers"] == ["CI-DC01"], result
        receipt = handoff.load_discovered(state)
        assert (receipt.source_ip, receipt.destination_ips, receipt.destination_port) == (charger, [target], 8000)
        assert ruleset.exists() and provisional.redirect.table_exists()
        assert target in discover.interface_addresses(interface)
        if recovering:
            addresses = discover.interface_addresses(interface)
            assert charger not in addresses and "10.253.57.31" in addresses
            assert duplicate_recovery.journal(state).exists()
        # Replay restart reconciliation with the same configured link and
        # durable receipt, but no kernel alias (kernel state lost at reboot).
        subprocess.run(["ip", "address", "del", f"{target}/32", "dev", interface], check=True)
        assert direct_alias.reconcile_claim(state, receipt, pair=pair, interface=interface)
        assert target in discover.interface_addresses(interface)


if __name__ == "__main__":
    if sys.argv[1] == "peer":
        asyncio.run(peer(sys.argv[2], int(sys.argv[3]), sys.argv[4]))
    else:
        prove(*sys.argv[2:])
