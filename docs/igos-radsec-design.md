# igOS RadSec (RADIUS over TLS) design

Status: **phase 1 implemented** (2026-12-09): `system radsec` and
`system login radius radsec-server`, non-FIPS; verified on 10.10.50.165
(§11). Phases 2-4 not started. Design decisions of 2026-12-08 folded in. The FIPS-specific analysis this builds on is in
[igos-fips-140-3-design.md](igos-fips-140-3-design.md) §4.1 "RadSec
feasibility" and §8.8.

## 1. Goal

Let every igOS RADIUS consumer reach its RADIUS servers over **RadSec**
(RFC 6614: RADIUS over TLS, TCP 2083), with one design for both builds:

- **Non-FIPS:** RadSec is an option per server, next to classic UDP RADIUS.
  It protects RADIUS across untrusted networks (cellular, Internet, a cloud
  RADIUS service) without IPsec.
- **FIPS:** RadSec is the only way RADIUS is allowed. Classic UDP RADIUS stays
  rejected because its protection is MD5.
- **Long term: RADIUS/1.1** (RFC 9765), RadSec without MD5. It is never
  forced: customers' servers speak RadSec today, so it is a per-server
  setting that falls back to RadSec (§4.4, §10).
- **Full feature set**, including server-initiated CoA / Disconnect (§4.5).

TACACS+ is out of scope: it has no TLS form in use.

### Decisions (2026-12-08)

1. RADIUS/1.1 is the long-term target, offered per server, never required by
   default.
2. Transport stays configurable per server: classic UDP or RadSec (non-FIPS);
   some customers have RadSec servers, others don't.
3. The client key may optionally live in the TPM, through the PKI / TPM key
   management restructure, not as a RadSec-specific mechanism (§4.6).
4. `radsecproxy` 1.11.5 rebuilt for bookworm, not bookworm's 1.9.2 (§3.1).
5. CoA / Disconnect are fully supported. Over cellular, RADIUS runs inside a
   VPN, so the server can reach the router and no reverse CoA is needed
   (§4.5).

## 2. Consumers today

All are classic UDP RADIUS; none speaks RadSec natively.

| Consumer | CLI | RADIUS client | Under FIPS today |
|---|---|---|---|
| Admin login | `system login radius` | `pam_radius_auth` | rejected |
| WPA-Enterprise | `interfaces wireless … security wpa radius` | hostapd | rejected |
| IPsec remote access | `vpn ipsec remote-access radius` (`eap-radius`) | strongSwan charon | rejected |
| IPoE subscribers | `service ipoe-server authentication radius` | accel-ppp | rejected |
| PPPoE / L2TP / SSTP / PPTP | `… authentication radius` | accel-ppp | whole feature rejected (no approved PPP auth) |
| OpenConnect | `vpn openconnect authentication radius` | ocserv (radcli, GnuTLS) | rejected |

## 3. Architecture: a local `radsecproxy` per consumer

```
pam_radius_auth ── UDP 127.0.0.1:18120 ──▶ radsecproxy (login)     ─┐  TLS 1.2/1.3,
hostapd ────────── UDP 127.0.0.1:<port> ─▶ radsecproxy (wireless)  ─┤  mutual certificates,
charon ─────────── UDP 127.0.0.1:<port> ─▶ radsecproxy (ipsec)     ─┼─ TCP 2083 ─▶ RADIUS server(s)
accel-ppp ──────── UDP 127.0.0.1:<port> ─▶ radsecproxy (ipoe)      ─┘              (RadSec)
                   (phase 1: login only)
```

- Each consumer keeps speaking plain RADIUS, but only to `127.0.0.1`, on its
  own port, with a generated shared secret.
- **One `radsecproxy` instance per consumer** (systemd
  `vyos-radsecproxy@<consumer>`), not one shared daemon as first planned:
  `radsecproxy` identifies clients only by source address and routes only by
  user name (realm), so with every consumer on 127.0.0.1 a single daemon
  could not send each consumer to its own servers. An instance is a few MB
  of memory.
- Each instance forwards to the RadSec servers its consumer lists, in order
  (fail-over).
- **Instance hardening:** `DynamicUser=yes` (the package's `radsecproxy`
  user isn't created in our image, and isn't needed), no capabilities,
  read-only system. The config (which holds the local secret), certificates
  and key stay root-only in `/run/radsecproxy/<consumer>/` and reach the
  service as systemd credentials (`LoadCredential`), readable only by its
  dynamic user.
