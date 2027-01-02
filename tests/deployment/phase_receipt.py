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
        elif line.startswith("ANSIBLER_TOTAL "):
            total = json.loads(line.removeprefix("ANSIBLER_TOTAL "))
            record["total"] = total | {"handoff_ms": total["critical_ms"]}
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
            if key == "handoff_ms" and r["label"] == "clean-install":
                # Legacy baseline measured startup, not verified interruption.
                if r["total"].get("schema") != "ansibler/timing/v1" and r["total"][key] is not None:
                    group.setdefault("legacy_startup_ms", []).append(r["total"][key])
                continue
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


BENCHMARK_LABELS = (
    "clean-install", "unchanged-reinstall", "stage",
    "same-schema-activation", "schema-advance",
)


def validate_benchmark_pairs(pairs):
    """Require one complete before/after pair, once each and in order."""
    records = []
    for pair, variants in (("1", ("before", "after")),):
        expected = [(variant, pair, label) for variant in variants for label in BENCHMARK_LABELS]
        rows = list(pairs[pair])
        observed = [(r["variant"], r["trial"], r["label"]) for r in rows]
        if observed != expected:
            raise ValueError("missing, duplicated or misordered benchmark sample")
        for row in rows:
            total = row.get("total", {})
            common = row["variant"] == "after"
            handoff = row["label"] in {"same-schema-activation", "schema-advance"} or (
                not common and row["label"] == "clean-install"
            )
            if common and (total.get("schema") != "ansibler/timing/v1"
                           or total.get("critical_status") != ("verified" if handoff else "not_applicable")):
                raise ValueError("invalid benchmark critical timing status")
            if (row["status"] != 0 or total.get("exit_code") != 0
                    or not row.get("plays")
                    or type(total.get("elapsed_ms")) is not int
                    or total["elapsed_ms"] < 0
                    or (handoff and (type(total.get("handoff_ms")) is not int
                                     or total["handoff_ms"] < 0))
                    or (not handoff and total.get("handoff_ms") is not None)):
                raise ValueError("invalid benchmark timing evidence")
        records.extend(rows)
    baselines = {r.get("baseline") for r in records}
    if len(baselines) != 1 or None in baselines:
        raise ValueError("benchmark baselines differ")
    return records


if __name__ == "__main__" and sys.argv[1] == "benchmark-summary":
    if len(sys.argv) != 3:
        raise SystemExit("Provide the benchmark pair receipts")
    pairs = {
        pair: [json.loads(line) for line in Path(filename).read_text().splitlines()]
        for pair, filename in zip(("1",), sys.argv[2:], strict=True)
    }
    records = validate_benchmark_pairs(pairs)
    print("Verified all 10 benchmark samples")
    summarize(records)
elif __name__ == "__main__":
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
            required = {"receiver", "socket"}
            if sum(detail.values()) != config["elapsed_us"] or not required <= seen:
                raise SystemExit("Missing or inconsistent configuration evidence")
