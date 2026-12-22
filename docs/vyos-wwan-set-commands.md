# VyOS WWAN Enhanced Interface — `set` Command Reference

This document defines the VyOS CLI `set` commands for the enhanced WWAN
interface management service.  Configuration is read from the VyOS config
tree by [src/conf_mode/interfaces_wwan.py](../src/conf_mode/interfaces_wwan.py)
and pushed to the FSM service over D-Bus.

All commands are under:
```
set interfaces wwan <wwanN> ...
```

This definition replaces the upstream VyOS WWAN tree.  The upstream per-interface
`apn`, `authentication`, `connect-on-demand`, `address`, and `dhcp-options`
nodes are removed — those functions are handled per-SIM by the enhanced service.
`ipv6-bridging` is a direct child of the wwan interface that copies the
carrier-supplied IPv6 prefix (typically /64) verbatim to a single downstream
LAN interface (no DHCPv6 client involved — not real PD).  Standard VyOS
`dhcpv6-options pd …` nodes are also available for real DHCPv6 PD via
dhcp6c.  VyOS infrastructure features (`description`,
`disable`, `vrf`, `ip`, `ipv6`, `mirror`, `mtu`) are retained.

---

## Configuration Tree

```
interfaces
  └── wwan <wwanN>
        ├── description <text>                            # max 255 characters
        ├── disable                                       # valueless — full teardown (delete-style, purges history); interface recreated when removed
        ├── mtu <68-1500>                                # fallback MTU — used only when carrier provides none and no per-SIM mtu set (default: 1420)
        ├── vrf <name>                                    # VRF instance name
        ├── connection-mode <always-on|connect-on-demand|dial-on-demand>
        ├── dial-on-demand                                # traffic-trigger settings (used only with connection-mode dial-on-demand)
        │     ├── idle-timeout <10-600>                   #   default: 30  (s with no egress traffic before the bearer is dropped to REGISTERED_IDLE)
        │     ├── connect-timeout <30-600>                #   default: 30  (s to wait for the bearer to come up after traffic triggers a dial)
        │     └── flush-timeout <30-600>                  #   default: 60  (s to hold triggering packets waiting for the bearer before dropping them and re-arming; clamped to >= connect-timeout)
        ├── connect-retry <conservative|normal|aggressive>  # bearer connect-retry backoff while demand is held (unset: failed-retry schedule applies)
        ├── network-mode <auto|lte|5g|5g-only|3g|2g>      # modem-level RAT selection
        ├── network-time                                  # NITZ → system clock (on by default; `disable` turns it off; NAS signaling, no data traffic)
        │     └── update-interval <300-2592000>           # re-sync cadence for drift correction, s (default: 3600)
        ├── default-route-metric <0-255>                  # administrative distance for the FSM-installed carrier default route(s) via FRR (default: 220; keeps cellular below a wired primary — static=1, DHCP=210)
        │
        ├── ip                                            # IPv4 routing parameters (standard VyOS interface options; ARP/broadcast knobs are inert on a point-to-point cellular bearer)
        │     ├── adjust-mss <bytes|clamp-mss-to-pmtu>
        │     ├── arp-cache-timeout <1-86400>             # ARP cache entry timeout, s (default: 30)
        │     ├── disable-arp-filter                      # valueless
        │     ├── disable-forwarding                      # valueless
        │     ├── enable-arp-accept                       # valueless
        │     ├── enable-arp-announce                     # valueless
        │     ├── enable-arp-ignore                       # valueless
        │     ├── enable-directed-broadcast               # valueless
        │     ├── enable-proxy-arp                        # valueless
        │     ├── proxy-arp-pvlan                         # valueless
        │     └── source-validation <strict|loose|disable>
        │
        ├── ipv6                                          # IPv6 routing parameters (reduced set; FSM owns RA/SLAAC/DAD + link-local on wwanN)
        │     ├── adjust-mss <bytes|clamp-mss-to-pmtu>
        │     ├── base-reachable-time <1-86400>           # NDP base reachable time, s (default: 30)
        │     ├── disable-forwarding                      # valueless
        │     ├── source-validation <strict|loose|disable>
        │     └── management-address                      # FSM-stamped <prefix>::host-id/128 on wwanN (opt-in; auto-permits TCP 443 + ICMPv6 + ESTABLISHED)
        │           ├── disable-default-https             # valueless — suppress auto-permit for TCP 443
        │           ├── host-id <ipv6-literal>            # host portion (default: ::1)
        │           ├── permit-tcp <1-65535> (multi)      # open additional inbound TCP port to mgmt address
        │           ├── permit-udp <1-65535> (multi)      # open additional inbound UDP port to mgmt address
        │           └── permit-source <ipv6-prefix> (multi)  # ACL: restrict all permits (including auto-443) to this source prefix
        │
        ├── ipv6-bridging                                # carrier /64 → single downstream LAN (NOT DHCPv6 PD)
        │     ├── interface <name>                        # downstream LAN interface that gets the prefix
        │     ├── reconciliation-interval <5-300>          # safety-net timer (default: 10 s)
        │     ├── translate-prefix <ipv6-/64>             # NPTv6 (RFC 6296): map a stable internal /64 ↔ carrier /64 (LAN never renumbers)
        │     └── router-advert                            # RFC 4861 RA timers for the bridged LAN (renumber speed)
        │           ├── min-interval <3-1350>             # MinRtrAdvInterval    (default: 3 s)
        │           ├── max-interval <4-1800>             # MaxRtrAdvInterval    (default: 10 s)
        │           ├── preferred-lifetime <0-2592000>    # AdvPreferredLifetime (default: 1800 s)
        │           └── valid-lifetime <1-2592000>        # AdvValidLifetime     (default: 3600 s)
        │
        ├── dhcpv6-options                                # standard VyOS DHCPv6 client (handled by dhcp6c)
        │     ├── duid <hex-string>                       # client DUID override
        │     ├── parameters-only                         # acquire config parameters only, no address
        │     ├── no-request-domain-name                  # do not request domain-name option
        │     ├── no-request-dns                          # do not request DNS servers
        │     ├── pd <instance>                           # prefix delegation instance (>= 0)
        │     │     ├── length <32-64>                    # requested prefix length (default: 64)
        │     │     └── interface <name>                  # delegate to this LAN interface
        │     │           ├── address <id>                # interface address within delegated prefix (default: EUI-64)
        │     │           └── sla-id <0-65535>            # site-level aggregation ID
        │     ├── rapid-commit                            # wait for immediate reply (skip advertise)
        │     ├── temporary                               # IPv6 temporary address
        │     └── no-release                              # do not send release on client exit
        │
        ├── ip-passthrough                                # DOCSIS-modem-style: hand carrier IP to one downstream device
        │     ├── interface <name>                        # designated LAN port (required)
        │     ├── mac <xx:xx:xx:xx:xx:xx>                 # optional — pin to a specific downstream MAC (default: first-MAC-wins)
        │     ├── lease-time <30-86400>                   # DHCP lease seconds (default: 3600; long lease is safe because reacquire-bounce is on by default)
        │     ├── passthrough-management-address <ipv4/prefix>        # FSM-provisioned mgmt v4 (default: 192.168.200.1/32; Policy B: skipped if 'interfaces ethernet <if> address' is set)
        │     ├── passthrough-management-address-ipv6 <ipv6/prefix>   # FSM-provisioned mgmt v6 (default: fd00:6c61:6e30::1/128; same Policy B)
        │     ├── dns-server <ipv4|ipv6> (multi)          # override DNS advertised to downstream (precedence: user > carrier > 8.8.8.8/1.1.1.1)
        │     ├── disable-mss-clamp                       # valueless — turn off TCP MSS clamp-to-PMTU on WWAN egress (on by default)
        │     ├── legacy-dhcpv4-compat                    # valueless — legacy mode: same-subnet v4 router/netmask, disable DHCP option 121
        │     ├── disable-reacquire-bounce                # valueless — opt OUT of the carrier-change LAN-port bounce (bounce is ON by default; it lets a link-driven downstream re-acquire at once so the long lease-time is safe). Disable for a downstream behind a switch, then lower lease-time.
        │     └── router-advert                           # RA tuning for the downstream device (dnsmasq)
        │           ├── interval <4-1800>                 # unsolicited RA cadence, s (default: 60)
        │           ├── router-lifetime <0-9000>          # default-router lifetime, s (default: 1800; 0 = not a default router)
        │           └── prefix-lifetime <0-2592000>       # SLAAC/DHCPv6 address lifetime, s (default: lease-time)
        │
        ├── mirror                                        # packet mirroring
        │     ├── ingress <interface>
        │     └── egress <interface>
        │
        ├── sim                                           # SIM management
        │     ├── primary-slot <1|2>
        │     │
        │     ├── slot <1|2>                              #   per-SIM tag node
        │     │     ├── disable                           #   valueless — turn off this slot (both slots enabled by default)
        │     │     ├── iccid <19-20 digits>              #   ICCID lock — only accept this SIM (tamper prevention)
        │     │     ├── apn <name>                        #   default: '' (use APN discovery)
        │     │     ├── username <text>                   #   default: ''
        │     │     ├── password <text>                   #   default: ''
        │     │     ├── auth-type <none|pap|chap|both>    #   default: none
        │     │     ├── pdp-type <ipv4|ipv6|ipv4v6>       #   default: ipv4v6
        │     │     ├── disable-roaming                   #   valueless — default: roaming enabled (set to turn off)
        │     │     ├── pin <4-8 digits>                  #   if set, SIM is auto-unlocked
        │     │     ├── puk <8 digits>                    #   PUK for auto-recovery (resets PIN)
        │     │     ├── supported-bands <all|band,band,...> #   default: all
        │     │     ├── preferred-carrier <MCCMNC|name>   #   e.g. '302610' or 'Bell'; default: '' (auto)
        │     │     ├── enable-network-scan               #   valueless — diagnostic scan; results in status
        │     │     ├── mtu <bytes>                       #   per-SIM MTU override (0 = use interface mtu)
        │     │     └── data-limit
        │     │           ├── size <bytes>                #   0 = unlimited (default)
        │     │           ├── action <none|disable|sim-failover|sim-failover-sticky>  #   default: none
        │     │           ├── billing-date <1-28>         #   default: 1
        │     │           └── warning <pct,pct,...>       #   e.g. '75,90,95'; empty = no warnings
        │     │
        │     ├── sim-failback
        │     |     ├── disable                           #   valueless — turn off failback
        │     |     ├── check-interval <seconds>          #   default: 600  (upper bound on primary-SIM poll cadence; capped to ~30 s internally)
        │     |     └── stability-time <seconds>          #   default: 300  (primary must stay present this long before failback; governs failback latency)
        │     │
        │     └── sim-failover
        │           ├── disable                           #   valueless — turn off failover
        │           ├── connect-retries <count>           #   default: 3
        │           ├── signal-loss-timer <seconds>       #   default: 60
        │           └── signal-threshold
        │                 ├── rssi <-120..-50>             #   default: -93  (2G/3G; enter integer only, e.g. -93)
        │                 └── rsrp <-140..-44>             #   default: -113 (LTE/5G; enter integer only, e.g. -113)
        │
        ├── apn-discovery
        │     └── disable                                #   valueless — disable Android APN DB (enabled by default)
        │
        ├── reconnection
        │     ├── disable-enhanced                        #   valueless — fall back to basic fixed-interval reconnection (enhanced by default)
        │     ├── signal-threshold
        │     │     ├── rssi <-120..-50>                  #   default: -85  (2G/3G; enter integer only, e.g. -85)
        │     │     └── rsrp <-140..-44>                  #   default: -105 (LTE/5G; enter integer only, e.g. -105)
        │     ├── retry-interval
        │     │     ├── good-signal <seconds>             #   default: 30
        │     │     └── poor-signal <seconds>             #   default: 120
        │     ├── max-wait-for-signal <seconds>           #   default: 120
        │     ├── signal-check-interval <seconds>         #   default: 10
        │     └── signal-strength-buffer <0-20>           #   default: 5 dB (integer)
        │
        ├── interface-management
        │     ├── disable                                 #   valueless — turn off interface management (on by default)
        │     ├── bearer-disconnect-delay <seconds>       #   default: 15
        │     ├── registration-recovery-delay <seconds>   #   default: 20
        │     ├── registration-flap-count <count>          #   default: 5 (0 = disabled)
        │     ├── registration-flap-window <seconds>       #   default: 360
        │     ├── ip-change-delay <milliseconds>           #   default: 500  (NOTE: milliseconds, unlike the other timers here which are seconds)
        │     ├── disable-ensure-link-up-on-connect       #   valueless — turn off link-up enforcement (on by default)
        │     ├── disable-monitor-bearer-state            #   valueless — turn off bearer-state tracking (on by default)
        │     ├── disable-monitor-ip-changes              #   valueless — turn off IP-change detection (on by default)
        │     └── interface-up-timeout <seconds>          #   default: 10
        │
        ├── connectivity-monitoring
        │     ├── disable                                 #   valueless — turn off connectivity monitoring (on by default)
        │     ├── interval <seconds>                      #   default: 60
        │     ├── timeout <seconds>                       #   default: 10
        │     ├── retry-count <count>                     #   default: 3
        │     ├── failure-threshold <count>               #   default: 2
        │     ├── disable-test-ipv4                       #   valueless — turn off IPv4 ping testing (on by default)
        │     ├── test-ipv6                               #   valueless — enable IPv6 ping testing (off by default)
        │     ├── require-both                            #   valueless
        │     ├── ipv4-targets <addr,addr,...>            #   default: 8.8.8.8,1.1.1.1
        │     └── ipv6-targets <addr,addr,...>            #   default: 2001:4860:4860::8888,...
        │
        ├── data-usage
        │     ├── monitoring-interval <seconds>           #   default: 30
        │     ├── size <bytes>                            #   default: 0 (unlimited); global fallback for per-SIM
        │     ├── action <none|disable|sim-failover|sim-failover-sticky>  #   default: none
        │     ├── billing-date <1-28>                    #   default: 1
        │     └── warning <pct,pct,...>                   #   default: (empty)
        │
        ├── hardware-reset
        │     ├── disable                                 #   valueless — turn off hardware reset (on by default)
        │     ├── max-attempts <count>                    #   default: 3
        │     └── cooldown <seconds>                      #   default: 300  (range 180-3600)
        │
        ├── failed-retry
        │     ├── disable                                 #   valueless — turn off periodic retry from FAILED state (on by default)
        │     ├── intervals <sec,sec,...>                  #   default: 30,60,120,300,600,1800,3600  (30s..60m)
        │     ├── max-interval <seconds>                  #   default: 7200  (cap once list exhausted, 2 hr)
        │     └── escalation-threshold <count>             #   default: 3  (disable/enable cycle after N failures; 0 = never)
        │
        ├── network-scan
        │     └── timeout <seconds>                       #   default: 180  (scans can take 2+ min; range 10-300)
        │
        ├── timeouts
        │     ├── connection <seconds>                    #   default: 120
        │     ├── registration <seconds>                  #   default: 180
        │     └── normal-monitoring-interval <seconds>    #   default: 30
        │
        └── logging
              ├── level <debug|info|warning|error>        #   default: info
              ├── sink <both|journal|syslog>              #   default: both
              ├── disable-verbose                        #   valueless (default: on)
```

---

## Runtime Changes: Live-Apply vs Full Restart

When you commit a change to a wwan interface that is already running, the
service classifies it into one of two buckets:

**Live-apply (no impact to the running connection).** The change takes effect
immediately without bouncing the bearer — the modem stays connected and traffic
is uninterrupted. This covers everything that does not alter how the *active*
bearer is established:

- all timers and intervals (`timeouts`, `reconnection`, `interface-management`
  delays, `data-usage monitoring-interval`, `network-scan timeout`, …)
- `data-usage` / per-SIM `data-limit` thresholds, actions, billing-date, warnings
- `connectivity-monitoring`, `reconnection`, `failed-retry`, `connect-retry`,
  `hardware-reset`, `sim-failover` / `sim-failback` policy, `apn-discovery`,
  `logging`
- `network-time` and its `update-interval` (re-sync cadence is picked up live; never bounces the bearer)
- `ip-passthrough` and `ipv6-bridging` (reconciled in place)
- **edits to the SIM slot you are *not* currently running on** — e.g.
  provisioning the backup SIM, fixing its APN, setting its PIN. These touch the
  standby slot only and are picked up naturally if/when failover switches to it.

