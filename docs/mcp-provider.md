# Native federated MCP provider

The provider is a subprocess using newline-delimited JSON-RPC 2.0 over stdio, not a listening service. GWay's current source adapter initializes protocol 2025-03-26, sends notifications/initialized, discovers tools/list and invokes tools/call. It enforces caller scopes and revalidates declarations. Provider names are composed as source_id + "__" + local name. The source ID must match the actual registry syntax (lowercase underscores allowed, hyphens not allowed); use **ocpp**, with an ocpp.json manifest, not ocpp-csms.json.

## Read-only evidence catalog

The default catalog contains `charger_list`, `charger_status`, `connector_list`,
`transaction_list` and `event_list`. The provider and CLI share the
appliance status API and derivation, not shell or CLI output. Read-only
tools use the fixed active data directory, enforce the current schema,
and never send OCPP requests. They exclude RFID and raw payloads and
distinguish stored observations from physical state. The SQLite busy
timeout is one second, the query progress deadline three seconds and
the GWay stdio deadline ten seconds.

The shared appliance_status API accepts optional explicit charger IDs and an opt-out of RFID policy reads; defaults preserve CLI behavior. MCP selects known IDs in its read-only snapshot before constructing status, limits lists to 100 IDs and total connector/open transaction rows to 1000, limits SQLite values to 64 KiB where Python exposes setlimit, and uses the external stdio deadline as a final bound. Python 3.10 lacks setlimit; acceptance must consider that limitation. No CLI output parsing.

The catalog provides transaction_list and event_list as bounded, metadata-only projections of stored evidence. Explicit charge_point_id required, limit 1–100 (default 20), optional exclusive before_id; descending local numeric ID order, not event-time order. next_before_id is null when exhausted. No payload, RFID or free-form diagnostic data. No cross-node transaction ID inference.

### Verified federation source contract

GWay Remote `gway_remote/mcp_federated_catalog.py` and `tests/test_mcp_multinode_federation.py` establish stable routes keyed by authenticated node and provider. For prefixed federation catalogs, source ID ocpp maps gway-001 to ocpp__charger_list, gway-002 to gway_002_ocpp__charger_list, gway-005 to gway_005_ocpp__charger_list and ocpp-abb-1 to ocpp_abb_1_ocpp__charger_list (same pattern for all five tools). The gateway derives the route from tool name, rejects duplicate providers and collisions, requires supports_provider_read for read-only dispatch, and never falls back to execute. The provider payload never selects another node; the gateway may expose a node selector or a prefixed tool name. Actual enrollment and dispatch must be checked on each node. Read-only operation is verified on the canary and native ABB provider; external ABB federation is not yet accepted.

Hermetic tests cover real EventStore SQLite, CLI contract parity, denial of writes, schema mismatch, bounds, paging, redaction, and stdio subprocess handshake and oversized frames. CI remains the acceptance gate.

## Optional typed execution
The package has nine typed live tools, explicitly enabled only by operator-owned startup argv `--enable-execute`. Default catalog remains read-only. All live calls, including GetConfiguration, declare readOnlyHint false and require gway:execute under the actual GWay scope classifier. No caller-supplied scope, node, data-dir or arbitrary command. The control socket is mode 0660; TLS and reset additionally require root or service-owner peer UID. Local users with access to the executable and socket are trusted OS principals; the provider does not implement an independent authorization protocol. Verify actual gateway denial and socket identity before enabling execution. Installed capabilities do not imply authorization or field acceptance.

All execute requests use the same send_control function as the CLI and existing server dispatch. Explicit charger required, physical connector required for start/unlock, transaction must be recorded for target charger before stop. Initial config access is restricted to reviewed standard keys; no arbitrary vendor keys, secrets or all-keys queries. Existing config_set performs a readback after the change; if the control transport fails before returning a response, delivery is unknown and must not be retried automatically. A missing readback after an acknowledged change preserves its acknowledgement and reports readback_error; CLI prints the status and warning and exits nonzero because verification is incomplete. Output distinguishes acknowledged, rejected, scheduled, reboot_required, not_dispatched and delivery_unknown, with physical_outcome not_verified. No queued commands or automatic retry. Repeated independent user calls are not deduplicated, and the gateway may fail before returning a typed result; operator must inspect evidence before another attempt.

Provider subprocess has a Linux 256 MiB address space cap even on Python 3.10 (no effect on CSMS or CLI), existing SQLite limits/deadline and gateway deadline. Execute socket deadline six seconds, below gateway ten seconds; a timeout does not cancel charger-side execution. CI tests include typed mapping, validation, annotation contract, opt-in, timeout/rejection, transaction ownership, redaction and an isolated fake Unix socket. Loopback tests are not field execution acceptance.

## Ansible registration and recovery
Every immutable wheel installs ocpp-csms-mcp. Explicit role variable ocpp_csms_mcp_enabled=true registers source ocpp in /etc/gway-mcp-providers/ocpp.json. Absent a saved policy or explicit selection, standalone installations remain unregistered; ordinary deploys otherwise preserve the policy described below. Execute requires enabled registration and exact service-owner control socket access. No extra service, credentials, port, ACL or sudo execution of provider. The full Git SHA is distinct from the short immutable release path. The manifest uses a direct release executable, not the current symlink. Fixed argv pins selected schema storage.

