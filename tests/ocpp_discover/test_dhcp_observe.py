import json

import pytest

from ocpp_discover import __main__, dhcp_observe


def packet(kind, *, xid="12ab", mac="02:00:00:00:00:01"):
    request = kind in {"Discover", "Request"}
    src, dst = ("0.0.0.0.68", "255.255.255.255.67") if request else ("192.0.2.1.67", "255.255.255.255.68")
    op = f"Request from {mac}" if request else "Reply"
    return (
        "IP (tos 0x0, ttl 64, id 0, offset 0, flags [none], proto UDP (17), length 328)\n"
        f"    {src} > {dst}: BOOTP/DHCP, {op}, length 300, xid 0x{xid}, Flags [Broadcast]\n"
        f"          Client-Ethernet-Address {mac}\n"
        f"            DHCP-Message (53), length 1: {kind}\n"
    )


def test_retransmissions_require_matching_phase_client_and_transaction():
    attempts = packet("Discover") * 2 + packet("Request") * 2
    unrelated = packet("Offer", xid="12ac") + packet("ACK", mac="02:00:00:00:00:02")
    result = dhcp_observe.summarize(attempts + unrelated + packet("Offer"))
    assert result == {
        "status": "repeated_requests_without_reply",
        "client_packets": 4,
        "request_groups_with_reply": 1,
        "repeated_request_groups_without_reply": 1,
    }


@pytest.mark.parametrize("reply", ["ACK", "NACK"])
def test_server_response_does_not_imply_lease(reply):
    result = dhcp_observe.summarize(packet("Request") * 2 + packet(reply))
    assert result["status"] == "dhcp_activity_observed"
    assert result["request_groups_with_reply"] == 1


def test_empty_capture_and_unrelated_packets_do_not_imply_dhcp_failure():
    assert dhcp_observe.summarize("ARP, Request who-has 192.0.2.2")["status"] == "no_client_dhcp_observed"
    assert dhcp_observe.summarize(packet("Discover"))["status"] == "dhcp_activity_observed"


@pytest.mark.parametrize("interface, seconds", [("any", 15), ("-i", 15), ("eth0", 0), ("eth0", float("nan")), ("eth0", 31)])
def test_rejects_unbounded_or_all_interface_capture(interface, seconds):
    with pytest.raises(ValueError):
        dhcp_observe.observe(interface, seconds)


def test_public_cli_uses_bounded_filtered_capture_and_outputs_counts(monkeypatch, capsys):
    def capture(argv, seconds):
        assert argv[argv.index("-i") + 1] == "eth0"
        assert "-p" in argv and argv[argv.index("-c") + 1] == "256"
        assert argv[-1] == "ip and udp and (port 67 and port 68)"
        assert seconds == 4
        return packet("Discover") * 2

    monkeypatch.setattr(dhcp_observe, "_bounded_tcpdump", capture)
    assert __main__.main(["dhcp-observe", "--interface", "eth0", "--seconds", "4"]) == 0
    output = capsys.readouterr().out
    assert "02:00:00:00:00:01" not in output
    assert json.loads(output)["repeated_request_groups_without_reply"] == 1
