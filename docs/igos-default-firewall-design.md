# igOS default firewall — closed by default

Status: design, options under review (started 2026-12-17). Addresses Z2 and
Z3 of [igos-zero-trust-design.md](igos-zero-trust-design.md).

Evidence comes from the code (vyos-1x, vyos-build, flask-react-web) and
from 10.10.200.6 (IOLAN SDX4, image 999.202612161802) on 2026-12-17,
unless stated otherwise.

## 1. Problem

An igOS unit ships with no firewall. Everything that listens is reachable,
on IPv4 and IPv6, on every interface:

| Port | Owner | Why it listens | Wanted |
|---|---|---|---|
| tcp 22 | sshd | `service ssh` | yes |
| tcp 80, 443 | nginx | `service https` (+ `enable-http-redirect`) | yes |
| udp 123 | chronyd | `service ntp` (`allow-client` limits who is served) | when serving NTP |
| tcp/udp 111 | rpcbind | `rpcbind.socket` + `.service`, enabled by Debian, pulled in by `nfs-common` (vyos-1x Depends) | no |
| udp 162 | systemd (`snmptrapd.socket`) | Debian enables the socket; `snmpd` pulls in `snmptrapd` | no |
| udp 3784, 4784, 7784 | FRR bfdd | `bfdd=yes` in `/etc/frr/daemons`; opens sockets with no BFD configured | no |

On 10.10.200.6:

- `firewall` is empty; no `vyos_filter` table; every hook chain has
  `policy accept`.
- `nat source rule 10` masquerades out `eth0`, the only interface. NAT only
  rewrites addresses; it does not filter traffic to the unit (§4.1).
- `eth0` has a SLAAC address (`fd12:3456:789a:0:280:baff:fe00:150`), so all
  of the above also answers on a routable IPv6 address.

None of the 43 model `default-config` files in vyos-build
(`data/models/*/*/default-config`) has a `firewall` section.

Customers use igOS units as edge routers and expect firewall behavior:
closed by default, they open what they need. Cisco ASA/Firepower, Fortinet,
Juniper SRX, Ubiquiti EdgeOS and MikroTik ship that way; plain VyOS (and
Cisco IOS routers) do not.

## 2. Options

| Option | What it is | When |
|---|---|---|
| **R. Rules-based** (§5) | Factory input/forward rules, with interface groups and port groups the customer edits | Phase 1 candidate |
| **Z. Zone-based** (§6) | Factory VyOS zones (LAN, WAN, UPLINK, LOCAL) and zone-to-zone rulesets | Phase 1 candidate |
| **A. Auto-open** (§7) | Configuring a service opens its port, scoped by the service's own options (Cisco ASA / Fortinet / SRX behavior) | Future; layers on top of R or Z |

R and Z are alternatives for the factory default; the choice can differ
per product line (for example Z on IRG edge routers, R on IOLAN device
servers). §8 compares them. Everything in §4 applies to both.

## 3. Decisions

Taken:

| Question | Decision |
|---|---|
| Closed by default | Yes, input and forward, IPv4 and IPv6 |
| Edge models (WAN + LAN) | Management from LAN only; WAN closed |
| Device servers (one or two Ethernet ports) | GUI and SSH (when enabled) stay reachable on the Ethernet port(s); nothing routed by default, routing back out the same port one step away |
| SSH service on device servers | Off in the factory config (as on every model today); port 22 stays open in the firewall; the GUI offers it at first setup and turns on `dynamic-protection` with it (§4.10) |
| Existing units | Migrate: add the default firewall to units that have none |
| Stray sockets | Mask rpcbind and snmptrapd in the image |
| Auto-open | Keep as a future option (§7). First provider would be serial lines, which would replace the manual `SERIAL-PORTS` group; **future item**, not part of the current defaults (2026-12-18) |
| Serial ports (IOLAN SDX1/2/4) | Factory config has no `service serial`: ports stay off (the board powers the transceivers off at boot until a port is configured) and `SERIAL-PORTS` stays empty. No port is exposed until the customer configures it and opens its TCP port. Decided 2026-12-18; the usual customer use case is not known yet |
| Edge LAN interface (IRG) | `eth0` directly, no bridge: every IRG model has one Ethernet port and no Wi-Fi (`model.conf`: `ethernet = 1`, `wifi = false`). Decided 2026-12-20 |
| Edge IPv4 / IPv6 (IRG) | IPv4: `eth0` 192.168.1.1/24, DHCP server and DNS (forwarded to the carrier's DNS servers: `service dns forwarding dhcp wwan0`), masquerade out `wwan0`. IPv6: the carrier /64 on `eth0` (`wwan0 ipv6-bridging interface eth0`), plus ULA `fd08::1/64` for management. GUI reachable from `eth0` over both. Decided 2026-12-20 |
| Serial ports on edge (IRG) | Same as the SDX: no serial config, `SERIAL-PORTS` empty; a port added to it opens on the WAN (LAN reaches everything anyway). Decided 2026-12-20 |
| Ping on edge WAN | Dropped, IPv4 and IPv6 (stealth). Decided 2026-12-20 |
| PerleCLOUD | Already on by default on every model without config: the igos-cloud-proxy package enables its systemd unit, and `service_cloud.py` only stops it when `service cloud` is configured and then removed. It connects out, so no firewall rule is needed |

Pending:

- R or Z, per product line (§8).
- Open questions (§11).

## 4. Common to both options

### 4.1 Why NAT is not a firewall

`nat source ... translation address masquerade` rewrites the source address
of connections leaving an interface. It never sees traffic addressed to the
unit itself (input hook), so it closes nothing on the unit. It only hides
hosts *behind* the unit, as a side effect (no mapping for unsolicited
inbound), and even that breaks if someone routes to the inside subnet
through the unit, because there is no forward filter.

### 4.2 Product profiles

Three profiles cover every model's factory interface layout:

| Profile | Models | Interfaces in `default-config` | Roles |
|---|---|---|---|
| **Edge** | IRG-1000, IRG-1A00, IRG-4000, IRG-5611[-C], IRG-5612[-C], IRG-7610[-C] | `eth0` 192.168.1.1/24 + `fd08::1/64` (DHCP server, DNS) and the carrier /64 (`ipv6-bridging`); `wwan0` (cellular, source NAT out) | LAN = `eth0`; WAN = `wwan0` |
| **Device server** | IOLAN-1000, -2A00, -2B00, -2C00, -3000, -4000, SDX1[-T], SDX2[-T], SDX4[-T], SDM2/SDM4 (all variants) | `eth0` (+ `eth1`), DHCP | UPLINK = `eth0`, `eth1` (management and serial data) |
| **Device server + Wi-Fi AP** | IOLAN-2D00, -2E00, -2F00, SDW2/SDW4 (all variants) | `eth0`, `eth1` DHCP; `br1` 192.168.1.1/24 over `wlanN` (DHCP server, DNS) | UPLINK = `eth0`, `eth1`; LAN = `br1` |

EVM boards (`am64x-evm/evm`, `j7200/evm`) are development boards with no
interfaces in their default config; they get the device-server profile
(open question 7).

What each profile allows, whichever option implements it:

| From → to | Edge | Device server | Device server + Wi-Fi |
|---|---|---|---|
| LAN → router | all | — | all |
| UPLINK → router | — | SSH, HTTP(S), serial ports, ping | SSH, HTTP(S), serial ports, ping |
| WAN → router | only ports the customer opens (`WAN-OPEN`, `SERIAL-PORTS`) | — | — |
| LAN → WAN / UPLINK | all | — | all (source NAT out `eth0`) |
| WAN / UPLINK → LAN | port forwards only | — | port forwards only |
| UPLINK → UPLINK (routed back out) | — | off; one step to enable (§4.4) | off; one step to enable |
| Router → anywhere | all | all | all |
| Always | established/related, loopback, DHCP / DHCPv6 client replies, ICMPv6 (§4.3) | same | same |

### 4.3 IPv6

- ICMPv6 must be accepted from every interface, or neighbor discovery and
  SLAAC break (eth0 on 10.10.200.6 now uses SLAAC).
- DHCPv6 client replies: udp 547 → 546.
- Every IPv4 rule set needs its IPv6 twin (`firewall ipv6 ...` for R,
  `ipv6-name` for Z).
- IPv6 forwarding stays on; SLAAC works because vyos-1x sets
  `accept_ra = 2` for `ipv6 address autoconf` (verified on 10.10.200.6).
- IRG `wwan0 ipv6-bridging interface eth0` routes, despite its name: the
  wwan FSM puts the carrier /64 on `eth0`, turns on forwarding and
  proxy-NDP on `wwan0`, and runs its own radvd on `eth0`
  (`interfaces_wwan_state_machine.py`, `docs/vyos-wwan-set-commands.md`).
  LAN IPv6 traffic therefore passes the inet forward hook, and the normal
  `firewall ipv6 forward` rules filter it; no bridge rules are needed.
- With `ipv6-bridging translate-prefix` (NPTv6, not in the factory config)
  the FSM DNATs **every** inbound packet for the carrier /64 to the
  internal /64 (table `ip6 wwanN_nptv6`). A forward rule matching
  `connection-status nat destination` would then accept all inbound IPv6
  to the whole LAN, so the edge IPv6 forward chain has no such rule.
- The ULA `fd08::1/64` on `eth0` is the router's address. Every ULA /64 on
  the bridged LAN is advertised for SLAAC whether or not the bearer is up
  (router lifetime 0 without it), by `igos-wwan-lan-radvd@wwan0.service`,
  which keeps running when the wwan manager stops or crashes. So
  `fd08::1` is reachable over IPv6 from the LAN, IPv6-only hosts
  included, with the cellular link down (decided 2026-12-20, open
  question 16).

### 4.4 Device servers and routing

A device server is normally an endpoint: with one Ethernet port a forwarded
packet can only go back out the port it came in on; with two (SDM, both
DHCP) they are two attachments, not an inside and an outside. But routing
back out the same port is a real use:

- router on a stick: VLAN sub-interfaces `eth0.10`, `eth0.20` routed
  between each other;
- two IP subnets on one segment (secondary address on `eth0`), the unit as
  gateway between them;
- VPN gateway: LAN hosts reach a WireGuard / IPsec tunnel through the unit
  (in `eth0`, out the tunnel).

So the kernel keeps forwarding on (as today), the firewall routes nothing
by default, and a ready-made "route via uplink" policy ships switched off
(§5.4, §6.4). Not `system ip/ipv6 disable-forwarding`: that would make the
uses above a two-step change.

When hosts and the gateway share one subnet, the kernel sends ICMP
redirects so hosts go direct next time; `set firewall global-options
send-redirects disable` stops that if unwanted. The factory
`nat source rule 10` (masquerade out `eth0`) stays: it matches nothing
until routing is enabled (open question 9).

### 4.5 Stray listeners (Z3)

Done 2026-12-21 in the vyos-build services hook
(`data/live-build-config/hooks/live/18-enable-disable_services.chroot`):

- `systemctl mask snmptrapd.socket` (udp 162). Nothing in vyos-1x receives
  traps (`service snmp trap-target` only sends); `snmptrapd.service` stays
  available.
- `systemctl disable rpcbind.socket rpcbind.service` (tcp/udp 111), not
  masked: rpcbind now starts only when NFS needs it. vyos-1x Depends on
  `nfs-common` for the serial NFS remote port buffer (`serial.py` sets
  `port_buffer_remote` for `nfs.server.address`; `iolan_apps` mounts). An
  NFSv3 mount with locking runs `start-statd`, which does `systemctl start
  rpc-statd.service`, and that unit `Requires=rpcbind.socket` (nfs-utils
  units, checked in the Debian packages), so rpcbind comes up with it.
  NFSv4 and `nolock` mounts don't need it at all. No `serial.py` change.
- bfdd (udp 3784, 4784, 7784) stays: VyOS runs a fixed FRR daemon set and
  BFD (`protocols bfd`, BFD on static routes and BGP neighbours) expects it.
  With no session configured it ignores incoming packets; the firewall
  drops the ports outside the LAN.

Only units that install the new image are affected; existing units keep
the listeners until upgraded, with only the firewall closing them.

Scan of 10.10.200.6 (SDX4, image 999.202612161802, no firewall yet) from
the LAN on 2026-12-21: tcp 22, 80, 111, 443 open; udp 111 and 123 answer;
nothing else answers on tcp (top 3000 ports).

Needed with either option: both trust the LAN fully (edge, Wi-Fi LAN), so
without this those listeners stay reachable from inside, and a customer
rule that accepts everything would expose them again.

### 4.6 Where the defaults live

- **New installs and factory reset:** each model's
  `data/models/<platform>/<model>/default-config` (vyos-build) gets the
  `firewall { ... }` section of its profile, in the chosen option.
  `vyos-router` copies it to `config.boot.default` at boot.
- To keep 43 files consistent, each profile's section lives once in
  vyos-build (proposed `data/models/firewall/<option>-<profile>.conf`) and a
  build step or CI check makes sure each model's `default-config` contains
  its profile verbatim (open question 8).

### 4.7 Migration of existing units

New igOS migration script `src/migration-scripts/igos/3-to-4`
(vyos-1x; bump `include/version/igos-version.xml.i` to 4). Runs once, at
the first boot of the new image, on the saved config:

1. If the config has **any** `firewall` node, do nothing. A customer who
   configured a firewall keeps it untouched.
2. Resolve the unit's model (`vyos.system.model.find_model()`) and read the
   `firewall` subtree of that model's `default-config`, so migration and
   factory defaults come from the same file.
3. Fit it to the unit's actual interfaces (option-specific: §5.5, §6.5).
4. **Routing guard (device servers):** if the existing config has
   interfaces that may be routed today (VLAN sub-interfaces, a second
   address on the uplink, VPN or tunnel interfaces), switch the "route via
   uplink" policy on, so the unit keeps routing after upgrade.
5. **Lockout guard (edge units):** a migrated IRG may be managed today over
   the cellular WAN. Migration therefore also opens 22, 80 and 443 on WAN,
   marked `migrated: remove to close WAN management`. New installs don't
   get this (open question 3).
6. Log what was added.

Units with no matching model (no EEPROM identity) are skipped and logged.

### 4.8 GUI today (flask-react-web)

- **IPv4 and IPv6 rule tabs** are implemented: rules with an interface
  `name` match, `global-options` (state policy, all-ping, log-martians),
  backed by parser/generator code with tests
  (`flask/app/core/security/parser/firewall.py`).
- **No firewall groups:** nothing reads or writes `interface-group`,
  `port-group` or `address-group`.
- **Zone-Based Firewall tab is a mock-up:**
  `react/src/components/firewall/ZoneBasedFirewallVisual.tsx` shows
  hard-coded zones ("Zone 1" with ETH0/ETH1), and the backend
  `update_firewall_zone()` (`flask/app/core/security/service/firewall.py`)
  is `pass`; the `zoneBasedFirewall` field is accepted and ignored.
- **Risk to verify before shipping either option:** the GUI save computes a
  diff between its model (`global-options`, `ipv4`, `ipv6`) and the
  current firewall (`compare_configs()`), and turns keys missing from its
  model into deletes. If the firewall read includes `group` or `zone`, a
  GUI save could delete the factory groups or zones. Test on a unit with
  each option's factory firewall.

So both options need GUI work: R needs group support (and must round-trip
group matches in rules); Z needs the zone tab implemented.

### 4.9 Containers

From code (`src/conf_mode/container.py`, `data/templates/https/nginx.default.j2`)
and nftables behavior; not yet tested on a unit.

How the firewall sees a container depends on its network mode:

| Mode | Interface | Path through the firewall | Result with §5 / §6 as written |
|---|---|---|---|
| `container network <net>` (bridge, usual) | `pod-<net>`; the unit is the prefix's first address (or `gateway`) | container → unit: input; container ↔ outside: forward; published ports: DNAT, then forward | **All dropped**: `pod-*` is in no group or zone. That includes the container's DNS (aardvark-dns on the bridge address, port 53) |
| `allow-host-networks` | the unit's own | the unit's own traffic: output, not filtered | Outbound works; ports it listens on are closed like any service |
| `network <net> type macvlan parent ethN` | own MAC on `ethN` | bypasses the unit's IP stack | Not filtered at all; it can't reach the unit's own addresses on `ethN` (macvlan limitation) |

Podman (netavark) adds its own accept and NAT rules, but in nftables a drop
in any base chain on a hook is final, so the VyOS chains decide.

API calls from a container. nginx serves the API paths only to `127.0.0.1`
and to `service https allow-client` addresses (IPv4 or IPv6 addresses and
prefixes), and a caller through nginx needs an API key:

- Bridge network: the container calls the unit's address on `pod-<net>`
  (`https://172.20.0.1/`, `https://[fd00:c0::1]/`), from its own address. Add
  the network's prefix to `allow-client`. IPv6-only networks work the same
  way: nginx listens on `[::]:443`.
- Host network (and programs on the unit itself): `https://127.0.0.1/`
  works, and so do `https://[::1]/` and `https://localhost/` (`nginx.default.j2`
  allows `::1` next to `127.0.0.1`; before 2026-12-18 they got 403, because
  `/etc/hosts` maps `localhost` to both and `getaddrinfo` prefers `::1`).

Proposal: containers are trusted outbound like a LAN; inbound only through
published ports; container → unit only DNS by default.

Option R, in every profile (the group matches nothing until a container
network exists):

```
# NOT YET SHIPPABLE: interface-group members reject the 'pod-*' wildcard (open question 13)
set firewall group interface-group CONTAINERS interface 'pod-*'

set firewall ipv4 input filter rule 70 description 'container DNS (aardvark-dns)'
set firewall ipv4 input filter rule 70 action accept
set firewall ipv4 input filter rule 70 inbound-interface group CONTAINERS
set firewall ipv4 input filter rule 70 protocol tcp_udp
set firewall ipv4 input filter rule 70 destination port 53

set firewall ipv4 forward filter rule 40 description 'containers to anywhere'
set firewall ipv4 forward filter rule 40 action accept
set firewall ipv4 forward filter rule 40 inbound-interface group CONTAINERS

# device server: add rule 20 (already in edge and Wi-Fi) for published ports
set firewall ipv4 forward filter rule 20 description 'port forwards (nat destination)'
set firewall ipv4 forward filter rule 20 action accept
set firewall ipv4 forward filter rule 20 connection-status nat destination

# + IPv6 twins; ICMPv6 (rule 15) already covers neighbor discovery on pod-*
```

Containers that call the API also need 443 from `CONTAINERS` (customer adds
it, with the prefix in `allow-client`).

Option Z: network names are chosen by the customer, so the factory config
can't name the members (unless `member interface` takes wildcards, open
question 10). The customer adds, per container network:

