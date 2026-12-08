# igOS RadSec (RADIUS over TLS) design

Status: **design, not implemented** (2026-12-08). The FIPS-specific analysis
this builds on is in [igos-fips-140-3-design.md](igos-fips-140-3-design.md)
§4.1 "RadSec feasibility" and §8.8.

## 1. Goal

Let every igOS RADIUS consumer reach its RADIUS servers over **RadSec**
(RFC 6614: RADIUS over TLS, TCP 2083), with one design for both builds:

- **Non-FIPS:** RadSec is an option per server, next to classic UDP RADIUS.
  It protects RADIUS across untrusted networks (cellular, Internet, a cloud
  RADIUS service) without IPsec.
- **FIPS:** RadSec is the only way RADIUS is allowed. Classic UDP RADIUS stays
  rejected because its protection is MD5.

TACACS+ is out of scope: it has no TLS form in use.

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

## 3. Architecture: one local `radsecproxy`

```
pam_radius_auth ─┐                        TLS 1.2/1.3, mutual certificates
hostapd ─────────┤  UDP, 127.0.0.1    ┌──────────────┐   TCP 2083   ┌───────────────┐
charon ──────────┼──────────────────▶ │ radsecproxy  │ ───────────▶ │ RADIUS server │
accel-ppp ───────┘  per-consumer port │ (one daemon) │              │ (RadSec)      │
                    and secret        └──────────────┘              └───────────────┘
```

- Each consumer keeps speaking plain RADIUS, but only to `127.0.0.1`, on its
  own listener port with its own generated shared secret.
- `radsecproxy` forwards each listener to the server group the consumer
  names, over TLS.
- **Why a proxy, not native RadSec in each client:** none of the clients
  supports it in our builds (hostapd 2.11's "preliminary RADIUS/TLS" is not
  in our binary). One proxy means one TLS stack, one certificate setup, one
  place to enforce FIPS, and no patches for the non-FIPS build.
- **Package:** `radsecproxy` from Debian (1.9.2 in bookworm), added to
  vyos-1x `Depends`. No vyos-build package work.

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
- `verify()` refuses a consumer that has both `server` and `radsec-server`.
  Failover across transports would be confusing and, under FIPS, unsafe.
- Several `radsec-server` entries give failover in order. `radsecproxy`
  detects dead servers with Status-Server (RFC 5997) when the server supports
  it.
- Accounting goes the same way as authentication, to the same servers.

### 4.3 Generated files

- `/run/radsecproxy/radsecproxy.conf`: one `client` block per consumer
  listener on loopback; one `server` block per RadSec server; one `realm`
  per consumer routing to its servers.
- Local secrets are random, generated at commit, kept in `/run` (mode 0600),
  and never shown in the config.
- `radsecproxy` runs as its own user and is restarted when its config changes.
  Listeners bind to `127.0.0.1` only.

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

- **Enforcement in `verify()`:** under FIPS a consumer's RADIUS is accepted
  only if it uses `radsec-server` and no `server`. The existing
  `fips_reject_radius` checks become "reject unless RadSec". PPP servers,
  OpenConnect and TACACS+ stay rejected.
- **EAP:** for WPA-Enterprise and IPsec EAP-RADIUS the RADIUS server chooses
  the EAP method, and the router can't enforce it. The Security Policy must
  require TLS-based EAP (EAP-TLS, PEAP, EAP-TTLS).

## 6. Operations

- `show radsec` (op mode): each RadSec server with connection state, TLS
  version, certificate expiry and last error.
- Log TLS failures with the reason (certificate not trusted, name mismatch,
  expired, connection refused). These are the usual deployment problems.
- An alert when a RadSec server's certificate, or this router's client
  certificate, is close to expiry fits the alerting design.

## 7. Phasing

| Phase | Scope | Non-FIPS | FIPS |
|---|---|---|---|
| 1 | `radsecproxy` + `system radsec` + `system login` | works | works after the lab ruling |
| 2 | WPA-Enterprise, IPoE | works | after the hostapd / accel-ppp MD5 patch |
| 3 | IPsec EAP-RADIUS | works | after the strongSwan plugin change, with plugin order verified |
| 4 | PPPoE / L2TP / SSTP | works | stays rejected |

## 8. Testing

- Lab RADIUS server: FreeRADIUS with its RadSec (`tls`) listener in a
  container, with its own CA and client certificates.
- Per phase: authentication accept/reject, accounting, failover between two
  servers, wrong CA, wrong server name, expired certificate, server down.
- FIPS unit: confirm `openssl dgst -md5` fails, the TLS session uses an
  approved suite, and `verify()` rejects classic `server` entries.

## 9. Open decisions

1. **Lab ruling** on MD5 inside RadSec and on loopback (FIPS only).
2. **Customer servers:** FreeRADIUS and Aruba ClearPass speak RadSec.
   Microsoft NPS is believed not to; customers would need a RadSec proxy in
   front of it.
3. **Dynamic authorization (CoA / Disconnect, RFC 5176):** used by IPoE and
   PPP. Confirm what `radsecproxy` 1.9.2 supports before Phase 2.
4. **RADIUS/1.1 (RFC 9765, experimental):** RadSec without MD5. The clean
   long-term answer for FIPS; check `radsecproxy` and server support.
5. **Private key in the TPM:** whether the client certificate's key may live
   in the TPM (tpm2-openssl provider) instead of a file.
6. **`radsecproxy` version:** bookworm's 1.9.2 versus a newer backport, if
   item 3 or 4 needs it.