**Full graceful restart (impacts the running connection).** These are
modem-level parameters that can only be written while the modem is disabled, and
a mistaken value can leave the modem unable to register at all. Committing one
tears the session down gracefully (drop bearer, remove ip-passthrough /
ipv6-bridging LAN state, stop monitoring) and re-runs the **same startup
sequence used at boot**, returning to the connection-mode's fresh-boot state
(`always-on` / `dial-on-demand` → connected; `connect-on-demand` →
`REGISTERED_IDLE`). Any prior runtime `disconnect_bearer()` is intentionally
discarded — the change is treated as "rebuild from scratch":

- `sim primary-slot` (switches which SIM is in service)
- `network-mode` (modem RAT selection)
- `connection-mode` (switching into/out of dial-on-demand changes whether the
  FSM emits health-check probe traffic, so it rebuilds from a clean startup
  rather than reconciling a live monitor mid-flight; changing it therefore
  brings the bearer down and back up). This is expected to be a rare, at-
  provisioning-time change.
- the **active** SIM slot's connection parameters: `apn`, `username`,
  `password`, `auth-type`, `pdp-type`, `roaming`, `supported-bands`

> In short: only the parameters of the bearer *currently in service* force a
> restart. Tuning knobs, monitoring/limits, and standby-SIM provisioning are all
> applied live.

---

## Default Behavior — Zero Configuration

If no `set interfaces wwan wwanN …` commands are issued beyond bringing the
interface up, the following defaults apply.  The modem will attempt to connect
automatically using a 4-priority APN discovery chain:

| Feature | Default (nothing configured) | Effect |
|---|---|---|
| **Description** | `(empty)` | No interface description |
| **Disable** | not set | Interface is admin-up |
| **VRF** | not set | Interface is in the default VRF.  **Incompatible** with `ip-passthrough` and `ipv6-bridging` — both splice the bearer to a LAN interface in the default VRF, so `verify()` rejects a non-default VRF assignment when either feature is active. |
| **Mirror** | not set | No ingress/egress mirroring |
| **IPv4 options** | VyOS defaults | Forwarding enabled, source-validation disabled |
| **IPv6 options** | VyOS defaults | Forwarding enabled, source-validation disabled |
| **IPv6 bridging** | not configured | No prefix is bridged; configure `ipv6-bridging interface <lan>` to copy the carrier /64 onto a downstream LAN interface (NOT DHCPv6 PD).  Add `translate-prefix <ipv6-/64>` to switch to NPTv6 (RFC 6296) mode — see below. |
| **IPv6 management-address** | not configured (opt-in) | FSM leaves `wwanN` address-only.  When the user creates `ipv6 management-address`, the FSM stamps `<carrier-prefix>::1/128` and installs an `ip6tables` chain permitting ICMPv6, ESTABLISHED/RELATED, and TCP 443 (VyOS HTTPS UI); everything else is dropped.  Use `disable-default-https` to suppress the 443 auto-permit, `permit-tcp` / `permit-udp` to open additional ports, and `permit-source` to gate all permits to a specific source prefix. |
| **DHCPv6 PD** | not configured | Standard VyOS `dhcpv6-options pd …` is available; dhcp6c runs only when configured.  **Mutually exclusive** with `ip-passthrough`, `ipv6-bridging` and `ipv6 management-address` — all four consume the carrier-assigned IPv6 prefix, so `verify()` permits only one. |
| **Bridging reconciliation** | `10 s` | Safety-net timer re-checks the downstream LAN interface; netlink watch provides instant detection |
| **Bridging RA timers** | min `3 s`, max `10 s`, preferred-lifetime `1800 s`, valid-lifetime `3600 s` | RFC 4861 Router Advertisement timers for the FSM-owned radvd on the bridged LAN.  Short defaults so SLAAC clients renumber quickly on a (rare) carrier prefix change.  Tunable via `ipv6-bridging router-advert …`; `verify()` enforces `min ≤ 0.75 × max` and `preferred ≤ valid`. |
| **NPTv6 translate-prefix** | not configured (verbatim bridging) | When `ipv6-bridging translate-prefix <internal-/64>` is set, the LAN is given the *stable internal* /64 instead of the carrier /64, and an nft NPTv6 (RFC 6296-style) rule 1:1-maps internal ↔ carrier at the wwan edge.  On a carrier prefix change only the translation's external prefix moves — the LAN never renumbers.  Must be a `/64`.  **Datapath requires hardware validation.** |
| **Passthrough RA timers** | interval `60 s`, router-lifetime `1800 s`, prefix-lifetime = `lease-time` | dnsmasq Router Advertisement tuning for the downstream device (only when `ip-passthrough` is active).  Tunable via `ip-passthrough router-advert …`; `verify()` requires `router-lifetime` to be `0` or ≥ `interval`. |
| **Active SIM slot** | `1` | Slot 1 is used |
| **APN** | per-SIM only, `(empty)` — triggers auto-discovery | Priority chain: 1) per-SIM configured APN, 1.5) in-memory last-connected APN, 3) Android APN DB (enabled by default), 4) automatic (let the network assign) |
| **Authentication** | per-SIM only, default `none` | No PPP auth; auth-type/username/password configured per SIM slot |
| **PDP type** | per-SIM only, default `ipv4v6` | Dual-stack bearer per slot unless overridden |
| **Roaming** | per-SIM only, default `enabled` | Roaming is permitted by default so aggregator/MVNO SIMs (e.g. roaming-style Rogers-on-Bell) work out of the box. Use `disable-roaming` per slot to forbid visited networks. |
| **Network mode** | `auto` | Modem selects best available RAT (5G→LTE→3G→2G) |
| **MTU** | `1420` (fallback) | Carrier-negotiated bearer MTU is used as-is when available; the interface `mtu` is a fallback used only when the carrier provides none and no per-SIM override is set — it is not a ceiling on the carrier value; a per-SIM `mtu` (if set) caps the effective MTU to the lesser of it and the carrier MTU. The WWAN state machine is the only writer of the wwanN MTU: a commit never sets it directly, and an `mtu` change takes effect through the state machine (immediately when connected) |
| **Per-SIM MTU** | `0` (use interface mtu) | Optional per-SIM override; when the SIM is active the effective MTU is the lesser of this value and the carrier MTU (or this value if the carrier provides none) |
| **SIM PIN** | per-SIM only | If a PIN is configured, the FSM always sends it automatically when the SIM is locked |
| **SIM failover** | per-SIM, `enabled` | Automatic switch to backup SIM on failure; use `disable` to turn off |
| **SIM failback** | `enabled` | After sim-failover fires, automatic return to primary SIM; use `disable` to turn off |
| **APN discovery (Android)** | `enabled` | Android APN database lookup, configured APNs, and automatic (network-assigned) APNs are all tried |
| **Connection mode** | `always-on` | Modem connects immediately at boot and stays connected |
| **Connect-retry profile** | unset | The `failed-retry` schedule governs connect retries; setting `connect-retry` replaces that schedule with a named profile |
| **Enhanced reconnection** | `enabled` | Signal-quality-aware reconnection; use `disable-enhanced` to fall back to basic fixed-interval |
| **Reconnection retry** | good-signal `15 s`, poor-signal `45 s` | Active by default (enhanced reconnection is on) |
| **Signal threshold** | RSSI `-85 dBm`, RSRP `-105 dBm` | Boundary between "good" and "poor" reconnection strategies; RSRP is used on LTE/5G, RSSI on 2G/3G (the two scales differ by ~20 dB) |
| **Bearer disconnect delay** | `15 s` | Grace period before tearing down a disconnected bearer |
| **Registration recovery delay** | `20 s` | Debounce for registration-lost flaps |
| **Registration flap detection** | count `5`, window `360 s` | If ≥5 debounced registration losses in 360 s, trigger SIM failover (0 = disabled) |
| **IP change delay** | `500 ms` | Settle time after IP re-assignment |
| **Interface management** | `enabled` | Master on/off for bearer, registration, IP monitoring subsystem |
| **Link / bearer / IP monitoring** | all `enabled` | Interface-up enforcement, bearer-state tracking, IP-change detection all active; use `disable-*` to turn off individually |
| **Interface-up timeout** | `10 s` | Max wait for kernel interface to come up after bearer connect |
| **Connectivity monitoring** | `enabled` | Active ping probes detect dead paths even when bearer stays up |
| **Connectivity ping targets** | IPv4: `8.8.8.8, 1.1.1.1`; IPv6: Google/Cloudflare DNS | (only effective when monitoring is enabled) |
| **SIM Failover** | `enabled` | Automatic switchover on signal loss or connect failures; use `disable` to turn off |
| **Data limits (per-SIM)** | size `0` (unlimited), action `none`, billing-date `1`, warning `(empty)` | No data cap enforcement; no warnings logged |
| **Data limits (global fallback)** | size `0`, action `none`, billing-date `1`, warning `(empty)` | Applies when per-SIM values are not set |
| **Data usage monitoring** | interval `30 s` | Counters tracked per billing cycle |
| **Hardware reset** | `enabled`, max `3` attempts, cooldown `300 s` | Modem power-cycles after repeated unrecoverable failures; use `disable` to turn off |
| **Failed-state retry** | `enabled`, intervals `30,60,120,300,600,1800,3600`, cap `7200 s`, escalation threshold `3` | Periodically reattempts connection from FAILED state; fast early retries (30s, 1, 2, 5 min) recover quickly from transient signal/antenna loss, while the carrier-friendly tail (10, 30, 60 min, cap 2 hr) avoids triggering Verizon/AT&T throttling on persistent failures; after 3 consecutive failures, escalates to modem disable/enable cycle to clear stale EPS context |
| **Band selection** | `all` | All modem-supported radio technologies enabled |
| **Network scan timeout** | `180 s` | Max wait for network scan completion (scans can take 2+ min) |
| **Connection timeout** | `120 s` | Max wait for MM `Simple.Connect()` to succeed |
| **Registration timeout** | `180 s` | Max wait for network registration |
| **Normal monitoring interval** | `30 s` | Polling cycle in CONNECTED state |
| **Logging** | level `info`, sink `both`, verbose `on` | Logs go to both journal and syslog by default |

### Minimum Viable Configuration

To connect a single SIM with a known APN and no other features:

```
set interfaces wwan wwan0 sim slot 1 apn 'your.carrier.apn'
```

Everything else uses the defaults above.  If the carrier requires authentication:

```
set interfaces wwan wwan0 sim slot 1 apn 'your.carrier.apn'
set interfaces wwan wwan0 sim slot 1 username 'user'
set interfaces wwan wwan0 sim slot 1 password 'pass'
set interfaces wwan wwan0 sim slot 1 auth-type 'chap'
```

If the SIM is PIN-locked:

```
set interfaces wwan wwan0 sim slot 1 pin '1234'
```

---

## Full `set` Command Listing

### Interface Parameters

> **If unconfigured:** Network-mode auto, MTU from carrier (fallback 1420 if carrier does not provide one).  APN, auth-type, PDP-type, roaming, username/password are all per-SIM only.

```
# Interface description (friendly name, max 255 characters)
set interfaces wwan wwan0 description 'Primary LTE uplink — Bell Canada'

# Admin shutdown — presence disables the interface
# set interfaces wwan wwan0 disable

# VRF binding
# NOTE: incompatible with ip-passthrough and ipv6-bridging (both stitch the
# bearer to a LAN interface in the default VRF) — verify() will reject it.
set interfaces wwan wwan0 vrf 'CELLULAR'

# Network mode — modem RAT selection
set interfaces wwan wwan0 network-mode 'auto'

# Network time (NITZ) — on by default.  The FSM sets the system clock
# from the cellular network's time once the modem registers (no data bearer
# required).  Guarded: it is applied only when the clock is NOT already
# NTP-synchronized, so it never overrides chrony — it is a cold-boot bootstrap
# for units with no RTC battery or no upstream NTP reachability.  The value is
# persisted to the hardware clock (RTC) when one is present.
#
# Acquisition is resilient to late NITZ: it is armed on ANY registration (not
# just first boot), tries once immediately, then keeps polling — fast for the
# first 15 min, then slowly and indefinitely — AND subscribes to the modem's
# NetworkTimeChanged push, until the clock is first set (or NTP takes over).
#
# Drift correction: after that first set the FSM RE-SYNCS the clock from NITZ
# every `update-interval` seconds (default 3600) so a free-running oscillator
# does not drift on a box with no reachable NTP.  Re-sync rides the same NAS
# signaling as acquisition — it generates NO data-bearer traffic, so it is safe
# on dial-on-demand / metered links — and the NTP guard still applies on every
# tick, so it silently no-ops whenever chrony owns the clock and resumes
# correcting only if NTP later loses sync.
#
# WHY THIS MATTERS — expired-data-plan recovery: if the data plan is exhausted,
# no data bearer can come up, so a configured NTP client can never reach a
# server.  If the RTC is also wrong (dead battery / drift) the box would other-
# wise NEVER recover a correct clock.  But the SIM still REGISTERS on the
# network without a data plan, and NITZ rides that registration signaling — so
# with this option the modem's network time is the one remaining way to fix the
# clock.  It keeps trying until the carrier provides the time.
# On by default; turn it off with:
# set interfaces wwan wwan0 network-time disable
# A modem time before the image build time (its power-on default) is ignored.
# Re-sync every hour (default); raise for less chatter, lower for tighter time:
# set interfaces wwan wwan0 network-time update-interval 3600

# MTU — fallback only when the carrier provides none and no per-SIM mtu is set; a per-SIM mtu, if set, caps the effective MTU to the lesser of it and the carrier MTU
set interfaces wwan wwan0 mtu 1420
```

### IPv4 Options

> **If unconfigured:** VyOS kernel defaults — forwarding enabled, source-validation disabled.
>
> `ip` inherits the **full standard VyOS interface option set**.  Beyond the
> three shown below, the ARP / broadcast knobs `arp-cache-timeout`,
> `disable-arp-filter`, `enable-arp-accept`, `enable-arp-announce`,
> `enable-arp-ignore`, `enable-proxy-arp`, `proxy-arp-pvlan` and
> `enable-directed-broadcast` are all accepted but are **inert on a
> point-to-point L3 PDN bearer** — there is no ARP on the cellular link — so
> leave them unset.

```
set interfaces wwan wwan0 ip adjust-mss '1380'
# set interfaces wwan wwan0 ip disable-forwarding
set interfaces wwan wwan0 ip source-validation 'strict'
```

### IPv6 Options

> **If unconfigured:** VyOS kernel defaults — forwarding enabled, source-validation disabled.
>
> `ipv6` exposes a deliberately **reduced** subset of the standard VyOS
> interface options — only the knobs actually honoured on a cellular bearer:
> `adjust-mss`, `disable-forwarding`, `source-validation`,
> `base-reachable-time`, plus the FSM-specific `management-address` subtree
> (documented below).
>
> The following standard options are **intentionally not exposed** on `wwanN`,
> because the modem terminates 3GPP SLAAC internally and the WWAN FSM is the
> sole owner of the interface's RA/SLAAC/DAD sysctls and link-local
> (`_harden_wwan_ipv6_sysctls`):
>
> - the host-SLAAC address modes `address autoconf` / `eui64` /
>   `interface-identifier` — host SLAAC can never complete on the bearer;
> - the DAD knobs `accept-dad` / `dup-addr-detect-transmits` — the FSM
>   overrides these on every commit, so they would do nothing;
> - `address no-default-link-local` — the FSM manages the `wwanN` link-local;
>   removing it would break IPv6 NDP.

```
set interfaces wwan wwan0 ipv6 adjust-mss '1380'
# set interfaces wwan wwan0 ipv6 disable-forwarding
set interfaces wwan wwan0 ipv6 source-validation 'strict'
```

### IPv6 Management-Address (FSM-stamped `<prefix>::host-id` on wwanN)

