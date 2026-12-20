# Deployment refactor: isolated CI evidence

Tracking: [#428](https://github.com/arthexis/ocpp-csms/issues/428).

## Before/after measurements

The figures below come from the actual `OCPP deployment finished in` and
`OCPP critical handoff time` receipts in successful GitHub-hosted integration
jobs. Compare identical scenarios, not field deployments. These are single
observations on separate hosted runners; runner load, package caches and
network conditions vary. They do not establish a production performance SLA.

| Scenario | P0/P1.1 total | P3 total | P0/P1.1 handoff | P3 handoff |
| --- | ---: | ---: | ---: | ---: |
| Clean install of the PR base (same-schema job) | 71 s | 48 s | 4.411 s | 2.423 s |
| Same-schema candidate upgrade | 51 s | 31 s | 3.713 s | 2.401 s |
| Unchanged candidate reinstall | 35 s | 24 s | n/a | n/a |
| Stage-only, already active revision | 14 s | 11 s | n/a | n/a |
| Stage-only, independent dependency version | 28 s | 16 s | n/a | n/a |
| Clean install of the PR head (schema-advance job) | 64 s | 47 s | 3.376 s | 2.627 s |
| New-schema candidate upgrade (synthetic fixture) | 51 s | 36 s | 3.551 s | 2.700 s |

Sources: [baseline same-schema job](https://github.com/arthexis/ocpp-csms/actions/runs/50651689327/job/156294538760),
[baseline schema-advance job](https://github.com/arthexis/ocpp-csms/actions/runs/50651689327/job/156294538770),
[P3 same-schema job](https://github.com/arthexis/ocpp-csms/actions/runs/50675072599/job/156367698930),
[P3 schema-advance job](https://github.com/arthexis/ocpp-csms/actions/runs/50675072599/job/156367698929).
The later diagnostics ACL/systemd identity correction is a separate source fix;
these measurements precede it. Handoff is stop-requested to verified
recovery, not a continuous measurement of charger availability.

## Acceptance matrix

Both cited runs passed real APT failure/retry, same-schema SQLite and
export preservation, stage dependency isolation and incompatible-wheel
rejection, schema advancement/downgrade protection, pre-writer rollback,
post-writer fail-forward (isolated Discover lifecycle), MCP publication,
and bounded uninstall preserving unrelated configuration and durable data.

P4 adds explicit timing receipt assertions for clean install, schema
upgrade, same-commit reinstall and stage-only. An absent/invalid receipt
fails the test; no absolute runner-speed threshold is imposed. No-op and
stage-only must preserve the live PID, pointer and database identity and
must not report a handoff. Active release checks resolve the Git revision,
current symlink, systemd executable and application status independently.
The final uninstall fixture also reinstalls the candidate and checks the
retained SQLite inode, restored diagnostics socket and unrelated evidence.
No field rollout is part of these CI checks.

CI-only Discover fixtures live under `tests/deployment/fixtures/`, require
the explicit disposable hosted-runner gate and dedicated dummy interface,
and set their controller source root explicitly. Production playbooks and
these fixtures both receive Ansible syntax and lint validation.

## Critical handoff optimization (001 canary baseline)

The P2/P3 operational validation on gway-001 reported a 29.880 s
stop-request-to-verified-service handoff, versus 16.618 s in the preceding
observation. Stage-only was 176 s, full deployment 249 s, and unchanged
deployment 177 s. These are individual field observations, not a controlled
benchmark; no charger was attached and continuous socket downtime was not
measured. See the operational evidence in [#428](https://github.com/arthexis/ocpp-csms/issues/428#issuecomment-7895657331).

Move selection assertions, service-user path/schema/WAL preflight, the full
diagnostic CLI (including historical charger/RFID queries), and root-owned
unit staging before provider withdrawal and Discover quiescence. The pending
unit is not a loadable systemd unit; only publish it by same-directory rename
once the old writer is stopped. Publish and daemon-reload together, leaving
the writer-start boundary explicit. A matching live unit needs no publication.

Retain one authoritative service-user SQLite verification after stop:
identity, current schema, WAL, full integrity and a successful
`BEGIN IMMEDIATE` followed by rollback, all in one connection. The preflight
intentionally does not take a writer lock; never promote, migrate or create
a database in the final gate. The first possible candidate writer start still
blocks automatic rollback.

Use one bounded task for TCP listener readiness and actual runtime status
from the immutable release, checking PID-based running state, startup evidence,
schema and storage health rather than repeating historical charger enumeration
after start. Keep both checks inside the same stop-to-health timing receipt;
preparation and release pointer/provider publication remain outside it.
Retain the original phase names for comparing stop, storage, systemd,
startup and health across deployments. The combined status check now has a
separate configurable `ocpp_csms_status_timeout` (30 s default).

These changes are intended to reduce offline Ansible round trips and
diagnostic work. Field improvement remains unmeasured until a controlled
canary rollout; compare the full timing receipt and phase breakdown, and
measure independent listener downtime during that rollout if practical.
