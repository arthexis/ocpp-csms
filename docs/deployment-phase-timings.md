# Deployment timing and reuse (#440)

For install, stage and expose, deploy.sh emits OCPP_TOTAL on stdout after
cleanup, including owner lock admission and any exposure refresh. elapsed_ms
uses the monotonic clock. exit_code preserves the wrapper result. handoff_ms
is null without a verified stop-to-health receipt, including an unchanged
reinstall. It includes Ansible overhead and can include initial startup with
no incumbent. It cannot measure charger-visible disruption. The human-readable
install and handoff receipts remain available.

OCPP_PHASES contains summed monotonic task microseconds and outcome counts
for each playbook invocation on localhost. Skipped tasks include their
condition evaluation. Phases can be absent when a branch is never entered.
Handoff tasks and health are separate buckets. The verified interval overlaps
both and must never be added to the total. Process startup, orchestration and
wrapper work explain gaps. Recovery and cleanup tasks are counted even after
a failed writer transition. An abruptly killed process may lack final stats.
No deployment log is installed. Only restricted CI fixtures retain JSONL.

## Local experiment

On one disposable x86-64 host, Python 3.12 and ansible-core 2.17.14, run
the revision command, capture fact, base directory tasks and release stat
from release_prepare.yml in a localhost play with facts disabled and a
temporary service home. Exclude the privileged policy include. Initialize
once, then run five warm plays per variant. Baseline dba72be. Times in
seconds, median [min, max], with task lines rounded to hundredths.

| Work | Before | After |
| --- | --- | --- |
| Revision | 0.52 [0.38, 1.11] | 0.64 [0.52, 0.72] |
| Capture fact | 0.02 [0.02, 0.03] | 0.02 [0.02, 0.03] |
| Inspect and converge five directories | 1.44 [1.29, 2.68] | 0.40 [0.39, 0.45] |
| Release stat | 0.48 [0.41, 0.62] | 0.45 [0.34, 0.52] |
| Whole measured play | 3.059 [2.913, 4.498] | 2.223 [2.021, 2.484] |

The repeated directory loop dominated this slice. Revision resolution is now
its largest task. Cold creation still pays for the file loop plus one probe.
The one initialization per variant took 2.878 and 4.003 seconds respectively.
These observations exclude package builds, systemd and downtime.

The target checks all five paths again using lstat. Missing or wrong-mode
directories fall back to the original file loop. A substituted link or file
fails closed. The revision-specific runtime already avoids rebuilding on a
hit. Never cache pip check, runtime ownership/imports, service configuration,
MCP authorization, Reports access, live writer state or storage checks.
No stage receipt is trusted as authority. Lock, recovery and writer gates
remain in place.

## Hosted evidence

The benchmark uses one fresh hosted VM in before/after/after/before order,
with the unconditional file loop restored only in temporary baseline worktrees.
Each trial covers a fresh release and data root, unchanged reinstall, staging
and same-schema activation with a damaged candidate unit, then unstaged schema
advance. Managed uninstall and retention of the previous data directory
separate trials. OS packages and caches can remain warm. Compare the printed
sample count, median, minimum and maximum in milliseconds by variant and label.
The phases-* artifacts retain plays, wrapper totals, receipts and status,
including APT and writer fault fixtures. A historical PR base can have only
legacy receipts. Timings are observations, never speed thresholds.