> **If unconfigured:** No FSM-stamped address; `wwanN` carries only the
> bearer's own carrier-assigned IID.  The feature is **opt-in** —
> creating the `management-address` node turns it on.
>
> **When enabled** (any `set interfaces wwan wwanN ipv6 management-address …`
> command), the FSM stamps `<carrier-prefix>::1/128` directly on `wwanN`
> and installs an FSM-owned `ip6tables` chain that always permits:
>
> - ICMPv6 (PMTUD, NDP, ping)
> - `ESTABLISHED,RELATED` (outbound-initiated flows return)
> - **TCP 443** — the VyOS HTTPS UI is reachable out of the box; suppress
>   this auto-permit with `disable-default-https` if you don't want the
>   web UI exposed on the WAN side.
>
> Everything else is dropped.  Use `permit-tcp` / `permit-udp` to open
> *additional* destination ports, and `permit-source` to restrict every
> permit (including the default-443) to specific source prefixes.
>
> **What this solves:** Cellular bearers have a stable carrier /64 per
> SIM/APN, but the per-bearer host IID (the lower 64 bits) changes every
> time the modem reconnects.  Pinning `nginx` or any other listener to
> the bearer address is therefore impractical, and binding to `::` exposes
> all carrier-assigned addresses including the dynamic one.  The
> management-address feature gives the router itself a permanent,
> carrier-renumber-tolerant IPv6 destination — `<carrier-prefix>::1` —
> that DDNS can track and external management can rely on.
>
> **How it works:**
>
> 1. **Address stamping** — when `_apply_bearer_ip_configuration` runs
>    and the bearer's `Ip6Config` has an IPv6 address, the FSM reads
>    the carrier prefix length, OR-merges the configured `host-id` onto
>    the prefix's network address, and adds the result as `/128` on
>    `wwanN` with `nodad` (DAD is meaningless on a 3GPP PDN bearer).
> 2. **Collision avoidance** — if the computed address would equal the
>    bearer's own carrier-assigned IID (extremely unlikely with the
>    default `::1` but possible if you pick an unusual host-id), the FSM
>    flips the low bit to step off the collision.
> 3. **Default-drop firewall with HTTPS auto-permit** — the FSM creates
>    an `ip6tables` chain `MGMT_W<N>_IN` and jumps to it from `INPUT` for
>    packets arriving on `wwanN` destined to the management address.
>    The chain permits ICMPv6, `ESTABLISHED,RELATED`, and (unless
>    `disable-default-https` is set) TCP 443.  Any user-configured
>    `permit-tcp` / `permit-udp` rules are appended next, then everything
>    else is dropped.  When `permit-source` is set, *all* permits —
>    including the auto-443 — are restricted to those source prefixes.
> 4. **Carrier renumber** — if the bearer comes back with a different
>    /64 (SIM swap, APN change), the FSM retracts the previous `/128`
>    and its firewall chain, then stamps the new prefix's `::host-id`.
> 5. **Bearer disconnect** — the address and chain are removed during
>    `_handle_bearer_disconnect` so a stale `/128` does not survive the
>    bearer going down.
>
> **Why this is separate from the carrier IID exposure problem.**  This
> feature only locks down the FSM-stamped management address (`::1` by
> default).  The bearer's own carrier-assigned IPv6 (the dynamic IID
> the network gave you) is governed by your main `firewall ipv6 input`
> configuration and is **not** touched by this chain.  If you want to
> firewall the carrier IID, do so in the normal VyOS firewall tree.
>
> **Mutually exclusive with `ip-passthrough`, `ipv6-bridging` and
> `dhcpv6-options pd`.**  All four lay claim to the carrier-assigned IPv6
> prefix on the bearer, so `verify()` refuses to commit a config that
> enables more than one.  (Passthrough hands the carrier IPv6 to a
> downstream device, leaving no FSM-owned address on `wwanN` to attach
> to.)
>
> **`host-id` format.**  The leaf accepts a full IPv6 literal with the
> upper 64 bits set to zero, e.g. `::1`, `::cafe`, `::dead:beef`.  The
> FSM OR-merges this with the carrier prefix's network address, so
> `::cafe` under a `2605:b100:101:235e::/64` carrier prefix produces
> the stamped address `2605:b100:101:235e::cafe`.  Bits outside the
> carrier's host portion are truncated with a warning, and `::0` is
> automatically promoted to `::1` (network address would alias the
> prefix itself).
>
> **Permit-source as an ACL for every permit.**  When `permit-source` is
> set, the auto-443 and every `permit-tcp` / `permit-udp` rule only
> allow traffic *from* the listed source prefix(es).  When
> `permit-source` is empty, ports are open to anyone.  Combine multiple
> `permit-source` entries to whitelist several office / VPN / DDNS hosts.

```
# Enable the feature with all defaults — stamps <prefix>::1 and opens TCP 443
# (VyOS HTTPS UI) to the whole internet.
set interfaces wwan wwan0 ipv6 management-address

# Open additional ports beyond the default 443 (e.g. SSH from anywhere):
set interfaces wwan wwan0 ipv6 management-address permit-tcp '22'

# Restrict the auto-443 and any extra permits to your office prefix only:
set interfaces wwan wwan0 ipv6 management-address permit-source '2001:db8:office::/48'

# Stamp the address but suppress the default HTTPS auto-permit — only the
# ports you list under permit-tcp / permit-udp will be reachable:
set interfaces wwan wwan0 ipv6 management-address disable-default-https
set interfaces wwan wwan0 ipv6 management-address permit-tcp '8443'

# Change the host-id from ::1 to something less guessable:
set interfaces wwan wwan0 ipv6 management-address host-id '::cafe'
```

### IPv6 Bridging (carrier /64 → one downstream LAN)

