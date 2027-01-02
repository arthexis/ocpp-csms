# Charger discovery and network adaptation

[Operator handbook](operations.md)

> Legacy reference for previously installed Discover. Since CSMS 0.2.0 it is no longer provisioned or removed by Ansible. These historical instructions describe the old installer; qualify and retire each existing installation manually before changing its network configuration.

For fixed plaintext endpoints on dedicated Ethernet, observe before changing networking. See [wired discovery](wired-discover.md) for shared and routed Ethernet.

## First-response checks

```sh
systemctl status ocpp-discover --no-pager
ocpp-discover status --json
ocpp-csms status
ocpp-csms inspect --all --offline
```

Compare expected adaptation, persistent configuration and current evidence.
Do not clear a receipt because a charger is absent. Escalate foreign rules,
ambiguous session proof or storage mismatch; see [recovery](recovery.md).

## OCPP Discover

OCPP Discover is the network-adaptation tool for chargers whose configured plaintext OCPP endpoint cannot easily be changed. Discover runs only on demand.

The installed operator surface is:

```text
ocpp-discover commission
ocpp-discover status [--json]
ocpp-discover diagnostics [--json]
ocpp-discover dhcp-observe --interface IFACE [--seconds 15]
ocpp-discover run --data-dir ACTIVE_SCHEMA_DIR --state-dir /run/ocpp-discover
ocpp-discover cleanup --state-dir /run/ocpp-discover
```

`status` is cheap and read-only. `diagnostics` compares the proven endpoint with persistent and live nftables state and may require root because Discover's durable state is root-owned.

`run` is now a passive TCP diagnostic. It never claims an ARP address or
installs a redirect. An existing connection can end the grace check early.
Use `--force-passive-capture` to observe anyway. The old `--arp-seconds`
and `--connect-timeout` options for `run` are retired. Use `commission`
for an intentional adaptation. Reserve `cleanup` for reviewed legacy state.

### On-demand lifecycle

The installer never starts commissioning. It records `on_demand` before creating
state on a fresh host. Upgrades require a qualified host. The installer rejects
retired overrides, unmarked existing state, a resident marker or conflicting
systemd state before switching releases.

For legacy migration, keep the installed dual-mode release until qualification.
Use a compatible dual-mode installer (for example `068e3566` if schema-compatible)
during an approved idle window. Verify ownership, receipts, persistent and live
rules, aliases and a recovery path first. Select `ocpp_discover_lifecycle: on_demand`
with that installer. Verify the disabled, idle one-shot, enabled restore unit,
boot recovery, charger reconnect, fresh OCPP traffic and Reports. Remove the
override before upgrading. Never fabricate a marker or erase state to bypass
the checks. Stop for review if the evidence is incomplete.

The current installer replaces the disabled one-shot with a static unit.
Expect `systemctl is-enabled ocpp-discover.service` to print `static` and
the idle unit to be inactive. It has no boot target, timer or restart policy.
Deployment only selects the profile. Even `wired_auto` selects an endpoint
within a manual attempt. Commissioning checks inherited state without replaying
address journals. Missing live adaptation requires review. Explicitly commission or validate one endpoint using:

```sh
sudo ocpp-discover commission
sudo journalctl -u ocpp-discover.service -n 25 --no-pager
ocpp-discover status --json
sudo ocpp-discover diagnostics --json
```

The command invokes the installed **one-shot** unit, which uses its
Ansible-selected interface, scope, listener and active CSMS database. The
output is a structured `discovered`, `direct`, `persistent`, `deferred`
or error outcome in the journal. No evidence is a deferred result (process
exit 3 returned by the operator CLI), not a failed systemd unit, a failure of CSMS, or proof of a commissioned charger.
Re-run when a genuine charger reconnect can be observed. Wired and explicit
direct-pair commissioning retain the modern fresh session proof. Generic
on-demand commissioning accepts repeated supported plaintext SYNs only; an
unresolved ARP endpoint requires an explicit direct-pair rather than the
legacy unlabelled /32 bootstrap. Existing non-wired redirects are validated
without automatic retargeting. Explicit recovery of ambiguous/changed
endpoints requires operator review and explicit recommissioning.