- **Restart:** server names are resolved when the instance starts and it
  exits if that fails; the unit restarts every 10 s without limit, so a unit
  that boots before DNS or the WAN is up recovers on its own.
- **Why a proxy, not native RadSec in each client:** none of the clients
  supports it in our builds (hostapd 2.11's "preliminary RADIUS/TLS" is not
  in our binary). One proxy means one TLS stack, one certificate setup, one
  place to enforce FIPS, and no patches for the non-FIPS build.
- **Package:** `radsecproxy` 1.11.5 rebuilt for bookworm in vyos-build
  (§3.1), added to vyos-1x `Depends`.

### 3.1 Why not bookworm's `radsecproxy` 1.9.2

1.9.2 (January 2023) is safe (Debian patched CVE-2026-104201 in
`1.9.2-2+deb12u1`) but lacks what this design uses:

| Missing in 1.9.2 | Added in | Needed for |
|---|---|---|
| `ServerName`: check the server certificate against a configured name | 1.10.0 | `server-name` (§4.1) |
| SNI on outgoing TLS | 1.10.0 | cloud / multi-tenant RADIUS services |
| Reload certificates on SIGHUP; re-check live connections | 1.11.0 | certificate renewal without dropping logins |
| `RequireMessageAuthenticator` | 1.11.0 | Blast-RADIUS (CVE-2024-3596) protection |
| Fixes for crashes under high load | 1.11.0 | stability |
| Message-Authenticator checking fixes, including CoA / Disconnect | 1.11.2–1.11.4 | correctness (§4.5) |

`bookworm-backports` has 1.11.2; Debian's 1.11.5 (forky/sid) rebuilt for
bookworm in vyos-build, as was done for OpenSSL, gets the latest fixes.

## 4. Configuration

### 4.1 RadSec servers (shared)

```
set system radsec server <name> address <ipv4|ipv6|fqdn>
set system radsec server <name> port <1-65535>             # default 2083
set system radsec server <name> ca-certificate <pki ca>    # trust anchor for the server
set system radsec server <name> certificate <pki cert>     # this router's client certificate
set system radsec server <name> server-name <name>         # expected name in the server certificate (default: address)
set system radsec server <name> disable
set system radsec source-address <ip>
set system radsec vrf <vrf>
```

- Certificates come from `pki`, like OpenVPN and the HTTPS server.
- The server's certificate is always verified against `ca-certificate` and
  `server-name`. There is no "skip verification" option.
- DTLS (RFC 7360) is left out at first; TLS is what servers support widely.
- Blast-RADIUS (CVE-2024-3596) doesn't apply on the TLS hop, since TLS
  authenticates every reply; `radsecproxy` ignores `RequireMessageAuthenticator`
  for TLS servers, so it isn't set.
- **As implemented (phase 1):**

  ```
  set system radsec server <name> address <ipv4|ipv6|fqdn>
  set system radsec server <name> port <1-65535>          # default 2083
  set system radsec server <name> ca-certificate <pki ca>
  set system radsec server <name> certificate <pki certificate>
  set system radsec server <name> server-name <name>      # default: address
  set system radsec server <name> disable
  set system radsec source-address <ipv4|ipv6>
  set system radsec timeout <1-50>                        # default 5
  ```

  - `timeout`: how long a consumer waits for an answer from its local proxy
    (failover between RadSec servers happens within it). Also how long a
    local login waits before falling back to local accounts when every
    RadSec server is down (`security-mode optional`).
  - `vrf` is **not** implemented yet: `radsecproxy` can't bind to a VRF
    itself, and `ip vrf exec` doesn't work for the unprivileged dynamic user.
    Open item.
  - SNI is sent for servers given by name; `StatusServer auto` detects
    whether the server answers Status-Server.

### 4.2 Consumers

Each consumer's existing `radius` node gains a list of RadSec servers:

```
set system login radius radsec-server <name>                    # one or more, in order
set interfaces wireless wlan0 security wpa radius radsec-server <name>
set vpn ipsec remote-access radius radsec-server <name>
set service ipoe-server authentication radius radsec-server <name>
```

