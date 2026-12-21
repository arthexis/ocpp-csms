# Optional charger network policy

`ansible/playbooks/charger-network.yml` is separate from installation. Nothing
is changed unless `charger_network_enabled=true` is explicitly supplied for a
host. It assumes a **dedicated** charger Ethernet link with one attested IPv4/MAC
peer, local CSMS port 9000 (existing Discover redirect remains untouched), existing
NAT/forwarding, systemd-timesyncd and preinstalled nftables/dnsmasq/Python. It does
not change charger configuration, install packages, restart CSMS, or reload the
global firewall. It cannot isolate devices sharing the same physical L2 segment.

Example inventory variables (illustrative; supply actual MAC, CP and approved
current Collector IPv4 through a private inventory):

```yaml
charger_network_enabled: true
charger_network_interface: eth0
charger_network_uplink: wlan1
charger_network_local_ip: 192.168.129.10
charger_network_peer_ip: 192.168.129.182
charger_network_peer_mac: "02:00:00:00:00:01"
charger_network_cp: example-charge-point
charger_network_collector_ip: 192.0.2.1 # replace with approved live address
charger_network_ntp: true
charger_network_ping_compat: false
charger_network_adopt_existing: false
```

Run with an explicit inventory/limit and `--check` first. The check is a read-only
preflight, not a prediction of all changed files. For an existing manual pilot,
explicitly set `charger_network_adopt_existing=true` after backing up the live
configuration. 002 and 005 use different peer addresses and MACs. Leave ping
compatibility false for NTP; 002 was observed exchanging NTP with external
ICMP blocked. 001 without an associated charger should remain disabled; no
service or firewall changes are made.

The isolated resolver answers the pinned Collector IPv4 and, when enabled,
maps all four `0.pool.ntp.org` through `3.pool.ntp.org` IPv4 names to the
local responder. Other queries fail closed. The complete set matters for
clients that resolve all four names before sending NTP. The Collector IP is
pinned intentionally: reconcile the policy with an explicitly approved current
DNS answer before an address change. IP/port
filtering is not TLS SNI enforcement; no unrelated HTTPS host should be assumed
isolated if it shares the same public IP. DNS logs are in
`journalctl -u ocpp-charger-dns.service`, NTP logs in
`journalctl -u ocpp-charger-ntp.service`. The SNTP responder relies on
the host's synchronized clock and the systemd-timesyncd D-Bus NTPMessage
and ServerAddress properties (via busctl JSON). It reports the measured
upstream round-trip delay, inherited root delay and dispersion, offset,
jitter and conservative age allowance. A short cache and bounded request
bursts keep simultaneous queries inexpensive, while Linux kernel receive
timestamps (the time64 socket ABI, checked at install time) preserve the actual
arrival time of queued packets. It withholds replies if unsynchronized, stale
or upstream timing evidence is invalid. It is not a general NTP daemon.

Rollback: keep the Ansible backup filenames and the previous live table saved
in `/var/lib/ocpp-charger-network/firewall.previous.nft`. On an idle charger,
restore prior config files and the prior dedicated table in one nft transaction
(delete only `inet ocpp_charger_egress`, then include the previous table if
present); restore only the prior include line, unit state, and service files.
Do not flush the global ruleset. Removing the guard restores the previous
network exposure; authorize that explicitly. No automatic rollback to an
unrestricted link is performed after a failure. A dedicated removal playbook
and real reboot/idempotency verification remain follow-up work.

Field pilots: 002 required a static Ethernet IP, explicit gateway and DNS
before central upload succeeded. 005 already had these settings and delivered
diagnostics both before and after restricted DNS/firewall/SNTP setup, without
ping simulation or reduced certificate validation. Physical SNTP client
acceptance and non-IoCharger interoperability are not yet verified.
