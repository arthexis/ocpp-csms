# Deployment ownership (P3.5 review)

Decision: retain the existing optional charger-network recipe in ocpp-csms
until an explicit, independently verified infrastructure handoff. This review
changes no field network configuration, ownership, service, or release.

| Resource | Current owner | Decision |
| --- | --- | --- |
| Dedicated charger DNS pin, local SNTP responder, egress allowlist | CSMS `charger-network.yml`, `ocpp-charger-dns.service`, `ocpp-charger-ntp.service`, `inet ocpp_charger_egress` | Keep separate from ordinary install and Discover. Node 002/005 policies stay unchanged. |
| Discovery redirect and optional DHCP | Discover lifecycle, `ip ocpp_field_redirect`, optional dedicated DHCP unit | Keep with Discover because its restore/check and writer readiness gates are coupled. Do not move or remove unmarked compatibility paths under this change. |
| Uplink NetworkManager and host-management firewall | GWay Remote `nm_uplink`; existing host-security service and `inet host_security` | No competing tables or shared-rule ownership. GWay Remote may eventually coordinate infrastructure, not overwrite charger rules. |
| Offline recovery/bundle provenance | GWay Box | Stage and verify pinned offline artifacts; CSMS remains owner of release validation, storage schema and writer/Reports handoff. |

Evidence in source: [CSMS charger-network contract](charger-network.md),
[Remote nm_uplink](https://github.com/arthexis/gway-remote/tree/main/ansible/roles/nm_uplink),
[Remote mobile API firewall](https://github.com/arthexis/gway-remote/blob/main/docs/mobile-api-firewall.md),
and [Box offline restore dependency contract](https://github.com/arthexis/gway-box/blob/main/docs/recovery/restore-dependency-contract.md).
The Remote firewall recipe specifically requires its existing host-security table
and backs up its own rule file; it is not a charger DNS/SNTP/egress owner.
CSMS's charger recipe attests the physical peer, MAC, route and current
Collector answer, requires idle OCPP sessions/connectors, and validates only
its dedicated table. Neither recipe is interchangeable. Physical SNTP
acceptance and non-IoCharger interoperability remain open per the charger contract.

## Requirements before any transfer

1. Obtain an authorized idle maintenance window per node and record the
   installed files, unit ownership, exact dedicated table/include, pinned
   destination and live session state. Never infer 003/004 from 002/005.
2. Stage equivalent configuration and rollback under the receiving owner's
   recipe; never add a concurrent manager, flush global nftables, or broaden
   egress. Preserve source peer isolation and separate Discover redirect.
3. Verify local/remote access, read-only charger evidence, DNS pinned response,
   synchronized-clock behavior, permitted Collector TLS, denied unrelated
   destinations, idempotence, actual reboot/restore and charger reconnect.
   Reconcile receipts before retiring the original recipe. No transfer is
   authorized by this document.

## Offline packaging

Box already has authenticated architecture-bound wheelset staging, dependency
closure and isolated CSMS/Reports replay fixtures. A CSMS install bundle must
include the reviewed application wheel, complete runtime wheelset from its
Requires-Dist metadata for the target ABI/architecture, Python/venv and
required system packages (including optional provisioned infrastructure),
reviewed Ansible/configuration inputs, immutable revision and authenticated
manifest. Build tools are not runtime requirements if a verified wheel is
supplied. The current ordinary Ansible deploy still builds/resolves using its
configured package sources; it is not an offline installer. An owner-reviewed
Box admission/adapter must explicitly prohibit network fallback, stage
packages, prove the same pip/import/ACL gates and preserve schema/rollback
boundaries and replay receipts on isolated native ARM64 before field use.
Keep certificate/credential and SQLite restore independent of generic
replaceable packages. Do not resurrect prepare-release or delegate just to
copy artifacts. No live offline install or field handoff is authorized here.
