# Installation and commissioning

[Operator handbook](operations.md)

Use the reviewed revision on an authorized host. Plan credentials, network isolation and downtime.

## Commissioning checklist

1. Verify target, reviewed release and network ownership. Keep public ingress closed until authentication is checked.
2. Install and verify the active service and evidence directory using `systemctl show ocpp-csms -p ExecStart -p MainPID` and `ocpp-csms status`.
3. Configure the charger URL, credentials and satellite network manually; USB tethering can provide a management uplink.
4. Confirm charger identity, fresh inbound OCPP evidence and connector state.
5. Verify Reports ingests the correct source. Require separate field acceptance for the first real charge.

Do not restart or change exposure during charging. Escalate ambiguous writer, release, source identity or TLS trust.

## Installation, exposure, and enrollment

### Installation and public WSS exposure

Run `./deploy.sh` as a non-root operator. It invokes
`ansible/playbooks/install.yml` on cloud and satellite hosts. CSMS always
listens on `0.0.0.0:9000` by default. Since 0.2.0 the installer does not provision Discover, DHCP, endpoint adaptation or restore units. Private diagnostics and explicit authenticated exposure remain separate. Legacy Discover artifacts must be assessed and retired manually; the installer does not change them.

A normal install refreshes public WSS only from `/etc/ocpp-csms/exposure.toml`.
If the file is missing, verify the intended site and certificate ownership,
then run `./deploy.sh --expose HOSTNAME` explicitly to restore the record.
Verify existing Discover-dependent connectivity before upgrading older appliances. Retire legacy units manually after confirming direct OCPP connectivity; 0.2.0 no longer includes their runtime and refuses to upgrade a host with old units. Do not use deployment as a network cleanup operation. Retain historical dependency trees referenced by
releases or processes and any whose ownership cannot be verified.

The deployment wrapper validates its own options before preparing the owner
lock or invoking Ansible. Select exactly one primary operation: normal install,
`--stage-only`, `--expose HOSTNAME`, `--diagnostics`, `--uninstall`, `--prune`,
or `--mcp-read-only`. Use `--` to forward arguments unchanged to the install,
stage or exposure playbook. Empty explicit hostnames/emails and incompatible
modes are rejected rather than falling back to a normal install. Every valid
operation retains the owner lock; a rejected invocation makes no host changes.
The wrapper returns the primary playbook's exit status (or 2 for invalid
arguments, 3 for a held owner lock). If installation succeeds but refreshing
existing public exposure fails, it reports that partial success and returns 1.

Diagnostics are a **default CSMS capability**. An ordinary
`./deploy.sh` provisions the private Unix-socket receiver and secure
archive directory on every host. On field nodes with one verified connected
charger on eth0, the same install also configures a private HTTPS ingress
by reading that charger's OCPP `sDomain` and choosing a safe local bind
address/port. No `--diagnostics` flag is needed for a normal installation.
It never provisions a public diagnostics endpoint implicitly.

If a charger is absent during first boot, the receiver is installed but
private HTTPS activation is deferred: no unverified TCP listener is created.
Re-run the *normal* `./deploy.sh` once the charger connects; the
`--diagnostics` option is retained only for targeted repair or port
override. The field bootstrap preinstalls nginx, OpenSSL and ACL; it also
disables the distribution's default HTTP site if nginx was installed fresh.
Existing nginx sites are never deleted or replaced by this preflight.

Public TLS/WSS is optional and independent of installation:

```bash
./deploy.sh
ocpp-csms auth basic --limit 3d
sudo systemctl restart ocpp-csms.service
./deploy.sh --expose ocpp.example.com --email operator@example.com
```

`--expose` invokes `ansible/playbooks/expose.yml`, which configures nginx,
Certbot and port 443 WSS forwarding to `127.0.0.1:9000`. This is nginx's
local upstream destination, **not** a change to the CSMS listener. Port 80
serves ACME HTTP-01 challenges only. Configure DNS and external firewall rules
for the desired reachability. Direct WS on port 9000 remains available wherever
network policy permits it; nginx does not disable direct connections.