A boot-only `ocpp-discover-restore.service` restores previously proven
address journals, never listens for first-contact traffic or installs a new
redirect. The OS loads the existing nftables fragment independently. DHCP
remains an independently controlled service. Legacy runtime aliases,
duplicate/mismatched live rules, or unproven journals block migration and
require review; never remove the Discover receipt to retire the daemon.

Do not run commissioning or its internal Python entry point concurrently
with a deployment, network change or another recovery operation. The
installer refuses a running one-shot before release convergence, including unchanged releases. The normal
operator command is managed by systemd. The physical reboot and reconnection qualification on
002 and 005 is documented in #422; other existing installations still require
their own ownership and field review before an explicit migration.

#### Commissioning checklist

- Identify dedicated or shared topology, wired interface, address/DHCP owner,
  conflicts and return route; record the original endpoint and protocol.
- Check CSMS active schema, connector/transaction state and management health.
- Require a fresh WebSocket and session-linked inbound OCPP proof for a new
  adaptation. Verify the live rule and saved receipt/fragment; distinguish
  direct connections that need no redirect.
- Confirm actual original ingress destination, successful new sessions,
  Heartbeats and Reports replication. During P2 qualification, test reboot
  with commissioning inactive and verify Watchtower remains reachable.
  Stop for review if evidence is missing.

#### P2 qualification evidence

The hosted wired lab uses a pinned `ocpp-simulator` in disposable network
and mount namespaces and a private CSMS database. It qualifies finite
commissioning, then starts a **new** connection with the commissioning
process absent on both the direct listener and redirected TCP/8000 and
TCP/80. The original ingress SYN tuple must identify exactly one new CSMS
session with events after the pre-connect watermark, including
BootNotification, StatusNotification and five accepted Heartbeats. Check
the unchanged CSMS process, complete live nftables ruleset, saved receipt
and fragment, and isolated management connection. Replay boot loading of
the Discover rule and finite address restoration without running Discover
again, then repeat the same connection proof. The real systemd fixture
separately checks persistent lifecycle policy and rollback; neither
fixture substitutes for a physical reboot or live Reports replication.

For an authorized field check, record the installed revision (not just the
merged PR), active CSMS PID/schema, charger/connector state, event
watermark, current transport tuple, live rules and hashes of the receipt
and fragment, IP/alias journals, DHCP service state, Reports forwarding
watermark and management health. **Do not proceed** if the rule has multiple
owners, legacy duplicate live rules, an unresolved alias or an open
transaction. Verify commissioning is inactive and static. Leave boot restore enabled. Require a genuinely new connection at the original endpoint
within five minutes, five consecutive fresh session-linked Heartbeats,
unchanged baseline networking and CSMS PID, and Reports/management
continuity. A surviving old WebSocket is not acceptance. Do not force a
charger reset to manufacture evidence. Verify that commissioning stays inactive throughout. A reboot with
Discover disabled is a separate authorized maintenance operation; verify
the reboot's new boot ID, rule and required alias restoration, fresh
OCPP proof and Reports/management health, and confirm that no resident process remains.
Do not infer field acceptance for a different existing appliance from the qualified nodes.

If an existing idle WebSocket remains connected, an explicitly authorized
operator can close **only that exact session** through the local CSMS Unix
control socket (service UID or root). This avoids relying on kernel
`INET_DIAG_DESTROY` support:

```sh
ocpp-csms close-idle-session --cp CHARGE_POINT_ID --session-id SESSION_ID
```

Obtain the exact current session ID from the active evidence database and
correlate its peer with the live TCP socket. No default charger or session
is inferred. The CSMS refuses an unrecognized/superseded session, any
open transaction, busy control or inbound CALL, missing physical connector
knowledge, non-Available occupancy, and missing/stale (over 120 seconds)
current-session StatusNotifications. On reconnecting hardware that does not
emit statuses, obtain fresh StatusNotifications with the separately
authorized existing OCPP TriggerMessage operation before the close. Do
not use historical connector status as a substitute. Independently ensure
the physical charger is idle and protected from new use during the
maintenance window. The operation sends only a normal WebSocket close,
not OCPP Reset, ChangeAvailability or a transaction command. A confirmed
close is not proof of reconnect. Never retry an unconfirmed close blindly;
restore Discover if the separately timed five-minute fresh-ingress gate
fails. The operator, not this primitive, owns capture and recovery.

### Discover truth model

Discover keeps three distinct kinds of truth:

```text
expected     /var/lib/ocpp-discover/discovered.json
configured   /etc/ocpp-discover/nftables.conf
observed     current charger traffic and CSMS evidence
```

`discovered.json` records the adaptation that was actually proven. It is ownership/evidence, not health state.

The persistent nftables fragment contains the exact narrow redirect that should exist after reboot. Debian loads that fragment normally; Discover does not replay the global ruleset or restart nftables at runtime.

### Installed storage and startup validation

The Ansible-managed CSMS storage root (normally `~/ocpp-csms-data`) is **not**
necessarily the running evidence database directory. The CSMS role selects a
versioned service directory under `schemas/<version>` and assigns it to
`ocpp_csms_service_data_dir`; Discover takes its `ocpp_discover_data_dir`
from that selected value, not an independent parent fallback. A prepared
schema directory is a candidate until the running CSMS writer and installed
unit establish which directory is active. Do not hardcode schema 8.

Before installing Discover integration, Ansible requires matching selected
CSMS/Discover directories and calls the read-only
`ocpp_discover.storage_contract` validator. It checks the live CSMS
`MainPID` and its unambiguous `serve --data-dir`, the real directory and
the existing readable SQLite evidence database, including essential event and
session-link tables and a valid schema version. The Discover unit repeats that
check with `ExecStartPre` on each explicit attempt, failing before capture or new
redirect work when the storage contract cannot be established. Validation
does not initialize or migrate SQLite, and failure does not authorize
discarding Discover's existing persistent adaptation or firewall state.

An enabled `ocpp-discover.service` indicates lifecycle drift. Compare the installed revision and both effective
service configurations with actual runtime health before claiming a deployed
fix. A merged source change alone does not establish that a particular node has
been upgraded. Storage validation runs before each attempt.

### First discovery

With no proven adaptation, each explicit attempt observes a bounded window for first-contact evidence. A quiet window ends the attempt.