Preflight rejects unsafe root-owned registry/manifest and checks executable before cutover. During activation withdraw old registration; after verified writer and active_storage agreement, publish with Ansible atomic copy (unsafe_writes false), identical content/mode converges. Safe pre-writer recovery restores old manifest bytes only when it matched previous current release and writer storage and the restored writer is confirmed. If writer may have started, existing forward-repair policy takes precedence; registration remains withdrawn. Staging does not register or withdraw. Explicit uninstall withdraws ocpp.json before removing releases. No rollback of evidence or automatic service downgrade. Older installers predating this feature must not be used to roll back an enabled provider without withdrawing its registration first.

Unit and disposable-runner tests exercise deterministic manifest rendering, permissions and lifecycle. Verify real GWay permission enforcement on each target.

The real disposable-runner lifecycle test is wired into the existing deployment CI job: enable read-only registration, check the exact manifest and service storage, invoke the installed provider's stdio discovery and verify execute_disabled without contacting a charger, repeat deployment without replacing manifest or restarting writer, stage-only without changing registration, then inject pre/post-writer faults to verify restoration/withdrawal. The publisher additionally checks the actual systemd ExecStart release and User, not just current symlink. Recovered public exposure refresh preserves the same Ansible flags.

## Durable deployment policy
Absent explicit flags, ordinary deployments preserve the root-owned /etc/ocpp-csms-mcp-policy.json (outside the provider registry and the user-writable CSMS config directory). Missing policy defaults to disabled. Explicit enabled=true without execute selects read-only; enabling execute requires an explicit execute=true with enabled registration. Explicit disable persists and removes the registration. Staging only reads policy; never writes it. Malformed or unsafe policy fails closed. The policy records operator intent before cutover, after validation and withdrawal of an excessive or incompatible prior manifest; pre-writer restoration cannot restore broader privileges. Uninstall removes policy. Existing pre-policy registrations require explicit adoption.

## Missing replies and configuration readback
The nine MCP operations handle suppressed OCPP CALLERROR / missing CALLRESULT explicitly: record a separate runtime event, return missing_ocpp_response, and do not fabricate an inbound result or retry. A valid ChangeConfiguration acknowledgement survives a missing readback. Loopback WebSocket fixture exercises remaining operations, positive and negative statuses, and CALLERROR. This fixture is not a claim of support in the standalone simulator release.

## Standalone read-only registration (no cutover)

The local installation owner can plan the registration using
`./deploy.sh --mcp-read-only NODE ACTIVE_REVISION PROVIDER_SHA256`. Use the
canonical node name and the complete active revision from the reviewed
deployment receipt. Supply the SHA-256 of the provider entry point from
independently verified release evidence, not a hash accepted solely from
the target being checked. By default the command only checks prerequisites;
`--apply` explicitly enables the fixed read-only registration. The existing
CSMS deploy lock also covers this path.

The command does not stage or install an application, reload or restart a
service, change socket access, or send charger traffic. It requires a safe root-owned registry or registry parent, a matching live writer and immutable
release, the same installation owner, readable stored evidence, and either
an absent or exact read-only manifest. It refuses to replace a different
manifest or any existing execute policy. It creates the standard registry directory only if absent, then publishes only `ocpp.json`,
checks the same writer PID/start time, then records the read-only policy so
ordinary deployments preserve it. A second application with the same
verified state does not rewrite the registration or policy.

Central Watchtower route admission remains separate. In particular, ABB
still requires its independently approved read-only relay and operator
configuration. Do not use this path to convert an existing execute
registration or to repair unexpectedly mutable release files. Preserve the
original provider and policy state before any rollout; reversal of a fresh
registration changes only those two root-owned files, not the writer.


## Managed satellite profile and explicit gway-003 deployment declaration

The owner profile can set `ocpp_csms_mcp_default_read=true`. This applies
only when the trusted durable MCP policy is absent; an existing explicit
disable or execute selection is preserved. Standalone defaults are unchanged.

For the specifically approved gway-003 only, the local installation owner
may stage a clean, reviewed exact-SHA checkout at
`~/.local/share/ocpp-csms/checkouts/<full-sha>` from the canonical HTTPS
origin. Pass both `ocpp_csms_mcp_deployment_checkout` and
`ocpp_csms_mcp_deployment_revision` to the normal owner Ansible installer
while read-only registration is enabled. The existing root-owned manifest
publication and writer validation also publish the fixed broker recipe.
A valid existing declaration is retained on ordinary successful deployments;
if withdrawn during a failed cutover, explicitly reconcile it from the
reviewed pin using the owner path. Never delete a referenced checkout.
The runner accepts no arguments, verifies host, pin and clean checkout,
and uses the normal installer with wired-auto on eth0 and DHCP disabled.
It requires existing noninteractive owner sudo; if unavailable, the broker
fails closed. Publication is not a new sudo grant. Perform the initial
owner installation from the local console if required. Do not use generic
remote execution to bypass the owner privilege boundary.
