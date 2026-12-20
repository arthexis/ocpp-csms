# Discover on shared and routed Ethernet

For a new satellite, on-demand is the default. For a qualified existing satellite,
use the same wired profile and explicitly select
`ocpp_discover_lifecycle: on_demand` through Ansible. `sudo ocpp-discover commission`
uses the same scoped session proof for one attempt, then exits; no evidence
defers instead of running a resident retry loop. See [lifecycle and commissioning](discover.md#on-demand-lifecycle-default-for-new-installations).
Recorded policies are sticky even across interruption of a first install; an existing unmarked Discover installation remains
resident until individually qualified and explicitly migrated (#422).

Enable wired discovery on a satellite with ordinary Ethernet DHCP or static
addressing. The automatic profile observes incoming traffic to assigned IPv4
addresses on the configured wired interface. It learns the peer, destination,
port and OCPP identity from traffic and the active CSMS schema.

```yaml
ocpp_discover_interface: eth0
ocpp_csms_wired_interface: eth0
ocpp_csms_host: 0.0.0.0
ocpp_discover_wired_auto: true
```

To narrow eligibility to a known origin, owned address and OCPP identity, also
set `ocpp_discover_wired_scope: ["10.74.1.2", "10.74.2.2", "CHARGE-POINT-ID"]`.
An existing configured scope also activates wired mode on its own.

The router must deliver packets to the assigned satellite address and preserve
the originating source address. A configured endpoint, an explicit route to
an endpoint address assigned on the satellite, or upstream destination
forwarding that preserves the source can provide this. Discover cannot observe
traffic the router sends elsewhere. A next-hop hardware address identifies the
router. Discover correlates the original IPv4 source and destination endpoint
with the WebSocket upgrade, OCPP identity and fresh CSMS evidence linked to the
observed TCP source port. Known gateway source addresses are rejected. Source
NAT or proxies using other addresses can be indistinguishable from a direct
client. Use source-preserving delivery and an explicit scope when origin
identity matters. Plain OCPP carries no cryptographic proof of charger identity.

The return lookup for the observed peer, sourced from the assigned satellite
address, must select the wired interface. Check
`ip -4 route get CHARGER_IP from SATELLITE_IP`. Same-prefix Ethernet and Wi-Fi
can coexist when the wired address is unique to its interface, neighbor
resolution delivers it on the wired link, and source-correct routing selects
the wired return path. Where needed, provision an independently reviewed
source policy and route in the owning network configuration. Coordinate the
network configuration with GWay Remote #1015 and PR #1018. Discover leaves
routes, NetworkManager profiles and DHCP to their owners. Keep direct-cable
repair and dedicated DHCP disabled in wired mode.

Traffic to the existing WS listener needs no redirect. For an observed
non-listener endpoint the service checks for conflicting listeners, refuses
TCP/22, TCP/443 and ambiguous observed endpoints, and opens a time-limited rule for one
interface, source, destination and TCP port. Plain HTTP, raw TCP and TLS do
not establish OCPP proof. Keep WSS on its configured TLS listener with its
normal certificates and authentication. Wired discovery uses IPv4. The CSMS
wired socket restriction applies to WS and native WSS for the selected address
family, including IPv6 on separately configured IPv6 listener profiles.
Loopback remains available for local verification. Do not publish a reverse
proxy to the satellite's loopback OCPP listener, since a proxy would establish
its own local connection.

The routed HTTP policy's explicit disable suppresses new probes on all
non-listener ports in wired mode. Remove any existing Discover adaptation
through the established lifecycle before switching scope or disabling a
previously persisted redirect. Expiring a probe stops it from admitting new
TCP connections. Existing conntrack mappings expire with their connections. Prior receipts and owned nftables fragments
must agree with the configured scope. The service re-observes reconnects for
that same endpoint and does not retarget it automatically.

## Disposable lab

Use a Linux host with user, mount and network namespaces, overlayfs,
iproute2, nftables, tcpdump, OpenSSL and a C compiler. Install this checkout
and OCPP Simulator 0.1.0 from source revision
`eecf3e08306b27a73643d87d0a727c164ded7826` in the same virtual environment.

```sh
PYTHONPATH=src python scripts/wired_discover_lab.py
```

The harness launches the pinned package's `SimulatorChargePoint` from inside
the simulator namespace. The child command is
`python scripts/wired_discover_lab.py --simulator 10.74.2.2 8000`.
The client uses the package's BootNotification and OCPP call methods to verify
accepted boot and connector status. The lab repeats with the corresponding
endpoint for each topology and checks the exact sessions in the disposable
active schema. It reconstructs the live redirect both from the saved boot
fragment and through the restarted Discover process. No Reports process runs
in the lab.

## Future physical acceptance on 001 → router → 004

1. Obtain rollout review before changing devices. Reserve a simulator-only
   charger identity and isolated CSMS/Reports storage on 004. Disable
   production forwarding for the test source. Record both nodes' software
   versions and 004's Ethernet, ordinary network and Watchtower connectivity.
2. Use distinct subnets on either side of the router. Confirm the router
   delivers simulator packets to 004's Ethernet address with the original
   001 source IP. Record the wired interface, local address and port, next-hop
   MAC, and originating source IP separately. Verify the return route above
   and preserve the existing default routes and Wi-Fi profiles.
3. Verify the running 004 CSMS and Discover both point at the same disposable
   active schema using Discover's storage contract. Record the database event
   watermark and start with an empty Discover state. Verify wired WS/native
   WSS reachability as configured, secondary-uplink rejection and management
   access. Use a separate non-production endpoint for these checks.
4. Configure the OCPP simulator on 001 to use 004's direct WS listener first.
   For example, run
   `ocpp-simulator run --cp "$LAB_CP" --url "ws://$SAT_IP:9000/ocpp/$LAB_CP" --remote --connectors 1`
   on 001 with the reserved identity and 004's wired address. Observe
   BootNotification, connector status and the exact CSMS session.
   Confirm direct WS creates no redirect receipt.
5. Repeat from fresh test state with the simulator targeting TCP/8000 on the
   same satellite address, then repeat independently on TCP/80. Verify the
   exact provisional rule, its matched WebSocket handshake and accepted boot,
   and the receipt and nftables fragment. Compare the receipt's peer, interface,
   destination and original port with the traffic and schema session. Confirm
   later reconnection against a new event watermark.
6. During the approved reboot window, reboot only the test satellite and check
   nftables restored the same exact rule. Require a fresh simulator reconnect and
   inbound OCPP session from the same origin. Recheck ordinary networking,
   Watchtower, connector state, and that production accounting has no simulator
   events. Restore the reviewed pre-test configuration and verify cleanup.