- When a consumer has `radsec-server` entries, its conf-mode script points it
  at its local listener (`127.0.0.1:<port>`, generated secret) instead of
  `server <ip> key …`.
- `system login radius`: `source-address` and `vrf` are refused with
  `radsec-server` (they'd apply to the loopback hop); use
  `system radsec source-address`.
- `verify()` refuses a consumer that has both `server` and `radsec-server`.
  Failover across transports would be confusing and, under FIPS, unsafe.
- Several `radsec-server` entries give failover in order. `radsecproxy`
  detects dead servers with Status-Server (RFC 5997) when the server supports
  it.
- Accounting goes the same way as authentication, to the same servers.

### 4.3 Generated files

- `/run/radsecproxy/<consumer>/radsecproxy.conf`: `ListenUDP` on
  `127.0.0.1:<port>` and `<port>+1` (pam_radius_auth sends accounting to the
  next port), one `client` (127.0.0.1, local secret), one `tls` and `server`
  block per enabled RadSec server, and `realm *` listing the servers in order
  for authentication and accounting.
- `/run/radsecproxy/<consumer>/{ca,cert,key}-<server>.pem`: CA chain, client
  certificate chain and key from `pki` (0600, directory 0700).
- `/run/radsecproxy/<consumer>.secret`: local secret, random, created on
  first use (so new after every boot), never in the config.
- Ports: `login` 18120/18121 (`vyos.radsec.LOCAL_PORTS`).
- Code: `python/vyos/radsec.py` (shared), `src/conf_mode/system_radsec.py`
  (server checks; re-runs consumers), each consumer's conf script (renders
  and starts its own instance), `data/templates/radsecproxy/radsecproxy.conf.j2`,
  `src/systemd/vyos-radsecproxy@.service`.
- Dependencies: `pki` → `system radsec` → consumers, so a certificate
  renewal or server change restarts the affected instances. pki refuses to
  delete a CA or certificate a RadSec server uses; `system radsec` refuses to
  delete a server a consumer uses.

### 4.4 RADIUS/1.1 (future)

```
set system radsec server <name> radius-1-1 <off|prefer|require>   # default off until supported
```

- RADIUS/1.1 is negotiated in the TLS handshake (ALPN). `prefer` falls back
  to RadSec with a server that doesn't offer it; `require` fails the
  connection instead.
- Only the proxy changes: consumers keep talking classic RADIUS on loopback.
- Blocked on implementations (§10). The setting is added when a usable proxy
  supports it.
- Under FIPS, `require` removes MD5 from the network side entirely, which
  narrows the lab ruling (§5) to the loopback hop.

### 4.5 Dynamic authorization (CoA / Disconnect, RFC 5176)

Normally the router asks and the server answers. CoA and Disconnect go the
other way: the server, on its own, tells the router to end a session or
change it (bandwidth, VLAN). accel-ppp (IPoE / PPPoE) and hostapd
(WPA-Enterprise clients) act on them; admin login does not.

Over RadSec the server must deliver these over TLS too, either by opening
its own TLS connection to the router, or by sending them back down the
connection the router opened ("reverse CoA"). Over cellular, RADIUS runs
inside a VPN, so the server can reach the router: the first way works
everywhere we deploy, and `radsecproxy` supports it.

```
set system radsec server <name> dynamic-authorization
set system radsec dynamic-authorization listen-address <ip>    # on the VPN
set system radsec dynamic-authorization port <1-65535>         # default 2083
```

- **Optional, off by default.** Without `dynamic-authorization` the router
  opens no listening port for RadSec at all (outbound connections only);
  that server simply cannot send CoA / Disconnect. It is set per server, so
  one server can use it while another doesn't.
- With it, `radsecproxy` also accepts TLS from that server, verified with the same
  `ca-certificate` and `server-name`, and passes each CoA / Disconnect to
  the local listener of the consumer it belongs to (accel-ppp, hostapd).
- Listens only on `listen-address` (the VPN side) or in the configured VRF;
  the firewall opens the port to configured RadSec servers only. It is never
  reachable on the cellular side.
- Server side: the customer's server lists each router's VPN address and
  certificate as a RADIUS client, the usual per-NAS setup for CoA.