```
set firewall zone CONTAINERS member interface pod-<net>
set firewall zone CONTAINERS from LOCAL firewall name ACCEPT-ALL
set firewall zone CONTAINERS from UPLINK firewall name UPLINK-TO-LAN      # published ports only (edge: from WAN, WAN-TO-LAN)
set firewall zone UPLINK from CONTAINERS firewall name ACCEPT-ALL         # (edge: WAN)
set firewall zone LOCAL from CONTAINERS firewall name CONTAINERS-TO-LOCAL # DNS 53, default drop
```

With Z, `container.py` should warn on commit when a `pod-<net>` interface is
in no zone. With R nothing is needed: the `pod-*` wildcard covers new
networks.

### 4.10 SSH off by default

No model's `default-config` has `service ssh`, and the factory `igos` user
has a locked password (`encrypted-password '!'`), so SSH at first boot
would only add a listener that can't accept a login. Device servers keep
it that way:

- **Service off, port open.** Port 22 stays in `MGMT-PORTS` (R) or
  `UPLINK-TO-LOCAL` (Z), so turning SSH on needs no firewall change. Whether
  the service runs is the control.
- **Why off:** less attack surface (sshd has had pre-login flaws such as
  CVE-2024-6387); secure-by-default and least-functionality expectations
  (EU Cyber Resilience Act, IEC 62443-4-2) that device-server customers
  check against.
