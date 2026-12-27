# Optional one-way comparison

Disabled by default. No service, user, permission or configuration is
installed. In an approved isolated test only, set OCPP_SHADOW_STATION to
one exact station ID. Start the matching ocpp-blood P6.2 reader before
that station connects. An existing session is never forced to reconnect.
Each newly admitted matching connection makes one attempt. There is no
polling or retry loop. Remove the override for subsequent normal starts.

The separate reader owns /run/ocpp-blood-shadow/in (0620, ocpp-shadow,
group ocpp-shadow-feed). Only the approved writer should share this
group. Provide the reader with a protected byte-identical copy of the
classic rfid.csv via its systemd credential. Missing, invalid or changed
policy prevents a completed capture. Never log the stream, which includes
identifiers. Use local, trusted data directories only.

The publisher writes an RFID SHA-256 header, then newline-delimited
JSON arrays of sequence, station, inbound CALL and already-sent reply,
and finally END plus count. Limit one window to 600 seconds, 4096 pairs,
2 MiB and atomic 4096-byte writes. Only paired responses are observed.
Queue pressure, a missing reader or policy drift ends mirroring without
changing the charger response. A publisher completion only confirms
delivery to the pipe. Require a matching successful consumer summary.
No control messages or callback path are accepted from the reader.

## Optional one-transaction mode (separate from the timed window)

A release with this observer needs one idle handoff before it can observe
an existing connection. It is disabled by default. The classic service must
have exactly one OCPP_TRANSACTION_SHADOW_STATION, no OCPP_SHADOW_STATION,
and supplementary group ocpp-shadow-feed. Use a temporary drop-in only.
Configure the reviewed, inactive Blood --live unit and protected policy
credential from Blood b858304. Do not enable either unit at boot. Preserve
the CPU 5%, memory high/max 16/32 MiB, swap 0, 8 tasks, idle I/O, private
network, 15 minute runtime and Restart=no controls. The transaction observer
is a separate thread in the classic process, outside those reader limits.

Create /run/ocpp-shadow-arm (tmpfs, 0700, classic service owner) before
starting the opted-in process. Install the example path unit transiently,
verify both units and start only the path watcher. To arm after a connection
exists, atomically rename a file containing the exact configured ID and
one LF to arm in that directory. Check status.json against the current
MainPID. ARMED has no idle timeout. The claimed marker prevents restart
from rearming. Never reuse a trial directory. Stale PID means inactive.
Remove claimed to abort and stop the path unit and reader. Clean the
drop-in, credential, group access and trial directory during idle recovery.
There is no automatic retry after disconnect mid-charge, failure or reboot.

The producer inspects only completed replies after classic delivery. The
latest accepted authorization for the same connection and tag can precede
the accepted start by up to 120 seconds. Rejections do not consume the
trial. A missing start, unrelated station, unscoped telemetry or heartbeat
cannot establish a transaction. CAPTURING retains observed pairs only in
memory until the matching stop, with at least one scoped meter report.
The 32-item queue, 4096-byte lines, 4096 pairs and 2 MiB cap apply even
to long transactions. An overlapping start, wrong lineage, lost connection,
changed policy or exhausted bound aborts comparison without changing CSMS.

COMPARING triggers the isolated reader only after stop. The bounded worker
has 20 seconds to deliver the original protocol. DISARMED_FAILED is not a
pass. DISARMED_SENT needs independent confirmation from the same invocation:
successful exit, seen == matched == sum of counts, all mismatch counters
zero and meter_checks == 1. The latter verifies the native stopped ledger
and final register. MeterValues replies matched does not establish stored
energy parity. Never include raw frames, station credentials or RFID in
receipts. Reader outcomes have no route back to charger control.

The arm file is one regular file, not a symlink. Commit it with an atomic
rename only after the service and watcher have been verified, with no
transaction in flight. The exact station comes from the classic process
environment, not from unchecked file contents. To inspect a run, compare
the PID in /run/ocpp-shadow-arm/status.json with systemctl show ocpp-csms
-p MainPID. Read only aggregate counters from the matching reader journal
invocation. A claimed marker plus a stale PID is an abort, not ARMED.
The status file updates at transitions, not for every sample.

Hosted CI exercises a real WebSocket connection both before and after
arming, rejected credentials, an accepted start at 100 Wh, a 6135 Wh
sample and a stop at 6140 Wh. The pinned native reader compares each
response and the stopped register. The test does not claim that either
system's stored energy projection equals the other.

### Explicit absent policy (Linux x86-64, transaction observer only)

The default is still CSV. A missing CSV fails that trial. Never create an
empty CSV to stand in for absence: it changes classic authorization.
Only for an already verified allow-all installation, select
`OCPP_TRANSACTION_SHADOW_POLICY=absent-v1` alongside the single station
before startup. Unknown values disable the observer. Use the same exclusive
arm ticket and idle checks. The data directory must belong to the CSMS
user, without group or other write access. Do not relax permissions or
change the live directory to meet this prerequisite.

Pair only with Blood 77c67533cdcda7d3c3924a49f8a2074f2bcfbaea or a reviewed
compatible build, with a separately reviewed unit using --live-absent-v1,
no LoadCredential or credentials directory and all original isolation and
limits. The first line is exactly `RFID ABSENT-V1` plus LF. There is no
fallback. See the [reader contract](https://github.com/arthexis/ocpp-blood/blob/77c67533cdcda7d3c3924a49f8a2074f2bcfbaea/shadow/x86-64.md).

The worker pins and watches the directory before checking absence. It
requires a missing leaf and a valid allow-all classic loader result at
arming, during capture and before every FIFO write including END. Policy
events (even transient creation), directory replacement, watch loss and
overflow abort the attempt. As with CSV, check both terminal producer
state and the native summary. A direct accepted start, scoped meter and
matching stop can yield three matches with zero Authorize messages.
No RFID decision for an unobserved Authorize is inferred.
