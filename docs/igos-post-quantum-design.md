# igOS post-quantum cryptography

Status tracker (started 2026-12-08). Records, per feature, what igOS offers
against "record now, decrypt later" quantum attacks, what is planned, and how
each item was verified.

Scope: **key exchange** first (it protects recorded traffic). Post-quantum
**signatures** (who is who) matter only once a quantum computer can
impersonate during a live connection, and clients largely can't use them yet.

## Claim

> igOS supports hybrid post-quantum key exchange (ML-KEM, NIST FIPS 203) for
> SSH, HTTPS/TLS and IPsec IKEv2, protecting traffic against "harvest now,
> decrypt later" attacks. Post-quantum-only operation can be enforced per
> service. Not available in FIPS mode.

- Covers **key exchange** (confidentiality of recorded traffic). It does not
  cover **signatures** (certificates, host keys, firmware signing), so don't
  say "quantum-safe" or "quantum-proof" without qualification.
- The protection applies only when the other end also supports it, unless
  post-quantum-only is enforced (then non-supporting peers are refused).
- Applies to images that include vyos-1x `744389b22` (TLS groups) and
  `93fb0a2dc` (IPsec); SSH since `7997a3eae`.

### Where the claim does not hold

**Exposed** means traffic recorded today could be decrypted later by a
quantum computer. **Not post-quantum** means a future quantum attacker could
impersonate or forge (a live attack), but recorded traffic is not at risk.

