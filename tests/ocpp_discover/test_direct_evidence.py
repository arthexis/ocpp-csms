import pytest

from ocpp_discover.direct_evidence import DirectEndpoint, select_endpoint


def packet(port, *, time="12:00:01", peer="192.0.2.20", target="192.0.2.1", flags="S"):
    return f"{time}.000000 IP {peer}.42000 > {target}.{port}: Flags [{flags}], seq 2\n"


def select(capture):
    return select_endpoint(capture, peer_ip="192.0.2.20", target_ip="192.0.2.1", listen_port=9000)


@pytest.mark.parametrize("port", [1, 80, 443, 8000, 8888, 8900, 65535])
def test_port_is_not_a_protocol_or_admission_gate(port):
    assert select(packet(port) + packet(port, time="12:00:03")) == DirectEndpoint("192.0.2.20", "192.0.2.1", port)


def test_ignores_other_peers_already_working_listener_and_non_initial_syn():
    capture = packet(8000, peer="192.0.2.99") + packet(8000, target="192.0.2.99")
    capture += packet(8000, flags="S.") + packet(9000) + packet(9000)
    assert select(capture) is None


def test_rejects_ambiguous_direct_ports_even_if_only_one_retries():
    with pytest.raises(ValueError, match="ambiguous_direct_tcp_destinations"):
        select(packet(8000) + packet(8000) + packet(8900))


def test_retry_is_bounded_and_midnight_wrap_is_supported():
    assert select(packet(8000) + packet(8000, time="12:00:40")) is None
    assert select(packet(8000, time="23:59:59") + packet(8000, time="00:00:03"))


def test_cli_limits_the_capture_and_reports_only_unproven_candidate(monkeypatch, capsys):
    from ocpp_discover import __main__, direct_evidence

    def capture(command, seconds):
        assert command[-1].startswith("ip and src host 192.0.2.20 and dst host 192.0.2.1")
        assert command[command.index("-c") + 1] == "256"
        assert seconds == 5
        return packet(8000) * 2

    monkeypatch.setattr(direct_evidence, "_bounded_tcpdump", capture)
    assert __main__.main(["direct-observe", "--interface", "eth0", "--peer-ip", "192.0.2.20",
                          "--target-ip", "192.0.2.1", "--seconds", "5"]) == 0
    assert capsys.readouterr().out == '{"status": "tcp_candidate_unproven", "destination_port": 8000}\n'
