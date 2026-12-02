import importlib.util
from pathlib import Path
import struct
import time

import pytest

SPEC = importlib.util.spec_from_file_location(
    "charger_network_sntp", Path(__file__).resolve().parents[1] / "scripts/charger_network_sntp.py"
)
sntp = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(sntp)


def test_reply_copies_originate_and_reports_stratum():
    now = time.time_ns()
    request = bytes([0x23]) + bytes(39) + sntp.stamp(now)
    reply = sntp.response(request, now, (3, bytes([1, 2, 3, 4]), now, 2))
    assert len(reply) == 48
    assert reply[:2] == bytes([0x24, 3])
    assert reply[24:32] == request[40:48]
    assert reply[32:40] == sntp.stamp(now)
    assert struct.unpack("!II", reply[40:48])[0] >= struct.unpack("!II", reply[32:40])[0]


@pytest.mark.parametrize("request", [b"", bytes(48), bytes([0x24]) + bytes(47)])
def test_bad_requests_are_rejected(request):
    with pytest.raises(ValueError):
        sntp.response(request, time.time_ns(), (2, bytes(4), 0, 0))
