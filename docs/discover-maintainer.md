# Discover maintainer and laboratory reference

[Development](development.md) | [Operator guide](discover.md)

These are advisory pure contracts and an optional isolated lab, not an
operator recovery executor. Do not use a synthetic assessment to authorize
field writes, rule changes or reboot recovery. For the implemented routed
TCP/80 policy, use the operator guide; the historical default-off design
does not describe current operation.

## Advisory recovery contract

## Authority and ownership boundary

The new recovery_contract module receives an external immutable Snapshot
comprising the live Discover nftables table, Discover-owned persistent
fragment and discovered.json receipt. Each has an ownership state (absent,
owned, foreign or unknown) and, when independently verified as owned,
a SHA-256-shaped content correlation digest.

**Equal digests, table names, file paths or receipts never establish
ownership.** An independently trusted read-only evidence collector would
have to establish exact ownership and rule scope. No such collector,
durable recovery journal or authorization capability is created by the recovery classifier.
The classifier treats ownership evidence as an *input*, not as a newly
invented proof. It never grants permission to add, replace or remove rules.

## Canonical semantic adaptation identity v1 (specification, not code)

An Artifact.digest represents SHA-256 of the **same normalized redirect
scope**, not SHA-256 of the different raw byte encodings of an nftables
table, a configuration fragment and a JSON receipt. Before setting
ownership=owned, a future independently trusted read-only observer must
verify that it controls the **entire exact rule scope** and that no extra
or contradictory rules or unknown ownership are present. Digest agreement
never substitutes for this ownership check.

For future interoperable implementations, scope v1 is the following
typed record, normalized by parsing each representation into the same
semantic fields:

- version: integer 1
- family: literal string ip
- table: literal string ocpp_field_redirect
- ingress_interface: exact Linux interface name (iifname)
- source_ipv4: canonical IPv4 source (ip saddr)
- destination_ipv4: deduplicated ascending numeric IPv4 array (ip daddr)
- tcp_destination_port: integer original destination TCP port (tcp dport)
- redirect_port: integer local TCP redirect port (redirect to :port)

The future observer must reject absent/ambiguous fields, unexpected
additional rules, invalid IPs/ports, differing scopes and any unverified
ownership. If implemented later, the digest serialization is UTF-8 JSON
with precisely those keys, keys sorted lexicographically, no insignificant
whitespace, standard decimal integers and canonical dotted-quad IPv4
addresses; hash those serialized bytes. **This patch neither computes
nor verifies such hashes**, and it does not mint trust or capabilities.
Host/path, charger ID, WebSocket identity and proof of a fresh OCPP
session are not present in the live nftables rule and **cannot** be inferred
from this digest. They require separate trusted evidence and session
correlation before any future field promotion.

A known Origin.SYNTHETIC is UNCERTAIN/OPERATOR_REQUIRED, never
PERSISTENT/PRESERVE in Phase.NONE or Phase.COMPLETE, even when all
three artifacts are labeled owned with identical digests. Historical
Origin.UNKNOWN retains the read-only preservation classification only
when independent ownership and scope consistency have already been
established; that classification is **not** permission to activate or
persist a field adaptation.

The optional phase is also externally supplied: none, preparing,
provisional, proven, committing, reconciling, complete or unknown.
The classifier does not write a journal. The interruption label (SIGKILL,
crash, simulated reboot, write failure, incomplete rollback) is used
only to describe injected test snapshots.

## State and decision matrix

| State | Evidence | Result |
| --- | --- | --- |
| absent | All artifacts absent, no active phase | Observe only |
| provisional | Only live table owned; explicit provisional phase | Operator required; do not auto-delete |
| proven | Only live table owned; explicit proven phase plus field session evidence | Operator required; never auto-persist |
| persistent | Three independently owned artifacts with matching **canonical semantic scope** digest, no intermediate phase, and origin **not explicitly synthetic** | Preserve only |
| reconciling | Explicit committing or reconciling phase with noncontradictory known evidence | Operator required; no replay |
| uncertain | Unknown ownership/phase, contradiction, orphan, missing durable file or unsupported phase | Operator required |
| foreign | Any foreign artifact | Operator required; never touch foreign rules |

Every decision is advisory: OBSERVE_ONLY, PRESERVE or OPERATOR_REQUIRED.
No action performs cleanup, applies nftables, promotes receipts, changes
a service or starts a retry loop. If journal evidence is lost, even an
apparently familiar live table must not be silently claimed or removed.

## Current non-atomic failure windows

- provisional.apply creates a live table before session proof; SIGTERM
  cleanup does not prove protection against SIGKILL or power loss
- handoff._promote_persistent_adaptation writes the fragment and then
  discovered.json, with exception rollback but no multi-artifact atomicity
- reconcile.reconcile changes the live table before committing persistent
  fragment and receipt; an interrupted or failed rollback may leave
  contradictory state
- file fsync and atomic replacement alone do not establish crash-safe
  durability across a table, two files and parent directories
- startup warnings do not certify live table provenance or physical topology

Hermetic pytest inputs simulate every interruption type before/during
commit or reconciliation, an orphan table, foreign rules, missing live
table after reboot, mismatched artifact digests and unproven synthetic
session evidence. They do not kill real processes or reboot an appliance.

An independent trusted observation adapter, ownership evidence and durable
journal would be required before any automated recovery executor could
use this classifier. No such executor is supplied by the pure contract.

## Advisory synthetic provenance contract

## Scope and typed evidence

`ocpp_discover.lab_provenance_contract` reuses the existing
`recovery_contract.Origin` enum: `FIELD`, `SYNTHETIC`, `UNKNOWN`.
Its immutable, slots-based inputs are:

- `EndpointScope`: one exact ingress interface, IPv4 source and captured
  TCP source port, IPv4 destination and original TCP destination port,
  local listener port, plaintext WebSocket Host, path and charger identity.
  The identity is the literal final path component. Ambiguous paths,
  encodings, query strings and multi-destination receipts are outside
  this deliberately narrow contract.
- `SessionBinding`: asserted session ID, exact peer IP/port and charger,
  one post-watermark inbound OCPP event, event-session linkage and the
  count of sessions matching the captured peer tuple. A count other than
  exactly one is inconclusive due to possible port reuse.
- `ProvenanceEvidence`: declared origin, exact endpoint/session, and
  immutable explicit inventories of synthetic charger IDs, source IPs
  and destination IPs. These inventories provide additional **denials**;
  they cannot create trust when empty.
- `IsolationAssessment`: decision and stable reason. It cannot grant a
  field write, a network change, or physical acceptance.

The implementation uses scalar fields and immutable tuples; it does not
embed `RedirectReceipt`'s mutable lists or retain mutable caller objects.
The API checks exact Python types and canonical IPv4 addresses. A `FIELD`
label, matching event ID, session count, Host/path, ownership string or
digest is still caller-supplied data, **not independently verified proof**.
Python frozen objects are a coding invariant, not a security boundary
against arbitrary privileged Python code.

## Decision matrix

| Evidence | Decision | Meaning |
| --- | --- | --- |
| `Origin.SYNTHETIC`, regardless of apparent session success | `LAB_ONLY` | No field promotion |
| Reserved lab destination or explicit synthetic identity/source/destination | `LAB_ONLY` | Deny field promotion, even if origin says FIELD |
| `Origin.UNKNOWN` | `DENY_NEW_PERSISTENCE` | Keep historical assessment separate |
| FIELD with absent, ambiguous, reused or mismatched session evidence | `DENY_NEW_PERSISTENCE` | Session evidence insufficient |
| FIELD with internally consistent exact-scope event evidence | `FIELD_REVIEW_REQUIRED` | **Review only**, never authorization |

Reserved lab destinations are `198.18.0.0/15`, `192.0.2.0/24`,
`198.51.100.0/24`, and `203.0.113.0/24`. These address-space
checks are **deny-only**. RFC 1918 private addresses are not universally
synthetic; real chargers may use private IP addresses. A laboratory using
other addresses or a realistic charge point ID must declare synthetic
origin and register its precise endpoints. The contract cannot detect
undisclosed simulations that mimic field traffic; it also never grants
write authority based on their absence.

The inbound OCPP event check requires event ID greater than its pre-redirect
watermark, inbound direction, the same charger and session ID, the same
captured IP/port, and exactly one matching peer session. These data fields
mirror useful first-contact correlation semantics but do not read SQLite
or attest physical peer exclusivity. No BootNotification is presumed merely
from the existence of an inbound event.

The pure classifier supplies no field-write authority. The current service
also denies reserved lab destination ranges as defense in depth; this does
not prove all remaining traffic is physical. Use isolated synthetic tests.
Preservation of independently verified historical UNKNOWN artifacts never
authorizes a new write.

## Optional namespace sandbox

This is a **separate, opt-in synthetic lab**; it never auto-starts on appliance
installation or in CI. It requires `bubblewrap` (`bwrap`), `nft`, and a
Linux kernel permitting unprivileged nested user/network namespaces. Missing
capabilities fail the lab rather than falling back to host networking.

Run in a disposable development environment, **never on gway-001/004,
Watchtower, or with a live charger's credentials**:

```bash
python -m ocpp_discover.lab_sandbox
```

The launcher uses fresh user/network/mount/PID/IPC namespaces via
`bwrap --unshare-all --clearenv`, a read-only mount of the host root, private
tmpfs mounts for `/tmp`, `/run`, `/var/lib`, and `/etc`, a new `/proc`
and `/dev`, and no shared network or shell. The child checks that its
network, mount and user namespaces differ from recorded parent identities;
`/proc/self/mountinfo` must also confirm an actual read-only root and
`tmpfs` filesystem types for every writable state mount. An arbitrary
`--inside` invocation without these properties fails closed. A
disposable schema-8 SQLite file is created under the private `/tmp` and
removed by namespace teardown. No CSMS account or actual production DB
is opened for writing.

The **synthetic EV Ready-shaped evidence** consists of a TCP/80 plaintext
WebSocket upgrade to `/ocpp/EVREADY_G3_SYNTHETIC`, a matching peer port,
and one fresh inbound OCPP event bound to a unique session. The lab checks
that pre-event evidence is rejected and reused TCP peer tuples are
ambiguous. A scoped `nft` table is validated, installed, inspected, then
deleted **inside the new network namespace only**, including cleanup after
inspection errors or a partially failed nft apply. It never calls field promotion or persistence writers.

The CI tests in `test_lab_sandbox_355.py` do **not** create namespaces or
execute nftables. They monkeypatch nft and the sandbox guard and test the
command restrictions, malicious/invalid namespace claims, disposable SQLite
proof and firewall cleanup. A green CI is not proof that a real kernel can
run the optional sandbox or that actual packets traverse the temporary NAT.

### Validation limits

This lab **does not replay actual TCP packets or run a real OCPP server**.
It exercises synthetic parsed WebSocket and SQLite evidence and actual
namespace-confined nft only when explicitly invoked. True end-to-end packet
delivery and BootNotification on a disposable CSMS still require a separate
isolated integration run with receipts; no traffic, charging or forwarding
behavior is implied. Real EV Ready gateway, OCPP events, Reports forwarding,
and reboot/recovery remain field-only acceptance gates.
