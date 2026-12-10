# Discover on shared and routed Ethernet

Use the wired scope on a satellite with ordinary Ethernet DHCP or static
addressing. Configure the original charger IPv4 address, a stable IPv4 address
assigned to the satellite's wired interface, and the OCPP charge point ID. The
scope reserves unused TCP endpoints between that pair of addresses for charger
first contact. Use it only when no unrelated service is expected to use those
endpoints. Discover observes the destination port from incoming TCP traffic.
Replace the example addresses and charge point ID with values for the satellite.

```yaml
ocpp_discover_interface: eth0
ocpp_csms_wired_interface: eth0
ocpp_csms_host: 0.0.0.0
ocpp_discover_wired_scope: ["10.74.1.2", "10.74.2.2", "CHARGE-POINT-ID"]
```

The router must deliver packets to the assigned satellite address and preserve
the originating source address. A directly configured endpoint, an explicit
route to the existing endpoint address assigned on the satellite, or upstream
destination forwarding that preserves the original source can provide this.
Discover cannot see unrelated routed traffic. A next-hop hardware address
identifies the router. Discover uses the originating IP from the packet,
the observed WebSocket upgrade and charge point ID, and fresh CSMS evidence
linked to the observed TCP source port. Do not use a shared source NAT address
or a proxy as the charger address. The recorded identity does not authenticate
a source that can impersonate both the configured address and charger ID.

The satellite must already have a return route to the charger via the wired
interface. With two uplinks, install an independently reviewed route for the
charger subnet or host through the wired gateway and verify it using
`ip -4 route get CHARGER_IP from SATELLITE_IP`. Avoid overlapping subnets on
the other interfaces. Discover does not manage routes or DHCP in wired scope
mode. Keep the direct pair, duplicate recovery, and dedicated DHCP disabled.

Traffic to the existing WS listener needs no redirect. For an observed
non-listener endpoint the service checks for conflicting listeners, refuses
TCP/443 and ambiguous observed ports, and opens a time-limited rule for one
interface, source, destination and TCP port. Plain HTTP, raw TCP and TLS do
not establish OCPP proof. Keep WSS on its configured TLS listener with its
normal certificates and authentication. Wired discovery uses IPv4. The CSMS
wired socket restriction applies to WS and native WSS for the selected address
family, including IPv6 on separately configured IPv6 listener profiles.
Loopback remains available for local verification. Do not publish a reverse
proxy to the satellite's loopback OCPP listener, since a proxy would establish
its own local connection.

The routed HTTP policy's explicit disable suppresses new probes on all
non-listener ports in wired scope mode. Remove any existing Discover adaptation
through the established lifecycle before switching scope or disabling a
previously persisted redirect. Expiring a probe stops it from admitting new
TCP connections. Existing conntrack mappings expire with their connections. Prior receipts and owned nftables fragments
must agree with the configured scope. The service re-observes reconnects for
that same endpoint and does not retarget it automatically.

## Disposable lab

Use a Linux host with unprivileged user, mount and network namespaces, overlayfs,
iproute2, nftables, tcpdump, a C compiler, and a virtual environment with this
project installed. Run from the checkout after activating that environment.

```sh
PYTHONPATH=.:src python scripts/wired_discover_lab.py
```

The harness creates its own simulator client, Linux router, satellite and
secondary uplink. The client speaks OCPP 1.6 over real WebSocket connections
and checks BootNotification and connector status responses. The lab uses an
isolated schema directory and mounts. It does not launch a Reports process or
write any events to production accounting.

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
