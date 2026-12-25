"""Collect only bounded timing records, never raw Ansible logs or arguments."""
import json
import os
from pathlib import Path
import statistics
import sys


def extract(lines):
    record = {"plays": [], "receipts": []}
    for line in lines:
        if line.startswith("OCPP_PHASES "):
            record["plays"].append(json.loads(line.removeprefix("OCPP_PHASES ")))
        elif line.startswith("OCPP_TOTAL "):
            record["total"] = json.loads(line.removeprefix("OCPP_TOTAL "))
        elif line.startswith(("OCPP deployment finished in ", "OCPP critical handoff time",
                              "TIMING HANDOFF PHASE [")):
            record["receipts"].append(line.rstrip())
    return record


def summarize(records):
    groups = {}
    for r in records:
        if r["status"] or "total" not in r:
            continue
        group = groups.setdefault((r["variant"], r["label"]), {})
        for key in ("elapsed_ms", "handoff_ms"):
            if r["total"][key] is not None:
                group.setdefault(key, []).append(r["total"][key])
        for play in r["plays"]:
            for phase, counts in play.items():
                group.setdefault("task_" + phase + "_ms", []).append(counts["elapsed_us"] / 1000)
            config = play.get("configuration", {})
            if "by_source_us" in config:
                components = {}
                for source, elapsed in config["by_source_us"].items():
                    key = source.split(":", 1)[0]
                    components[key] = components.get(key, 0) + elapsed
                if sum(components.values()) != config["elapsed_us"]:
                    raise ValueError("configuration timings do not reconcile")
                for key, elapsed in components.items():
                    group.setdefault("config_" + key + "_ms", []).append(elapsed / 1000)
    for (variant, label), metrics in sorted(groups.items()):
        for metric, samples in sorted(metrics.items()):
            print(variant, label, metric, len(samples), statistics.median(samples),
                  min(samples), max(samples))


if __name__ == "__main__":
    path = Path(os.environ["CSMS_EVIDENCE"])
    if sys.argv[1] == "summary":
        summarize(map(json.loads, path.read_text().splitlines()))
    else:
        label, status, receipt = sys.argv[1:]
        with open(receipt, errors="replace") as stream:
            record = extract(stream)
        record.update(label=label, status=int(status), variant=os.getenv("VARIANT", "candidate"),
                      trial=os.getenv("TRIAL", "1"))
        if os.getenv("BASELINE"):
            record["baseline"] = os.environ["BASELINE"]
        with path.open("a") as output:
            print(json.dumps(record), file=output)
        # The actual PR base in schema_aware_upgrade can predate structured timing.
        if label != "clean-install" or os.getenv("VARIANT"):
            if not record["plays"] or record.get("total", {}).get("exit_code") != int(status):
                raise SystemExit("Missing phase evidence or incorrect deploy status")
        if os.getenv("VARIANT") and label in {
            "clean-install", "unchanged-reinstall", "same-schema-activation", "schema-advance",
        } and not int(status):
            config = record["plays"][0]["configuration"]
            detail = config["by_source_us"]
            seen = {key.split(":", 1)[0] for key in detail}
            required = {"discover", "boot", "receiver", "socket"}
            if record["variant"] == "after":
                required.add("unit_check")
                if ("provision" in seen) != (label in {"clean-install", "schema-advance"}):
                    raise SystemExit("Unexpected Discover provisioning path: " + label)
            if sum(detail.values()) != config["elapsed_us"] or not required <= seen:
                raise SystemExit("Missing or inconsistent configuration evidence")
