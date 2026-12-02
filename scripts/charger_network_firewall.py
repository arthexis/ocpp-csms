"""Reconcile one nftables table; never reload the host firewall."""
import hashlib
import json
from pathlib import Path
import subprocess
import tempfile

NFT = "/usr/sbin/nft"
TABLE = ("inet", "ocpp_charger_egress")
CONFIG = Path("/etc/ocpp-charger-egress.nft")
STATE = Path("/var/lib/ocpp-charger-network")


def run(*args, **kwargs):
    return subprocess.run([NFT, *args], text=True, capture_output=True, **kwargs)


def fingerprint(value):
    return hashlib.sha256(value.encode()).hexdigest()


def snapshot():
    tables = run("list", "tables", check=True).stdout.splitlines()
    if "table inet ocpp_charger_egress" not in tables:
        return None
    return run("-s", "list", "table", *TABLE, check=True).stdout


def apply():
    desired = CONFIG.read_text()
    previous = snapshot()
    receipt = STATE / "firewall.json"
    expected = {"config": fingerprint(desired), "live": fingerprint(previous or "")}
    if previous is not None and receipt.exists() and json.loads(receipt.read_text()) == expected:
        print("unchanged")
        return
    if previous is not None:
        (STATE / "firewall.previous.nft").write_text(previous)
    else:
        (STATE / "firewall.previous.nft").unlink(missing_ok=True)
    payload = ("delete table inet ocpp_charger_egress\n" if previous is not None else "") + desired
    with tempfile.NamedTemporaryFile(mode="w", prefix="ocpp-nft-", suffix=".nft") as candidate:
        candidate.write(payload)
        candidate.flush()
        run("-c", "-f", candidate.name, check=True)
        run("-f", candidate.name, check=True)
    actual = snapshot()
    if actual is None:
        raise RuntimeError("dedicated policy missing after apply")
    receipt.write_text(json.dumps({"config": fingerprint(desired), "live": fingerprint(actual)}))
    print("changed")


if __name__ == "__main__":
    apply()