- **One step to turn on.** The GUI's first-time setup offers an unchecked
  "Enable SSH" box next to the password step; the SSH page can turn it on
  later.
- **Brute-force blocking with it.** When the GUI turns SSH on it also sets
  `service ssh dynamic-protection` (sshguard). sshguard reads sshd's log and
  blocks an address through its own nftables table, so it works alongside
  this firewall. VyOS defaults: `threshold` 30 (about 3 failed logins at 10
  points each), `block-time` 120 s (×1.5 for each repeat block),
  `detect-time` 1800 s (score forgotten after 30 minutes), `allow-from`
  for addresses never blocked. It covers SSH only, not the GUI login.
- **Recovery without SSH:** the `ttyS0` console or the push-button factory
  reset, if the GUI fails on a unit whose owner never turned SSH on.

## 5. Option R: rules-based

### 5.1 Building blocks

Ordinary VyOS groups, so the customer (and the GUI) changes behavior by
editing a group, not rules:

| Group | Type | Contents | Profiles |
|---|---|---|---|
| `LAN` | interface-group | trusted inside interfaces | edge, Wi-Fi |
| `WAN` | interface-group | untrusted outside interfaces | edge |
| `UPLINK` | interface-group | `eth0`, `eth1` (dual-port models only). `interface-group` members don't accept wildcards (`eth0*`, `pod-*` fail validation); a VLAN sub-interface (`eth0.10`) is added by name | device server, Wi-Fi |
| `MGMT-PORTS` | port-group | 22, 80, 443 | device server, Wi-Fi |
| `WAN-OPEN` | port-group | empty; customer adds ports to open on WAN | edge |
| `SERIAL-PORTS` | port-group | serial line TCP ports (open question 2); opened on `UPLINK` (device server, Wi-Fi) or `WAN` (edge) | all |
| `CONTAINERS` | interface-group | `pod-*` (container bridge networks, §4.9) | all |

Rule numbers below 100 are factory rules; customer rules go from 100 up
(open question 1). Factory rules are evaluated first.

### 5.2 Common rules

```
set firewall global-options state-policy established action accept
set firewall global-options state-policy related action accept
set firewall global-options state-policy invalid action drop

set firewall ipv4 input filter default-action drop
set firewall ipv4 input filter rule 10 description 'loopback'
set firewall ipv4 input filter rule 10 action accept
set firewall ipv4 input filter rule 10 inbound-interface name lo
set firewall ipv4 input filter rule 20 description 'DHCP client replies'
set firewall ipv4 input filter rule 20 action accept
set firewall ipv4 input filter rule 20 protocol udp
set firewall ipv4 input filter rule 20 source port 67
set firewall ipv4 input filter rule 20 destination port 68

set firewall ipv4 forward filter default-action drop

# IPv6: same, plus
set firewall ipv6 input filter rule 15 description 'ICMPv6 (ND, RA, errors)'
set firewall ipv6 input filter rule 15 action accept
set firewall ipv6 input filter rule 15 protocol ipv6-icmp
# rule 20: udp 547 -> 546
```

The output chain is left alone: the router's own traffic is not filtered.

### 5.3 Edge (IRG)