Before changing nginx, requesting a certificate, or opening public exposure,
`--expose` first verifies both the persisted Basic authentication mode and
the **live CSMS listener**. It sends a single anonymous WebSocket handshake
to nginx's loopback upstream (default `127.0.0.1:9000`) using a randomized
non-charger path, and requires HTTP **401** with the CSMS-specific Basic
challenge. A running process that has not yet loaded new credentials might
otherwise answer **101 Switching Protocols**; this and any other result
(including unreachable/timeout) fail closed with no exposure changes.
The probe never sends credentials or OCPP messages and cannot enroll a charger.
After `ocpp-csms auth basic`, restart CSMS as shown above before `--expose`.

Exposure is an independent operation; do not combine `--expose` with
`--stage-only`.
Use `--no-certbot` only with an already-provisioned compatible certificate.
Verify `nginx -t`, `certbot renew --dry-run` when applicable, and a full
authenticated WSS session before commissioning a charger. Separate clients
requiring isolated credentials or databases need separate CSMS instances.

### Internal WSS smoke test (no DNS or public ports)

The installed delegate can be checked using its native TLS listener at
`127.0.0.1:9443`. This is independent of nginx, Certbot and the public
`--expose` workflow. The listener must already be enabled, and its certificate
must have a DNS SAN that matches the test's `--tls-hostname`. No DNS record is
needed: the client uses that hostname for TLS verification but connects the
socket directly to `127.0.0.1`. The certificate (or its issuing CA) must be
provided explicitly as a trusted PEM; insecure TLS verification is not supported.

Use an **existing dedicated test CP identity already provisioned in Basic auth**.
Do not use pending first-claim credentials or overwrite a real Vendor charger's
identity. A single-instance Basic-auth configuration binds one identity, so
this smoke test is not suitable for an instance already provisioned for a
different production charger without an approved separate test identity or
isolated test installation. The smoke sends actual simulated OCPP start/stop
events to the installed database.

```bash
ocpp-csms tls status
ocpp-csms tls check --ws-port 9000
python3 scripts/internal_wss_smoke.py \
  --cp SIM-WSS-LOCAL \
  --tls-hostname localhost.test \
  --ca-file /path/to/trusted-local-test-cert.pem \
  --port 9443
```

The script prompts securely for the existing Basic-auth password and verifies
BootNotification, Heartbeat, Authorize, StartTransaction, MeterValues,
StopTransaction, and persisted events. It never opens a public port, starts a
new server, changes TLS/auth configuration, or modifies systemd. Use a
disposable or dedicated CP identity for transactions and confirm its port
is bound to loopback before running the test.

### HTTP Basic authentication (WSS)

The default for existing local deployments is `none` (no `auth.json`).
For a public standalone endpoint, explicitly configure Basic auth **before
opening TCP/443**:

```bash
ocpp-csms auth basic --limit 3d    # pending first-claim enrollment
# OR: ocpp-csms auth basic --cp Vendor-001  # pre-register a known identity
ocpp-csms auth status
sudo systemctl restart ocpp-csms.service
```

With `--limit 3d`, the first successful WSS Basic authentication during the
next 72 hours claims the supplied URL's final charge-point ID and permanently
binds the stored credential to that identity. An unclaimed credential expires
after 72 hours and is rejected; once claimed, normal authenticated reconnections
do not expire. In pending mode the Basic username must equal the identity in the
URL. The first-claim risk is intentional: keep the credential private until Vendor
commissions the charger. The known-ID `--cp` alternative needs no enrollment
window.

The command prompts twice for the password without exposing it on the command
line; the persistent configuration is stored at `/etc/ocpp-csms/auth.json`
with mode 0600 and a salted scrypt password hash. Run it as the CSMS service
identity or a user permitted to write the persistent configuration directory.
The password is not recoverable from the hash; repeat the command to rotate.
Existing sessions are interrupted by restart, so schedule rotations.

In Basic mode, the WSS WebSocket upgrade requires an HTTP Authorization Basic
header. Once enrolled, the username must equal both the bound charge-point ID and the
last URL path segment; missing or wrong credentials return 401. Plaintext WS
returns 403 in Basic mode regardless of credentials. Bad persisted auth
configuration causes startup failure instead of anonymous fallback.
If the auth file is absent the original anonymous-local behavior remains;
therefore **never expose a cloud CSMS publicly before setting Basic auth**.