- Reverse CoA (server to router over the router's own connection) is not
  needed for this; `radsecproxy` doesn't support it. It would only matter
  for routers reachable without a VPN.

### 4.6 Client key in the TPM (optional)

- The client certificate is always a `pki certificate`. Whether its key is a
  file or held by the TPM is a property of the PKI entry, not of RadSec.
- `radsecproxy` loads its key through OpenSSL; with the tpm2-openssl
  provider loaded for it, a TPM key (`TSS2 PRIVATE KEY` file) works without
  proxy changes.
- Depends on the TPM / PKI key management restructure
  ([igos-tpm-pki-integration-design.md](igos-tpm-pki-integration-design.md)),
  so that TPM-held and file keys are managed the same way. RadSec gets TPM
  keys from that work with no RadSec change.
- FIPS: the TPM provider is outside the validated module. A TPM-held RadSec
  key under FIPS needs its own answer (open decision §10).

## 5. FIPS

The non-FIPS design above is unchanged; FIPS only adds rules.

- **TLS:** `radsecproxy` uses the system OpenSSL, so under FIPS it gets the
  validated module and only approved TLS versions and suites (`openssl.cnf`).
  Certificate keys must be FIPS-acceptable (RSA ≥ 2048, ECDSA P-256/P-384).
- **MD5 inside RadSec:** RADIUS still uses MD5 inside the tunnel and on the
  loopback hop. Treating that as a non-security function needs a **lab
  ruling**, recorded in the Security Policy. Until then the FIPS side cannot
  ship.
- **MD5 availability:** under FIPS, OpenSSL cannot compute MD5. That only
  matters for clients that get MD5 from OpenSSL. In the non-FIPS build all of
  them work as-is.

  | Client | FIPS build |
  |---|---|
  | `pam_radius_auth`, `radsecproxy` | work (own MD5 / nettle) |
  | hostapd, accel-ppp | need a patch: MD5 from a private OpenSSL library context with the `default` provider |
  | strongSwan EAP-RADIUS | needs its `md5` and `hmac` plugins loaded, with HMAC-SHA2 still served by the FIPS `openssl` plugin |
  | ocserv | stays rejected (GnuTLS, outside the boundary) |

- **Phase 1 decision:** until the lab ruling, FIPS still rejects all RADIUS
  login, including `radsec-server` (`fips.reject_feature('RADIUS (system
  login)')`). The rules below apply once the ruling is in.
- **Enforcement in `verify()`:** under FIPS a consumer's RADIUS is accepted
  only if it uses `radsec-server` and no `server`. The existing
  `fips_reject_radius` checks become "reject unless RadSec". PPP servers,
  OpenConnect and TACACS+ stay rejected.
- **EAP:** for WPA-Enterprise and IPsec EAP-RADIUS the RADIUS server chooses
  the EAP method, and the router can't enforce it. The Security Policy must
  require TLS-based EAP (EAP-TLS, PEAP, EAP-TTLS).

## 6. Operations

- **Today:** `journalctl -u vyos-radsecproxy@login` (or `show log` of the
  unit) shows connections, TLS version and cipher, and failures with the
  reason, e.g. `certificate name check failed`, `certificate verify
  failed`, `connection to server lab lost`.
- `show radsec` (op mode, not built yet): each RadSec server with connection
  state, TLS version, certificate expiry and last error.
- Log TLS failures with the reason (certificate not trusted, name mismatch,
  expired, connection refused). These are the usual deployment problems.
- An alert when a RadSec server's certificate, or this router's client
  certificate, is close to expiry fits the alerting design.

## 7. Phasing

| Phase | Scope | Non-FIPS | FIPS |
|---|---|---|---|
| 1 | `radsecproxy` + `system radsec` + `system login` | **done** (2026-12-09) | after the lab ruling |
| 2 | WPA-Enterprise, IPoE, CoA / Disconnect (§4.5) | works | after the hostapd / accel-ppp MD5 patch |
| 3 | IPsec EAP-RADIUS | works | after the strongSwan plugin change, with plugin order verified |
| 4 | PPPoE / L2TP / SSTP | works | stays rejected |
| later | TPM-held client key (§4.6) | after the TPM / PKI restructure | open decision |
| later | RADIUS/1.1 (§4.4) | when a proxy supports it | removes MD5 from the network side |

## 8. Testing

- Lab RADIUS server: FreeRADIUS with its RadSec (`tls`) listener in a
  container, with its own CA and client certificates.
- Per phase: authentication accept/reject, accounting, failover between two
  servers, wrong CA, wrong server name, expired certificate, server down,
  certificate renewal (SIGHUP reload) without dropping logins.
- Phase 2: CoA and Disconnect from the server over the VPN to accel-ppp and
  hostapd; the dynamic-authorization port is not reachable outside the VPN.
- FIPS unit: confirm `openssl dgst -md5` fails, the TLS session uses an
  approved suite, and `verify()` rejects classic `server` entries.

## 9. Open decisions

1. **Lab ruling** on MD5 inside RadSec and on loopback (FIPS only).
2. **Customer servers:** FreeRADIUS and Aruba ClearPass speak RadSec; Cisco
   ISE supports RADIUS over DTLS. Microsoft NPS is believed to support
   neither; customers would need a RadSec proxy in front of it.
3. **TPM-held key under FIPS** (§4.6).
4. **RADIUS/1.1 implementation** (§10): add it to `radsecproxy` ourselves
   and contribute it, or wait. Only once a customer or the lab asks.

## 10. RADIUS/1.1 status (2026-12-08)

| Item | State |
|---|---|
| RFC 9765 (RADIUS/1.1) | Experimental, April 2025 |
| RadSec itself (RFC 6614 / 7360) | Experimental; `draft-ietf-radext-radiusdtls-bis` (rev 18) moving it to the standards track, not yet published |
| `draft-ietf-radext-deprecating-radius` (rev 10) | Deprecates classic RADIUS's weak practices (MD5-only protection, UDP across untrusted networks) |
| FreeRADIUS 3.2.x | Since 3.2.3, behind `--with-radiusv11`, off by default, "for testing interoperability". The switch had a typo that left it out of every build until the fix of 2026-10-02 (PR #5956). Standard packages don't enable it |
| `radsecproxy` | Not supported; feature request open since March 2023; 1.11.5 (Nov 2026) lacks it |
| hostapd, radcli, pam_radius_auth, accel-ppp, strongSwan | Not supported |
| Commercial servers | No confirmed support found |

The only usable route today would be a FreeRADIUS built with the option as
the local proxy, much heavier than `radsecproxy`, little-run code, and only
useful against another FreeRADIUS. RadSec now and RADIUS/1.1 later is the
plan; the proxy design means only the proxy changes.

## 11. Phase 1 verification (2026-12-09)

On 10.10.50.165 (image 999.202612081944 with `radsecproxy` 1.11.5, phase 1
hand-deployed), against FreeRADIUS 3.2.11 with a RadSec (`tls`) listener and
its own lab CA, reached through an SSH reverse tunnel:

| Test | Result |
|---|---|
| SSH login as a RADIUS-only user | accepted; TLS 1.3 to the server; accounting start/stop delivered over TLS |
| Wrong password | rejected |
| `server-name` not in the server certificate | refused: `certificate name check failed` |
| Server certificate from an untrusted CA | refused: `certificate verify failed` |
| Router certificate from a CA the server doesn't trust | server refuses (`unknown CA`) |
| Two servers, first unreachable | login through the second in 2-4 s |
| Every RadSec server down | RADIUS login fails; local `igos` login still works after the timeout (9 s with the 5 s default) |
| Router certificate renewed in `pki` | proxy restarted with the new certificate, logins continue |
| Change only `system radsec` | login instance re-rendered and restarted |
| Commit checks | refused: `server` and `radsec-server` together; `vrf` with `radsec-server`; unknown or in-use server; missing certificate; IP-version mismatch with `source-address`; deleting a pki CA in use |
| Remove everything | instance stopped, `/run/radsecproxy` emptied, RADIUS removed from PAM |

- Post-quantum: `radsecproxy` uses the system OpenSSL defaults, so it offers
  `X25519MLKEM768` first and follows `system openssl tls-groups`. The lab
  FreeRADIUS 3.2 listener refused the hybrid group (it sets its own group
  list), so the link was classic: hybrid needs a server that accepts it.
- Tests: `src/tests/test_radsec.py` (unit), smoketest
  `test_system_radsec.py` (passes on the unit).
- Open for phase 1: `vrf`; `show radsec`; FIPS (lab ruling). vyos-1x now
  `Depends` on `radsecproxy (>= 1.11)`; customers get phase 1 with the next
  image build.