```
set firewall group interface-group LAN interface eth0
set firewall group interface-group WAN interface wwan0

set firewall ipv4 input filter rule 30 description 'LAN to router'
set firewall ipv4 input filter rule 30 action accept
set firewall ipv4 input filter rule 30 inbound-interface group LAN
set firewall ipv4 input filter rule 40 description 'customer-opened ports on WAN'
set firewall ipv4 input filter rule 40 action accept
set firewall ipv4 input filter rule 40 inbound-interface group WAN
set firewall ipv4 input filter rule 40 protocol tcp_udp
set firewall ipv4 input filter rule 40 destination group port-group WAN-OPEN
set firewall ipv4 input filter rule 50 description 'serial line ports'
set firewall ipv4 input filter rule 50 action accept
set firewall ipv4 input filter rule 50 inbound-interface group WAN
set firewall ipv4 input filter rule 50 protocol tcp_udp
set firewall ipv4 input filter rule 50 destination group port-group SERIAL-PORTS

set firewall ipv4 forward filter rule 10 description 'LAN to anywhere'
set firewall ipv4 forward filter rule 10 action accept
set firewall ipv4 forward filter rule 10 inbound-interface group LAN
set firewall ipv4 forward filter rule 20 description 'port forwards (nat destination)'
set firewall ipv4 forward filter rule 20 action accept
set firewall ipv4 forward filter rule 20 connection-status nat destination

# IPv6: input rules 30-50 twinned; ICMPv6 echo from WAN dropped before rule 15
set firewall ipv6 input filter rule 14 description 'no ping from WAN'
set firewall ipv6 input filter rule 14 action drop
set firewall ipv6 input filter rule 14 inbound-interface group WAN
set firewall ipv6 input filter rule 14 protocol ipv6-icmp
set firewall ipv6 input filter rule 14 icmpv6 type-name echo-request
# IPv6 forward: rule 10 only, no 'nat destination' rule (§4.3, NPTv6)
set firewall ipv6 forward filter rule 10 description 'LAN to anywhere'
set firewall ipv6 forward filter rule 10 action accept
set firewall ipv6 forward filter rule 10 inbound-interface group LAN
```

GUI, SSH, DHCP, DNS and NTP work from the LAN, over IPv4 and IPv6; nothing
answers on the cellular WAN, ping included, until the customer adds a port
to `WAN-OPEN` or `SERIAL-PORTS`. LAN hosts with carrier IPv6 addresses get
RFC 6092 simple security: outbound allowed, inbound only replies.
PerleCLOUD keeps working: the agent connects out and replies match
`established`.

Status (2026-12-20): written into the vyos-build `default-config` of all
nine IRG models, with `eth0` as the LAN (the `br1` bridge with `eth0` as its
only member is gone).

### 5.4 Device server, and device server + Wi-Fi

```
set firewall group interface-group UPLINK interface eth0
set firewall group interface-group UPLINK interface eth1      # dual-port models only (not the SDX)
set firewall group port-group MGMT-PORTS port 22
set firewall group port-group MGMT-PORTS port 80
set firewall group port-group MGMT-PORTS port 443

set firewall ipv4 input filter rule 30 description 'management on uplink'
set firewall ipv4 input filter rule 30 action accept
set firewall ipv4 input filter rule 30 inbound-interface group UPLINK
set firewall ipv4 input filter rule 30 protocol tcp
set firewall ipv4 input filter rule 30 destination group port-group MGMT-PORTS
set firewall ipv4 input filter rule 40 description 'serial line ports'
set firewall ipv4 input filter rule 40 action accept
set firewall ipv4 input filter rule 40 inbound-interface group UPLINK
set firewall ipv4 input filter rule 40 protocol tcp_udp
set firewall ipv4 input filter rule 40 destination group port-group SERIAL-PORTS
set firewall ipv4 input filter rule 50 description 'ping'
set firewall ipv4 input filter rule 50 action accept
set firewall ipv4 input filter rule 50 protocol icmp
set firewall ipv4 input filter rule 50 icmp type-name echo-request

# routing back out the uplink (§4.4): off until 'disable' is deleted
set firewall ipv4 forward filter rule 30 description 'route via uplink (delete "disable" to enable)'
set firewall ipv4 forward filter rule 30 action accept
set firewall ipv4 forward filter rule 30 inbound-interface group UPLINK
set firewall ipv4 forward filter rule 30 disable
```

Device server + Wi-Fi adds the Wi-Fi LAN:

```
set firewall group interface-group LAN interface br1
set firewall ipv4 input filter rule 60 description 'Wi-Fi LAN to device'
set firewall ipv4 input filter rule 60 action accept
set firewall ipv4 input filter rule 60 inbound-interface group LAN
set firewall ipv4 forward filter rule 10 description 'Wi-Fi LAN to uplink'
set firewall ipv4 forward filter rule 10 action accept
set firewall ipv4 forward filter rule 10 inbound-interface group LAN
set firewall ipv4 forward filter rule 20 description 'port forwards (nat destination)'
set firewall ipv4 forward filter rule 20 action accept
set firewall ipv4 forward filter rule 20 connection-status nat destination
```

On 10.10.200.6 this closes 111, 123, 162 and BFD, keeps 22, 80, 443, and
routes nothing until rule 30 is enabled.

### 5.5 Migration specifics

Drop group members that don't exist in the config; add every configured
`ethernet ethN` to `UPLINK` (as `ethN*`); lockout guard adds 22/80/443 to
`WAN-OPEN`; routing guard deletes `disable` on forward rule 30.

## 6. Option Z: zone-based

### 6.1 How VyOS zones work (vyos-1x, verified in code)

From `interface-definitions/firewall.xml.in`, `src/conf_mode/firewall.py`
and `data/templates/firewall/nftables-zone.j2`:

- `firewall zone <Z> member interface <if>` (or `member vrf`); an interface
  can be in one zone only.
- One zone may be `local-zone`: the router itself (Cisco "self" zone). It
  can't have members.
- `firewall zone <Z> from <Y> firewall name <ruleset>` (and `ipv6-name`):
  what may enter zone Z from zone Y; the ruleset is a `firewall ipv4 name`
  (and `ipv6 name`). `default-firewall` gives a ruleset for every source
  zone without its own `from`.
- `default-action` (drop or reject; **default drop**) for anything else
  entering the zone.
- Rendered as separate base chains at priority 1 on the forward, input and
  output hooks (`VYOS_ZONE_FORWARD`, `VYOS_ZONE_LOCAL`,
  `VYOS_ZONE_OUTPUT`), in the same `vyos_filter` table as the
  `ipv4 input|forward filter` chains (priority 0). A packet must pass
  both, so with zones the `input|forward filter` chains stay unconfigured
  (accept).
- `global-options state-policy` is applied first in the zone chains.

Behaviors that matter for defaults:

| Case | Result |
|---|---|
| Traffic to the router from an interface in no zone | Dropped (local zone default-action) |
| Router's own traffic out to a zone without `from LOCAL` | **Dropped** (local zone out chain default). Every zone needs `from LOCAL`, or DNS, NTP and PerleCLOUD from the router break |
| Forwarded traffic whose **outbound** interface is in no zone | Not zone-filtered (accepted) |
| Traffic between interfaces of the same zone | Accepted unless `intra-zone-filtering` is set |
| New interface (VLAN, WireGuard, OpenVPN) | Must be added to a zone by name (wildcard support for `member interface`: to verify) |

