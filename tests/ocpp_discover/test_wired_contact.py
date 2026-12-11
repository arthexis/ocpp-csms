from subprocess import CompletedProcess

import pytest

from ocpp_discover import wired_contact


def syn(port, *, peer="10.74.1.2", target="10.74.2.2"):
    return f"12:00:00.000001 IP {peer}.41001 > {target}.{port}: Flags [S], seq 1\n"


def test_auto_wired_candidate_excludes_ineligible_endpoints(monkeypatch):
    listeners = "LISTEN 0 128 0.0.0.0:8080 0.0.0.0:*\n"
    monkeypatch.setattr(wired_contact.subprocess, "run",
                        lambda args, **kwargs: CompletedProcess(args, 0, listeners))
    observed = (
        syn(8000) * 2 + syn(8080) * 2 + syn(22) + syn(443) + syn(9000)
        + syn(8888, target="10.74.3.2") + syn(8888, peer="10.74.2.2")
    )
    assert wired_contact._automatic_endpoint(
        observed, {"10.74.2.2"}, {"10.74.2.2", "10.74.3.2"}, 9000,
    ) == ("10.74.1.2", "10.74.2.2", 8000)


@pytest.mark.parametrize("other", [syn(8001), syn(8000, peer="10.74.1.3")])
def test_auto_wired_candidate_defers_ambiguous_observation(monkeypatch, other):
    monkeypatch.setattr(wired_contact.subprocess, "run",
                        lambda args, **kwargs: CompletedProcess(args, 0, ""))
    with pytest.raises(RuntimeError, match="ambiguous_wired_endpoints"):
        wired_contact._automatic_endpoint(
            syn(8000) * 2 + other, {"10.74.2.2"}, {"10.74.2.2"}, 9000,
        )
