"""Pure synthetic receipt factory; every call returns independent mutable lists."""
from ocpp_discover.redirect import RedirectReceipt, WebSocketRequest


def make_receipt(*, interface="enp2s0", port=8080, source_ip="172.16.5.40",
                 path="/ocpp/CP7", captured_at="2026-10-05T00:00:00+00:00"):
    destination = "172.16.5.1"
    return RedirectReceipt(
        interface=interface, listen_port=9100, source_ip=source_ip,
        destination_ips=[destination],
        requests=[WebSocketRequest(destination, f"{destination}:{port}", path)],
        captured_at=captured_at, destination_port=port,
    )
