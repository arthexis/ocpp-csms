# Everyday operation and command reference

[Operator handbook](operations.md)

Start with read-only observations. Obtain authorization and verify charging state before live commands.

## Find a command by intent

| Task | Start here |
| --- | --- |
| Observe charger state | [Status](#status-and-charger-views), [inspect](#inspect-read-only-charger-investigation) |
| Investigate a session | [Events](#transactions-and-events), [faults](#fast-fault-investigation), [transaction explanation](#explain-a-transaction) |
| Check history and energy | [Operational reports](#operational-reports) |
| Manage settings and RFID | [Configuration](#configuration), [RFID](#rfid-authorization) |
| Send a live operation | [Remote control](#remote-start-stop-and-reset) |
| Collect an archive | [Diagnostics](diagnostics.md) |

Stored evidence commands do not contact chargers. Live queries such as
default inspect send OCPP but do not change configuration. Control commands
may interrupt charging. Obtain authorization and verify charger and connector.
After a timeout inspect evidence before retrying; missing reply does not prove non-execution.

## Commands

Run `ocpp-csms --help` for the authoritative current surface.


Use `diagnose` for charger diagnostics and `avail` or `availability` for availability control. Maintenance commands accept `--cp`; `-j`/`--json` emits a machine-readable response. An accepted OCPP request acknowledges
submission, **not** physical completion. `Scheduled` availability means the
requested change is pending. Firmware update requires explicit `--confirm`;
`diagnose --location URL` requires a charger-reachable upload URL. Transfer URLs must
use HTTP(S) or FTP(S) without fragments, and retry values cannot be negative.


Common operations include:

```text
ocpp-csms status [--cp CHARGER]
ocpp-csms status --charging
ocpp-csms cps [--charging] [--json]
ocpp-csms cps ...
ocpp-csms cp CHARGE_POINT [--json]
ocpp-csms cp CHARGE_POINT [--json]
ocpp-csms txn [ID] [--active|--last] [--cp CHARGE_POINT] [-c N|--connector N] [--events]
ocpp-csms txn ...
ocpp-csms rfid report [RFID]
ocpp-csms rfid export [--cp CHARGER]
ocpp-csms rfid version [--cp CHARGER]
ocpp-csms rfid clear [--cp CHARGER]
ocpp-csms config [KEY ...] [--cp CHARGE_POINT]
ocpp-csms config download [--cp CHARGER] [--show-sensitive] [--json] [--output FILE]
ocpp-csms profile templates
ocpp-csms profile help TEMPLATE
ocpp-csms profile send max-power --watts WATTS [--start ISO-8601] [--cp CHARGE_POINT]
ocpp-csms profile composite [--cp CHARGE_POINT] [-c N|--connector N] [--duration SECONDS] [-T|--local-time] [--json]
ocpp-csms profile clear ...
ocpp-csms txn start [--cp CHARGE_POINT] [-c N|--connector N] [--rfid TAG]
ocpp-csms txn stop ID
ocpp-csms reset [--cp CHARGER] [--hard]
ocpp-csms events [--cp CHARGER] [--since TIME] [--until TIME] [-n VALUE|--limit VALUE]
ocpp-csms report [--since TIME] [--until TIME] [--cp CHARGE_POINT] [--selection legacy|start|completion|activity] [--json]
ocpp-csms alerts [--cp CHARGER] [--since TIME] [--until TIME] [-n VALUE|--limit VALUE] [-N] [--json]
ocpp-csms explain --cp CHARGER --at TIME [--minutes N]
```

### Field maintenance (OCPP 1.6J)

Use the existing Unix control socket to send one-shot maintenance requests to a connected charge point.
Omit `--cp` when only one charge point is connected; otherwise specify `--cp ID` .

```bash
ocpp-csms trigger heartbeat
ocpp-csms trigger status -c 1
ocpp-csms trigger meter -c 1
ocpp-csms avail disable -c 2
ocpp-csms avail enable -c 2
ocpp-csms avail disable  # connector 0: whole charge point
ocpp-csms unlock -c 1
```

Trigger supports `boot`, `heartbeat`, `status`, `meter`, `diagnostics`, and `firmware` when the charge point supports them; `-c` applies to status and meter only. Both `avail` and `availability` select availability control. Availability returns `Accepted`, `Rejected`, or `Scheduled`; Scheduled means the charger has deferred the change (typically until an active transaction finishes). Unlock requires a physical connector ID greater than zero. All commands support `--json` for the raw OCPP response. A charger accepting a request does **not** prove the physical action completed; inspect subsequent events and connector status.

### Capability inspection and reconciliation

```bash
ocpp-csms capabilities [--cp CP001] [--json]
ocpp-csms reconcile [--cp CP001] [-c 1] [--json]
ocpp-csms rfid cache clear [--cp CP001]
```

`capabilities` fetches `SupportedFeatureProfiles` from a connected charge point, labeling features **Advertised**, **Not advertised**, or **Unknown**. Advertised features are not necessarily verified as operational. `reconcile` is a **read-only local snapshot** of stored connector notifications and open transaction archives; it does not interrogate the charger, assert physical state, infer missing StopTransaction frames, or modify transactions. Disconnected charge points are marked uncertain. `rfid cache clear` issues OCPP `ClearCache`, and does not change the charger local authorization list managed by `rfid clear`.

### Status and charger views

`cp` shows one charge point and its connectors; `cps` lists charge points. `-c` aliases `--connector`, and `--cp` selects a charge point.

### Transactions and events

`txn start` and `txn stop ID` are the canonical remote control operations, with immediate dispatch. Transaction stop requires a positional ID. `txn ID`, `txn --active`, and other history queries remain unchanged.


`txn` exposes transaction history and active/last transaction views. `events` exposes recorded runtime and OCPP evidence, while `explain` provides a time-centered diagnostic view for a charger. Event-specific `--txn` filters are unchanged.

By default, `events` shows the latest **200 events**. Use `--exclude He,Me` to hide actions whose names contain any comma-separated fragment (such as `Heartbeat` and `MeterValues`), or `--only vaL,beAt` to show only matching actions. Matching is case-insensitive and substring-based; filters apply before the count limit and also work with `--follow`. When both are provided, `--exclude` takes precedence. `-n` and `--limit` are interchangeable: an integer caps the number of matching events, while a duration (`s`, `m`, `h`, `d`, or `w`, case-insensitive) returns **all** events in that time window without a count cap. `--since` and `--until` accept either relative durations such as `3d` or ISO-8601 timestamps. A duration limit ends at `--until` when given, otherwise at the current UTC time; `--since` further restricts the window. The latest events are selected first and printed chronologically. Compact grouping and JSON output use the same filters. The default text timeline groups adjacent routine `MeterValues` requests and their empty acknowledgements for the same charge point, connector, and transaction (e.g. `MeterValues C1 tx=42 ↔ ×4`). This is an observed adjacent exchange, not a protocol-message-ID correlation. Unmatched or unusual records remain visible, and grouping never changes the underlying event count or time-window boundaries. Use `--detail` to inspect individual event detail; check command help for the available output flags; `--json` and `--raw --json` retain ungrouped machine-readable evidence. `explain` uses the same compact text formatter.

```bash
ocpp-csms events                       # latest 200 events
ocpp-csms events -n 50                 # latest 50 events
ocpp-csms events -n 1d                 # all events from the last day
ocpp-csms events --since 3d            # all events within three days
ocpp-csms events --since 3d -n 1d      # all events within the last day
ocpp-csms events --until 2d -n 1d      # events from 3 to 2 days ago
ocpp-csms events -n 1.5h --json        # JSON events from the last 90 minutes
```

### Vendor DataTransfer (OCPP 1.6J)

Send opaque vendor-specific strings over the existing charge-point WebSocket:

```bash
ocpp-csms data-transfer send --cp CP001 --vendor com.example.vendor --message-id diagnostic --data '{"value":1}'
ocpp-csms data-transfer send --vendor com.example.vendor --data 'opaque text' --json
```

`--data` is transmitted as a string without interpreting or transforming its contents. The charger may respond with `Accepted`, `Rejected`, `UnknownVendorId`, or `UnknownMessageId`; only `Accepted` is considered successful. Incoming charger-originated DataTransfer messages are recorded in the existing evidence store and acknowledged with `UnknownVendorId` by default; they **never execute arbitrary vendor operations**. No vendor-specific plugins, new services, or schema changes are introduced.

### OCPP reservations

Use `reserve` to list recorded reservations, `reserve ID` to inspect historical evidence, `reserve create` to send OCPP `ReserveNow`, and `reserve cancel ID` to cancel. Reservation IDs are operator-supplied positive integers, unique for the charger. Connector 0 lets the charger choose any connector. The charger must support reservations; an `Accepted` response acknowledges the request, not guaranteed future availability.

```bash
ocpp-csms reserve --cp CP001
ocpp-csms reserve 42 --json
ocpp-csms reserve create --cp CP001 -c 1 --rfid ABC123 --id 42 --until 1h
ocpp-csms reserve cancel 42 --cp CP001
```

Optional `--parent-rfid` maps to `parentIdTag`. Requests and responses use the existing OCPP evidence store. Reservation creation does not require a new service, scheduler, or local booking database. A reservation ID must be tracked by the operator for cancellation.

### Firmware management (OCPP 1.6J)

`UpdateFirmware` tells a connected charge point to retrieve a firmware image from a charger-reachable external URL. This may interrupt charging or reboot the charger. An explicit `--confirm` is required; retrieval is requested immediately.

```bash
ocpp-csms firmware update --location https://example.org/fw.bin --confirm
ocpp-csms firmware update --cp CP001 --location https://example.org/fw.bin --confirm
ocpp-csms firmware status --cp CP001
ocpp-csms firmware history --cp CP001 --since 7d
```

The CLI also supports `--retries`, `--retry-interval`, and `--json`. The OCPP `UpdateFirmware.conf` is an empty acknowledgement and **does not establish successful downloading or installation**. `firmware status` and `firmware history` inspect recorded `FirmwareStatusNotification` observations; no polling service or firmware hosting is installed. Firmware URLs are redacted in event evidence, including user info, path, and query tokens. Validate vendor/model compatibility and the charger's supported retrieval protocol before submitting an update.

### Charger diagnostic upload requests

`ocpp-csms diagnose` reads stored diagnostic evidence by default and sends **no OCPP request**. Use `--list` to request the same history view explicitly, or `--location URL` to send OCPP 1.6 `GetDiagnostics` to a connected charge point. The upload URL must be reachable by the **charger**; an external server receives uploads.

```bash
ocpp-csms diagnose --cp CP001
ocpp-csms diagnose --cp CP001 --list -n 20 --json
ocpp-csms diagnose --cp CP001 --location https://uploads.example.org/charger
ocpp-csms diagnose --cp CP001 --location https://uploads.example.org/charger --since 1d --until now --retries 2 --retry-interval 30
```

The old `diag request`, `diag history`, and `diagnostics` commands have been removed. Request evidence redacts upload credentials, path, and query strings. History reads stored GetDiagnostics requests/responses and DiagnosticsStatusNotification events. It does **not** establish strict request-to-notification correlation because persisted events lack OCPP message IDs, and an `Uploaded` notification does not prove the destination received the file. A future optional CSMS-managed diagnostic receiver provisioned by Ansible is outside this PR.

### Incoming maintenance notifications

The CSMS accepts and records OCPP 1.6 `DiagnosticsStatusNotification` and `FirmwareStatusNotification`, including unsolicited notifications. Their status transitions are available in `events`; `UploadFailed`, `DownloadFailed`, and `InstallationFailed` additionally appear in `alerts`. Ordinary progress is not an alert. These handlers only acknowledge and preserve evidence; they do not request diagnostics, host uploads, or initiate firmware updates.

### Alerts

`alerts` shows exceptional recorded events as individual occurrences, without
compact grouping. It shares the relative/ISO time and count/duration limit
semantics of `events`, including `-N/--no-limit`. The default selects the
latest 100 **matching alerts**, rather than the latest 100 unfiltered events.
Use `--cp`, a positional charge point, or the event-specific `--txn` filter to restrict
the result; `--json` exposes the versioned alert contract.

```bash
ocpp-csms alerts --since 3d
ocpp-csms alerts --since 3d -N
ocpp-csms alerts --cp CP001 --txn 123 --json
```

Ordinary charging starts remain events, not alerts.
The current classifier reports explicitly recognized faults, authorization
rejections, and disconnects; state-derived offline thresholds and recovery
correlation are future work.

### Operational reports

The default `--selection legacy` leaves the existing `ocpp-csms/report/v1`
JSON structure and historical receipt-time filtering unchanged, including the
old inclusive upper bound. New `--selection` modes opt in to corrected UTC
instant comparison and **[since, until)** (end-exclusive) boundaries:

- `start`: receipt of the transaction's start in the period; counts sessions
  initiated. An open transaction can appear.
- `completion`: receipt of `StopTransaction` in the period; counts completed
  sessions, even if they began earlier.
- `activity`: at least one **persisted inbound StartTransaction, MeterValues,
  or StopTransaction event** linked by transaction ID and charger, received
  in the period. It is an **observed-event** criterion, not an assumption
  that stale historical open transactions were physically charging.

The explicit mode is shown in JSON as `data.period.selection` and
`data.period.end_exclusive=true`. The optional
`data.subtotal.energy_basis=full_sessions_not_period_allocated` warns that
energy and duration are **full-session** totals: a transaction selected by
activity may appear on multiple days, so **never sum those daily totals as
daily kWh consumed**. Per-window energy accounting requires separate
MeterValues-based allocation. Charger health stays a current snapshot,
and the existing alert filter is unchanged. Naive timestamps are interpreted
as UTC; offset and `Z` instants are normalized before selection.

`ocpp-csms report` summarizes transactions whose start was received in the selected
period (default: last day), with individual RFID, charge point, connector, state,
measured kWh, and duration when available. The **SUBTOTAL** row gives the
period's transaction count, completed/incomplete breakdown, measured energy,
and meter coverage. Missing measurements are not treated as zero. Alerts are
counted over the selected period, while charger health is explicitly a **current**
snapshot, not a historical reconstruction.

```bash
ocpp-csms report --since 1d
ocpp-csms report --since 7d --cp CP001 --json
ocpp-csms report --since 2026-11-16T00:00:00Z --until 2026-11-17T00:00:00Z --selection completion
ocpp-csms report --since 1d --selection activity -j
```

### Configuration

`config download` issues a full OCPP `GetConfiguration` and records every returned key with both its `readonly` flag and current value.

When exactly one charger is connected, the charger ID may be omitted. With multiple connected chargers, an explicit charger is required.

Configuration commands are dispatched to the connected charge point without an inferred charger-state gate.

Sensitive values are masked by default using `[REDACTED]`. Use `--show-sensitive` only when the actual secret-bearing values are intentionally required.

Examples:

```bash
ocpp-csms config download
ocpp-csms config download --cp CHARGER
ocpp-csms config download --cp CHARGER --json
ocpp-csms config download --cp CHARGER --output charger-config.json
ocpp-csms config download --cp CHARGER --show-sensitive --output charger-config-private.json
ocpp-csms config download --cp CHARGER
```

`--output` writes a structured JSON snapshot. Human-readable terminal output remains available unless `--json` is requested.

### Remote start, stop, and reset

Remote commands are sent only to chargers connected to the current CSMS process and are never queued for later delivery. Accepted commands and resulting charger behavior are recorded as separate facts.

Remote start, stop, and reset commands have no scheduling options.

Control commands are dispatched immediately to connected chargers. There are no inferred charger-state gates or delayed/queued execution; the charger responds to each OCPP command.

Start and reset requests are dispatched to connected charge points without a busy-state gate; the charger decides whether to accept them.

### Smart Charging

The built-in `max-power` template is an Absolute `ChargePointMaxProfile` anchored by default at `2000-01-01T00:00:00Z`. The deliberately old fixed start avoids making immediate station-wide limits depend on close agreement between charger and CSMS clocks. Use `--start` with an ISO-8601 date-time including timezone to override that anchor; explicit values are normalized to UTC before being sent.

`profile composite -T` converts the returned `scheduleStart` to the CSMS host local timezone for human-readable output. JSON output remains unchanged and preserves the charger/OCPP timestamp exactly as returned.

Smart Charging is intentionally stateless on the CSMS side. The charger owns installed profiles and effective schedules; upper layers own site/business policy.

## Configure nominal charger power (metadata only)

Use `rating` to configure nominal power without changing the charger's
OCPP settings, current limit or Smart Charging profiles. This metadata is
separate from live `Power.Active.Import` samples and does not alter charging.

```sh
# With one known charger, omit --cp. Omitted --connector sets a charger-wide default.
ocpp-csms rating set --power-kw 50
# Explicit per-outlet rating:
ocpp-csms rating set --cp CP001 --connector 1 --power-kw 22
# Apply explicitly to every *currently observed* physical outlet:
ocpp-csms rating set --cp CP001 --connector all --power-kw 22
ocpp-csms rating show --cp CP001 --json
ocpp-csms rating list
ocpp-csms rating clear --cp CP001 --connector 1
```

Connector 0 is the station-wide aggregate, **not** a separate physical outlet.
A charger-wide default is shared capacity, not an independently summable
per-connector capability. A connector override takes precedence over the
default; clearing it restores the inherited default. If more than one charger
is known, `--cp` is required. `--connector all` requires observed physical
outlets (IDs greater than zero); it cannot guess unreported connectors.

Values persist under the CSMS data directory in `charger-ratings.json` and
appear as additive `rated_power_w` / `rating_scope` status-export metadata,
including same-cursor exports with no new transactions. Reports can display
them as `nominal` if measured power is unavailable or stale. No CSMS database
schema migration, restart, or OCPP control message is required.

## RFID authorization

RFID authorization is optional and file-backed. With no
`<data-dir>/rfid.csv`, every RFID remains accepted. When the file exists it
becomes the allow list and is re-read for every authorization decision, so
editing it does not require restarting the service.

The smallest valid file is one RFID per line:

```text
CARD-A
CARD-B
```

An optional header makes richer CSV files self-describing and allows columns to
be reordered:

```csv
rfid,name,enabled
CARD-A,Alice,true
CARD-B,Former employee,false
```

Without a header, extended rows use the fixed order
`rfid[,name[,enabled]]`. With a header, supported columns are `rfid`,
`name`, and `enabled`; `rfid` is required. Blank lines and lines beginning
with `#` are ignored. Duplicate RFIDs or malformed values make the file
invalid.

When `rfid.csv` is present, an enabled listed RFID is `Accepted`, an
unlisted RFID is `Invalid`, and a listed disabled RFID is `Blocked`. An
invalid authorization file fails closed as `Blocked`. The same policy is
applied to both OCPP `Authorize` and `StartTransaction`.

Human-readable `ocpp-csms status` reports one of:

```text
RFID authorization: Allow All
RFID authorization: rfid.csv (27 cards)
RFID authorization: rfid.csv (invalid)
```

Machine-readable status uses `null` when no RFID authorization file is
configured and a structured object when one is present.

`ocpp-csms rfid report` summarizes every RFID observed in transaction history,
including transaction count and total energy. The authorization columns adapt to
the sources that are actually known at report time:

- with `rfid.csv` only, `ALLOW` and `NAME` describe the current file;
- with no `rfid.csv` but a connected charger whose current local-list version
  matches accepted CSMS history, `ALLOW` and `NAME` describe that charger
  cache;
- with both a file and a known connected charger cache, `ALLOW` describes the
  file and `CACHE` describes the charger;
- an observed RFID absent from a known source shows `missing`; an unrecognized
  live charger-list version shows `unknown` for `CACHE`;
- when the charger is disconnected, or when the CSMS has never successfully sent
  it a list, charger cache columns are omitted rather than inferred from stale
  history.

When a connected charger has accepted-list history, the report also shows
`Charger local list: version N`. If `rfid.csv` is present, a `Sync:` line reports
`current`, `differs`, or `unknown` by comparing the current enabled-card
set with the stored snapshot for the charger's live list version. Supplying a
tag keeps the detailed per-RFID report:

```bash
ocpp-csms rfid report
ocpp-csms rfid report CARD-A
```

The same `rfid.csv` can be exported to a connected OCPP 1.6 charge point's
Local Authorization List:

```bash
ocpp-csms rfid export [--cp CHARGER]
ocpp-csms rfid version [--cp CHARGER]
ocpp-csms rfid clear [--cp CHARGER]
```

`export` sends only entries whose `enabled` value is true, using a Full
`SendLocalList` update. The CSMS first reads `GetLocalListVersion`, chooses a
new version that does not reuse any version previously accepted for that
charger, sends the list, and then reads the charger version again for
verification. `clear` sends an empty Full list at version 0 and verifies that
the charger reports version 0. These operations require charger support for the
optional OCPP 1.6 Local Authorization List Management feature.

Accepted lists are stored in SQLite by charger and list version, together with
the exact RFID/name snapshot that was sent, its hash, and the version reported
by the charger after the update. Rejected or failed `SendLocalList` attempts
are not stored in the RFID-list history; their OCPP request/response evidence
remains in the normal event log. Standard OCPP 1.6 exposes the current list
version but does not provide an operation to download the charger's list
contents, so the CSMS keeps this accepted-list history itself.

### Inspect (read-only charger investigation)

```bash
ocpp-csms inspect --cp CP001
ocpp-csms inspect --cp CP001 --deep
ocpp-csms inspect --cp CP001 --offline --json
ocpp-csms inspect --all
```

`status` reports existing CSMS observations without interrogating chargers. `inspect` compares stored connector/transaction observations and, by default, queries the selected connected charger for its advertised feature profiles. `--deep` additionally requests local RFID list version and a composite schedule. `--offline` performs **no** OCPP requests. Each live query has a bounded timeout (`--timeout SECONDS`) and errors are reported as unknown instead of aborting other checks. Neither command changes configuration, clears RFID caches, resets chargers, starts/stops charging, or attempts repair. Conflicts are reported as warnings; missing evidence and unsupported functionality are not automatic failures.

### Follow live OCPP events

Use `ocpp-csms events --follow` (or `events -f`) to print the initial filtered history and then stream newly persisted OCPP and runtime records until Ctrl+C. This observes the existing SQLite evidence store; it does not contact chargers, restart commands, or run a service.

```bash
ocpp-csms events -f
ocpp-csms events -f --cp CP001 --since 10m
ocpp-csms events -f --txn 42
ocpp-csms events -f --json
```

Follow mode honors existing time-window, transaction, charger and history-limit filters. With `--json`, it outputs **one JSON event per line (JSONL)** instead of the one-shot events envelope, for straightforward streaming pipelines. It tracks OCPP and runtime event IDs separately to avoid relying on globally unique IDs. Routine events are displayed using the existing human-readable formatter, with no synthetic OCPP message correlation.

### Compare charger configuration snapshots

`config diff` is read-only and uses the same JSON snapshot format as `config download`:

```bash
ocpp-csms config download --cp CP001 --output baseline.json
ocpp-csms config diff baseline.json newer.json
ocpp-csms config diff baseline.json --cp CP001
ocpp-csms config diff baseline.json --json
```

Two files are compared entirely offline. With one file, the command runs a fresh OCPP GetConfiguration query against `--cp`, or the charge point recorded in the snapshot, and compares the live response. Added, removed and changed keys are reported, including read-only flag differences. Passwords and other sensitive keys are masked in comparisons regardless of how the input snapshots were captured. Exit status: 0 for identical, 1 for differences; invalid inputs or live query errors are reported as errors. No charger configuration is modified.

### Explain a transaction

```bash
ocpp-csms txn explain 42
ocpp-csms txn explain 42 --json
ocpp-csms txn explain 42 --verbose
ocpp-csms txn explain 42 --context 5
```

`txn explain` analyzes recorded StartTransaction/StopTransaction evidence, overlapping open transactions, meter start/stop anomalies and transaction-related events. `--context MINUTES` adds nearby same-charger events, labeled contextual rather than conclusively associated. Findings distinguish observations from inferences. No active charger interrogation, new tables or automatic recovery are involved.

### List reservation evidence

```bash
ocpp-csms reserve
ocpp-csms reserve --cp CP001
ocpp-csms reserve --all --since 7d
ocpp-csms reserve --json
ocpp-csms reserve 42 --cp CP001 --json
```

This read-only command reconstructs locally observed `ReserveNow`, `CancelReservation` and reservation-associated `StartTransaction` evidence. `Requested` means the CSMS sent the request without an unambiguously attributable response; `Accepted` is the charger's recorded response and **does not mean currently active**. `--all` includes rejected, canceled, used and expired requests. Each row displays the reservation ID and charge point needed for `reserve cancel ID --cp CP`; `reserve ID` reads the matching historical evidence without contacting the charger. The event archive lacks message-level request/response correlation for these commands, so concurrent ambiguous responses are not attributed by guesswork. No charger queries or new storage are required.

### Firmware preflight

```bash
ocpp-csms firmware check --cp CP001
ocpp-csms firmware check --cp CP001 --location https://example.org/firmware.bin
ocpp-csms firmware check --cp CP001 --offline --json
```

`firmware check` reads connection and transaction evidence, reconciliation conflicts, recorded BootNotification firmware version, and prior FirmwareStatusNotification status. For a connected charger (unless `--offline`), it requests only `SupportedFeatureProfiles` through GetConfiguration with a bounded timeout. The optional URL receives syntax validation only; the CSMS does not download the image or assert that the charger can reach the URL. Report statuses distinguish OK, warning, unknown and error. Exit codes: 0 for no known blockers, 1 for warnings, 2 for a blocked preflight. This operation does not establish firmware compatibility and never sends UpdateFirmware.

### Firmware retrieval timing

Firmware updates require `--confirm` and a charger-reachable firmware URL:

```bash
ocpp-csms firmware update --cp CP001 --location https://example.org/fw.bin --confirm
```

Firmware delivery sends the OCPP `retrieveDate` parameter with the current time. The request is immediate; actual installation timing remains charger-controlled.

### Fast fault investigation

Use `ocpp-csms faults` to list recent incoming `StatusNotification` faults without raw JSON or `jq` pipelines. `-n 5` shows the last five matching faults; add `--cp ID` to select a charger. Charger timestamps are shown separately from CSMS receipt time, since offline queues may arrive days late. `ocpp-csms events --detail` also shows `vendor_id` and `vendor_error_code` when supplied.

Charger-scoped commands use `--cp CHARGER` instead of positional charger identifiers. Omit `--cp` where the command supports all-charger inspection or can infer a unique connected charger. Transaction IDs, connector IDs and operation names retain their documented selectors.
