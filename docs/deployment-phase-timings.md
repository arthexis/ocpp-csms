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
Metrics prefixed task_ sum task execution. Only handoff_ms measures the
verified critical interval.
The phases-* artifacts retain plays, wrapper totals, receipts and status,
including APT and writer fault fixtures. A historical PR base can have only
legacy receipts. Timings are observations, never speed thresholds.

## Hosted pilot

[Run 51648759337](https://github.com/arthexis/ocpp-csms/actions/runs/51648759337)
used two samples per variant. Read the verified interval from the raw
OCPP_TOTAL records. The pilot summary used the same key for task sums and
verified intervals, corrected by the task_ prefix in subsequent runs.

| Seconds, median [range] | Before | After |
| --- | --- | --- |
| Clean | 49.621 [44.121–55.121] | 44.824 [44.513–45.135] |
| Unchanged | 30.185 [29.974–30.395] | 30.568 [28.381–32.755] |
| Stage | 22.643 [22.346–22.939] | 21.324 [20.819–21.828] |
| Activation | 34.607 [33.101–36.113] | 33.015 [31.855–34.174] |
| Paired stage + activation | 57.250 [55.447–59.052] | 54.338 [52.674–56.002] |
| Verified activation interval | 2.115 [2.065–2.164] | 2.090 [2.024–2.155] |
| Schema advance | 43.487 [42.493–44.480] | 41.222 [40.070–42.373] |

Activation wheel/release tasks declined from 2.260 to 1.416 s. Configuration
(9.359 s) and preflight (8.661 s) dominated the remaining activation work.
The unchanged result varied in both directions. Small samples and warm caches
limit causal claims, particularly for clean installs and the verified interval.

## Discover preflight follow-up

For the next comparison the benchmark uses the qualification tasks from
#441 (4af9c6c) only in its disposable before worktrees. Both variants keep
the batched release directory checks. The earlier hosted pilot above measured
a different change. Compare task_preflight_ms within a single job.

The five Discover footprint paths were used for existence only. Each
qualification now reads all five with lstat in one target invocation, even
if the unit already exists. Dangling links still count. Only ENOENT means
absent. Keep the separate no-follow marker stat, owner/mode checks, content
validation, live systemd state inspection and final busy-job checks.
No results carry over from pre-APT to post-APT or between invocations.

With ansible-core 2.17.14 on localhost, a disposable unit file, state
directory, dangling runtime link and two absent paths, the summed task
times for these five inspections were 1.835 s [1.33–2.02] before and
0.645 s [0.50–0.70] after (six per variant in repeated ABBA order).
This isolated probe omitted privilege escalation and systemd. It estimates
module overhead only. Use hosted runs for the complete deployment.

## Wheel preparation follow-up

For wheel preparation the hosted before worktrees use release_build.yml
from #442 (7075e86). Preflight and all subsequent verification are identical.
Compare task_wheel_release_ms and task_dependencies_ms on fresh releases,
along with the total. A staged activation or unchanged reinstall exercises
the existing release path and should perform no build.

The missing-release path combines three layout tasks into one and four
backend/build/selection tasks into one. Each revision still gets its own
standard Python venv. Use absolute canonical release directories with the
standard venv and wheels children. The layout task fails if the revision
appears after the initial stat. Inspect a failed inactive revision before
using guarded prune. No automatic replacement or copying from current.

The existing build environment still converges against project metadata.
The isolated backend check runs before pip wheel. Only a newly produced,
single regular application wheel in the original directory can reach the
installer. Package index policy, pip check, import ownership, Reports and
the live handoff gates remain independent checks. No build or validation
result is cached by this optimization.