This is Basic authentication, **not** mutual TLS/client certificates. Client certificate authentication is not supported by this procedure. A charger
must be configured to send Basic credentials during the WebSocket handshake.

### Canonical charger URL

Give the charger operator the **full canonical** WSS URL:

```text
wss://<hostname>/<charge-point-id>
```

For example, if Vendor identifies its charge point as `Vendor-001`, the configured
URL should be `wss://ocpp.example.com/Vendor-001` (replace the example hostname
with the actual DNS record). **Confirm whether the Vendor charger appends its
identity automatically**: if it does, enter only the documented base URL to
avoid doubling the ID.

The current CSMS takes the **last nonempty URL path segment** (before the
query string) as its charge-point identity. Thus alternate paths can connect,
but a different final segment creates a **different logical charger identity**.
A wrong URL is not an alias of the canonical one. The same final segment
on two concurrent connections represents a duplicate identity; do not treat
this as independent chargers or rely on its session state. Use the exact
canonical URL for every reconnection and rollback procedure.

This convention is **not access control**. The CSMS currently allows unknown
charge-point identities by default, so arbitrary paths do not establish
authorization. Before exposing a public endpoint, establish a suitable
identity/authentication policy and verify the actual Vendor firmware requirements.

The native WSS listener requires a readable certificate/key matching the DNS
hostname. Verify certificate chain trust externally and test a full OCPP 1.6J
session over public WSS before changing the real charger configuration.
Binding public TCP/443 from an unprivileged process requires a deliberate
privileged-port strategy; the default native TLS port is 9443.

## TLS configuration

TLS configuration is optional and disabled by default. `tls config` records the
certificate, key, hostname and port without enabling the WSS listener.

```sh
sudo ocpp-csms tls config --cert /etc/ocpp-csms/tls/server.crt --key /etc/ocpp-csms/tls/server.key --hostname csms.example.com --port 9443
ocpp-csms tls status
sudo ocpp-csms tls check
```

The configuration is stored atomically at `/etc/ocpp-csms/tls.json` with
restrictive permissions. Certificates and private keys remain at operator-supplied
absolute paths; no keys are copied into immutable releases or printed by status.
The `check` command checks local certificate/key loadability, expiration,
DNS Subject Alternative Name matching, and port conflict with the default WS
port. It requires OpenSSL to inspect certificate extensions. This cannot
establish whether any particular charger trusts the certificate. Run checks
under the CSMS service account to verify effective readability.

### Optional WSS listener

The `ocpp-csms.service` starts plaintext WS. If the persistent
`/etc/ocpp-csms/tls.json` configuration has `"enabled": true` and passes
certificate/key checks, the same process also starts WSS on the configured
port. Both listeners dispatch to the existing OCPP handler and share session
and transaction state. TLS readiness and bind failures are logged without
bringing down WS. `tls config` leaves TLS disabled by default. Before enabling WSS, verify
that the service account can read the private key and that the certificate
passes validation. Use `tls enable` to activate the listener.

### Live TLS management

With the CSMS running, `ocpp-csms tls enable` activates the configured WSS
listener immediately, while `ocpp-csms tls reload` validates new credentials
and updates the existing listener TLS context for new connections. Existing
WS and WSS sessions are not restarted. `ocpp-csms tls status` reports live
listener state when the local Unix control socket is reachable.

TLS management commands are authorized through Linux Unix-socket peer
credentials: root or the running CSMS process UID. Existing charger control
commands retain their prior behavior. Use `--data-dir` for a non-default
control socket. TLS configuration and certificate files must be readable by
the CSMS service account, not just the operator writing them.

`tls disable` stops new WSS connections while established sessions finish.
The runtime reports retired listener ports under `draining_ports` until their
connections close. A changed WSS port is applied make-before-break on `tls
reload`: the new listener must bind successfully before the previous listener
stops accepting connections. Existing sessions survive both operations.
Normal CSMS shutdown still closes all connections. A charger using a retired
port cannot reconnect until its endpoint configuration is updated.

### Persistent TLS provisioning