On a properly isolated charger-facing interface, two matching SYN attempts
within 30 seconds to a non-local IPv4 TCP/80 destination can select one
**temporary**, exact-interface/source/destination/port redirect when routed
HTTP is explicitly authorized. Traffic must actually reach this host (for
example, by the charger's gateway configuration). A SYN is not OCPP proof:
unrelated HTTP could be disrupted during the temporary redirect. Never
authorize this on a shared general-purpose HTTP network. Local SSH, HTTPS
and TLS/WSS traffic must not be intercepted.

**Routed plaintext TCP/80 is enabled by default** for the Discover
service's configured charger-facing physical Ethernet interface when no policy
file exists. The legacy `OCPP_DISCOVER_ALLOW_ROUTED_HTTP_80` environment
variable does not grant authority. An existing private policy file at
`/etc/ocpp-discover/routed-http-policy.json` takes precedence: v1 requires
`version: 1`, boolean `enabled`, and exact `interface`. The optional
legacy boolean `dedicated_charger_network_verified` is accepted but no
longer grants or blocks permission. An explicit `enabled: false` remains
disabled. Invalid/malformed/untrusted policy fails closed, and the policy
loader retains root ownership, mode `0600`, no-follow and ancestor checks.

At runtime, permission additionally requires a readable, active physical
Ethernet interface with the configured name; the kernel `ifindex` is pinned
and reread immediately before applying a provisional redirect. Kernel
observations do not prove external peer exclusivity and are not used as an
impossible mandatory gate. The selected interface must be charger-facing;
no management interface or route is automatically modified. Existing strict
TCP/80 matching and session evidence checks still apply. Unexpected errors
remain visible, while inconclusive first-contact evidence is deferred with
bounded exponential backoff (maximum 60 seconds per delay).

Known benchmark and documentation-only destination ranges are blocked from
field persistence as defense in depth. **This does not by itself isolate a
synthetic replay or prove physical origin.** Use a disposable CSMS database and isolated network/firewall fixtures for
synthetic runs. An explicitly authorized trusted canary may run bounded local
integration tests without production data or shared network mutation; the
optional namespace sandbox has its own stricter isolation requirements.
The physical EV Ready connection, forwarding and reboot recovery remain
unverified on the actual EV Ready installation.

After a provisional redirect, Discover must observe the matching plaintext
WebSocket upgrade and charger path identity, correlate its source TCP peer
with **one unambiguous** CSMS session, and find a fresh inbound OCPP event
linked to that session after the pre-redirect watermark. A charger identity
or SYN alone cannot prove the observed connection. Missing/legacy session
links, reused peer tuples, timeouts and mismatches are not accepted as
session proof. The temporary redirect is removed on unsuccessful proof;
see [Provisional WebSocket session evidence](#provisional-websocket-session-evidence)
for the limits of this correlation.

The earlier provisional redirect for a host-local TCP/8888 endpoint is disabled by default because unrelated local probes can select it. An operator who has isolated that network and confirmed the endpoint can explicitly set `OCPP_DISCOVER_ALLOW_LOCAL_8888=1` in the Discover service environment. This does not enable local port 80, SSH or TLS interception. Existing proven persistent adaptations remain governed by their own validation and recovery flow.

If no usable TCP destination exists, discovery may fall back to repeated unresolved ARP evidence and temporarily claim only the required address as an additive `/32` while diagnosing the endpoint.

A successful candidate must be proven by fresh CSMS connection and fresh inbound OCPP before Discover writes both:

```text
/var/lib/ocpp-discover/discovered.json
/etc/ocpp-discover/nftables.conf
```

Temporary state is rolled back on failure. TLS/WSS traffic is opaque and is refused rather than guessed.

### Passive DHCP first-contact observation

Run `sudo ocpp-discover dhcp-observe --interface eth0 --seconds 15` on the
configured charger-facing link. It samples at most 256 DHCPv4 packets for up
to 30 seconds and reports counts, not packet contents or client addresses.
`repeated_requests_without_reply` means two or more matching client attempts
had no matching reply in this sample. A reply is not proof of an assigned
lease, and a quiet sample is not proof of static addressing. The diagnostic
does not run a server, claim addresses, or change Discover routing.

### Optional DHCP on a dedicated charger cable

Dedicated DHCP is independent of commissioning. A normal install with
explicit opt-in provisions `dnsmasq-base` and starts the dedicated DHCP
unit. This supplies leases without starting Discover. A stage-only install
skips DHCP provisioning and leaves the running unit alone. A normal install
defaults to DHCP off, so repeat the opt-in on upgrades that need leases.
Shared or routed profiles (`ocpp_discover_wired_auto` or a wired scope)
and duplicate recovery exclude this service. The guard rejects a DHCP client
interface even if it also carries a static IPv4 alias.
Ansible rejects conflicting profiles before package work and checks live
topology before CSMS handoff. These checks cannot identify every shared
segment. Confirm cable isolation and DHCP ownership before opting in.

If the configured Discover interface is a dedicated, physically wired charger link with a static IPv4
address, set `ocpp_discover_dhcp_enabled: true` and explicitly choose
`ocpp_discover_dhcp_start` and `ocpp_discover_dhcp_end` within that subnet.
Reserve these addresses for the charger and do not use the service on a
segment already served by another DHCP server or shared with management.
The range contains at most 32 leases. The service refuses ambiguous or
nonstatic subnets, overlapping uplinks and an interface carrying a default
route. At boot it rechecks those prerequisites. The service does not
announce DNS or a router, change interface addresses, or configure IP
forwarding. Disabling it stops only `ocpp-discover-dhcp.service` and
preserves its lease file.

### Opt-in direct-cable first contact

On a dedicated charger cable, set `ocpp_discover_direct_pair` to
`[CHARGER_IPV4, PI_SIDE_TARGET_IPV4]` to consider any destination port for
that exact pair. Use `auto` for the target to select a single repeatedly
requested, unanswered address from the declared peer; ambiguous observations
leave the link unchanged. Pair the source with a known static charger address or a
single-address DHCP pool. For an unassigned target in the same static charger subnet, Discover
waits for repeated ARP from the configured charger, checks for duplicate
ownership and temporarily adds a labeled /32 to the Pi's charger interface.
It removes that alias if the attempt fails. With a proven receipt, boot
restoration restores that exact alias on the same link after another
duplicate check. It never renumbers the charger or the Pi's primary address. Existing TCP/80 policy still applies. The probe
does not redirect a port in use by a local listener, and writes persistent
state only after matching the fresh WebSocket and OCPP session. Without
proof, the temporary rule is removed.

### Duplicate IPv4 evidence

On the charger cable, use `ocpp-discover duplicate-observe --interface eth0
--address PI_IPV4` with an address currently assigned to that interface.
It reports a conflict only after one other MAC claims the address at least
twice; it ignores our own announcements and unassigned-address probes.
This command is observation-only. To opt in to recovery, provide
`ocpp_discover_duplicate_recovery: [OLD_PI_CIDR, NEW_PI_CIDR]` together with
a static charger address and an explicit distinct target in
`ocpp_discover_direct_pair`. Do not enable the managed DHCP server in this
mode. The Raspberry Pi must have one static IPv4 address on the dedicated
charger interface and no active session. Discover checks for a duplicate
replacement, journals the transition, and rolls back unless a fresh OCPP
session proves the result. The charge point and management interface are
never reconfigured. If the charger's configured CSMS target
is also its own duplicate IP, changing the Pi address will not repair that
target; the charger needs a different reachable CSMS destination.

### Passive TCP candidate observation

On a dedicated direct link with a known charger and target IPv4 pair,
`ocpp-discover direct-observe --interface eth0 --peer-ip PEER --target-ip TARGET`
looks for repeated initial TCP attempts to a single destination port. It
samples headers only and can report a candidate on any valid port. The
candidate is not proof of WebSocket or OCPP; this command never claims an
address, redirects packets, or persists an adaptation.

### Passive TLS endpoint observation

`sudo ocpp-discover tls-observe --interface eth0 --seconds 15` captures a bounded
sample of TCP traffic and reports candidate TLS ClientHello endpoints as JSON.
For offline inspection use `ocpp-discover tls-observe --pcap capture.pcap`
(classic Ethernet pcap format). The observer extracts source/destination
IPv4 addresses and ports, plaintext SNI when present, ALPN, and offered TLS
versions. TCP segments and TLS handshake fragments across records are joined
before parsing. This is **observation-only**: no address claims, redirects,
TLS interception, or durable adaptation changes. TLS candidates are **not**
proof of WSS, OCPP, or a successful charger connection. Missing/encrypted SNI
cannot be recovered; IPv6, pcapng, and IP-fragment reassembly are not yet
supported.

### Changed endpoints

Commissioning validates an existing adaptation against its recorded scope.
A missing charger or a different endpoint never triggers automatic retargeting.
Review the receipt, network ownership and active sessions before scheduling
a new commissioning attempt. Preserve the last proven state for recovery.

### Discover ownership

Discover owns only:

```text
/etc/ocpp-discover/nftables.conf
/var/lib/ocpp-discover/discovered.json
/run/ocpp-discover/
/etc/systemd/system/ocpp-discover.service
/etc/systemd/system/ocpp-discover-restore.service
/etc/ocpp-discover/lifecycle-mode
```

Runtime discovery never edits the global `/etc/nftables.conf` file and never flushes or replaces unrelated nftables state.

Appliance installation provides the runtime tools Discover needs:

```text
tcpdump
nftables
iproute2
```

### Provisional WebSocket session evidence

CSMS records a random per-WebSocket `session_id` and the observed remote
TCP IP/port in `discovery_sessions`. Each inbound OCPP event, including
atomically persisted StartTransaction, StopTransaction and MeterValues,
is linked to that session through `discovery_event_sessions`. The
additive evidence tables are initialized idempotently alongside SQLite
schema v8 without changing `PRAGMA user_version` or historical event rows.
Historical unlinked events **cannot** prove a new discovery session.

For a temporary redirect, Discover captures a matching plaintext WebSocket
upgrade, source IP/port and charger path identity. It first snapshots the
inbound-event watermark. The SQLite proof requires **exactly one** matching
`discovery_sessions` row for the observed charger/peer tuple and at least
one later inbound event joined through `discovery_event_sessions` to
that same session, peer IP/port and charger ID. Concurrent sessions with
the same charger ID but different peer ports cannot cross-prove; duplicate
matching tuples (including port reuse) are ambiguous and rejected.
Missing legacy tables/linkage and absent fresh events fail closed.

This is **observed transport peer/session correlation**, not cryptographic
identity or independent physical-charger attribution. A proxy or source NAT
that rewrites the source peer tuple prevents this proof and must not be
bypassed. TCP port reuse, incomplete plaintext upgrades and captures that
cannot establish the peer remain limitations. Successful source-level
tests do not establish an installed node's revision, network isolation or
physical EV Ready field acceptance.
