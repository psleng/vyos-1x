# igOS post-quantum cryptography

Status tracker (started 2026-12-08). Records, per feature, what igOS offers
against "record now, decrypt later" quantum attacks, what is planned, and how
each item was verified.

Scope: **key exchange** first (it protects recorded traffic). Post-quantum
**signatures** (who is who) matter only once a quantum computer can
impersonate during a live connection, and clients largely can't use them yet.

## 1. Status at a glance

| Feature | Post-quantum key exchange | Default (non-FIPS) | Status |
|---|---|---|---|
| SSH server | `mlkem768x25519-sha256`, `mlkem768nistp256-sha256`, `sntrup761x25519-sha512` (+`@openssh.com`) | **on**: ML-KEM offered first | **Done**; CLI values added (§2.1) |
| HTTPS (GUI, API) | `X25519MLKEM768` (+ `SecP256r1MLKEM768`, `SecP384r1MLKEM1024`) | **on** (OpenSSL 3.5 defaults) | **Done**; can't be forced yet (§3.2) |
| Other TLS on system OpenSSL (syslog-TLS, email, cloud agent) | same OpenSSL 3.5 groups | **on** when the peer supports it | **Done** (§2.2) |
| IPsec | ML-KEM alone: `dh-group 33/34/35` | off | **Partial**: hybrid planned (§3.1) |
| WireGuard | none (protocol limit) | — | Pre-shared key only (§3.3) |
| Certificates (`pki`) | ML-DSA in OpenSSL 3.5, not offered | — | Not planned yet (§3.4) |
| RadSec (planned) | via TLS groups | — | Follows TLS (§3.5) |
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
  that don't set their own groups use the OpenSSL defaults, which include
  `X25519MLKEM768`, `SecP256r1MLKEM768` and `SecP384r1MLKEM1024`.
- Current Chrome, Edge and Firefox offer `X25519MLKEM768`, so GUI sessions
  are already hybrid.
- Verified on 10.10.50.165: `openssl s_client -connect 127.0.0.1:443
  -tls1_3` → `Negotiated TLS1.3 group: X25519MLKEM768`.
- **Cloud agent → PerleCLOUD is already hybrid:** the agent (aiohttp) uses
  the system OpenSSL defaults, and both `devices.perleapps.com` and
  `devices.sandbox.perledev.com` negotiate `X25519MLKEM768` (verified from
  .165, 2026-12-08).
- **Cannot be forced today:** outside FIPS, `openssl.cnf` sets no group list
  and nginx sets none, so services offer hybrid first but still accept
  classical groups. There is no CLI to require post-quantum only (§3.2).
- **Not every server can do it:** `download.perle.com` (update checks, image
  downloads) speaks only TLS 1.2, which has no post-quantum groups.

## 3. Planned / open

### 3.1 IPsec hybrid key exchange (next)

- **Today:** `dh-group 33/34/35` use ML-KEM-512/768/1024 **alone** as the
  key exchange (strongSwan 6.0.7, `ml` plugin). Few peers support that.
- **Plan:** additional key exchanges (RFC 9370, with IKE_INTERMEDIATE,
  RFC 9242): classic ECDH plus ML-KEM, keys depend on both. strongSwan
  syntax e.g. `aes256gcm16-prfsha384-ecp384-ke1_mlkem768`.
  - CLI (proposed): `vpn ipsec ike-group <x> proposal <n>
    additional-key-exchange <1-7> dh-group <33|34|35>`, and the ESP PFS
    equivalent so child SA rekeys stay hybrid.
  - `verify()`: a base `dh-group` must be set; ML-KEM only as an additional
    exchange; refused under FIPS.
  - Opt-in per ike-group; recommended pattern is a hybrid proposal first and
    a classic one as fallback (downgrades are caught by IKE authentication).
- **Side effects:** peer must support RFC 9370 (strongSwan 6+, recent
  vendor firewall releases; not the built-in Windows / iOS / Android
  clients); handshake grows by ~2.3 KB (IKE fragmentation, on by default,
  covers it; test over cellular, MTU 1440); one extra round trip at setup;
  no effect on data throughput or existing tunnels.
- **Tests:** template unit tests, smoketest, live tunnel .165 ↔ another
  strongSwan 6 endpoint, including over cellular.

### 3.2 TLS group control (non-FIPS)

- The system-wide TLS group list is set only under FIPS, from the FIPS
  policy (`system openssl tls groups` in `data/fips/approved-algorithms.toml`,
  written to `openssl.cnf` by `system_option.py`); there is no CLI for it.
- To let customers require post-quantum TLS, add the setting per service
  rather than only globally:
  - `service https tls-groups` (nginx `ssl_ecdh_curve`): GUI / API only;
    browsers older than late 2024 would then be refused.
  - a non-FIPS system-wide list (`openssl.cnf`) for everything else,
    including the cloud agent.
- A system-wide post-quantum-only list would break connections to servers
  that can't do it: today `download.perle.com` (TLS 1.2 only), and
  potentially customers' syslog, SMTP and RADIUS servers. So per-service
  settings, or a global list that keeps a classical fallback.

### 3.3 WireGuard

- The protocol has no post-quantum key exchange. `peer <x> preshared-key`
  mixes a symmetric key into the handshake, which protects recorded traffic
  if the key is distributed securely (out of band). Document as the
  recommendation; nothing to build.

### 3.4 Post-quantum certificates (ML-DSA)

- OpenSSL 3.5 supports ML-DSA (verified: 3 ML-DSA signature algorithms
  listed). `pki` generates only RSA / DSA / EC keys. Browsers and most
  clients don't accept ML-DSA certificates yet, and SSH has none. Revisit
  when clients do.

### 3.5 RadSec

- RadSec ([igos-radsec-design.md](igos-radsec-design.md)) runs over TLS
  through system OpenSSL, so it gets the hybrid groups automatically when
  the RADIUS server supports them.

## 4. FIPS mode

- Every post-quantum algorithm is off under FIPS: the validated module
  (OpenSSL FIPS provider 3.1.2) has no ML-KEM.
  - SSH: key exchange limited to ECDH (NIST curves) and DH groups 14/16/18
    (`data/fips/approved-algorithms.toml`).
  - TLS: NIST curves and FFDHE only (FIPS policy `system openssl tls groups`,
    written to `openssl.cnf`).
  - IPsec: strongSwan's `ml` plugin disabled; `dh-group 33-35` refused at
    commit.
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

# FIPS state (1 = all post-quantum off)
cat /proc/sys/crypto/fips_enabled
```

## 6. Change log

| Date | Change |
|---|---|
| 2026-12-08 | Tracker created. SSH CLI accepts the post-quantum key exchanges (vyos-1x `7997a3eae`). |
| 2026-12-08 | Verified: SSH post-quantum-only enforcement works; PerleCLOUD connections are hybrid; `download.perle.com` is TLS 1.2 only; TLS cannot be forced without new CLI. |