Ansible creates `/etc/ocpp-csms` (0750) and `/etc/ocpp-csms/tls`
(0700), owned by the existing non-root CSMS service user. On upgrade it
normalizes a regular `tls.json` to that service user's ownership and mode
0600 **without editing its contents**. It never creates or overwrites
certificate files, keys, or enabled/disabled state. The configuration and
credentials remain independent of immutable releases and survive upgrades.

Run `ocpp-csms tls config` as the service user rather than root (or correct
the resulting ownership) so the non-root daemon can read `tls.json`. A
private key deployed outside the managed TLS directory must likewise be
readable by that user; the role deliberately does not change arbitrary
certificate/key permissions. A configured and enabled TLS listener must
pass `tls check` under the service identity before Ansible proceeds with
service handoff. WS-only installations need no TLS credentials.

TLS check confirms **local readiness**, not that a remote charger trusts
the certificate or that the WSS port is publicly reachable. A live WSS
charger handshake and real-device reconnect remain separate field tests.

### Uninstall

`./deploy.sh --uninstall` runs `ansible/playbooks/uninstall.yml` and removes
managed systemd services (including the diagnostic receiver and its activation
socket), replaceable application releases, identifiable CSMS-managed nginx sites, and persisted public/private
ingress selections. An ambiguous private nginx site must be resolved before
uninstalling. It does not delete SQLite databases, transaction/diagnostic
archives, Basic authentication credentials, or TLS certificates/keys.
Back up durable data before uninstalling. If legacy Discover units still exist, uninstall refuses before mutating CSMS; retire those units manually first. The uninstaller does not remove Discover-owned network state.

### Canary deployment and validation

Hosted CI validates Python and Ansible changes without touching field
equipment. GWay-001 is the designated trusted canary. Use the authorized
remote execution route to run the canonical installer from the exact
reviewed commit, not an arbitrary newer main revision. Stage with
`./deploy.sh --stage-only --no-private-diag-probe`, verify the candidate
and the active charge state, then activate through the approved installer
when safe. The no-probe flag avoids live private diagnostics configuration
requests during a release-only rollout. Verify active revision, CSMS
listener, database integrity, direct OCPP connectivity, and Reports
read access. A dispatch or staging result is not activation evidence.

Field simulator and external WSS acceptance are separate operator-authorized
tests; do not run them against production data or chargers as part of PR CI.


### Immutable runtime and deployment ownership

On ARM64 (`aarch64` or `arm64`), Ansible selects PyPI as the sole index
for build requirements, wheel creation and runtime installation. These tasks
ignore pip configuration files and clear inherited extra indexes, including
piwheels. The host configuration, other architectures and deployment timeout
are unchanged. Existing releases still follow the normal validation path.

If your site relies on pip configuration files for an offline wheelhouse,
private mirror, CA bundle, proxy or network limits, set
`ocpp_csms_arm64_pypi_only: false` in inventory or pass
`./deploy.sh --stage-only -- -e ocpp_csms_arm64_pypi_only=false` and keep
the same override for activation. This restores the original pip environment.
There is no automatic fallback to an extra index if resolution fails.

New releases contain a single self-contained runtime venv under
`releases/<revision>/venv`. The application wheel's metadata resolves runtime
dependencies; developer extras stay in local development installations. The
reusable build venv is keyed by the project's `build-system.requires`, Python
version and architecture. The deployment controller requires Python 3.11+
to read TOML metadata using the standard library; the application wheel's
supported Python versions are unchanged. On every stage/reuse, before any
writer cutover, validate `pip check`, the release-owned distribution/import
paths, CLI and existing Reports consumer access. A failed stage is not a
repair instruction; inspect the inactive release and use the guarded prune
procedure. Historical releases, including their dependency venvs and .pth
references, are not rewritten or deleted by this layout change.

The deployment identity is the effective non-root POSIX account and its
passwd home, not an inherited HOME or USER. Install, Discover, exposure,
diagnostics, MCP read-registration and uninstall share the CSMS role's
canonical paths. Runtime storage follows the actual writer, not the current
release pointer or a prepared schema directory. The shell prune root uses
the same passwd home as the canonical owner lock. Normal bootstrap verifies
the diagnostic socket is enabled and active without activating its service
or issuing a charger query; private/public ingress additionally checks the
local receiver protocol before publishing the respective configuration. See
[network ownership and offline handoff](deployment-ownership.md).