### 6.2 Common pieces

```
set firewall global-options state-policy established action accept
set firewall global-options state-policy related action accept
set firewall global-options state-policy invalid action drop

set firewall ipv4 name ACCEPT-ALL default-action accept
set firewall ipv6 name ACCEPT-ALL default-action accept

set firewall zone LOCAL local-zone
set firewall zone LOCAL default-action drop
```

Every zone gets `from LOCAL firewall name ACCEPT-ALL` (and `ipv6-name`),
so the router's own traffic is not blocked (same as option R, which leaves
output alone). Rulesets into LOCAL always start with the common rules:
DHCP / DHCPv6 client replies and, for IPv6, ICMPv6.

### 6.3 Edge (IRG)

```
set firewall zone LAN member interface eth0
set firewall zone LAN default-action drop
set firewall zone LAN from LOCAL firewall name ACCEPT-ALL
set firewall zone LAN from WAN firewall name WAN-TO-LAN

set firewall zone WAN member interface wwan0
set firewall zone WAN default-action drop
set firewall zone WAN from LOCAL firewall name ACCEPT-ALL
set firewall zone WAN from LAN firewall name ACCEPT-ALL

set firewall zone LOCAL from LAN firewall name LAN-TO-LOCAL
set firewall zone LOCAL from WAN firewall name WAN-TO-LOCAL

# LAN-TO-LOCAL: accept all (DHCP, DNS, GUI, SSH, NTP)
set firewall ipv4 name LAN-TO-LOCAL default-action accept
# WAN-TO-LOCAL: drop, except DHCP client replies and ports the customer opens
set firewall ipv4 name WAN-TO-LOCAL default-action drop
set firewall ipv4 name WAN-TO-LOCAL rule 20 ...   # DHCP client replies
set firewall ipv4 name WAN-TO-LOCAL rule 40 destination group port-group WAN-OPEN ...
set firewall ipv4 name WAN-TO-LOCAL rule 50 destination group port-group SERIAL-PORTS ...
# WAN-TO-LAN: port forwards only
set firewall ipv4 name WAN-TO-LAN default-action drop
set firewall ipv4 name WAN-TO-LAN rule 20 connection-status nat destination
set firewall ipv4 name WAN-TO-LAN rule 20 action accept
# + ipv6-name twins (ICMPv6 accepted in *-TO-LOCAL, except echo-request
#   from WAN); the IPv6 WAN-TO-LAN has no 'nat destination' rule (§4.3)
```

`show firewall zone-policy` shows the matrix: LAN → WAN allowed, WAN → LAN
port forwards only, LAN → router all, WAN → router `WAN-OPEN` only.

### 6.4 Device server, and device server + Wi-Fi

```
set firewall zone UPLINK member interface eth0
set firewall zone UPLINK member interface eth1     # dual-port models only
set firewall zone UPLINK default-action drop
set firewall zone UPLINK from LOCAL firewall name ACCEPT-ALL
# routing back out the uplink (§4.4): intra-zone traffic is accepted by
# default, so the factory config sets it off; delete to enable
set firewall zone UPLINK intra-zone-filtering action drop

set firewall zone LOCAL from UPLINK firewall name UPLINK-TO-LOCAL
# UPLINK-TO-LOCAL: DHCP client replies, MGMT-PORTS (22/80/443),
# SERIAL-PORTS, ping; default-action drop
```

VLAN sub-interfaces and tunnels must be added to `UPLINK` (or their own
zone) by name before they pass anything (§6.1).

Device server + Wi-Fi adds:

```
set firewall zone LAN member interface br1
set firewall zone LAN from LOCAL firewall name ACCEPT-ALL
set firewall zone LAN from UPLINK firewall name UPLINK-TO-LAN   # port forwards only
set firewall zone UPLINK from LAN firewall name ACCEPT-ALL      # Wi-Fi clients out
set firewall zone LOCAL from LAN firewall name ACCEPT-ALL       # Wi-Fi LAN to device
```

### 6.5 Migration specifics

Zone members must exist: drop members not in the config, put every
configured `ethernet ethN` and its VLANs in `UPLINK` (device server), and
put any other interface (tunnels, extra bridges) in a zone or leave it
unzoned with a logged warning (unzoned: no access to the router, forwarded
traffic to it not filtered). Lockout guard adds 22/80/443 to `WAN-OPEN`;
routing guard deletes `intra-zone-filtering` on `UPLINK`.

## 7. Option A: services open their own ports (future)

Status (2026-12-18): **future item**; the serial-line provider below is the
first candidate. Until then `SERIAL-PORTS` is edited by hand.

Outline, to design in detail later:

- `src/conf_mode/firewall.py` derives "auto" rules from service config at
  commit (`python/vyos/firewall_auto.py` provider registry: one function
  per service returning family/protocol/ports and any
  `listen-address` / `interface` / `allow-from` restriction). This is the
  Cisco ASA (`ssh <net> inside`), Fortinet (per-interface admin access) and
  SRX (`host-inbound-traffic`) model: the service's own settings say where
  it is reachable.
- On top of R: rendered into `VYOS_INPUT_filter` after the customer's
  rules, before `default-action`. On top of Z: rendered into a chain that
  the `*-TO-LOCAL` rulesets jump to. Not a separate nftables table: every
  base chain on a hook must accept, so a separate default-deny table would
  override the customer's accepts.
- Services trigger a firewall re-render through
  `data/config-mode-dependencies/vyos-1x.json` + `set_dependents('firewall',
  conf)` (the mechanism `nat.py` uses for `conntrack`).
- First provider: serial lines (`service serial device <tty> ...` server
  `port`, required per line, no fixed default), which replaces the manual
  `SERIAL-PORTS` group. Then ssh, https, snmp, dns forwarding, dhcp-server,
  routing protocols, VPN.
- `show firewall` needs an op-mode change to show auto rules
  (`get_nftables_details()` in `src/op_mode/firewall.py` matches nft lines
  to config rules by a `<priority>-<rule id>` comment).