| # | Area | Exposure | Why | Mitigation / plan |
|---|---|---|---|---|
| 1 | **FIPS mode** | **Exposed**: every service | The validated module (OpenSSL FIPS provider 3.1.2) has no ML-KEM, so all post-quantum algorithms are refused | Wait for a validated OpenSSL 3.5 module (§4) |
| 2 | Images without these changes | **Exposed**: TLS can't be forced, no IPsec hybrid | Feature not in the build | Ship a build with the commits above |
| 3 | SSH with older clients | **Exposed** unless post-quantum-only is forced | Falls back to classic for OpenSSH < 8.5 and clients without ML-KEM or sntrup761 (e.g. older PuTTY) | `service ssh key-exchange` with only the post-quantum methods (§2.1); old clients are then refused |
| 4 | HTTPS GUI/API with older browsers | **Exposed** unless forced | Classic for browsers without `X25519MLKEM768` (before Chrome/Edge 131, Firefox 132, Safari 26) | `service https tls-groups X25519MLKEM768` (§2.3) |
| 5 | Outbound TLS to servers without ML-KEM | **Exposed** | The server decides: e.g. `download.perle.com` (TLS 1.2 only, being fixed), customers' syslog, LDAP, HTTP config-load servers | Upgrade the servers; `system openssl tls-groups` post-quantum-only refuses them instead |
| 6 | **Email** (`system email`, msmtp 1.8.23) | **Exposed** | msmtp uses GnuTLS 3.7.9 (bookworm), which has no ML-KEM; `system openssl tls-groups` doesn't apply | Rebuild msmtp against OpenSSL 3.5 (msmtp supports both), or a private GnuTLS (§3.4) |
| 7 | **OpenConnect VPN server** (ocserv 1.1.6) | **Exposed** | ocserv is GnuTLS-only (no OpenSSL option) and GnuTLS 3.7.9 has no ML-KEM. A newer ocserv doesn't help. VPN clients need ML-KEM too | Use OpenVPN (§2.5) or IPsec with `post-quantum prefer` for post-quantum remote access; private GnuTLS with leancrypto if ocserv is needed (§3.4) |
| 8 | OpenVPN, SSTP (accel-ppp), Wi-Fi EAP (hostapd, wpa_supplicant) with an older peer | **Exposed** unless both ends have OpenSSL 3.5+ and TLS 1.3 (OpenVPN verified hybrid, §2.5) | OpenSSL-based, so hybrid by default when the peer supports it; older peers fall back to classic | `system openssl tls-groups` with post-quantum groups only (these services are restarted on commit, §2.3); older peers are then refused |
| 9 | IPsec without `post-quantum` / `additional-key-exchange` | **Exposed** | Off by default; classic proposals only | Set `ike-group <x> post-quantum prefer` (§2.4) |
| 10 | IPsec with `prefer` and a peer without RFC 9370 | **Exposed** | Falls back to classic (built-in Windows/iOS/Android clients, older firewalls) | `post-quantum require`; peer upgrade |
| 11 | IPsec with IKEv1 | **Exposed** | IKEv1 has no additional key exchanges | Migrate to IKEv2 |
| 12 | **WireGuard** | **Exposed** without `preshared-key` | The protocol has no post-quantum key exchange | `peer <x> preshared-key`, distributed out of band (§3.1) |
| 13 | RadSec / RADIUS | **Exposed** with classic RADIUS, or with a RadSec server that doesn't accept ML-KEM | RadSec for `system login` is implemented (phase 1); the proxy offers `X25519MLKEM768` first (system OpenSSL), but the server decides: the FreeRADIUS 3.2 lab server negotiated classic. Classic RADIUS has no key exchange at all (MD5 shared secret) | RadSec with an ML-KEM-capable server; other consumers in later phases ([igos-radsec-design.md](igos-radsec-design.md)) |
| 14 | Unencrypted protocols (GRE, L2TP, VXLAN without IPsec, SNMPv1/v2c, syslog UDP, plain RADIUS) | **Exposed** (readable today) | No encryption at all; not a quantum issue | Run over IPsec with `post-quantum` |
| 15 | Wi-Fi WPA2-PSK / WPA3-SAE | **Exposed** to offline password guessing | SAE is elliptic-curve based; WPA2-PSK is already vulnerable to offline guessing classically. No post-quantum option in the Wi-Fi standards | Strong passphrases; sensitive traffic over IPsec |
| 16 | Certificates, SSH host keys, IKE/TLS authentication | **Not post-quantum** | RSA / ECDSA / Ed25519 only; no ML-DSA in `pki` and few clients accept it | Revisit when clients support ML-DSA (§3.2) |
| 17 | Secure boot, kernel and image signatures (TI HS-SE chain, minisign `perle.minisign.pub`) | **Not post-quantum** | Classical signatures; a future quantum attacker could forge firmware. Matters for long-lived units | Plan ML-DSA / SLH-DSA (FIPS 204/205) firmware signing |
| 18 | Peers and management outside the unit (PerleCLOUD back end, users' browsers to PerleCLOUD) | Out of scope | Not igOS | PerleCLOUD's own TLS configuration |

Symmetric-only mechanisms are **not** exposed when the keys are strong
(256-bit keys stay strong against quantum search): WireGuard and Wi-Fi with
long random keys, SNMPv3 and routing-protocol authentication with strong
keys, the SIM-based cellular air interface.

## 1. Status at a glance

| Feature | Post-quantum key exchange | Default (non-FIPS) | Status |
|---|---|---|---|
| SSH server | `mlkem768x25519-sha256`, `mlkem768nistp256-sha256`, `sntrup761x25519-sha512` (+`@openssh.com`) | **on**: ML-KEM offered first | **Done**; CLI values added (§2.1) |
| HTTPS (GUI, API) | `X25519MLKEM768` by default; `SecP256r1MLKEM768`, `SecP384r1MLKEM1024`, pure ML-KEM when configured | **on** (OpenSSL 3.5 defaults) | **Done**; can be forced with `service https tls-groups` (§2.3) |
| OpenVPN | `X25519MLKEM768` (TLS control channel) | **on** when the client has OpenSSL 3.5+ | **Done**, verified (§2.5) |
| Other TLS on system OpenSSL (cloud agent, syslog-TLS, SSTP, Wi-Fi EAP) | same OpenSSL 3.5 groups | **on** when the peer supports it | **Done**; can be forced with `system openssl tls-groups` (§2.3) |
| TLS on GnuTLS (email/msmtp, OpenConnect/ocserv) | none (GnuTLS 3.7.9) | — | **Exposed** (see the exposures table, rows 6-7) |
| IPsec | Hybrid: classic + ML-KEM (`post-quantum prefer\|require`, `additional-key-exchange`); ML-KEM alone: `dh-group 33/34/35` | off (needs a matching peer) | **Done** (§2.4) |
| WireGuard | none (protocol limit) | — | Pre-shared key only (§3.1) |
| Certificates (`pki`) | ML-DSA in OpenSSL 3.5, not offered | — | Not planned yet (§3.2) |
| RadSec (`system login`, phase 1) | via TLS groups (system OpenSSL) | **on** when the server accepts it | **Done** for login; other consumers planned (§3.3) |
| FIPS mode | **none**: all post-quantum algorithms refused | — | Blocked on a validated module (§4) |

## 2. Done

### 2.1 SSH

- OpenSSH 10.6p2 (vyos-build `package-build-iGOS/openssh`). Left unset,
  `service ssh key-exchange` gives OpenSSH's defaults, which start with
  `mlkem768x25519-sha256`, then `sntrup761x25519`.
- vyos-1x `7997a3eae`: the CLI now also accepts `mlkem768x25519-sha256`,
  `mlkem768nistp256-sha256`, `sntrup761x25519-sha512` and
  `sntrup761x25519-sha512@openssh.com`, so an explicit list can keep them.
  Smoketest `test_ssh_post_quantum_kex`.
- **Client compatibility:** ML-KEM needs OpenSSH 9.9 or later. OpenSSH
  8.5–9.8 does `sntrup761x25519-sha512@openssh.com` (that name only; the
  plain `sntrup761x25519-sha512` name arrived in 9.9). When setting
  `key-exchange` explicitly, list both sntrup names, or older clients fall
  back to classic curve25519.
- **Forcing post-quantum only works:** with `key-exchange` set to just
  `mlkem768x25519-sha256`, `sntrup761x25519-sha512` and
  `sntrup761x25519-sha512@openssh.com`, a client offering only
  `curve25519-sha256` is refused ("no matching key exchange method"), while
  an OpenSSH 9.6 client connects with sntrup761 (verified on .165,
  2026-12-08). Clients older than OpenSSH 8.5 are then locked out.
- Host and user keys stay classical (RSA / ECDSA / Ed25519): OpenSSH has no
  post-quantum signatures yet.
- Verified on 10.10.50.165 (2026-12-08): OpenSSH 10.6 client →
  `mlkem768x25519-sha256`; OpenSSH 9.6 client (Ubuntu 24.04) →
  `sntrup761x25519-sha512@openssh.com`.

### 2.2 TLS (OpenSSL 3.5.7)

- igOS's OpenSSL 3.5 includes ML-KEM and the hybrid TLS groups. Services
  that don't set their own groups use the OpenSSL defaults. The only
  post-quantum group in that default list is `X25519MLKEM768`, offered
  first. `SecP256r1MLKEM768`, `SecP384r1MLKEM1024` and pure
  `MLKEM512/768/1024` are supported but refused unless configured (§2.3).
- Current Chrome, Edge and Firefox offer `X25519MLKEM768`, so GUI sessions
  are already hybrid.
- Verified on 10.10.50.165: `openssl s_client -connect 127.0.0.1:443
  -tls1_3` → `Negotiated TLS1.3 group: X25519MLKEM768`.
- **Cloud agent → PerleCLOUD is already hybrid:** the agent (aiohttp) uses
  the system OpenSSL defaults, and both `devices.perleapps.com` and
  `devices.sandbox.perledev.com` negotiate `X25519MLKEM768` (verified from
  .165, 2026-12-08).
- Left unset, services offer hybrid first but still accept classical
  groups. To require post-quantum, see §2.3.
- **Not every server can do it yet:** `download.perle.com` (update checks,
  image downloads) speaks only TLS 1.2, which has no post-quantum groups.
  Being fixed on the server side; igOS gives no warning for it.

### 2.3 TLS group control

Two optional settings, both multi-value, order = preference. Left unset,
nothing changes (OpenSSL defaults).

- `service https tls-groups <group>`: GUI / API only (nginx
  `ssl_ecdh_curve`). Unset, nginx follows the system list.
- `system openssl tls-groups <group>`: system-wide (`Groups` in
  `/etc/ssl/openssl.cnf`), for every service on the system OpenSSL that
  doesn't set its own list, including the cloud agent, syslog-TLS and the
  GUI. OpenSSL reads `openssl.cnf` only at process start, so on change
  `system_option.py` restarts every service that does TLS through it
  (`OPENSSL_TLS_SERVICES`): nginx, the cloud agent, rsyslog, OpenVPN
  interfaces, the SSTP server, SSTP clients, Wi-Fi client and wired 802.1X
  `wpa_supplicant`, RadSec proxies, haproxy and stunnel. `try-restart`:
  stopped services stay stopped. Restarting briefly drops their sessions
  (VPN tunnels, 802.1X); PPPoE clients are not touched.
  - Verified on 10.10.50.165 (2026-12-09): an OpenVPN server restarted on
    commit; with `X25519MLKEM768` only, a default client connected and a
    classic `X25519` client was refused; deleting the setting restored it.
- Values: `X25519MLKEM768`, `SecP256r1MLKEM768`, `SecP384r1MLKEM1024`,
  `MLKEM512`, `MLKEM768`, `MLKEM1024`, `X25519`, `X448`, `P-256`, `P-384`,
  `P-521`, `ffdhe2048`…`ffdhe8192`.
- **Post-quantum only:** set only post-quantum groups. Clients (and, for
  the system list, servers) that can't do them are refused: browsers older
  than late 2024, and any outbound peer without ML-KEM. igOS gives no
  warning; it's the operator's choice. A safer system-wide choice keeps a
  classical fallback, e.g. `X25519MLKEM768` then `P-256`.
- Under FIPS, both settings accept only approved groups (NIST curves,
  FFDHE; `data/fips/approved-algorithms.toml`). With `system openssl
  tls-groups` unset, FIPS uses the policy default list.
- Verified on 10.10.50.165 (2026-12-08):
  - `service https tls-groups SecP256r1MLKEM768`: only that group accepted,
    `X25519MLKEM768`, `X25519` and `P-256` refused.
  - `system openssl tls-groups X25519MLKEM768 P-256`: nginx restarted and
    refused `X25519`/`X448`; the cloud agent restarted and negotiated
    `X25519MLKEM768` with PerleCLOUD. With just `X25519MLKEM768`, `P-256`
    was refused too. Deleting the node restored the defaults.
- Tests: `src/tests/test_tls_groups.py`; smoketests `test_tls_groups`
  (service https) and `test_openssl_tls_groups` (system option).

### 2.4 IPsec hybrid key exchange

IKEv2 additional key exchanges (RFC 9370, over IKE_INTERMEDIATE, RFC 9242):
a classic ECDH / MODP exchange plus ML-KEM, and the keys depend on both.
Unlike TLS there's no automatic mode: igOS writes every IKE proposal from
the `ike-group`, and the responder only accepts proposals it has itself, so
both ends must be configured. Off by default.

- **Simple (`ike-group <x> post-quantum prefer|require`):** adds a hybrid
  copy of each proposal (`-ke1_mlkem768`).
  - `prefer`: hybrid copies first, the classic proposals after them as
    fallback. A peer without RFC 9370 skips the hybrid proposals and gets
    classic; a downgrade forced by an attacker is caught by IKE
    authentication.
  - `require`: hybrid copies only; classic-only peers are refused
    (`NO_PROPOSAL_CHOSEN`).
- **Advanced (`proposal <n> additional-key-exchange <1-7> dh-group
  <33|34|35>`):** builds the hybrid proposal explicitly, e.g. ML-KEM-1024
  for CNSA 2.0 or to match a vendor exactly (`ecp384-ke1_mlkem1024`).
  `post-quantum` leaves such proposals as they are.
- `verify()`: both need `key-exchange ikev2`; with `additional-key-exchange`
  the proposal's own `dh-group` must be classic; refused under FIPS.
- **ESP is unchanged:** every IKEv2 rekey (CHILD_SA and IKE_SA) mixes in
  `SK_d` from the hybrid IKE SA (RFC 7296 §2.17, §2.18), so child SAs and
  rekeys keep the post-quantum protection even with classic ESP PFS.
- **Side effects:** peer must support RFC 9370 (strongSwan 6+, recent
  vendor firewall releases; not the built-in Windows / iOS / Android
  clients, which fall back with `prefer`); the handshake grows by about
  1.2 KB per direction for ML-KEM-768 (IKE fragmentation, on by default,
  covers it); one extra round trip at setup; no effect on data throughput.
- Verified on 10.10.50.165 (2026-12-08) against strongSwan 6.0.7 (built
  with `ml`) behind NAT:
  - `prefer` + hybrid peer → `ECP_384/KE1_ML_KEM_768`; traffic passed; IKE
    rekey stayed hybrid; CHILD_SA rekey with ECP_384 PFS fine.
  - `prefer` + classic-only peer → `ECP_384` (fallback).
  - `require` + classic-only peer → `NO_PROPOSAL_CHOSEN`; + hybrid peer →
    `KE1_ML_KEM_768`.
  - `additional-key-exchange 1 dh-group 35` → `KE1_ML_KEM_1024`.
  - Commit refused for IKEv1, for an ML-KEM base group with
    `additional-key-exchange`, and for a non-ML-KEM additional group.
  - Not yet tested over cellular.
- Tests: `src/tests/test_ipsec_post_quantum.py`; smoketest
  `test_site_to_site_post_quantum`.

### 2.5 OpenVPN

- OpenVPN 2.6.14 uses the system OpenSSL 3.5 and sets no TLS groups of its
  own (only with `--tls-groups`, which igOS doesn't set), so the TLS control
  channel offers `X25519MLKEM768` first. The data-channel keys are derived
  from that TLS session, so they get the same protection.
- Needs a client built with OpenSSL 3.5 or later and TLS 1.3; older clients
  fall back to classic. To refuse them, set `system openssl tls-groups` to
  post-quantum groups only, then restart the OpenVPN interfaces (they read
  `openssl.cnf` only at start).
- `shared-secret-key` (static key) mode has no key exchange: it is a
  symmetric key, not exposed to quantum attacks if the key stays secret, but
  deprecated by OpenVPN.
- Verified on 10.10.50.165 (2026-12-08), two OpenVPN 2.6.14 instances over
  loopback: with the server limited to `X25519MLKEM768`, a default client
  connected and a client limited to `X25519` was refused (TLS handshake
  failure). OpenVPN's log shows no "peer temporary key" for hybrid groups
  (it prints only classic ones), so use this test, not the log, to confirm.

## 3. Planned / open

### 3.1 WireGuard

- The protocol has no post-quantum key exchange. `peer <x> preshared-key`
  mixes a symmetric key into the handshake, which protects recorded traffic
  if the key is distributed securely (out of band). Document as the
  recommendation; nothing to build.

### 3.2 Post-quantum certificates (ML-DSA)

- OpenSSL 3.5 supports ML-DSA (verified: 3 ML-DSA signature algorithms
  listed). `pki` generates only RSA / DSA / EC keys. Browsers and most
  clients don't accept ML-DSA certificates yet, and SSH has none. Revisit
  when clients do.

### 3.3 RadSec

- RadSec ([igos-radsec-design.md](igos-radsec-design.md)) runs over TLS
  through system OpenSSL, so it gets the hybrid groups automatically when
  the RADIUS server supports them, and follows `system openssl tls-groups`.

### 3.4 GnuTLS (ocserv, msmtp)

- ocserv (OpenConnect VPN server) works only with GnuTLS; msmtp (email)
  can use GnuTLS or OpenSSL, and Debian builds it with GnuTLS. Both use the
  system GnuTLS 3.7.9, which has no ML-KEM.
- GnuTLS added the hybrid groups (`X25519MLKEM768`, `SecP256r1MLKEM768`)
  in 3.8.9, and **only when built with `leancrypto`**. Debian trixie's
  GnuTLS 3.8.9 is not (checked 2026-12-08: no ML-KEM groups in
  `gnutls-cli --list`), so moving to Debian 13 doesn't fix this.
- **Options:**
  - msmtp: rebuild against OpenSSL 3.5; it then gets the system
    groups and follows `system openssl tls-groups`. Small change.
  - ocserv: package GnuTLS ≥ 3.8.9 with leancrypto as a private copy
    (used only by ocserv, and msmtp if not moved to OpenSSL), not a
    replacement for the system `libgnutls30`, which curl, apt and others use.
    Then rebuild ocserv against it; possibly add the groups to ocserv's TLS
    priority string. About a day of packaging plus testing.
  - Clients matter as much: the OpenConnect client needs GnuTLS with ML-KEM
    or OpenSSL 3.5; support in Cisco Secure Client (AnyConnect) is
    unconfirmed. Server-side support alone gives users nothing.
- **Cisco status (checked 2026-12-08, from Cisco docs; not tested on the
  wire):** no Cisco SSL VPN (AnyConnect protocol) product does post-quantum,
  so a post-quantum ocserv would only help the open-source OpenConnect
  client built against OpenSSL 3.5+ (it sets no groups of its own).
  - Cisco Secure Client 5.1.x (latest 5.1.21): TLS 1.3 with classical groups
    only; DTLS 1.3 not supported; no ML-KEM in any release.
    ([5.1 release notes](https://www.cisco.com/c/en/us/td/docs/security/vpn_client/anyconnect/Cisco-Secure-Client-5/release/notes/release-notes-cisco-secure-client-5-1.html))
  - ASA / FTD SSL VPN: classical groups only (ASA `ssl ecdh-group`
    19/20/21). ASA's RFC 9370 "multiple key exchanges" (9.20) is
    site-to-site with classical groups only.
    ([ASA new features](https://www.cisco.com/c/en/us/td/docs/security/asa/roadmap/asa_new_features.html))
  - Cisco's post-quantum for VPN is IKEv2 only:
    - PPK (RFC 8784, pre-shared symmetric key mixed into IKEv2): Secure
      Client 5.1.8+ with ASA 9.18.1+, Windows only.
    - ML-KEM hybrid IKEv2: Cisco 8000 Secure Routers, IOS XE 26.1+ only.
      ([IOS XE PQC IKEv2](https://www.cisco.com/c/en/us/td/docs/routers/ios-xe/security-vpn/security-vpn/m-pqc-ikev2.html))
  - Roadmap (updated 2026-12-07): Secure Client post-quantum **IPsec** and
    firewall IPsec/SSH/TLS decryption "by June 2027"; no post-quantum TLS
    for Secure Client listed.
    ([Cisco quantum-safe roadmap](https://www.cisco.com/c/dam/en_us/about/doing_business/trust-center/docs/quantum-safe-communications-roadmap.pdf))
  - For igOS: Cisco is heading to IKEv2, which igOS already supports with
    ML-KEM hybrid (§2.4). igOS IPsec also has a `ppk` option; whether it
    interoperates with Secure Client's PPK is untested (Cisco documents it
    only against ASA). Re-check around mid-2027.
- **Recommendation:** not now; OpenVPN (§2.5) and IPsec with
  `post-quantum prefer` cover post-quantum remote access, and no Cisco
  client would benefit from a post-quantum ocserv yet. Do the msmtp rebuild if email is in scope;
  do ocserv when a customer needs it or a distro ships GnuTLS with ML-KEM.

## 4. FIPS mode

- Every post-quantum algorithm is off under FIPS: the validated module
  (OpenSSL FIPS provider 3.1.2) has no ML-KEM.
  - SSH: key exchange limited to ECDH (NIST curves) and DH groups 14/16/18
    (`data/fips/approved-algorithms.toml`).
  - TLS: NIST curves and FFDHE only (FIPS policy `system openssl tls-groups`,
    written to `openssl.cnf`).
  - IPsec: strongSwan's `ml` plugin disabled; `dh-group 33-35`,
    `post-quantum` and `additional-key-exchange` refused at commit.
- **Path forward:** OpenSSL 3.5's FIPS provider includes ML-KEM (FIPS 203).
  Once a 3.5 module is validated, the natural FIPS choices are
  `SecP256r1MLKEM768` / `SecP384r1MLKEM1024` (TLS) and
  `mlkem768nistp256-sha256` (SSH: the approved P-256 half carries the
  security, ML-KEM is an added secret, per SP 800-56C; needs a lab ruling
  and confirmation that OpenSSH does the P-256 part through OpenSSL).
  Tracked in [igos-fips-140-3-design.md](igos-fips-140-3-design.md).

## 5. How to check on a unit

```
# SSH: what sshd offers, and what a client negotiates
sudo sshd -T -f /run/sshd/sshd_config | grep -i ^kexalgorithms
ssh -v <unit> true 2>&1 | grep "kex: algorithm"

# TLS: what the GUI / API negotiates
echo | openssl s_client -connect 127.0.0.1:443 -tls1_3 2>/dev/null | grep -i "negotiated"

# What OpenSSL offers
openssl list -kem-algorithms
openssl list -tls-groups

# IPsec: negotiated key exchange (look for KE1_ML_KEM_*)
sudo swanctl --list-sas | grep -E "ECP|MODP|CURVE"

# FIPS state (1 = all post-quantum off)
cat /proc/sys/crypto/fips_enabled
```

## 6. Test plan for the next full build

Everything below was verified on 10.10.50.165 with the code **hand-deployed**
on older images. Re-run it on a full build (vyos-1x ≥ `75d743ffd`,
flask-react-dev ≥ `6f5aeb7b`, vyos-build with `radsecproxy`) to confirm the
packaged result. Check off in the table and note the image version.

Image tested: 999.202612100336 (vyos-1x `37b1aa0d7`, OpenSSL 3.5.7, OpenSSH 10.6p2) on 10.10.50.165, with 10.10.99.250:2293 (same image) as the IPsec and OpenVPN peer  Date: 2026-12-10

Findings from this run:

- FIPS switches the SSH host key type: Ed25519 only outside FIPS, RSA and ECDSA only in FIPS (template). Every client that saved the other type gets "host key changed" or "no matching host key type" after each switch. Document for operators.
- R2 untrusted router certificate: with TLS 1.3 the router logs the RadSec connection as up; the refusal (`unknown CA`) is only visible on the server.
- A commit refused by a FIPS check can leave its other parts committed (here `pki certificate` with an RSA-1024 key).
- Loading a 280 MB container image on a 2 GB unit filled `/var/tmp` (tmpfs), and the overloaded unit logged qmi_wwan `-EPIPE` USB stalls and two ModemManager crashes (SEGV, ABRT). Don't run large containers on units with cellular in use.

### 6.1 Re-verify (worked hand-deployed)

| # | Test | How | Expected | Result |
|---|---|---|---|---|
| B1 | Build contents | `dpkg -l radsecproxy`; `ls /opt/vyatta/share/vyatta-cfg/templates/system/openssl /opt/vyatta/share/vyatta-cfg/templates/system/radsec`; `show version` | radsecproxy 1.11.5; both CLI nodes present | Pass: radsecproxy 1.11.5; `system openssl` and `system radsec` nodes present |
| S1 | SSH post-quantum key exchange | OpenSSH ≥ 9.9 client: `ssh -v` → `kex: algorithm` | `mlkem768x25519-sha256` | Pass: `mlkem768x25519-sha256` (unit's OpenSSH 10.6 client) |
| S2 | SSH post-quantum only | `service ssh key-exchange` = mlkem768x25519-sha256, sntrup761x25519-sha512, sntrup761x25519-sha512@openssh.com; client with `-oKexAlgorithms=curve25519-sha256` | classic client refused; OpenSSH 9.6 connects with sntrup761 | Pass: curve25519-only client refused; OpenSSH 9.6 got `sntrup761x25519-sha512@openssh.com`; 10.6 got ML-KEM |
| T1 | GUI default | `openssl s_client -connect <unit>:443 -tls1_3` | `Negotiated TLS1.3 group: X25519MLKEM768` | Pass: `X25519MLKEM768` |
| T2 | `service https tls-groups SecP256r1MLKEM768` | probe each group with `-groups` | only SecP256r1MLKEM768 accepted | Pass: only `SecP256r1MLKEM768` accepted; after delete X25519MLKEM768 and classic groups again |
| T3 | `system openssl tls-groups X25519MLKEM768 P-256` | probe GUI; check `/etc/ssl/openssl.cnf`; cloud agent journal | X25519/X448 refused; nginx restarted; cloud agent reconnects with X25519MLKEM768 | Pass: `Groups = X25519MLKEM768:P-256`; X25519/X448 refused; nginx and cloud agent restarted, agent reconnected (group not logged) |
| T4 | Restart on change (§2.3) | OpenVPN server (`interfaces openvpn`, pki certs); set `system openssl tls-groups X25519MLKEM768`; client with `--tls-groups X25519` | `openvpn@` restarted on commit; classic client refused, default client connects; delete restores | Pass (server .165, client 2293): default link hybrid `X25519MLKEM768`; commit restarted `openvpn@vtun10`; classic client refused, default client connects; delete restarted it, classic connects |
| T5 | Stopped services stay stopped | after T4, `systemctl is-active accel-ppp@sstp haproxy stunnel` (not configured) | inactive | Pass: all inactive |
| T6 | Delete `system openssl` | | no `ssl_conf`/`Groups` in openssl.cnf; X25519 accepted again | Pass: no `ssl_conf`/`Groups`; X25519 and X448 accepted |
| I1 | IPsec `post-quantum prefer` | strongSwan 6 peer with `ml` plugin (container recipe in §2.4) | `ECP_384/KE1_ML_KEM_768`; traffic passes; IKE and CHILD rekey OK | Pass (2293 initiator via NAT, .165 responder): `ECP_384/KE1_ML_KEM_768`, NAT-T; traffic passed; IKE rekey stayed hybrid, CHILD rekey with ECP_384 PFS |
| I2 | `prefer` + classic-only peer | | falls back to `ECP_384` | Pass: `ECP_384` |
| I3 | `require` + classic-only peer | | `NO_PROPOSAL_CHOSEN` | Pass: `NO_PROPOSAL_CHOSEN` |
| I4 | `additional-key-exchange 1 dh-group 35` | | `KE1_ML_KEM_1024` | Pass: `KE1_ML_KEM_1024` |
| I5 | Commit checks | IKEv1 with post-quantum; ML-KEM base group with additional-key-exchange | refused | Pass: both refused with clear messages; control (IKEv2 + `prefer`) renders `aes256-sha384-ecp384-ke1_mlkem768,aes256-sha384-ecp384` |
| R1 | RadSec login | `system radsec server` + `system login radius radsec-server`; FreeRADIUS 3.2 RadSec container ([igos-radsec-design.md](igos-radsec-design.md) §11) | RADIUS user logs in; wrong password refused; accounting arrives | Pass (.165 client, FreeRADIUS 3.2.11 via SSH reverse tunnel): login in 4-5 s; wrong password rejected; accounting Start/Stop delivered |
| R2 | RadSec certificate checks | wrong `server-name`; untrusted server CA; router cert the server doesn't trust | each refused, reason in `journalctl -u vyos-radsecproxy@login` | Pass: wrong name `certificate name check failed`; untrusted CA `certificate verify failed`; untrusted router cert refused by the server (`unknown CA`), but the router log shows `TLS connection ... up` (TLS 1.3), reason only on the server |
| R3 | RadSec failover / all down | dead server first; then stop the RADIUS server | login via second server; local login after ~`timeout` | Pass: dead server first, login via the second in 2-4 s; all down: RADIUS refused, local `igos` in 9.7 s. First login after the server returns can fail while radsecproxy reconnects |
| R4 | RadSec post-quantum | RadSec server that accepts `X25519MLKEM768` (e.g. FreeRADIUS 3.2 with `ecdh_curve = "X25519MLKEM768:prime256v1"`) | hybrid on the RadSec link | Pass: `X25519MLKEM768` with stock FreeRADIUS 3.2.11 (OpenSSL 3.5.5), no `ecdh_curve` needed |
| F1 | FIPS: post-quantum refused | `system option fips`, reboot; set `service ssh key-exchange mlkem768x25519-sha256`, `ike-group post-quantum`, `system openssl tls-groups X25519MLKEM768` | each refused at commit | Pass: all three refused at commit with the approved-values message |
| F2 | FIPS: RadSec login | as R1 in FIPS mode; RSA-1024 client cert; classic `radius server` | login works (TLS 1.3, ECDH P-256); weak cert and classic RADIUS refused | Pass: login works, RadSec group P-256, `fips.so` in radsecproxy; RSA-1024 and classic `radius server` refused. Note: the refused RSA-1024 commit still committed the `pki certificate` part |
| W1 | Web CLI through a port forward (flask-react-dev `6f5aeb7b`) | GUI via `https://<addr>:<non-443 port>` (port forward or SSH tunnel); open the web CLI | shell opens and runs commands; foreign Origin still 401 | Pass (SSH forward localhost:8443 to :443): login 200; shell connect 204; WebSocket opened and ran a command; foreign Origin 401 (WebSocket and authz) |

### 6.2 Not yet tested

| # | Test | How | Expected | Result |
|---|---|---|---|---|
| N1 | IPsec hybrid over cellular | I1 with the unit's WAN on `wwan0` (MTU 1440), peer reachable over the carrier | tunnel up (IKE fragmentation handles the ~1.2 KB larger handshake); no stalls on rekey | |
| N2 | SSTP / wired 802.1X / RadSec restarted by tls-groups change | configure each, change `system openssl tls-groups` | `accel-ppp@sstp`, `wpa_supplicant-wired@<if>`, `vyos-radsecproxy@login` restarted; PPPoE client (`ppp@pppoe0`) **not** restarted | |
| N3 | Browser check | current Chrome/Firefox to the GUI; DevTools → Security | key exchange `X25519MLKEM768` | |
| N4 | PerleCLOUD with `system openssl tls-groups` post-quantum only | `X25519MLKEM768` only; cloud agent journal | agent connects (both cloud hosts support it); `download.perle.com` fails until the site is fixed | |
| N5 | Classic RADIUS consumers unchanged | WPA-Enterprise or IPoE with classic `radius server` (non-FIPS) | authentication works as before | |

## 7. Comparison with Cisco

Source: Cisco Live 2026, BRKSEC-2175 "Quantum Safe Cryptography and Why You
Need it" (read 2026-12-11), plus the roadmap links in §3.4. Cisco's claims are
taken from their slides and were not tested on the wire.

Cisco's vocabulary differs from ours:

- **Quantum resistant** = IKEv2 with a pre-shared key mixed in (PPK,
  RFC 8784). Cisco counts this as shipping (ASA/FTD, IOS-XE).
- **Post-quantum** = ML-KEM (FIPS 203) in IKEv2 (RFC 9370 / 9242), TLS 1.3
  and SSH. Mostly a 2026-27 roadmap item. Cisco's Gen 1 routers (Catalyst
  8200/8300/8500) get none of it; the Gen 2 Cisco 8000 gets IKEv2, SSH and
  TLS 1.3, with LMS-signed PQ secure boot targeted 2027-30.
- Cisco's own table marks Webex, SD-WAN, wireless, ISE (RADIUS and TACACS+)
  and Secure Access as not quantum resistant. Only firewall, VPN router and
  MACsec are marked resistant; none is post-quantum.

| Area | Cisco | igOS | Position |
|---|---|---|---|
| IKEv2 PPK (RFC 8784) | Shipping | `ppk` option exists; interoperability with Cisco's PPK untested | Level (untested) |
| IKEv2 hybrid ML-KEM (RFC 9370) | Roadmap 2026-27 (IOS-XE 26.x, ASA/FTD 10.x) | Done and verified, incl. ML-KEM-1024 (§2.4) | **Ahead** |
| SSH ML-KEM | Roadmap (ML-KEM-1024) | Done, ML-KEM-768 hybrid on by default (§2.1); OpenSSH has no ML-KEM-1024 | Ahead, 768 only |
| TLS 1.3 hybrid (GUI, API, OpenVPN, cloud agent) | Draft / roadmap | Done, `X25519MLKEM768` by default, groups configurable (§2.2, §2.3, §2.5) | **Ahead** |
| RADIUS / TACACS+ | Not resistant; PQ TACACS+ is an IETF draft | RadSec login works and negotiated hybrid in the lab (§3.3); no TACACS+ | Ahead on RadSec |
| Remote-access VPN | Secure Client has no PQ TLS; IPsec PQ by June 2027 | OpenVPN hybrid (§2.5); ocserv exposed (§3.4) | Ahead, with a gap |
| MACsec | Resistant only (PSK / MKA) | None | Behind |
| Certificates and signatures | ML-DSA on roadmap | Classical only (§3.2) | Level (both missing) |
| Secure boot / image signing | LMS-signed images on Gen 2, 2027-30 | Classical (TI HS-SE, minisign); ML-DSA / SLH-DSA is a plan item only | Behind |
| FIPS 140-3 with PQ | FIPS 203/204/205 validation in progress | All PQ refused in FIPS mode (§4) | Behind |
| NIAP / CNSA 2.0 | Pursuing both; deck says a VPN device must be NIAP-approved and have a PQ roadmap | None | Behind |
| Open exposures | | WireGuard (no PQ), GnuTLS services (msmtp, ocserv), IPsec off by default, older peers fall back to classic | See exposures table |
| HQC (second KEM, NIST 2025) | Mentioned as ML-KEM-1024 alternative | Not planned | Behind (low priority) |

Takeaways:

- **Key exchange** is where igOS leads: hybrid ML-KEM already ships and is
  verified for SSH, TLS and IKEv2, where Cisco's is mostly roadmap.
- **Government sales** are the gap: NIAP/CNSA 2.0 certification, PQ under
  FIPS, and PQ signatures with secure boot. These need a plan and dates.
- **Cheap follow-ups:** test PPK against Cisco's RFC 8784 mode; run the
  cellular IPsec test (N1); rebuild msmtp against OpenSSL 3.5 (§3.4);
  decide whether to track HQC.
- **Don't copy the deck's RFC descriptions:** it calls RFC 8784 "multiple
  key exchanges". RFC 8784 is PPK, RFC 9370 is multiple key exchanges, and
  RFC 9206 is the CNSA 1.0 IPsec profile (as used in this document).

## 8. Change log

| Date | Change |
|---|---|
| 2026-12-08 | Tracker created. SSH CLI accepts the post-quantum key exchanges (vyos-1x `7997a3eae`). |
| 2026-12-08 | Verified: SSH post-quantum-only enforcement works; PerleCLOUD connections are hybrid; `download.perle.com` is TLS 1.2 only; TLS cannot be forced without new CLI. |
| 2026-12-08 | TLS group control: `service https tls-groups` and `system openssl tls-groups` (§2.3). Corrected: OpenSSL 3.5's default list has only `X25519MLKEM768` as post-quantum. |
| 2026-12-08 | IPsec hybrid key exchange: `ike-group post-quantum prefer\|require` and `proposal additional-key-exchange` (§2.4). |
| 2026-12-08 | Added the claim statement and the exposures table. Corrected: email (msmtp) and OpenConnect (ocserv) use GnuTLS 3.7.9, which has no ML-KEM. |
| 2026-12-08 | GnuTLS (§3.4): ML-KEM needs GnuTLS ≥ 3.8.9 built with leancrypto (not Debian's); ocserv is GnuTLS-only; options and recommendation. |
| 2026-12-08 | OpenVPN verified hybrid by default (§2.5); recommended over ocserv for post-quantum remote access. |
| 2026-12-08 | Cisco post-quantum status for AnyConnect/Secure Client, ASA, FTD, IOS XE (§3.4): no post-quantum SSL VPN; IKEv2 only, roadmap June 2027. |
| 2026-12-09 | RadSec phase 1 (`system login`): offers hybrid through the system OpenSSL; depends on the server (lab FreeRADIUS 3.2: classic). |
| 2026-12-09 | `system openssl tls-groups` now restarts every system-OpenSSL TLS service on commit (OpenVPN, SSTP, 802.1X, RadSec, haproxy, stunnel; was nginx, cloud agent, rsyslog only). |
| 2026-12-09 | Added §6, test plan for the next full build (re-verify hand-deployed work; untested items). |
| 2026-12-10 | §6 on image 999.202612100336: all 21 re-verify items pass (B1, S1-S2, T1-T6, I1-I5, R1-R4, F1-F2, W1); four findings noted under the image line. |
| 2026-12-11 | Added §7, comparison with Cisco (BRKSEC-2175); change log renumbered to §8. |
