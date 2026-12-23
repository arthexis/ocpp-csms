"""Default routed HTTP policy without host I/O."""
from ocpp_discover import routed_http_runtime as runtime
from ocpp_discover.routed_http_policy import RoutedHttpPolicy
from ocpp_discover.routed_http_topology import InterfaceTopology


def _physical(interface="eth0", index=7):
    topology = InterfaceTopology(interface, True, "ethernet", True, None, (), (interface,), True, True)
    return runtime.KernelObservation(interface, index, topology, False)


def test_no_external_peer_attestation_required(monkeypatch):
    monkeypatch.setattr(runtime, "collect_kernel_observation", lambda name: _physical(name))
    authorized = runtime.authorize_routed_http(RoutedHttpPolicy(True, "eth0"), "eth0")
    assert authorized is not None
    assert authorized.authorizes("eth0")
    assert runtime.still_authorized(authorized, "eth0")
    assert not runtime.still_authorized(authorized, "wlan0")
    monkeypatch.setattr(runtime, "collect_kernel_observation", lambda name: _physical(name, 8))
    assert not runtime.still_authorized(authorized, "eth0")