## 8. Comparing R and Z

| | R. Rules-based | Z. Zone-based |
|---|---|---|
| Mental model | Rule lists per hook plus groups | "LAN may reach WAN, WAN may not reach LAN, management from LAN"; familiar from Cisco ZBFW, Fortinet, SRX |
| Seeing the policy | Read input and forward rule lists | `show firewall zone-policy` matrix |
| Open a port on WAN | Add port to `WAN-OPEN` (1 command) | Same, `WAN-OPEN` referenced from `WAN-TO-LOCAL` (1 command) |
| Add a VLAN / new LAN interface | Add to the group by name (1) | Add to a zone (1); forgetting it cuts the interface off from the router |
| Add an isolated guest network | New group + input and forward rules (several, error-prone) | New zone + its `from` policies (clearer; grows per zone pair: 3 zones = 6 pairs, 5 = 20) |
| Router's own traffic | Not filtered | Filtered; needs `from LOCAL` on every zone (shipped, but a trap for customers who rebuild zones) |
| IPv4 + IPv6 | Rules twice | Rulesets twice (`name` + `ipv6-name`) |
| Segmentation later (Z10: LAN, guest, VPN, WAN) | Needs rework | Natural fit |
| Single-network device servers | Simple | Overhead (UPLINK + LOCAL for one network) |
| GUI today | Rules tabs work; groups missing | Zone tab is a mock-up; backend missing |
| GUI later | Group editor + "open a port" | Zone matrix (rows from, columns to); the easiest firewall UI to understand |

Rule of thumb: zones fit products where customers think in several
networks (edge routers, Wi-Fi AP models); rules fit single-network device
servers. Mixing per product line works but means two styles to document,
test and support.

## 9. Testing

- Per profile and option, on a unit with the factory config (fresh
  install):
  - `sudo nft list ruleset` shows the expected chains, default drop.
  - From another host on IPv4 and on the SLAAC address:
    `nmap -sT -p 22,80,111,443` and `nmap -sU -p 111,123,162,3784`
    → only the profile's ports open.
  - DHCP renew, SLAAC, PerleCLOUD connection, NTP client, DNS from the
    router still work (Z: proves `from LOCAL`).
  - Edge: LAN client gets DHCP/DNS, reaches internet over wwan0; GUI from
    LAN works (192.168.1.1, `fd08::1`, the carrier-prefix address), from
    WAN doesn't; a LAN host with a carrier IPv6 address reaches the
    internet and is not reachable from outside (`nmap -6` from a host on
    another carrier); ping from WAN unanswered on IPv4 and IPv6.
  - Device server: a host using the unit as gateway is not routed; after
    enabling "route via uplink" it is (same subnet, VLAN to VLAN, to a
    WireGuard peer); serial line port in `SERIAL-PORTS` reachable.
- Containers (§4.9), on IPv4 and on an IPv6-only container network: inside
  the container, name resolution and outbound traffic work; a published
  port is reachable from the uplink; `curl -k https://<gateway>/info` is
  refused until the prefix is in `allow-client` and 443 is opened from
  `CONTAINERS`. On the unit, `curl -k https://localhost/info` reaches the
  API (smoketest `test_api_ipv6_localhost` covers `[::1]`).
- GUI: open the firewall page and save a change on each option's factory
  firewall; groups / zones must survive (§4.8 risk).
- Migration: config without firewall → firewall added, fitted to the
  unit's interfaces, edge unit still reachable on WAN 22/443; config with
  any firewall → unchanged.
- Image: `systemctl is-enabled snmptrapd.socket` → masked,
  `systemctl is-enabled rpcbind.socket` → disabled; `ss -tulpn` shows no
  111/162. With a serial port buffer to an NFSv3 server: the buffer works
  and rpcbind is running.

## 10. Work breakdown

| Repo | Item | R | Z |
|---|---|---|---|
| vyos-build | Profile sections; add to every model `default-config`; consistency check | ✓ | ✓ |
| vyos-build | Hook masking rpcbind and snmptrapd sockets | ✓ | ✓ |
| vyos-1x | igOS migration 3-to-4 (+ version bump), lockout and routing guards | ✓ | ✓ |
| flask-react-web | Fix save so it never deletes firewall nodes it doesn't model | ✓ | ✓ |
| flask-react-web | Group editor; rules with group matches; "open a port" | ✓ | |
| flask-react-web | Zone tab: real zones, members, zone matrix, rulesets | | ✓ |
| vyos-1x | Docs: zero trust tracker Z2/Z3 status | ✓ | ✓ |
| vyos-build | `CONTAINERS` group and rules in every profile (§4.9) | ✓ | |
| vyos-1x | nginx: `allow ::1` for the API (§4.9) — done 2026-12-18 | ✓ | ✓ |
| vyos-1x | `container.py`: warn when `pod-<net>` is in no zone | | ✓ |
| flask-react-web | First-time setup: unchecked "Enable SSH" box; turning SSH on also sets `dynamic-protection` (§4.10) | ✓ | ✓ |
| later | Option A (§7) | | |

## 11. Open questions