> **If unconfigured:** No prefix is bridged.  The FSM applies the bearer's
> IPv6 address as `/128` directly on `wwanN` and stops there.
>
> **What this is (and isn't):** This feature copies the carrier-supplied
> IPv6 prefix verbatim to a single downstream LAN interface so SLAAC
> clients on that LAN can form globally-routable addresses.  It is **not**
> DHCPv6 PD — there is no sub-delegation, no `dhcp6c`, and no `length` knob.
> The carrier hands you a /64 (most common on LTE/5G), and that exact /64
> becomes the on-link prefix on your designated LAN port.  For real
> DHCPv6 PD (carrier-issued sub-prefix), use the standard VyOS
> `dhcpv6-options pd …` tree below — that runs `dhcp6c` and accepts a
> requested `length`.  Note the two are **mutually exclusive**: bridging
> and PD both consume the carrier prefix, so `verify()` permits only one
> (along with `ip-passthrough` and `ipv6 management-address`).
>
> **How it works:** The FSM reads the bearer's `Ip6Config` to learn the
> carrier prefix and prefix length.  It then assigns the first usable
> host address inside that prefix (network + 1, or network + 2 if that
> would collide with the bearer's own carrier-assigned address) at the
> carrier's prefix length onto the configured downstream interface.
> SLAAC clients on the LAN auto-configure addresses inside the same
> prefix, and standard `service router-advert` / `service dhcp-server ipv6`
> can be layered on top — both work because the prefix is genuinely
> on-link on the LAN interface.
>
> **End-to-end reachability — what bridging configures for you:**
> Putting the same /64 on two interfaces is necessary but not sufficient.
> When bridging is active the FSM also configures:
>
> 1. **Kernel sysctls** (saved on apply, restored on remove):
>    - `net.ipv6.conf.all.forwarding = 1`
>    - `net.ipv6.conf.<wwan>.proxy_ndp = 1`
>    - `net.ipv6.conf.<lan>.forwarding = 1`
>
>    Note: `accept_ra`/`autoconf` on `<wwan>` are independently forced to
>    `0` at bearer-up time (in both bridging and non-bridging modes) by
>    the FSM's RA-isolation hardening — the modem hands us full IPv6
>    config via `Ip6Config`, so any RA the carrier emits must be ignored
>    by the kernel to avoid duplicate /64 SLAAC addresses, competing
>    default routes, RDNSS pollution and MTU clobber.
> 2. **Dynamic proxy-NDP** — an asyncio task watches `RTM_NEWNEIGH`/
>    `RTM_DELNEIGH` on the LAN interface.  Every LAN neighbor with an
>    address inside the carrier prefix gets a matching
>    `ip -6 neigh add proxy <addr> dev <wwan>` entry, so the carrier
>    router's Neighbor Solicitations on the bearer link are answered by
>    the router on behalf of the LAN host.  Entries are removed when the
>    neighbor disappears and on bearer disconnect.  Without this, LAN
>    clients can SLAAC successfully but return traffic from the carrier
>    is black-holed.
> 3. **Address sanity** — the LAN address is added with `nodad` to
>    suppress DAD against the router's own proxy entries, and the host
>    bit is shifted off network+1 if that would duplicate the bearer's
>    address.
> 4. **FSM-managed radvd (SLAAC + RDNSS)** — a dedicated `radvd` runs per
>    wwan interface as `igos-wwan-lan-radvd@wwanN.service` (conf at
>    `/run/wwan/bridging-radvd-wwanN.conf`, pid at
>    `/run/wwan/bridging-radvd-wwanN.pid`) and advertises the carrier
>    prefix plus the carrier's IPv6 DNS servers via RDNSS.  The whole
>    point of this feature is that the operator never has to *know*,
>    let alone type, the carrier-assigned prefix — the FSM reads it
>    from the bearer on first connect and configures radvd
>    automatically.  It also advertises every ULA /64 configured on the
>    LAN interface (see *LAN management address* below).
> 5. **Rare-renumber safety net** — in practice the carrier-assigned
>    /64 is bound to the APN/IMSI and stays put for the life of the
>    SIM.  On the rare event that does change it (SIM swap, APN change,
>    multi-SIM failover) the FSM detects the difference, briefly
>    advertises `AdvPreferredLifetime 0` on the old prefix, marks the
>    kernel address `preferred_lft 0 valid_lft 30`, then installs the
>    new prefix.  This path is a no-op on every normal bearer-up.
>
> **Do NOT configure `service router-advert` for the bridged LAN.**
> The FSM owns the RA daemon for that interface.  Layering a
> user-configured radvd on top will cause two daemons to bind the same
> interface and SLAAC clients will see conflicting prefixes/lifetimes.
> Standard `service router-advert` for *other* (non-bridged) LANs is
> unaffected.
>
> **DHCPv6 server is intentionally not provided.**  Stateful DHCPv6 on
> the bridged LAN would exclude every Android device (Android does not
> implement DHCPv6 IA_NA).  SLAAC + RDNSS via the FSM-owned radvd covers
> all modern clients including Windows, macOS, iOS, Linux, and Android.
>
> **Late-appearing LAN interfaces:**  The downstream LAN interface (e.g.
> `eth0`) may not exist when the bearer connects.  The FSM handles this
> with two mechanisms:
>
> 1. **Netlink watch** — an asyncio task listens for `RTM_NEWLINK` events.
>    When the pending interface appears, the bridged prefix is applied
>    instantly.  Always active when `ipv6-bridging interface` is set.
> 2. **Periodic reconciliation** — a safety-net timer
>    (`reconciliation-interval`, default 10 s) re-checks on each tick.
>    Catches edge cases the netlink watch might miss (e.g. interface
>    destroyed and re-created between events).
>
> If the interface is destroyed (`RTM_DELLINK`) it is moved back to the
> pending set and re-applied when it reappears.  Bearer disconnect removes
> the bridged prefix (deprecated first: `AdvPreferredLifetime 0` and router
> lifetime 0); bearer reconnect re-applies it.
>
> **Tuning renumber speed (RFC 4861 Router Advertisements):**  The
> FSM-owned radvd (mechanism #4 above) sends its RAs on a cadence and
> advertises prefix lifetimes that are, by default, deliberately short so
> downstream SLAAC clients pick up a changed carrier prefix quickly.  All
> four values are operator-tunable under `ipv6-bridging router-advert`
> (leaving the node unset reproduces the previously hard-coded behaviour,
> so it changes nothing):
>
> | Command | radvd / RFC 4861 field | Default | Effect |
> |---|---|---|---|
> | `min-interval <3-1350>` | `MinRtrAdvInterval` | `3 s` | Lower bound between unsolicited RAs |
> | `max-interval <4-1800>` | `MaxRtrAdvInterval` | `10 s` | Upper bound between unsolicited RAs — **lower = clients hear a new prefix sooner** |
> | `preferred-lifetime <0-2592000>` | `AdvPreferredLifetime` | `1800 s` | How long the advertised address stays *preferred*; shorter = the old prefix is deprecated faster |
> | `valid-lifetime <1-2592000>` | `AdvValidLifetime` | `3600 s` | How long the advertised address stays *valid* |
>
> `verify()` rejects a configuration where `min-interval > 0.75 ×
> max-interval` or `preferred-lifetime > valid-lifetime` (both are RFC 4861
> / radvd hard requirements) with a clear error instead of a silent radvd
> start failure.  `AdvDefaultLifetime` (the router lifetime) is derived
> automatically from `max-interval` and never needs tuning.

```
# Bridge the carrier-supplied /64 to eth0
set interfaces wwan wwan0 ipv6-bridging interface 'eth0'

# Reconciliation interval — safety-net for late-appearing interfaces (default 10 s)
set interfaces wwan wwan0 ipv6-bridging reconciliation-interval 10

# RFC 4861 Router Advertisement timers on the bridged LAN — all optional.
# The values below ARE the defaults; omit any line to keep its default.
set interfaces wwan wwan0 ipv6-bridging router-advert min-interval 3
set interfaces wwan wwan0 ipv6-bridging router-advert max-interval 10
set interfaces wwan wwan0 ipv6-bridging router-advert preferred-lifetime 1800
set interfaces wwan wwan0 ipv6-bridging router-advert valid-lifetime 3600
```

> **LAN management address (works with the cellular link down):**  Unlike
> `ip-passthrough`, `ipv6-bridging` does not provision a management
> address on the LAN interface — the router already owns
> `<carrier-prefix>::1/64` there as soon as the bearer is up.  That
> address, however, exists only while the bearer is up and changes if the
> carrier reprovisions the prefix (SIM swap, APN change, multi-SIM
> failover).  For a permanent management address, configure a ULA
> (RFC 4193) /64 directly on the LAN interface:
>
> ```
> set interfaces ethernet eth0 address 'fd00:6c61:6e30::1/64'
> ```
>
> Every ULA /64 on the LAN interface is advertised for SLAAC whether or
> not the bearer is up, so LAN hosts, IPv6-only ones included, always
> have an address in it and reach the router at `fd00:6c61:6e30::1`:
>
> | Bearer | Router advertisement on the LAN |
> |---|---|
> | Up | Carrier /64 + ULA /64s + carrier DNS (RDNSS); the router is the default router |
> | Down, connecting, no SIM/modem, dial-on-demand idle, IPv4-only bearer | ULA /64s only, router lifetime 0 (no default route) |
> | wwan manager stopped or crashed | ULA /64s only: radvd runs in its own unit, and the manager's `ExecStopPost` withdraws the carrier prefix and default route |
> | `ipv6-bridging` removed, interface deleted or disabled | None (radvd stopped) |
>
> radvd starts at commit (the conf script runs it, so a manager that is
> not running does not matter) and the FSM re-reads the LAN's ULAs every
> 15 s, so changing the address on `eth0` takes effect within that time.
> ULA prefixes are advertised with preferred/valid lifetimes of 4 h/24 h.
> SLAAC clients prefer the global carrier address for off-link traffic
> and use the ULA for on-LAN management.

> **NPTv6 prefix translation (RFC 6296) — a carrier-independent prefix
> for the *whole* LAN:**  The ULA above gives the router a stable
> management address, but downstream hosts still SLAAC off the carrier
> /64 and therefore renumber whenever the carrier rotates the prefix.  If
> you instead want the entire LAN to keep a fixed, operator-chosen prefix
> across carrier renumbering, set `translate-prefix` to a stable internal
> /64:
>
> ```
> set interfaces wwan wwan0 ipv6-bridging interface 'eth0'
> set interfaces wwan wwan0 ipv6-bridging translate-prefix 'fd00:6c61:6e30::/64'
> ```
>
> In this mode `ipv6-bridging` behaves as follows:
>
> 1. The LAN (`eth0`) is given `fd00:6c61:6e30::1/64` and the FSM-owned
>    radvd advertises **the internal prefix**, so SLAAC hosts form stable
>    `fd00:6c61:6e30::/64` addresses that never change.
> 2. A dedicated nftables table `ip6 wwanN_nptv6` installs a stateless
>    1:1 prefix map — the same `snat`/`dnat prefix to` construct VyOS
>    `nat66` uses — rewriting the internal /64 ↔ the current carrier /64
>    at the `wwanN` edge:
>
>    ```
>    oifname wwanN ip6 saddr fd00:6c61:6e30::/64 snat prefix to <carrier>/64
>    iifname wwanN ip6 daddr <carrier>/64        dnat prefix to fd00:6c61:6e30::/64
>    ```
>
> 3. On a carrier prefix change **only the external prefix of that rule
>    is refreshed** — the LAN address and RAs are untouched, so downstream
>    hosts never renumber (verbatim-copy mode would instead deprecate the
>    old prefix and SLAAC the new one).
> 4. LAN hosts are mirrored on the wwan side with proxy-NDP for their
>    *translated* address (`<carrier>::<host-IID>`), just as verbatim
>    bridging proxies the host's own address.
>
> **Mutually exclusive** with `ip-passthrough`, DHCPv6-PD and `ipv6
> management-address` (same rule as plain `ipv6-bridging` — all consume
> the carrier prefix).  Use a ULA range (`fd00::/8`, RFC 4193) for the
> internal prefix so it never collides with real global space.
>
> > ⚠️ **Datapath not yet hardware-validated.**  The NPTv6 forwarding
> > path — the nft prefix translation, proxy-NDP for translated
> > addresses, and the carrier's routed-vs-on-link /64 behaviour — cannot
> > be exercised without live cellular hardware; treat this mode as
> > needing a board bring-up test before production use.  In particular
> > the proxy-NDP mirror assumes nftables `prefix to` keeps the host IID
> > verbatim (stateful prefix NAT), not RFC 6296 checksum-neutral IID
> > adjustment.

### DHCPv6 (standard VyOS — real PD via dhcp6c)

> Standard VyOS `dhcpv6-options` are available on the wwan interface and
> are handled by the upstream `Interface.update()` flow (i.e. `dhcp6c`
> runs per interface).  Use this when the carrier supports DHCPv6 PD and
> you want a sub-prefix larger than the bearer's /64.

```
# Request a /60 prefix delegation from the carrier
set interfaces wwan wwan0 address 'dhcpv6'
set interfaces wwan wwan0 dhcpv6-options pd 0 length '60'
set interfaces wwan wwan0 dhcpv6-options pd 0 interface eth0 address '1'
set interfaces wwan wwan0 dhcpv6-options pd 0 interface eth0 sla-id '0'
```

### IP Passthrough (DOCSIS-Modem-Style)

> **If unconfigured:** No passthrough.  The carrier IP lives on `wwanN` and
> the router NATs/forwards normally.
>
> **What it does:** When a downstream device must own the public carrier IP
> directly (single-host CPE, IoT gateway behind a customer firewall,
> telematics, point-of-sale terminals that demand a "real" public address),
> the FSM hands the carrier-assigned IPv4 and IPv6 to one wired client via
> a tiny isolated DHCP/RA service on a designated LAN interface.  The
> downstream NIC sees the carrier address as if it were directly attached.
>
> **Why this is not a true L2 bridge:**  3GPP PDN bearers are L3-only — no
> Ethernet frames cross the modem.  Commercial cellular CPE products
> implement "IP Passthrough" as a DHCP handoff, not a bridge.  The FSM
> does the same: bearer L3 → dnsmasq → downstream NIC.
>
> **Architecture (FSM-owned, single CLI knob):**
>
> 1. The FSM brings a per-passthrough `dnsmasq` instance up on the
>    designated interface (`--bind-interfaces`, scoped PID file in
>    `/run/wwan/passthru-<if>.pid`).
> 2. **DHCPv4** offers exactly one lease — the carrier IPv4 — to the first
>    MAC seen (or to a pinned MAC).  Lease time defaults to **3600 s**: a
>    long lease is safe because `reacquire-bounce` is **on by default**, so an
>    IP change is pushed to the downstream immediately via a LAN-port bounce
>    (event-driven) rather than waiting for a renewal.  Lower `lease-time`
>    (and/or `disable-reacquire-bounce`) only when the downstream cannot be
>    driven by the bounce (e.g. behind a switch), so IP changes are tracked
>    via renewals instead.  The
>    carrier-supplied DNS servers from the bearer's `Ip4Config` are
>    advertised via DHCP
>    option 6 (with `8.8.8.8/1.1.1.1` as a last-resort fallback if the
>    bearer didn't provide any).  **Default mode** advertises `/32` plus
>    DHCP option 121 (RFC 3442 classless route) with the management address
>    as gateway.  **Legacy mode** (`legacy-dhcpv4-compat`) instead advertises
>    a same-subnet router + subnet mask and suppresses option 121 for older
>    clients that do not implement RFC 3442.
> 3. **DHCPv6 IA_NA + IA_PD + RA (M=1, O=1)** offers the carrier IPv6 to
>    the same client.  RA advertises the FSM as the default gateway with
>    DNS via option 23, again sourced from the bearer's `Ip6Config`.
>    Both stateful options are always offered; per RFC 8415 §18.2.4 the
>    server only returns an IA_PD if the client requested one, so the
>    behavior is fully automatic:
>
>    | Downstream device | What it asks for | What it gets |
>    |---|---|---|
>    | Windows / Linux / macOS PC | IA_NA only | Carrier `/128` + RA + DNS |
>    | OpenWrt / pfSense / VyOS / cellular passthrough CPE | IA_NA + IA_PD | Carrier `/128` + carrier prefix as PD + RA + DNS |
>
>    IA_PD is emitted whenever the carrier delivers any prefix `/64` or
>    shorter.  Common cases:
>
>    | Carrier prefix | What gets delegated | Typical case |
>    |---|---|---|
>    | `/56`, `/60` | Whole carrier prefix as one PD | Enterprise / fixed-wireless |
>    | `/64` | Whole `/64` as one PD | Most LTE / 5G mobile (Bell, AT&T, Verizon) |
>    | `/128` (no prefix) | None — IA_NA only | Carriers that hand out a single host |
>
>    For the `/64` case the downstream router puts the carrier `/128` on its
>    WAN (from IA_NA) and the carrier `/64` on its LAN (from IA_PD); IPv6
>    longest-prefix-match resolves the apparent overlap correctly.  This
>    follows the standard "prefix passthrough" handoff used by commercial
>    cellular CPE products.
> 4. **Inbound forwarding via policy routing** — the carrier IP stays
>    bound to `wwanN` so the router itself still has a working source
>    for outbound traffic (ModemManager probes, NTP, DNS, etc.).  Inbound
>    packets to the carrier IP are diverted to the LAN interface via:
>
>    ```
>    ip rule add iif wwanN to <carrier_ip> lookup passthruN
>    ip route add <carrier_ip> dev <lan_if> table passthruN
>    ```
>
>    The rule fires *before* the local table is consulted, so packets
>    arriving on `wwanN` for the carrier IP are forwarded to the
>    downstream device (whose MAC is resolved via normal ARP/NDP since
>    it received the IP via DHCP).  Locally-originated traffic doesn't
>    match `iif wwanN` and continues to use the local table.
>
>    In default mode that ARP is sent from the management address, the
>    gateway the device has a host route to on this port, so a device with
>    ARP filtering (VyOS/Linux `arp_filter`) answers it even while its
>    default route uses another interface, e.g. when this port is its
>    failover path; no downstream configuration is needed.  The
>    carrier-subnet address the LAN port holds for dnsmasq is `scope host`
>    for that reason; legacy mode keeps it as the source because it hands
>    it out as the on-link gateway.  The `passthruN` routes and the port's
>    link-local are restored after the LAN bounce or any other admin
>    down/up of the port.
> 5. **Management address** — because the carrier IP is leased away, the
>    LAN interface still needs an address for SSH/HTTPS to the router.
>    The FSM auto-provisions `192.168.200.1/32` (v4) and
>    `fd00:6c61:6e30::1/128` (v6) by default.  These are configurable.
>    The address stays on the port for as long as ip-passthrough is
>    configured, bearer or not.  Its /64 (`fd00:6c61:6e30::/64`) is
>    advertised for SLAAC (`<net>::2/64` is added next to the /128 so
>    dnsmasq can advertise it), so the device always has a stable IPv6
>    address for reaching the router.
> 6. **Persistent source-address whitelist** — mirrors the PD ip6tables
>    egress filter.  A per-FSM chain on FORWARD drops any traffic
>    arriving on the LAN interface whose source is not the current
>    carrier IP (link-local is always permitted on v6 so NDP keeps
>    working).  This is *persistent*, not just during a swap — if a
>    downstream device clings to a stale address after the carrier
>    rolls the IP, packets are dropped continuously, not just during
>    the 5 s grace window.  The whitelist is rewritten in place on
>    every IP change.
> 7. **Policy B coexistence:** if the user has set
>    `interfaces ethernet <if> address ...` explicitly, the FSM defers
>    entirely — no auto-mgmt address is added.  Silent → FSM provides
>    defaults.  This avoids fighting VyOS's own ethernet config.
>
> **Router Advertisement tuning (optional):**  The RA cadence and the
> advertised address lifetimes are tunable under `ip-passthrough
> router-advert`.  Because the RA/DHCP server here is `dnsmasq` (not
> `radvd`), the knobs map onto what dnsmasq actually exposes:
>
> | Command | dnsmasq field | Default | Effect |
> |---|---|---|---|
> | `interval <4-1800>` | `ra-param` RA interval | `60 s` | How often unsolicited RAs are sent |
> | `router-lifetime <0-9000>` | `ra-param` router lifetime | `1800 s` | Default-router validity; `0` = advertise as non-default-router |
> | `prefix-lifetime <0-2592000>` | SLAAC/DHCPv6 lease | `lease-time` | Downstream address preferred/valid lifetime |
>
> Defaults reproduce the previously hard-coded `ra-param=…,60,1800`, so
> leaving the node unset changes nothing; `prefix-lifetime` falls back to
> `lease-time` when unset.  `verify()` rejects a `router-lifetime` shorter
> than `interval` (unless `0`) — that would leave the downstream device
> without a default route between advertisements (RFC 4861).  Note that fast
> IPv6 renumbering does **not** depend on these: on a carrier IPv6 change the
> FSM already fires a burst of deprecation RAs (`preferred=0 valid=0`) for
> the old prefix, so the downstream drops it immediately instead of waiting
> for a lifetime to expire.
>
> **Safety net (late LAN port / dead dnsmasq):**  `dnsmasq --bind-interfaces`
> cannot start on a not-yet-present netdev, and unlike `ipv6-bridging` there
> is no netlink watch here.  A per-instance reconcile task therefore
> re-checks every 15 s: while passthrough is active and holds a carrier IP,
> if the designated interface now exists but `dnsmasq` is not running, it
> replays the last apply — recovering both a downstream port that appears
> after the bearer connected and a `dnsmasq` that died.  The replay is
> idempotent and serialized against normal applies, so it never double-runs.
>
> **Carrier IP changes (the hard part):**  When the carrier reassigns an
> address (renew, handover, reconnect), stale connections must die
> immediately or the downstream device will black-hole until its lease
> expires.  The FSM applies this sequence:
>
> 1. `iptables` rule blocks egress with `saddr == old_carrier_ip` (v4 + v6).
> 2. `conntrack -D -s old_carrier_ip` flushes existing flows.
> 3. Old policy-routing entry (`ip rule` + table route) is removed.
> 4. dnsmasq config rewritten + `SIGHUP`.
> 5. New policy-routing entry installed for the new carrier IP.
> 6. **DHCPFORCERENEW** (RFC 3203) for v4 — sent via the `dhcp_release2`
>    helper from `dnsmasq-utils`.  If the helper is missing, the FSM
>    logs a one-time warning and the downstream device renews at T1
>    (`lease/2`).  (With the default 3600 s lease the bounce, not the
>    renewal timer, drives IP-change recovery — see `reacquire-bounce`.)
>    DHCPv6 Reconfigure
>    (RFC 8415 §18.2.11) is handled implicitly by dnsmasq's SIGHUP.
> 7. After downstream renewal is observed (or a 5 s grace window
>    elapses), the `iptables` block is removed.
>
> **Bearer down:**  the carrier handoff is removed (the carrier lease is
> released with FORCERENEW + NAK, iptables rules and policy routes are torn
> down) but the management address stays, and dnsmasq switches to a
> no-carrier lease so the device can still reach the router:
>
> - **DHCPv4:** the next address in the management /30
>   (`192.168.200.2/30` for the default `192.168.200.1`; the router adds
>   `192.168.200.1/30` next to its /32), no gateway, no DNS.  The lease is
>   120 s, or `lease-time` if that is shorter, so devices that ignore
>   FORCERENEW and rely on a short `lease-time` keep their renewal cadence.
>   Such a device still holding the carrier lease when the bearer drops is
>   NAKed at its next renewal and moves to this lease.
> - **IPv6:** the management /64 is advertised with router lifetime 0
>   (on-link only, no default route).
>
> When the bearer returns, the no-carrier lease is released (FORCERENEW +
> NAK) and, if the device held it, the LAN port is bounced, so the device
> re-DHCPs the carrier IP at once; a device that misses both renews at T1
> (half the no-carrier lease: 60 s, or less with a shorter `lease-time`)
> and is NAKed.
> This covers every state in which the wwan manager runs (no SIM or modem,
> not registered, connecting, SIM switch).  dnsmasq is started by the
> manager, so while the manager is stopped only the management address
> remains (reachable from a statically configured device).
>
> **Restrictions:**
>  - The designated interface must not be in a bridge or bond.
>  - `ipv6-bridging` (`set interfaces wwan wwan0 ipv6-bridging …`) is
>    mutually exclusive with passthrough — both consume the bearer's IPv6.
>    Use passthrough's built-in IA_PD (above) to delegate the carrier
>    prefix to the downstream router instead.  `ipv6 management-address`
>    and `dhcpv6-options pd` are likewise mutually exclusive with
>    passthrough for the same reason — only one carrier-prefix consumer
>    may be active.
>  - The interface should be wired (not Wi-Fi) — DHCPFORCERENEW behaviour
>    on wireless drivers is unreliable.
>  - Legacy downstream products that ignore DHCP option 121 can use
>    `ip-passthrough legacy-dhcpv4-compat`; keep it disabled for newer
>    equipment so the default modern behavior is preserved.
>  - **`reacquire-bounce` is ON by default and makes IP-change recovery
>    event-driven.**  On a carrier IP change it briefly bounces the
>    designated LAN port so a link-event-driven downstream (e.g. ISC
>    dhclient, which ignores DHCPFORCERENEW) re-acquires immediately — which
>    is what makes the long default `lease-time` (3600 s) safe rather than
>    relying on frequent renewals.  It briefly drops downstream connectivity
>    on the segment and only triggers the re-acquire when the downstream is
>    directly attached (an intermediate switch may hold its carrier up).  Opt
>    out with `ip-passthrough disable-reacquire-bounce` (and then lower
>    `lease-time` so IP changes are tracked via renewals).
>  - **`connection-mode dial-on-demand` is rejected at commit time** when
>    passthrough is configured.  Passthrough leases the carrier IP straight
>    through to a downstream device and assumes an always-up bearer;
>    dial-on-demand exposes a `disconnect_bearer()` lever that could tear
>    the bearer down out from under the downstream device, stranding it
>    with a stale lease and a black-holed route.  Use the default
>    `connection-mode always-on` with passthrough.
>  - **IPv4 routing parameters on `wwanN` that break passthrough are
>    rejected at commit time:** `ip disable-forwarding` (passthrough must
>    forward inbound carrier-IP traffic out the LAN port) and
>    `ip source-validation strict` (strict reverse-path filtering drops the
>    asymmetrically-routed inbound traffic).  Use `ip source-validation
>    loose` or `disable` if you need RPF.

```
# Single CLI knob — designate the LAN port
set interfaces wwan wwan0 ip-passthrough interface 'eth1'

# Optional: pin to a specific MAC (otherwise first-MAC-wins on lease)
set interfaces wwan wwan0 ip-passthrough mac 'aa:bb:cc:dd:ee:ff'

# Optional: tune lease (default 3600 s, range 30–86400)
#   The long default is safe because reacquire-bounce is on by default
#   (IP changes are pushed via a LAN-port bounce, not renewals). Lower it
#   only if you also disable-reacquire-bounce (e.g. downstream behind a
#   switch), so a carrier IP change is tracked within a renewal window.
set interfaces wwan wwan0 ip-passthrough lease-time '3600'

# Optional: override the auto-provisioned management addresses
#   (only takes effect if 'interfaces ethernet <if> address' is unset —
#    Policy B: explicit user config always wins)
set interfaces wwan wwan0 ip-passthrough passthrough-management-address '192.168.200.1/32'
set interfaces wwan wwan0 ip-passthrough passthrough-management-address-ipv6 'fd00:6c61:6e30::1/128'

# Optional: override DNS advertised to the downstream device (multi-value).
#   Precedence: user override > carrier-supplied DNS > 8.8.8.8/1.1.1.1 fallback.
#   Mix v4 and v6 freely — they are split automatically into DHCPv4 option 6
#   and DHCPv6 option 23 / RA RDNSS. Use this for NextDNS, OpenDNS, internal
#   resolvers, or carrier-mandated DNS for compliance.
#   IPv6 addresses must be fully formed (RFC 5952 form, with `::` shorthand
#   permitted, e.g. '2606:4700:4700::1111' is the fully formed form of
#   '2606:4700:4700:0000:0000:0000:0000:1111'). One address per `set` command —
#   comma- or space-separated lists in a single value are not accepted.
set interfaces wwan wwan0 ip-passthrough dns-server '1.1.1.1'
set interfaces wwan wwan0 ip-passthrough dns-server '9.9.9.9'
set interfaces wwan wwan0 ip-passthrough dns-server '2606:4700:4700::1111'

# Optional: disable TCP MSS clamp-to-PMTU on WWAN egress.
#   Clamping is ON BY DEFAULT — this is industry-standard for cellular CPE
#   passthrough and transparently fixes oversized-TCP-segment drops
#   for downstream clients that ignore DHCP option 26 / RA MTU. The clamp
#   uses --clamp-mss-to-pmtu so it auto-tracks the bearer MTU dynamically.
#   Only disable for PMTUD black-hole debugging.
# set interfaces wwan wwan0 ip-passthrough disable-mss-clamp

# Optional: legacy DHCPv4 compatibility mode for older downstream clients.
#   Enabled: same-subnet IPv4 gateway/netmask, suppress DHCP option 121.
#   Disabled (default): modern /32 + option 121 mode.
# set interfaces wwan wwan0 ip-passthrough legacy-dhcpv4-compat

# Optional: opt OUT of the carrier-change LAN-port bounce (it is ON by
#   default). The bounce makes a link-driven downstream (ISC dhclient, which
#   ignores DHCPFORCERENEW) re-acquire the new carrier IP at once, which is
#   what makes the long default lease-time safe. Disable it for a downstream
#   behind a switch or that must not see a link flap — and then lower
#   lease-time so IP changes are tracked via renewals instead.
# set interfaces wwan wwan0 ip-passthrough disable-reacquire-bounce

# Optional: tune the downstream Router Advertisements (dnsmasq).
#   Defaults shown; omit any line to keep its default. router-lifetime must
#   be 0 or >= interval; prefix-lifetime defaults to the lease-time when unset.
set interfaces wwan wwan0 ip-passthrough router-advert interval 60
set interfaces wwan wwan0 ip-passthrough router-advert router-lifetime 1800
set interfaces wwan wwan0 ip-passthrough router-advert prefix-lifetime 60
```

### Packet Mirroring

> **If unconfigured:** No mirroring — neither ingress nor egress traffic is copied.

```
set interfaces wwan wwan0 mirror ingress 'eth2'
set interfaces wwan wwan0 mirror egress 'eth2'
```

### SIM Configuration

> **If unconfigured:** Slot 1 active, sim-failover and sim-failback enabled, dual-SIM ready.  PIN/PUK are per-SIM only (no global default).

```
set interfaces wwan wwan0 sim primary-slot 1

# Per-SIM slot configuration
set interfaces wwan wwan0 sim slot 1 apn 'pda.bell.ca'
set interfaces wwan wwan0 sim slot 1 username ''
set interfaces wwan wwan0 sim slot 1 password ''
set interfaces wwan wwan0 sim slot 1 auth-type 'chap'
set interfaces wwan wwan0 sim slot 1 pdp-type 'ipv4v6'
set interfaces wwan wwan0 sim slot 1 disable-roaming
set interfaces wwan wwan0 sim slot 1 pin '1234'
set interfaces wwan wwan0 sim slot 1 puk '12345678'
set interfaces wwan wwan0 sim slot 1 iccid '89302610123456789012'
set interfaces wwan wwan0 sim slot 1 supported-bands 'all'
set interfaces wwan wwan0 sim slot 1 preferred-carrier '302610'
set interfaces wwan wwan0 sim slot 1 enable-network-scan
set interfaces wwan wwan0 sim slot 1 mtu 1500
set interfaces wwan wwan0 sim slot 1 data-limit size 5000000000
set interfaces wwan wwan0 sim slot 1 data-limit action 'disable'
set interfaces wwan wwan0 sim slot 1 data-limit billing-date 1
set interfaces wwan wwan0 sim slot 1 data-limit warning '75,90,95'

set interfaces wwan wwan0 sim slot 2 apn 'backup.apn'
set interfaces wwan wwan0 sim slot 2 auth-type 'none'
set interfaces wwan wwan0 sim slot 2 pdp-type 'ipv4'
set interfaces wwan wwan0 sim slot 2 pin '5678'
set interfaces wwan wwan0 sim slot 2 data-limit size 0
set interfaces wwan wwan0 sim slot 2 data-limit action 'sim-failover'
set interfaces wwan wwan0 sim slot 2 data-limit billing-date 1
set interfaces wwan wwan0 sim slot 2 data-limit warning '75,90'

# SIM failback (enabled by default; use 'disable' to turn off)
# set interfaces wwan wwan0 sim sim-failback disable
set interfaces wwan wwan0 sim sim-failback check-interval 600   # upper bound on poll cadence (capped to ~30 s internally)
set interfaces wwan wwan0 sim sim-failback stability-time 300   # primary must stay present this long before failback (governs latency)

# SIM failover (enabled by default; use 'disable' to turn off)
# set interfaces wwan wwan0 sim sim-failover disable
set interfaces wwan wwan0 sim sim-failover connect-retries 3
set interfaces wwan wwan0 sim sim-failover signal-loss-timer 60
set interfaces wwan wwan0 sim sim-failover signal-threshold rssi -93
set interfaces wwan wwan0 sim sim-failover signal-threshold rsrp -113
```

### APN Discovery

> **If unconfigured:** Android APN database lookup is enabled by default.  The full priority chain is used: configured APN, in-memory last-connected APN, Android APN DB, and automatic (network-assigned) APN.

```
# APN discovery is on by default — to disable:
# set interfaces wwan wwan0 apn-discovery disable
```

### Connection Mode

> **If unconfigured:** `always-on` — modem connects at boot and stays connected.
> `connect-retry` unset — the `failed-retry` schedule governs connect retries.

```
set interfaces wwan wwan0 connection-mode 'always-on'

# Connect-retry profile — how aggressively the FSM keeps retrying a bearer
# connect while something still wants the bearer up (see "Bearer-Demand Leases"
# below).  conservative | normal | aggressive.  No default: when unset, the
# failed-retry intervals/max-interval apply unchanged.  Live-apply.
# set interfaces wwan wwan0 connect-retry 'aggressive'
```

### Connection Mode Design Notes

Three connection modes are available (choose one):

| Mode | Startup bearer | D-Bus `connect_bearer()` | D-Bus `disconnect_bearer()` | D-Bus `get_bearer_status()` |
|---|---|---|---|---|
| **always-on** (default) | yes, auto | **rejected** (`InvalidConnectionMode`) | **rejected** (`InvalidConnectionMode`) | `"connected"` / `"disconnected"` |
| **connect-on-demand** | **no** (REGISTERED_IDLE) | bring up bearer | drop bearer → REGISTERED_IDLE (ignored while another client holds a lease) | `"connected"` / `"disconnected"` |
| **dial-on-demand** | **yes**, auto | bring up bearer | drop bearer → REGISTERED_IDLE (ignored while another client holds a lease) | `"connected"` / `"disconnected"` |

**always-on** — Current default.  Modem registers, bearer is established, Linux
interface comes up, and stays connected indefinitely.  Because the bearer is
managed entirely by the FSM (auto-connect at boot, self-heal on failure), the
manual `connect()` / `connect_bearer()` / `disconnect()` / `disconnect_bearer()`
D-Bus calls are **rejected** with a `com.igos.IgosModemManager.InvalidConnectionMode`
error — there is no on-demand semantics in this mode.  Switch to
`connect-on-demand` or `dial-on-demand` for manual bearer control.

**connect-on-demand** — VyOS-compatible explicit mode.  The FSM registers the
modem on the network but does **not** establish a bearer.  The modem sits idle
at `REGISTERED_IDLE` until an external application issues a D-Bus
`connect_bearer()` call.  **Once a connect is issued the bearer behaves
exactly like always-on** — it stays up and auto-reconnects on failure
(carrier drop, signal loss, modem reset) — until an explicit
`disconnect_bearer()` (or `disconnect()`) is issued.  A transient failure does
**not** drop the modem back to idle; only an explicit disconnect does.  SMS is
available while parked at `REGISTERED_IDLE`.

The standing connect/disconnect intent is **persisted** (in the FSM's
`__runtime_state__`): if the service crashes or is restarted, connect-on-demand
remembers whether it was in the requested-connected state and re-establishes
the bearer automatically on startup (rather than forgetting and parking idle).
Likewise, an explicit disconnect is remembered, so the bearer stays down across
a restart until the next `connect_bearer()`.

**dial-on-demand** — A **variant of always-on** with external bearer
management.  The FSM registers the modem **and** establishes the bearer
automatically at startup, exactly like always-on.  An external application can
then:

1. Call D-Bus `disconnect_bearer()` → bearer drops, modem parks at
   `REGISTERED_IDLE` (registered, SMS available, no data).  **Linux is not
   told the bearer went down** — the kernel interface stays up with its (now
   stale) IP and routes, so upstream apps still see the interface as available.
2. Call D-Bus `connect_bearer()` → bearer is re-established.
3. Poll D-Bus `get_bearer_status()` → returns `"connected"` or `"disconnected"`.

**While the bearer is up, dial-on-demand reacts to the same events as
always-on**, all honored and propagated to Linux:

- bearer drops unexpectedly (carrier deactivation, signal loss) → the kernel
  interface is brought down and auto-recovery re-establishes the bearer;
- bearer comes back up → IP/routes re-applied and the interface brought up;
- the carrier-assigned IP address changes → the interface is re-cycled and
  re-addressed;
- the SIM swaps / fails over → full teardown and reconnect on the new SIM.

**No FSM-originated probe traffic.**  Unlike always-on, dial-on-demand emits
**no** connectivity health-check pings — the `connectivity-monitoring` ping
loop is suppressed for the whole life of the interface in this mode.  The
dial-on-demand consumer is expected to watch `wwanN` for traffic to decide
whether the link is still needed; FSM-generated pings are traffic too, so they
would defeat that idle detection and pin the bearer up forever.  For the same
reason the signal-loss failover's connectivity cross-check is skipped (weak
signal is treated as inconclusive rather than probed).  Passive event handling
above (bearer-state, IP-change, registration, SIM) is unaffected — none of it
puts packets on the wire.

The other difference from always-on is the **explicit** `disconnect_bearer()`
(or on-demand `disconnect()`): that, and only that, drops the bearer without
notifying Linux and suppresses auto-reconnect until the next `connect_bearer()`.
A transient/unexpected failure while connected does **not** suppress recovery.

**Traffic trigger is dual-stack.**  The `dial-on-demand@` traffic trigger (the
NFQUEUE trap that dials when it sees outbound traffic for `wwanN`) queues both
IPv4 **and** IPv6 *unicast* — so a forwarded or locally-originated IPv6 flow
raises the bearer exactly like IPv4.  Only IPv6 *multicast* chatter (`ff00::/8`
— RA/RS/MLD/ND-solicit/mDNS) is dropped before the queue so housekeeping can
never wake or hold the metered modem; link-local and inbound RAs are already
neutralised at the source by the FSM's carrier hardening (`accept_ra=0`,
`autoconf=0`, `addr_gen_mode=3`) and output hygiene.  (Cellular *failover* for
both families is driven by the route-based `protocols failover` engine, not the
IPv4-only WAN load-balancer; the traffic trigger just dials the cellular bearer
when forwarded traffic falls to the WWAN's failover route — see **Cellular
failover** below.)

Unlike connect-on-demand, dial-on-demand does **not** persist the disconnect
intent across a service crash/restart: because it is a variant of always-on, it
**always comes up connected at boot**, regardless of whether the bearer was
manually disconnected before the restart.

In `connect-on-demand` and `dial-on-demand` modes, the bearer methods
(`connect_bearer`, `disconnect_bearer`) and the standalone `connect()` /
`disconnect()` methods are available and return fire-and-forget `"accepted"`
responses; the caller polls `get_bearer_status()` to observe the actual state.
In `always-on` mode the bearer is FSM-managed, so `connect()`, `disconnect()`,
`connect_bearer()` and `disconnect_bearer()` are **rejected** with a
`com.igos.IgosModemManager.InvalidConnectionMode` error.  `get_bearer_status()`
is available in every mode.

**Disconnect / idle behaviour differs by mode:**
- ****** released via MM `Simple.Disconnect()` in both modes; the next
  `connect_bearer()` (or a failover lease) re-establishes it transparently.
- **dial-on-demand** — **silent**: Linux is **not** told the bearer went down.
  The kernel interface stays **carrier-up** (`UP,LOWER_UP`) with its (now stale)
  IP, and the default route is withdrawn, so upstream apps still see the
  interface as "available".  This is the "variant of always-on" behaviour.
- **connect-on-demand** — every idle returns the kernel interface to the same
  baseline as a cold-start `REGISTERED_IDLE`: the carrier address is **flushed**
  and the link is forced **DOWN** (no carrier), so upstream apps see it as down.
  This applies whether idle is reached at startup (never dialed) or from
  `CONNECTED` via a failover failback / lease release or resting-state divergence
  enforcement — the on-demand teardown explicitly flushes the address and sets
  the link down for this mode so a torn-down bearer is never misrepresented as a
  live, addressed interface.
- Registration-loss events still propagate normally in both modes (interface
  goes down).

### Bearer-Demand Leases (on-demand modes)

In `connect-on-demand` and `dial-on-demand`, a client that needs the bearer up
can hold a named **lease**.  The FSM keeps the bearer up while any lease is
live, unless a veto applies:

```
lease demand brings the bearer up  ⇔  live lease
                                       AND NOT ( airplane mode / disable
                                                 OR data-limit hold )
```

**No leases means no change.**  The lease reconciler only manages a bearer that
lease demand brought up, or that was already up while a lease was held.  It
never touches a bearer the existing logic brought up, such as dial-on-demand's
connect at boot or an operator `connect_bearer()`.  An interface that never
receives a lease never runs the reconciler: the 1 s sweep task starts on the
first lease and stops once no lease is live and it no longer manages the
bearer.  `always-on` ignores leases entirely, and the D-Bus lease calls are
rejected in that mode.

| Lease owner | Held by | TTL | Purpose |
|---|---|---|---|
| `failover` | `protocols failover` daemon | 120 s, renewed each loop | Holds the cellular bearer up for the **whole** outage while a connect-on-demand WWAN is the active failover egress; released (after a hold-down) when a higher-priority path recovers |
| `dod-traffic` | *(reserved)* | positive TTL, renewed | Reserved for a lease-driven dial-on-demand trigger; the current traffic trigger still uses `connect_bearer()` / `disconnect_bearer()` |
| `cli` / `operator` | operator tooling | may be persistent | Explicit operator demand |

While it runs, the reconciler checks every second:

- **Lease live** → it takes over the bearer.  From `REGISTERED_IDLE` it
  connects.  From `DISCONNECTED` / `FAILED` it queues a connect.  If the bearer
  is already `CONNECTED`, it takes over that bearer.
- **No live lease, bearer lease-managed** → after a short grace (~5 s) it idles
  the bearer to `REGISTERED_IDLE`.  A new lease during the grace cancels the
  teardown.  If an operator `connect_bearer()` request is active, control goes
  back to the operator and the bearer stays up.
- **Mid-transition** (connecting, SIM switch, configuring, …) → it does nothing
  and checks again on the next tick.

If a client stops renewing its lease (for example, it crashes), the lease
expires and the bearer is not held up indefinitely.  A finite lease can never
exceed 1 h.  Only `cli` / `operator` may hold a persistent lease.

**Vetoes.**  Airplane mode, `disable`, and an active **data-limit hold** all
override leases.  A failover lease never reconnects a SIM that has hit its data
limit.  The lease stays recorded, and if the hold lifts while the lease is
still live, the bearer comes up.

**Cellular failover (`protocols failover`).**  Cellular failover is driven by
the route-based `protocols failover` engine — **not** the WAN load-balancer,
which is IPv4-only load-sharing.  A WWAN is added as a failover next-hop with the
via-less **`interface`** form, because a point-to-point cellular link has no
gateway (the route is installed as `… dev wwanN`).  The daemon installs/withdraws
each next-hop's route by `metric`, so the lowest-metric healthy next-hop wins;
each next-hop's `check` keeps a registered-but-idle modem selectable via the
modem-registration spoof (you can't ping through an idle bearer).  How the bearer
is *raised* when the WWAN becomes the active (lowest-metric healthy) egress
differs by connection-mode:

- **`connect-on-demand` is lease-pinned.**  The failover daemon acquires the
  `failover` lease while the WWAN is the active egress, deterministically raising
  the bearer and holding it up for the whole outage (so tunnels such as
  WireGuard, IPsec or OpenVPN don't flap), and releasing it after a hold-down
  once a higher-priority path recovers.  This is required because an idle
  connect-on-demand link is fully link-down with no route, so nothing on the
  data path can bootstrap it; the lease is a route-independent D-Bus demand to
  the FSM.

- **`dial-on-demand` keeps its traffic-triggered duty cycle.**  The daemon does
  **not** lease a dial-on-demand link.  Its failover route is installed via the
  WWAN, so when the higher-priority paths fail, forwarded traffic falls to the
  WWAN, hits the `dial-on-demand@` nftables trigger, and dials the modem on
  demand; the metered bearer idles back down between flows.  A failed/too-slow
  dial flushes the held packets after `flush-timeout` and re-arms (see
  `dial-on-demand flush-timeout`).

If no failover next-hop is a connect-on-demand WWAN, the daemon never acquires a
lease and the lease path stays inactive.

**Example — prioritized dual-stack failover to a cellular backup.**
eth0 (primary) → eth1 (secondary) → wwan0 (cellular backup), for IPv4 **and**
IPv6.  Use `connect-on-demand` to pin the bearer up for the whole outage, or
`dial-on-demand` for a metered, traffic-triggered backup:

```
# Cellular interface: on-demand so the bearer stays idle until failover.
set interfaces wwan wwan0 connection-mode 'connect-on-demand'

# IPv4 default failover: eth0 (metric 1) > eth1 (metric 2) > wwan0 (metric 220).
set protocols failover route 0.0.0.0/0 next-hop <eth0-gw> interface eth0 metric 1 check target '8.8.8.8' type icmp
set protocols failover route 0.0.0.0/0 next-hop <eth1-gw> interface eth1 metric 2 check target '8.8.8.8' type icmp
set protocols failover route 0.0.0.0/0 interface wwan0 metric 220 check target '8.8.8.8' type icmp

# IPv6 default failover: same priority order, via route6.
set protocols failover route6 ::/0 next-hop <eth0-gw6> interface eth0 metric 1 check target '2606:4700:4700::1111' type icmp
set protocols failover route6 ::/0 next-hop <eth1-gw6> interface eth1 metric 2 check target '2606:4700:4700::1111' type icmp
set protocols failover route6 ::/0 interface wwan0 metric 220 check target '2606:4700:4700::1111' type icmp
```

Note the via-less **`interface wwan0`** next-hop for the cellular link (no
gateway → installed as `… dev wwan0`), versus `next-hop <gw> interface ethN` for
the wired links.  While the bearer is idle its `check` is answered by the
modem-registration spoof so the link stays selectable; once it is raised, a real
ICMP probe through the bearer confirms reachability.  When eth0 and eth1 both
fail their checks, wwan0 becomes the active egress: `connect-on-demand` dials via
the `failover` lease, `dial-on-demand` dials when the first forwarded packet hits
its trigger.  IPv6-only deployments configure `route6` alone.

**`disconnect_bearer()` is lease-aware.**  With no live lease it behaves
exactly as before.  If another client holds a live lease, the call still clears
the operator request, but it skips the teardown and does not suppress
auto-recovery.  This keeps one client (for example `protocols failover` holding
the `failover` lease on a `connect-on-demand` link during an outage) from having
its bearer dropped by another client's disconnect.  (A `dial-on-demand` link
under failover is **not** leased, so its own idle watcher is free to drop the
bearer between flows.)  To force the link down regardless of leases, use
airplane mode or `disable`.

**Connect retry while demand is held.**  If the bearer can't be established
while demand exists, clients don't loop.  The FSM's failed-state retry keeps
trying, and its schedule is the `failed-retry` intervals/max-interval unless
`connect-retry` names a profile.  A profile applies the same way to every
failure reason:

| Profile | Retry schedule (s) | Ceiling (s) |
|---|---|---|
| `conservative` | 30, 120, 300, 900, 1800 | 7200 |
| `normal` | 30, 60, 120, 300, 600, 1800, 3600 | 7200 |
| `aggressive` | 5, 10, 20, 30, 60, 120 | 300 |

After the schedule is exhausted, every further attempt waits for the ceiling.
`normal` matches the default `failed-retry` schedule.  When `connect-retry` is
set, it replaces the `failed-retry intervals` and `max-interval`.
`failed-retry disable` and `escalation-threshold` still apply.

Use `show interfaces wwan wwanN bearer-leases` to see who is holding the
bearer up and why.

> **Status:** All three connection modes are **fully implemented**.

### Enhanced Reconnection Strategy

> **If unconfigured:** Signal-quality-aware reconnection is active.  To fall back to basic fixed-interval reconnection, set `reconnection disable-enhanced`.

```
# Enhanced reconnection is enabled by default — no command needed to activate.
# To disable: set interfaces wwan wwan0 reconnection disable-enhanced
set interfaces wwan wwan0 reconnection signal-threshold rssi -85
set interfaces wwan wwan0 reconnection signal-threshold rsrp -105
set interfaces wwan wwan0 reconnection retry-interval good-signal 15
set interfaces wwan wwan0 reconnection retry-interval poor-signal 45
set interfaces wwan wwan0 reconnection max-wait-for-signal 120
set interfaces wwan wwan0 reconnection signal-check-interval 10
set interfaces wwan wwan0 reconnection signal-strength-buffer 5
```

### Interface Management

> **If unconfigured:** All monitors active (bearer-state, IP-changes, link-up enforcement).  Delays: bearer-disconnect 15 s, registration-recovery 20 s, IP-change 500 ms, interface-up timeout 10 s.

```
set interfaces wwan wwan0 interface-management disable
set interfaces wwan wwan0 interface-management bearer-disconnect-delay 15
set interfaces wwan wwan0 interface-management registration-recovery-delay 20
set interfaces wwan wwan0 interface-management registration-flap-count 5
set interfaces wwan wwan0 interface-management registration-flap-window 360
set interfaces wwan wwan0 interface-management ip-change-delay 500
# Link-up enforcement, bearer-state tracking, and IP-change detection are on by default.
# To disable individually:
# set interfaces wwan wwan0 interface-management disable-ensure-link-up-on-connect
# set interfaces wwan wwan0 interface-management disable-monitor-bearer-state
# set interfaces wwan wwan0 interface-management disable-monitor-ip-changes
set interfaces wwan wwan0 interface-management interface-up-timeout 10
```

> **Link held down without a data bearer.** The carrier default routes
> (`0.0.0.0/0` and `::/0` via `wwanN`, distance `default-route-metric`) are always
> configured in FRR and become active whenever `wwanN` is up — with or without a
> SIM, since the modem driver reports carrier while the interface is admin-up. The
> WWAN manager therefore keeps `wwanN` DOWN until a bearer has IP configuration,
> and sets it DOWN again if anything else raises it (a commit, `ip link set up`,
> another component), regardless of `interface-management disable`. Without this
> a SIM-less unit whose wired default has a higher distance (e.g. 230 vs 220)
> routes all default traffic into the modem. `connection-mode dial-on-demand` is
> exempt: it keeps the link up while idle so local traffic can trigger a redial.

### Connectivity Health Monitoring

> **If unconfigured:** Enabled — active ping probes to detect dead paths.  Interval 60 s, timeout 10 s, failure-threshold 2, IPv4 targets: 8.8.8.8 + 1.1.1.1.
>
> **Suppressed under `connection-mode dial-on-demand`.**  In that mode the FSM
> emits no probe traffic at all (the consumer watches `wwanN` for traffic to
> decide whether the link is needed, so FSM pings would keep it up forever).
> The monitor is disabled for the life of the interface regardless of the
> settings below.  Because `connection-mode` is a full-restart parameter,
> switching modes re-evaluates this from a clean startup.
>
> **Suppressed while `ip-passthrough` is active.**  The carrier IPv4 address
> and IPv6 prefix are routed to the downstream device, replies to the router's
> own probes included, so they could never succeed.  Checked on every poll, so
> adding or removing `ip-passthrough` takes effect without a reconnect.  The
> signal-loss failover's cross-check treats the link as inconclusive, as in
> dial-on-demand.
>
> Only the enabled families are judged: with the default (IPv4 only) the test
> fails when no IPv4 target answers, and `failure-threshold` consecutive failed
> tests reconnect the bearer (repeated recoveries escalate to SIM failover).
> On a private APN or a network that drops ICMP, set targets that answer
> there, or `disable` the monitor.

```
# To disable connectivity monitoring:
# set interfaces wwan wwan0 connectivity-monitoring disable
set interfaces wwan wwan0 connectivity-monitoring interval 60
set interfaces wwan wwan0 connectivity-monitoring timeout 10
set interfaces wwan wwan0 connectivity-monitoring retry-count 3
set interfaces wwan wwan0 connectivity-monitoring failure-threshold 2
# test-ipv4 is on by default — to disable:
# set interfaces wwan wwan0 connectivity-monitoring disable-test-ipv4
set interfaces wwan wwan0 connectivity-monitoring test-ipv6
set interfaces wwan wwan0 connectivity-monitoring require-both
set interfaces wwan wwan0 connectivity-monitoring ipv4-targets '8.8.8.8,1.1.1.1,9.9.9.9'
set interfaces wwan wwan0 connectivity-monitoring ipv6-targets '2001:4860:4860::8888,2606:4700:4700::1111'
```

### SIM Failover Policy

> **If unconfigured:** Enabled — automatic SIM switchover on sustained signal loss or repeated connect failures.  Use `disable` to turn off.

```
# To disable failover:
# set interfaces wwan wwan0 sim sim-failover disable
set interfaces wwan wwan0 sim sim-failover connect-retries 3
set interfaces wwan wwan0 sim sim-failover signal-loss-timer 60
set interfaces wwan wwan0 sim sim-failover signal-threshold rssi -93
set interfaces wwan wwan0 sim sim-failover signal-threshold rsrp -113
```

**Signal-loss failover.**  While connected, the active SIM's signal is polled
continuously.  When it stays below the `signal-threshold` for the metric the
modem actually reports — **RSRP** on LTE/5G-NR, **RSSI** on 2G/3G (the two
scales differ by ~20 dB, which is why each has its own value) — for
`signal-loss-timer` seconds without recovering, the router fails over to the
alternate SIM (slot must be present and enabled).  The same cooldown/backoff
that prevents missing-SIM ping-pong applies here, so a marginal cell can't
cause rapid SIM flapping.  Failover is skipped silently on single-SIM setups.

> **Hysteresis:** the threshold has a built-in ~3 dB recovery deadband.  Once
> the signal-loss timer is armed (signal dropped below `signal-threshold`),
> recovery is only declared when the signal climbs ~3 dB *above* the threshold.
> This stops normal sample-to-sample jitter around the threshold from
> repeatedly flapping the "dropped/recovered" state (and re-arming the timer)
> when coverage is sitting right on the boundary.

> **Triggers:** SIM failover fires on any of — (a) sustained weak signal as
> above, (b) the configured SIM going missing/locked/FAILED, (c) the APN
> connect cascade failing `connect-retries` times, or (d) the active SIM
> reaching its `data-limit` when the limit `action` is `sim-failover` /
> `sim-failover-sticky`.  All four paths share one switch engine, so the same
> cooldown/backoff and reentrancy guards apply to every trigger — they cannot
> race each other.

**Failback (returning to the primary SIM).**  Two parameters work together —
they are *not* alternatives:

> * `sim-failback check-interval` (default 600 s) is an **upper bound on the
>   poll cadence**: how often, at most, the failback monitor probes whether the
>   primary SIM is physically present (IMSI/ICCID visible in the modem's slot).
>   The probe is a cheap local D-Bus read that never touches the radio, so the
>   monitor actually wakes on a fine cadence (`min(check-interval, 30 s)`,
>   floored at 5 s) to keep failback responsive — set `check-interval` *below*
>   30 s if you want even tighter polling.  Values above 30 s no longer slow
>   failback down (see `stability-time`).
> * `sim-failback stability-time` (default 300 s) is the **continuous-presence
>   dwell** and the dominant term in failback latency: the primary SIM must
>   remain present for this long *without interruption* before failback fires.
>   The dwell is wall-clock based and re-verified on every fine poll, so
>   failback occurs at `stability-time` (±one poll cadence), not rounded up to
>   a full `check-interval`.  If the primary disappears at any point, the dwell
>   counter resets to zero (anti-flap).
>
> There is **no signal-recovery detection** — while running on the alternate
> SIM the modem cannot measure the primary SIM's signal, so failback is driven
> by *presence + time*, not by the primary's link quality.  In the signal-loss
> case the primary SIM was never removed (just weak), so its presence gate is
> satisfied immediately and failback occurs once `stability-time` elapses.  A
> failback cooldown (~600 s) additionally prevents rapid failover↔failback
> ping-pong, so the effective minimum dwell on the alternate SIM is roughly
> `max(stability-time, failback-cooldown)`.

### Data Usage Monitoring

> **If unconfigured:** Counters tracked every 30 s.  No enforcement action unless a per-SIM `data-limit` is configured.  Set `data-usage warning` (global fallback) or per-SIM `data-limit warning` with comma-separated percentages to log warnings as usage climbs toward the limit.

**Data-limit actions:**
| Action | Behaviour |
|---|---|
| `none` | Log warning when limit hit but take no action (default) |
| `disable` | Disconnect bearer when limit hit |
| `sim-failover` | Switch to backup SIM; failback resumes normally when `sim-failback` is enabled |
| `sim-failover-sticky` | Switch to backup SIM **and suppress failback** until the billing cycle resets — avoids overage charges on the primary SIM |

> **Interaction with signal-loss failover:** while a `sim-failover-sticky` hold
> is active (primary abandoned because it hit its data cap), signal-loss
> failover will **not** switch back onto the capped primary even if the backup
> SIM's signal goes weak.  This prevents the two mechanisms from fighting each
> other (weak-signal dragging you back onto a SIM that sticky is deliberately
> avoiding).  If a disconnect/disable action cannot fail over — no usable
> alternate SIM present, target slot disabled, or failover globally disabled —
> the bearer is disconnected rather than left running on the over-limit SIM.

```
set interfaces wwan wwan0 data-usage monitoring-interval 30
set interfaces wwan wwan0 data-usage size 0
set interfaces wwan wwan0 data-usage action 'none'
set interfaces wwan wwan0 data-usage billing-date 1
set interfaces wwan wwan0 data-usage warning '75,90,95'
```

### Hardware Reset

> **If unconfigured:** Enabled — up to 3 modem power-cycle attempts with 300 s cooldown on unrecoverable failures.

```
# Hardware reset is enabled by default — to disable:
# set interfaces wwan wwan0 hardware-reset disable
set interfaces wwan wwan0 hardware-reset max-attempts 3
set interfaces wwan wwan0 hardware-reset cooldown 300
```

### Failed-State Retry

> **If unconfigured:** Enabled — backoff intervals 5, 10, 20, 30 minutes; capped at 30 minutes indefinitely.
>
> When the FSM enters the FAILED state (e.g. data plan exhausted, carrier
> provisioning delay for a new SIM, transient network-side error), it
> automatically retries the APN connection cascade using stepped backoff.
> This covers scenarios where the user tops up their data plan, the monthly
> billing cycle resets, or the carrier completes provisioning.

```
# Failed-state retry is enabled by default — to disable:
# set interfaces wwan wwan0 failed-retry disable
set interfaces wwan wwan0 failed-retry intervals '30,60,120,300,600,1800,3600'
set interfaces wwan wwan0 failed-retry max-interval 7200
set interfaces wwan wwan0 failed-retry escalation-threshold 3

# Shortcut: a named connect-retry profile replaces intervals + max-interval
# (see "Bearer-Demand Leases").  Leave unset to use the values above.
# set interfaces wwan wwan0 connect-retry 'aggressive'
```

### Carrier / Network Scan

> **If unconfigured:** Network-mode auto (all technologies), network scanning disabled, scan timeout 180 s.
>
> **Network-mode vs Per-SIM bands:**
> The `network-mode` setting (see Basic Commands above) controls which radio
> technologies (2G/3G/LTE/5G) the modem hardware is allowed to use via the
> ModemManager `SetCurrentModes` API.  This is a modem-level setting.
> Specific band names (e.g. `eutran-7`, `ngran-78`) are **per-SIM only**
> because different carriers use different frequencies.
> Use per-SIM `supported-bands` for carrier-specific band restrictions.
> The final active band set is: per-SIM ∩ modem-supported.
>
> **`network-mode` values and how they map to the modem.**  The selection is
> *capability-driven*: the value expresses intent, and the service writes the
> matching `(allowed, preferred)` tuple from the modem's own `SupportedModes`
> (so it is never rejected, and unsupported RATs degrade gracefully).
>
> | Value | RATs enabled | Preferred | Notes |
> |---|---|---|---|
> | `auto` | everything the modem supports | none | default |
> | `lte` | 4G only | none | |
> | `5g` | 4G + 5G NR | 5G | NSA + SA — keeps the LTE anchor; this is the right choice for most 5G deployments |
> | `5g-only` | 5G NR only | 5G | **SA only**, no LTE anchor — requires the modem (and network) to support 5G standalone; if the modem only does NSA the service falls back to the closest supported tuple and logs it |
> | `3g` | 3G only | none | |
> | `2g` | 2G only | none | |
>
> Note `5g` is *not* "5G only" — it is 5G-preferred with a 4G anchor (the
> standard NSA arrangement).  Use `5g-only` for true standalone NR.
>
> **Changing bands (or SIM slot / network-mode) at runtime triggers a full
> graceful restart.** These are modem-level parameters that can only be
> written while the modem is *disabled*, and a mistaken value can leave the
> modem unable to register at all. Rather than patch the change onto a live
> modem, committing one of these edits makes the service tear the whole
> session down gracefully (drop the bearer, remove any ip-passthrough /
> ipv6-bridging LAN state, stop monitoring) and then re-run the **exact same
> startup sequence it performs at boot** — gentle-reset → disable →
> SIM/bands/mode → enable → unlock → connect. The modem therefore returns to
> its connection-mode's fresh-boot state: `always-on` and `dial-on-demand`
> come back **connected**, `connect-on-demand` parks at `REGISTERED_IDLE`.
> Any prior runtime `disconnect_bearer()` is intentionally discarded for the
> always-on family — a band change is treated as "rebuild from scratch", not
> "honour the last state". This makes the outcome predictable and recoverable
> even if the band value was wrong.
>
> **2G/3G/LTE and 5G NR** band restrictions are all applied via ModemManager's
> `CurrentBands` property.  ModemManager exposes the modem's supported 5G NR
> bands in `SupportedBands`, so no separate QMI write path is needed.  Any
> requested band the modem does not advertise (for example RedCap-only bands,
> which are not exposed until registration and cannot be set) is silently
> ignored.  Selecting `all` (or a selection that matches no supported band)
> enables the modem's full supported band set, clearing any prior restriction.
>
> `preferred-carrier` and `enable-network-scan` are **per-SIM only** settings
> because each SIM has its own carrier.  Configure them under
> `sim slot N preferred-carrier` and `sim slot N enable-network-scan`.
>
> `preferred-carrier` accepts two formats:
> - **MCCMNC code** (e.g. `'302610'` for Bell) — used for direct `Register()`; fast, no scan needed.
> - **Friendly name** (e.g. `'Bell'`) — matched as a case-insensitive substring against `operator-long` from a network scan.  A scan is performed **automatically** when a friendly name is used; no separate `network-scan enable` is required.
>
> MCCMNC is preferred because it avoids the 2+ minute scan delay.
>
> **Network scan behaviour:**
> - **`preferred-carrier` with a friendly name** → scan runs automatically to resolve the name to an MCCMNC code for registration.
> - **`preferred-carrier` with an MCCMNC code** → direct `Register()`, no scan.
> - **`network-scan enable` (with or without preferred-carrier)** → a diagnostic scan is performed and the results are cached in the status output under `available_networks`.  Each entry includes operator name, MCCMNC code, availability status, and access technology.
> - If both a friendly name **and** `network-scan enable` are set, a single scan serves both purposes.

```
set interfaces wwan wwan0 network-scan timeout 180
```

#### Band Name Reference

Band names use the **3GPP band number** (the industry-standard number from
Wikipedia / carrier specs) prefixed with the technology.  The code translates
these to ModemManager `MM_MODEM_BAND_*` uint32 constants internally — users
never type the MM constant directly.

The prefix is required because the same band number can exist across
technologies (e.g. Band 1 exists in UMTS, LTE, and 5G NR).

**Example:** `set interfaces wwan wwan0 sim slot 1 supported-bands 'eutran-7,eutran-28,ngran-78'`

| Technology | Band Name | MM Constant | Frequency |
|---|---|---|---|
| **2G (GSM)** | `gsm-850` | 1 | 850 MHz |
| | `gsm-900` | 2 | 900 MHz |
| | `gsm-1800` | 3 | 1800 MHz |
| | `gsm-1900` | 4 | 1900 MHz |
| **3G (UMTS)** | `umts-1` | 5 | 2100 MHz |
| | `umts-2` | 6 | 1900 MHz PCS |
| | `umts-3` | 7 | 1800 MHz DCS |
| | `umts-4` | 8 | 1700/2100 MHz AWS |
| | `umts-5` | 9 | 850 MHz |
| | `umts-6` | 10 | 800 MHz |
| | `umts-7` | 11 | 2600 MHz |
| | `umts-8` | 12 | 900 MHz |
| | `umts-9` | 13 | 1700 MHz |
| | `umts-10` | 14 | 1700/2100 MHz |
| **LTE (EUTRAN)** | `eutran-1` | 31 | 2100 MHz |
| | `eutran-2` | 32 | 1900 MHz PCS |
| | `eutran-3` | 33 | 1800 MHz DCS |
| | `eutran-4` | 34 | 1700/2100 MHz AWS |
| | `eutran-5` | 35 | 850 MHz |
| | `eutran-6` | 36 | 800 MHz |
| | `eutran-7` | 37 | 2600 MHz |
| | `eutran-8` | 38 | 900 MHz |
| | `eutran-9` | 39 | 1800 MHz |
| | `eutran-10` | 40 | 1700/2100 MHz |
| | `eutran-11` | 41 | 1500 MHz |
| | `eutran-12` | 42 | 700 MHz a |
| | `eutran-13` | 43 | 700 MHz c |
| | `eutran-14` | 44 | 700 MHz PS |
| | `eutran-17` | 47 | 700 MHz b |
| | `eutran-18` | 48 | 800 MHz |
| | `eutran-19` | 49 | 800 MHz |
| | `eutran-20` | 50 | 800 MHz DD |
| | `eutran-21` | 51 | 1500 MHz |
| | `eutran-25` | 55 | 1900 MHz+ |
| | `eutran-26` | 56 | 850 MHz+ |
| | `eutran-28` | 58 | 700 MHz APT |
| | `eutran-41` | 71 | 2500 MHz |
| | `eutran-66` | 96 | 1700/2100 MHz |
| | `eutran-71` | 101 | 600 MHz |
| **5G NR (NGRAN)** | `ngran-1` | 301 | 2100 MHz |
| | `ngran-2` | 302 | 1900 MHz |
| | `ngran-3` | 303 | 1800 MHz |
| | `ngran-5` | 305 | 850 MHz |
| | `ngran-7` | 307 | 2600 MHz |
| | `ngran-8` | 308 | 900 MHz |
| | `ngran-12` | 312 | 700 MHz |
| | `ngran-13` | 313 | 700 MHz c |
| | `ngran-14` | 314 | 700 MHz PS |
| | `ngran-18` | 318 | 800 MHz |
| | `ngran-20` | 320 | 800 MHz DD |
| | `ngran-25` | 325 | 1900 MHz |
| | `ngran-26` | 326 | 850 MHz |
| | `ngran-28` | 328 | 700 MHz APT |
| | `ngran-29` | 329 | 700 MHz SDL |
| | `ngran-30` | 330 | 2300 MHz |
| | `ngran-34` | 334 | 2010 MHz TDD |
| | `ngran-38` | 338 | 2600 MHz TDD |
| | `ngran-39` | 339 | 1900 MHz TDD |
| | `ngran-40` | 340 | 2300 MHz TDD |
| | `ngran-41` | 341 | 2500 MHz TDD |
| | `ngran-48` | 348 | 3600 MHz CBRS |
| | `ngran-50` | 350 | 1500 MHz SDL |
| | `ngran-51` | 351 | 1500 MHz |
| | `ngran-53` | 353 | 2400 MHz |
| | `ngran-65` | 365 | 2100 MHz |
| | `ngran-66` | 366 | 1700/2100 MHz AWS |
| | `ngran-67` | 367 | 700 MHz EU SDL |
| | `ngran-70` | 370 | 1700/2100 MHz |
| | `ngran-71` | 371 | 600 MHz |
| | `ngran-74` | 374 | 1400 MHz SDL |
| | `ngran-75` | 375 | 1500 MHz SDL |
| | `ngran-76` | 376 | 1500 MHz SDL |
| | `ngran-77` | 377 | 3700 MHz TDD |
| | `ngran-78` | 378 | 3500 MHz TDD |
| | `ngran-79` | 379 | 4700 MHz TDD |
| | `ngran-80` | 380 | 1800 MHz SUL |
| | `ngran-81` | 381 | 900 MHz SUL |
| | `ngran-82` | 382 | 800 MHz SUL |
| | `ngran-83` | 383 | 700 MHz SUL |
| | `ngran-84` | 384 | 2100 MHz SUL |
| | `ngran-86` | 386 | 1700 MHz SUL |
| | `ngran-89` | 389 | 800 MHz SUL |
| | `ngran-90` | 390 | 2500 MHz TDD |
| | `ngran-91` | 391 | 800/1400 MHz |
| | `ngran-92` | 392 | 800/700 MHz |
| | `ngran-93` | 393 | 900/1500 MHz |
| | `ngran-94` | 394 | 880/1400 MHz |
| | `ngran-95` | 395 | 2100 MHz SUL |
| **5G NR FR2 (mmWave)** | `ngran-257` | 557 | 28 GHz mmWave |
| | `ngran-258` | 558 | 26 GHz mmWave |
| | `ngran-260` | 560 | 39 GHz mmWave |
| | `ngran-261` | 561 | 28 GHz mmWave |

### Timeouts

> **If unconfigured:** Connection 120 s, registration 180 s, CONNECTED-state poll every 30 s.

```
set interfaces wwan wwan0 timeouts connection 120
set interfaces wwan wwan0 timeouts registration 180
set interfaces wwan wwan0 timeouts normal-monitoring-interval 30
```

### Logging and Monitoring

> **If unconfigured:** Level `info`, sink `both` (journal + syslog), verbose on.

```
set interfaces wwan wwan0 logging level 'info'
set interfaces wwan wwan0 logging sink 'both'
# To disable (all on by default):
# set interfaces wwan wwan0 logging disable-verbose
```

---

## Config Mapping Reference

> Parameters marked *(VyOS conf_mode)* are handled by the VyOS configuration
> script directly (kernel sysctl / ip commands) and are not forwarded to
> the FSM service.

| VyOS `set` Command | FSM Config Key | Default |
|---|---|---|
| **VyOS Infrastructure** | | |
| `description` | *(VyOS conf_mode)* | `(empty)` |
| `disable` | `interface_disabled` | `false` (admin-up) |
| `vrf` | *(VyOS conf_mode)* | not set (default VRF) |
| `mirror ingress` | *(VyOS conf_mode)* | not set |
| `mirror egress` | *(VyOS conf_mode)* | not set |
| `ip adjust-mss` | *(VyOS conf_mode)* | not set |
| `ip disable-forwarding` | *(VyOS conf_mode)* | not set (forwarding on) |
| `ip source-validation` | *(VyOS conf_mode)* | `disable` |
| `ipv6 adjust-mss` | *(VyOS conf_mode)* | not set |
| `ipv6 disable-forwarding` | *(VyOS conf_mode)* | not set (forwarding on) |
| `ipv6 source-validation` | *(VyOS conf_mode)* | `disable` |
| `ipv6-bridging interface` | `ipv6_bridging.interface` | not set |
| `ipv6-bridging reconciliation-interval` | `ipv6_bridging.reconciliation_interval` | `10` |
| `dhcpv6-options pd …` | *(standard VyOS, dhcp6c)* | not configured |
| **WWAN Service** | | |
| `sim primary-slot` | `primary_sim_slot` | `1` |
| `sim sim-failback disable` | `sim_failback_enabled` | `enabled` |
| `sim sim-failback check-interval` | `sim_failback_check_interval` | `600` |
| `sim sim-failback stability-time` | `sim_failback_stability_time` | `300` |
| `sim sim-failover disable` | `sim_failover` | `enabled` |
| `sim sim-failover connect-retries` | `sim_failover_connect_retries` | `3` |
| `sim sim-failover signal-loss-timer` | `sim_failover_signal_loss_timer` | `60` |
| `sim sim-failover signal-threshold rssi` | `sim_failover_signal_threshold_rssi` | `-93` |
| `sim sim-failover signal-threshold rsrp` | `sim_failover_signal_threshold_rsrp` | `-113` |
| `sim slot N apn` | `sim_slot_N_apn` | `(empty)` |
| `sim slot N username` | `sim_slot_N_username` | `(empty)` |
| `sim slot N password` | `sim_slot_N_password` | `(empty)` |
| `sim slot N auth-type` | `sim_slot_N_auth_type` | `none` |
| `sim slot N pdp-type` | `sim_slot_N_pdp_type` | `ipv4` |
| `sim slot N disable-roaming` | `sim_slot_N_roaming` | `enabled` |
| `sim slot N pin` | `sim_slot_N_pin` | `(empty)` |
| `sim slot N puk` | `sim_slot_N_puk` | `(empty)` |
| `sim slot N iccid` | `sim_slot_N_iccid` | `(empty)` |
| `sim slot N supported-bands` | `sim_slot_N_supported_bands` | `all` |
| `sim slot N preferred-carrier` | `sim_slot_N_preferred_carrier` | `(empty)` |
| `sim slot N enable-network-scan` | `sim_slot_N_enable_network_scan` | `false` |
| `sim slot N mtu` | `sim_slot_N_mtu` | `0` (use interface mtu) |
| `sim slot N data-limit size` | `sim_slot_N_data_limit_size` | `0` |
| `sim slot N data-limit action` | `sim_slot_N_data_limit_action` | `none` |
| `sim slot N data-limit billing-date` | `sim_slot_N_data_limit_billing_date` | `1` |
| `sim slot N data-limit warning` | `sim_slot_N_data_limit_warning` | `(empty)` |
| `sim slot N disable` | *(D-Bus only)* | both enabled (no `disable` set) |
| `apn-discovery disable` | `android_apn_discovery` | `enabled` |
| `connection-mode` | `connection_mode` | `always-on` |
| `connect-retry` | `connect_retry` | *(unset — failed-retry schedule)* |
| `reconnection disable-enhanced` | `enhanced_reconnection` | `enabled` |
| `reconnection signal-threshold rssi` | `reconnection_signal_threshold_rssi` | `-85` |
| `reconnection signal-threshold rsrp` | `reconnection_signal_threshold_rsrp` | `-105` |
| `reconnection retry-interval good-signal` | `retry_interval_good_signal` | `30` |
| `reconnection retry-interval poor-signal` | `retry_interval_poor_signal` | `120` |
| `reconnection max-wait-for-signal` | `max_wait_for_signal` | `120` |
| `reconnection signal-check-interval` | `signal_check_interval` | `10` |
| `reconnection signal-strength-buffer` | `signal_strength_buffer` | `5` |
| `interface-management disable` | `interface_management_enabled` | `true` |
| `interface-management bearer-disconnect-delay` | `bearer_disconnect_delay` | `15` |
| `interface-management registration-recovery-delay` | `registration_recovery_delay` | `20` |
| `interface-management registration-flap-count` | `registration_flap_count` | `5` |
| `interface-management registration-flap-window` | `registration_flap_window` | `360` |
| `interface-management ip-change-delay` | `ip_change_delay` | `500` |
| `interface-management disable-ensure-link-up-on-connect` | `ensure_link_up_on_connect` | `true` |
| `interface-management disable-monitor-bearer-state` | `monitor_bearer_state` | `true` |
| `interface-management disable-monitor-ip-changes` | `monitor_ip_changes` | `true` |
| `interface-management interface-up-timeout` | `interface_up_timeout` | `10` |
| `connectivity-monitoring disable` | `connectivity_monitoring_enabled` | `true` |
| `connectivity-monitoring interval` | `connectivity_monitoring_interval` | `60` |
| `connectivity-monitoring timeout` | `connectivity_monitoring_timeout` | `10` |
| `connectivity-monitoring retry-count` | `connectivity_monitoring_retry_count` | `3` |
| `connectivity-monitoring failure-threshold` | `connectivity_monitoring_failure_threshold` | `2` |
| `connectivity-monitoring disable-test-ipv4` | `connectivity_monitoring_test_ipv4` | `true` |
| `connectivity-monitoring test-ipv6` | `connectivity_monitoring_test_ipv6` | `false` |
| `connectivity-monitoring require-both` | `connectivity_monitoring_require_both` | `false` |
| `connectivity-monitoring ipv4-targets` | `connectivity_monitoring_ipv4_targets` | `8.8.8.8,1.1.1.1` |
| `connectivity-monitoring ipv6-targets` | `connectivity_monitoring_ipv6_targets` | `2001:4860:...` |
| `data-usage monitoring-interval` | `data_usage_monitoring_interval` | `30` |
| `data-usage size` | `data_limit_size` | `0` |
| `data-usage action` | `data_limit_action` | `none` |
| `data-usage billing-date` | `data_limit_billing_date` | `1` |
| `data-usage warning` | `data_limit_warning` | `(empty)` |
| `hardware-reset disable` | `hardware_reset_enabled` | `true` |
| `hardware-reset max-attempts` | `max_hardware_resets` | `3` |
| `hardware-reset cooldown` | `hardware_reset_cooldown` | `300` |
| `failed-retry disable` | `failed_retry_enabled` | `true` |
| `failed-retry intervals` | `failed_retry_intervals` | `30,60,120,300,600,1800,3600` |
| `failed-retry max-interval` | `failed_retry_max_interval` | `7200` |
| `failed-retry escalation-threshold` | `failed_retry_escalation_threshold` | `3` |
| `network-mode` | `network_mode` | `auto` |
| `network-time` | `network_time_enabled` | `enabled` (`network-time disable` turns it off) |
| `network-time update-interval` | `network_time_update_interval` | `3600` |
| `mtu` | `mtu` | `1420` |
| `network-scan timeout` | `network_scan_timeout` | `180` |
| `timeouts connection` | `connection_timeout` | `120` |
| `timeouts registration` | `registration_timeout` | `180` |
| `timeouts normal-monitoring-interval` | `normal_monitoring_interval` | `30` |
| `logging level` | `log_level` | `info` |
| `logging sink` | `log_sink` | `both` |
| `logging disable-verbose` | `verbose_logging` | `true` |

---

## Example: Bell Canada Dual-SIM with Monitoring

```
set interfaces wwan wwan0 description 'Primary LTE uplink — Bell Canada'
set interfaces wwan wwan0 mtu 1420

set interfaces wwan wwan0 sim primary-slot 1
set interfaces wwan wwan0 sim slot 1 apn 'pda.bell.ca'
set interfaces wwan wwan0 sim slot 1 auth-type 'chap'
set interfaces wwan wwan0 sim slot 1 pdp-type 'ipv4v6'
set interfaces wwan wwan0 sim slot 1 pin '1234'
set interfaces wwan wwan0 sim slot 1 data-limit size 5000000000
set interfaces wwan wwan0 sim slot 1 data-limit action 'disable'
set interfaces wwan wwan0 sim slot 1 data-limit billing-date 1

set interfaces wwan wwan0 sim slot 2 pin '5678'
set interfaces wwan wwan0 sim slot 2 data-limit action 'sim-failover'

# sim-failover and sim-failback are enabled by default — no 'enable' command needed
# To disable: set interfaces wwan wwan0 sim sim-failover disable

# apn-discovery is enabled by default — to disable:
# set interfaces wwan wwan0 apn-discovery disable
# reconnection enhanced is on by default — to disable:
# set interfaces wwan wwan0 reconnection disable-enhanced
set interfaces wwan wwan0 reconnection signal-threshold rssi -85
set interfaces wwan wwan0 reconnection signal-threshold rsrp -105

# connectivity-monitoring and interface-management are enabled by default
set interfaces wwan wwan0 connectivity-monitoring interval 60
set interfaces wwan wwan0 connectivity-monitoring failure-threshold 2
set interfaces wwan wwan0 connectivity-monitoring ipv4-targets '8.8.8.8,1.1.1.1,9.9.9.9'

set interfaces wwan wwan0 interface-management registration-recovery-delay 20
set interfaces wwan wwan0 interface-management bearer-disconnect-delay 15

# hardware-reset is on by default — to disable:
# set interfaces wwan wwan0 hardware-reset disable
set interfaces wwan wwan0 logging level 'info'
```

---

## Example: Full Site Configuration (Bridge + NAT + DHCP + RA + Firewall)

This is a complete worked example that turns a fresh VyOS unit into a
cellular-uplinked LAN router:

- `eth0` + `eth1` bridged into `br0` (LAN segment)
- IPv4 `192.168.10.0/24` with DHCP server on the bridge
- IPv6 ULA `fd00:6c61:6e30::/64` with SLAAC + RDNSS on the bridge
- `wwan0` as the WAN uplink, with IPv4 masquerade NAT
- Default-drop firewall on both `input` and `forward` chains for IPv4/IPv6
- SSH, HTTPS/API, and DNS forwarder bound to LAN addresses only
- Sensible conntrack sizing for a NAT router

> **Paste from the console (`ttyS0`/`ttyS3`), not over WWAN.** The
> `service ssh listen-address` and `service https listen-address` lines
> will detach those daemons from `wwan0` at commit time. If you also
> want HTTPS reachable on the cellular side, add
> `set interfaces wwan wwan0 ipv6 management-address` — that gives you a
> stable `<carrier-prefix>::1/128` on `wwan0` with its own auto-443
> firewall chain.

```bash
# ===========================================================================
# LAN bridge — eth0 + eth1 on br0
# ===========================================================================
set interfaces bridge br0 description 'LAN / management'
set interfaces bridge br0 address '192.168.10.1/24'
set interfaces bridge br0 address 'fd00:6c61:6e30::1/64'
set interfaces bridge br0 stp
set interfaces bridge br0 member interface eth0
set interfaces bridge br0 member interface eth1

# ===========================================================================
# WWAN uplink
# ===========================================================================
set interfaces wwan wwan0 description 'LTE uplink'
# Uncomment if you know the APN; otherwise APN discovery handles it:
# set interfaces wwan wwan0 sim slot 1 apn 'your.carrier.apn'

# ===========================================================================
# IPv4 NAT — masquerade LAN out wwan0
# ===========================================================================
set nat source rule 100 description 'Masquerade LAN to WWAN'
set nat source rule 100 outbound-interface name 'wwan0'
set nat source rule 100 source address '192.168.10.0/24'
set nat source rule 100 translation address 'masquerade'

# ===========================================================================
# DHCPv4 server on the bridge
# ===========================================================================
set service dhcp-server shared-network-name LAN authoritative
set service dhcp-server shared-network-name LAN subnet 192.168.10.0/24 subnet-id '1'
set service dhcp-server shared-network-name LAN subnet 192.168.10.0/24 option default-router '192.168.10.1'
set service dhcp-server shared-network-name LAN subnet 192.168.10.0/24 option name-server '192.168.10.1'
set service dhcp-server shared-network-name LAN subnet 192.168.10.0/24 option domain-name 'lan.local'
set service dhcp-server shared-network-name LAN subnet 192.168.10.0/24 lease '86400'
set service dhcp-server shared-network-name LAN subnet 192.168.10.0/24 range LAN start '192.168.10.100'
set service dhcp-server shared-network-name LAN subnet 192.168.10.0/24 range LAN stop '192.168.10.200'

# ===========================================================================
# IPv6 Router Advertisements on the bridge (SLAAC + RDNSS for the ULA)
# ===========================================================================
set service router-advert interface br0 default-lifetime '1800'
set service router-advert interface br0 name-server 'fd00:6c61:6e30::1'
set service router-advert interface br0 prefix fd00:6c61:6e30::/64 autonomous-flag 'true'
set service router-advert interface br0 prefix fd00:6c61:6e30::/64 on-link-flag 'true'
set service router-advert interface br0 prefix fd00:6c61:6e30::/64 valid-lifetime '2592000'
set service router-advert interface br0 prefix fd00:6c61:6e30::/64 preferred-lifetime '604800'

# ===========================================================================
# DNS forwarder — listens on LAN only, serves LAN only.  Forwards to the
# carrier's DNS servers: the FSM registers them per bearer under
# dhcp-wwan0 / dhcpv6-wwan0 (and for the router itself in resolv.conf), so
# this works on private APNs that only allow the carrier's resolvers.
# ===========================================================================
set service dns forwarding dhcp 'wwan0'
set service dns forwarding cache-size '10000'
set service dns forwarding listen-address '192.168.10.1'
set service dns forwarding listen-address 'fd00:6c61:6e30::1'
set service dns forwarding allow-from '192.168.10.0/24'
set service dns forwarding allow-from 'fd00:6c61:6e30::/64'

# ===========================================================================
# SSH — bind to LAN only
# ===========================================================================
set service ssh port '22'
set service ssh listen-address '192.168.10.1'
set service ssh listen-address 'fd00:6c61:6e30::1'

# ===========================================================================
# HTTPS / API — bind to LAN only
# ===========================================================================
set service https listen-address '192.168.10.1'
set service https listen-address 'fd00:6c61:6e30::1'

# ===========================================================================
# Firewall — global state policy
# ===========================================================================
set firewall global-options state-policy established action 'accept'
set firewall global-options state-policy related action 'accept'
set firewall global-options state-policy invalid action 'drop'

# ===========================================================================
# Firewall — IPv4 input (to the router itself)
# ===========================================================================
set firewall ipv4 input filter default-action 'drop'

set firewall ipv4 input filter rule 10 action 'accept'
set firewall ipv4 input filter rule 10 inbound-interface name 'lo'

set firewall ipv4 input filter rule 20 action 'accept'
set firewall ipv4 input filter rule 20 inbound-interface name 'br0'

set firewall ipv4 input filter rule 30 action 'accept'
set firewall ipv4 input filter rule 30 protocol 'icmp'
set firewall ipv4 input filter rule 30 icmp type-name 'echo-request'
set firewall ipv4 input filter rule 30 limit rate '5/second'

set firewall ipv4 input filter rule 100 action 'drop'
set firewall ipv4 input filter rule 100 inbound-interface name 'wwan0'
set firewall ipv4 input filter rule 100 log

# ===========================================================================
# Firewall — IPv4 forward (transit)
# ===========================================================================
set firewall ipv4 forward filter default-action 'drop'

set firewall ipv4 forward filter rule 10 action 'accept'
set firewall ipv4 forward filter rule 10 inbound-interface name 'br0'
set firewall ipv4 forward filter rule 10 outbound-interface name 'wwan0'

# ===========================================================================
# Firewall — IPv6 input
# ===========================================================================
set firewall ipv6 input filter default-action 'drop'

set firewall ipv6 input filter rule 10 action 'accept'
set firewall ipv6 input filter rule 10 inbound-interface name 'lo'

set firewall ipv6 input filter rule 20 action 'accept'
set firewall ipv6 input filter rule 20 inbound-interface name 'br0'

set firewall ipv6 input filter rule 30 action 'accept'
set firewall ipv6 input filter rule 30 protocol 'ipv6-icmp'

set firewall ipv6 input filter rule 40 action 'accept'
set firewall ipv6 input filter rule 40 inbound-interface name 'wwan0'
set firewall ipv6 input filter rule 40 protocol 'udp'
set firewall ipv6 input filter rule 40 destination port '546'

set firewall ipv6 input filter rule 100 action 'drop'
set firewall ipv6 input filter rule 100 inbound-interface name 'wwan0'
set firewall ipv6 input filter rule 100 log

# ===========================================================================
# Firewall — IPv6 forward
# ===========================================================================
set firewall ipv6 forward filter default-action 'drop'

set firewall ipv6 forward filter rule 10 action 'accept'
set firewall ipv6 forward filter rule 10 inbound-interface name 'br0'
set firewall ipv6 forward filter rule 10 outbound-interface name 'wwan0'

set firewall ipv6 forward filter rule 20 action 'accept'
set firewall ipv6 forward filter rule 20 protocol 'ipv6-icmp'

# ===========================================================================
# System odds and ends
# ===========================================================================
set system time-zone 'America/Toronto'                    # adjust as needed
set system conntrack hash-size '32768'
set system conntrack table-size '262144'
```

Then commit and save:

```bash
compare
commit
save
```

### Notes

1. After commit, SSH / HTTPS will only answer on `192.168.10.1` and
   `fd00:6c61:6e30::1`. Use the console or the LAN side.
2. To expose HTTPS on cellular at a stable IPv6, add
   `set interfaces wwan wwan0 ipv6 management-address` — that creates
   `<carrier-prefix>::1/128` on `wwan0` with an FSM-owned firewall
   chain that auto-permits TCP 443, ICMPv6, and ESTABLISHED/RELATED.
3. If your carrier needs an explicit APN, uncomment the `sim slot 1 apn`
   line under the WWAN section.
4. DHCPv6 server on LAN is deliberately omitted — RA + SLAAC + RDNSS is
   enough for almost every modern client. Add `service dhcp-server-v6`
   only if you have older Windows clients that ignore RDNSS.

---

## Optional: Performance & Robustness Extras

These are things commonly omitted from a basic site config but worth adding
on a production WWAN-uplinked router. None are strictly required — they're
quality-of-life and resilience tweaks.

```bash
# ===========================================================================
# Performance / throughput tuning
# ===========================================================================
# Profiles the kernel for throughput (vs. latency). Sensible for a NAT router.
set system option performance 'throughput'

# Reboot automatically on kernel panic (60 s grace).
set system option reboot-on-panic

# BBR congestion control + fq qdisc — better behaviour over lossy LTE/5G.
set system sysctl parameter net.ipv4.tcp_congestion_control value 'bbr'
set system sysctl parameter net.core.default_qdisc value 'fq'

# ===========================================================================
# Larger ARP / NDP tables (only if you expect >256 LAN clients)
# ===========================================================================
# set system sysctl parameter net.ipv4.neigh.default.gc_thresh3 value '4096'
# set system sysctl parameter net.ipv6.neigh.default.gc_thresh3 value '4096'

# ===========================================================================
# LLDP — handy for switch/AP discovery on the LAN
# ===========================================================================
set service lldp interface br0
set service lldp legacy-protocols cdp

# ===========================================================================
# WAN-side hardening recap (also documented under "IPv4/IPv6 Options")
# ===========================================================================
# Drop packets arriving on wwan0 whose source address isn't routable back
# out wwan0 — kills spoofed/martian traffic at the WAN edge.
set interfaces wwan wwan0 ip source-validation 'strict'
set interfaces wwan wwan0 ipv6 source-validation 'strict'

# Clamp TCP MSS to path MTU on the WAN — prevents PMTUD blackholes behind
# carriers that drop ICMP "frag needed" / "packet too big".
set interfaces wwan wwan0 ip adjust-mss 'clamp-mss-to-pmtu'
set interfaces wwan wwan0 ipv6 adjust-mss 'clamp-mss-to-pmtu'

# ===========================================================================
# Dynamic DNS (optional — uncomment and fill in if you publish a hostname)
# ===========================================================================
# set service dns dynamic name-server cloudflare address 'wwan0'
# set service dns dynamic name-server cloudflare protocol 'cloudflare'
# set service dns dynamic name-server cloudflare host-name 'router.example.com'
# set service dns dynamic name-server cloudflare zone 'example.com'
# set service dns dynamic name-server cloudflare key '/config/auth/cloudflare.key'
```

> The `ip source-validation` and `adjust-mss` lines duplicate examples shown
> earlier under "IPv4 Options" / "IPv6 Options" — they're repeated here so
> the full-site recipe is self-contained.