1. R: factory rules 10–99, customer rules 100+. OK?
2. `SERIAL-PORTS` default contents: **decided 2026-12-18: empty**, and no
   serial service in the factory config (customer adds each line's port).
   Empty port-group verified in code (renders an empty nft set; only a
   warning), not yet on a unit. Still open: what the usual customer setup
   is (raw TCP, Telnet, SSH or TLS), which decides what the GUI and the
   future auto-open (§7) should offer first.
3. Migration lockout guard: keep 22/80/443 open on WAN for migrated edge
   units (current proposal), or close and rely on PerleCLOUD / LAN access?
4. Ping on edge WAN: **decided 2026-12-20: dropped**, IPv4 and IPv6.
5. tcp 80 in `MGMT-PORTS` (only redirects to 443): keep or drop?
6. Bridge filtering for IRG IPv6 pass-through: **closed 2026-12-20**,
   `ipv6-bridging` routes, so the IPv6 forward chain filters it (§4.3).
7. EVM boards: which profile and interfaces?
8. Where profile sections live and how model files are kept in sync
   (generate `default-config` at build, or CI check)?
9. Device servers: keep the factory masquerade out `eth0` once routing is
   enabled (hosts see the unit's address), or remove it so routed traffic
   keeps its source address (needs return routes on the network)?
10. Z: does `member interface` accept wildcards (`eth0*`) for VLANs?
11. R or Z per product line (§8).
12. Containers (§4.9): trusted outbound like a LAN, with only DNS to the
    unit by default? Or closed until the customer opens them?
13. `CONTAINERS` with `pod-*`: `interface-group` members and
    `inbound-interface name` both reject it (`name` doesn't list `pod`
    either). Allow the wildcard in the XML, or have `container.py` add each
    `pod-<net>` to the group?
14. Mask rpcbind? **Done 2026-12-21 differently**: disabled at boot,
    started on demand by `rpc-statd` for NFSv3 locking; snmptrapd masked
    (§4.5).
15. Remaining gaps after the SDX defaults (2026-12-18): migration `3-to-4`
    not written (existing units get no firewall); masking hook written 2026-12-21;
    `SERIAL-PORTS` empty, so serial-over-network is blocked until ports are
    added; GUI save may delete the `group` nodes (§4.8); nothing tested on a
    unit yet (§9). Edge (IRG) defaults written 2026-12-20; the other device
    servers (iolan-*, SDM, SDW) wait on the dual-port layout decision (both
    uplink, one WAN + one LAN, or bridged).
16. Edge IPv6 management when the cellular link is down: **done
    2026-12-20**. The LAN's ULA /64s are advertised in every state by a
    radvd unit outside the wwan manager; ip-passthrough also keeps its
    management address across bearer loss and gives the device a
    no-carrier lease (`docs/vyos-wwan-set-commands.md`).

## 12. Change log

| Date | Change |
|---|---|
| 2026-12-17 | Document started (auto-open design). Same day, after review: per-model factory defaults (profiles edge / device server / device server + Wi-Fi), migration of existing units, management LAN-only on edge models, GUI/SSH kept on device-server Ethernet ports; device servers route nothing by default with a one-step switch to route back out the same port. Restructured into option R (rules), option Z (zones) and option A (auto-open, future); GUI state recorded (zone tab is a mock-up, no group support). |
| 2026-12-18 | Added §4.9 containers: bridge networks are dropped by the defaults as written; `CONTAINERS` group (R) or zone (Z); API access from containers over IPv4 and IPv6. Open question 12. nginx now allows the API from `::1`, so `https://localhost/` works on the unit. |
| 2026-12-18 | Option R device-server profile written into the vyos-build `default-config` of IOLAN SDX1, SDX2, SDX4 (and -T): `UPLINK` = `eth0`, empty `SERIAL-PORTS`, no `CONTAINERS` (wildcards not accepted, open question 13). The factory `service ntp allow-client` list is removed on these models: NTP client only, no udp 123 server. Same day: NTS servers replace the NTP pool (zero-trust Z8), `super-operator` gets `password-reset`, and the redundant `graphql authentication type key` is dropped. |
| 2026-12-18 | Decided: SSH stays off by default on device servers, port 22 stays open in the firewall; GUI first-time setup offers SSH and turns on `dynamic-protection` with it (§3, §4.10). |
| 2026-12-18 | Decided: IOLAN SDX1/2/4 ship no serial configuration (ports off, `SERIAL-PORTS` empty); auto-open of serial ports (§7) recorded as a future item (§3, §7, open question 2). |
| 2026-12-20 | Option R edge profile written into the vyos-build `default-config` of all nine IRG models. LAN moves from `br1` (a bridge whose only member was `eth0`) to `eth0` directly; ULA corrected from `fd08::1/8` to `/64`; `ipv6-bridging` now targets `eth0`. `SERIAL-PORTS` opens on the WAN, as on the SDX; ping from WAN dropped on IPv4 and IPv6 (open question 4 decided). Found that `ipv6-bridging` routes rather than bridges, so the IPv6 forward chain filters it (§4.3, open question 6 closed), and that NPTv6 `translate-prefix` would turn a `nat destination` accept into an open LAN, so the edge IPv6 forward chain has none. Same alignment as the SDX: NTS servers, `password-reset`, no `graphql authentication type key`, no empty `plaintext-password`; NTP `allow-client` kept for LAN clients. PerleCLOUD recorded as on by default through its systemd unit (§3). Open question 16 (IPv6 GUI with the bearer down). |
| 2026-12-20 | Open question 16 done in vyos-1x: ipv6-bridging advertises the LAN's ULA /64s in every state (radvd in `igos-wwan-lan-radvd@<wwan>.service`, started at commit; the manager's `ExecStopPost` withdraws the carrier prefix), so the GUI is reachable over IPv6 from the LAN with the cellular link down. ip-passthrough keeps its management address across bearer loss and gives the device a no-carrier lease (§4.3). |
| 2026-12-20 | IRG LAN DNS: the forwarder resolved from the root servers, never via the carrier's DNS, which fails on private APNs that only allow the carrier's resolvers. The wwan FSM now also registers the carrier DNS under `dhcp-wwan0` / `dhcpv6-wwan0`, `service dns forwarding dhcp` accepts interfaces that appear later, and the IRG defaults set `service dns forwarding dhcp wwan0`. |
| 2026-12-20 | IRG NTP: the router syncs over `wwan0` (NTS; NITZ and HTTPS `Date` bootstrap the clock when the RTC has run down or NTS is unreachable, e.g. on a private APN). The NTP server is limited to the LAN by chrony itself (`service ntp interface eth0`, `allow-client` 192.168.1.0/24, `fd08::/64`, loopback and link-local), not only by the firewall, and DHCP hands out `ntp-server 192.168.1.1`. Not done: serving time to the LAN while chrony is unsynchronised (WAN down). |
| 2026-12-21 | §4.5 stray listeners done in vyos-build: snmptrapd.socket masked, rpcbind disabled at boot and started on demand by rpc-statd (NFSv3 locking for the serial NFS buffer), bfdd left to the firewall. Open question 14 closed. Scan of 10.10.200.6 recorded. |
