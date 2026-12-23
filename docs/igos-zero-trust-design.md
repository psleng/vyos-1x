# igOS zero trust — gap analysis

Status tracker (started 2026-12-08). Purpose: find where igOS still trusts
something just because of where it is (a network, the loopback, a shared
secret, an unauthenticated clock) instead of verifying it, and track the fixes.

Framework: NIST SP 800-207 (zero trust architecture) tenets, grouped by the
CISA Zero Trust Maturity Model v2 pillars (identity, devices, networks,
applications, data, plus visibility, automation and governance).

Scope, three roles of the unit:

1. **The router as a managed device:** who can manage it (GUI, API, SSH,
   console, PerleCLOUD) and how that is verified.
2. **The router as an enforcement point** for the networks it serves
   (firewall, VPN, Wi-Fi, segmentation).
3. **The router as a member of PerleCLOUD:** how the unit and the cloud
   trust each other.

Evidence comes from the code and from 10.10.50.165 (image 999.202612072021,
lab configuration) on 2026-12-08, unless stated otherwise. Earlier GUI and
cloud findings (G1–G20) are in
[igos-gui-security-findings.md](igos-gui-security-findings.md); they are
fixed and listed in §3 as "in place".

## 1. Holes at a glance

Severity uses the same scale as the GUI findings document.

| ID | Pillar | Hole | Severity | Status |
|---|---|---|---|---|
| Z1 | Identity | Units whose NVMEM "sticker" password isn't programmed fall back to the shared `igos` / `igos` login; the installer accepts `igos` with a warning; no forced change at first login | **Critical** for unprogrammed units, otherwise Low | Open (§2.1) |
| Z2 | Networks | No firewall in the factory configuration; once interfaces are set up, the GUI (443, 80) and SSH (when enabled) answer on every interface, including WAN and cellular | **High** | Open, design: [igos-default-firewall-design.md](igos-default-firewall-design.md) (§2.2) |
| Z3 | Networks | Services nobody configured listen on every interface: `rpcbind` (111 TCP/UDP), `snmptrapd` socket (162/UDP), `bfdd` (3784, 4784, 7784/UDP) | **High** | Open, design: [igos-default-firewall-design.md](igos-default-firewall-design.md) (§2.3) |
| Z4 | Identity | SSH allows passwords with no second factor by default; no brute-force protection by default | Medium | Open (§2.4) |
| Z5 | Identity | MFA is available (PAM OTP, used by SSH and the GUI) but never required, not even for administrators | Medium | Open (§2.4) |
| Z6 | Identity | Factory operator groups `default` and `super-operator` both allow `*`: every operator can run every operational command | Medium | Open (§2.5) |
| Z7 | Devices | Unit identity to PerleCLOUD is a bearer token (TPM-sealed), not a device certificate; registration PIN file is world-readable; strength of TPM sealing on unfused (HS-FS) parts unconfirmed | Medium | Open (§2.6) |
| Z8 | Devices | Time is unauthenticated (NTP pool, no NTS), yet certificates, temporary-account expiry, OTP and logs depend on it | Medium | In progress: NTS servers in the IOLAN SDX1/2/4 factory configs (2026-12-18); other models and existing units open (§2.7) |
| Z9 | Devices | Secure boot, dm-verity and signed images depend on build flags and fused parts; no attestation of boot state to PerleCLOUD | Medium | Partial (§2.8) |
| Z10 | Networks | The router's own LAN, VPN and Wi-Fi networks are flat by default: any device or VPN user reaches every host | Medium | Open (§2.9) |
| Z11 | Applications | Loopback is trusted: Flask (127.0.0.1:5000, plain HTTP), Redis (no password) and FRR vty ports are reachable by any local process | Low | Open (§2.10) |
| Z12 | Governance | PerleCLOUD is fully trusted: a compromised cloud can act as administrator on every registered unit | Medium | Partial (§2.11) |
| Z13 | Visibility | Logs stay on the unit by default (no remote syslog); not tamper-evident | Medium | Open (§2.12) |
| Z14 | Data | Secrets in `config.boot` (PSKs, RADIUS secrets, keys) are plaintext on disk unless config encryption is turned on | Medium | Partial (§2.13) |
| Z15 | Data | Traffic not yet post-quantum (FIPS mode, GnuTLS services, WireGuard, signatures) | — | Tracked in [igos-post-quantum-design.md](igos-post-quantum-design.md) |

## 2. Holes in detail

### 2.1 Z1: shared default password (Identity, Critical if unprogrammed)

- **Per-device password exists:** while the default account `igos` still
  has the factory placeholder (`encrypted-password '!'`), `system_login.py`
  applies the board's NVMEM "sticker" password (`get_nvmem_password()`,
  `python/vyos/system/hardware.py`, the `password` cell of the identity
  EEPROM) to `/etc/shadow`, without writing it into the config. So a unit
  programmed at manufacture has a unique password printed on its label.
- **Fallback is shared:** when the cell is blank (all `0xFF`/`0x00`),
  unreadable, or the board is x86, it uses `DEFAULT_PASSWORD = 'igos'`
  (`python/vyos/utils/auth.py`). The installer (`image_installer.py`) also
  accepts `igos` with only a warning ("Default password used. Consider
  changing").
- Lab units, including .165, run `igos` / `igos` (password set at install);
  `chage -l igos`: password never expires.
- Zero trust: a credential known to everyone is no credential. Regulated
  too: UK PSTI (in force April 2024) bans universal default passwords; the
  EU Cyber Resilience Act requires secure-by-default configuration.
- **Fix options:**
  - Make NVMEM password programming a mandatory manufacturing step
    (nexus-build / production test), and check for it: refuse or warn
    loudly at boot when the cell is blank on a production build.
  - The installer should refuse `igos` as the password.
  - Optionally force a password change at first login.

### 2.2 Z2: no firewall by default (Networks, High)

- `config.boot.default.igos` has no `firewall` and no `listen-address` for
  `service https`. On .165, `firewall` is empty and nginx listens on
  `0.0.0.0:443` and `0.0.0.0:80`, sshd on `0.0.0.0:22`, on all interfaces:
  `eth0`, `br0` and `wwan0` (cellular, public-facing on many carriers).
- Zero trust: the management plane should be reachable only from where it
  is needed, and every request still authenticated.
- **Fix options:**
  - Factory firewall: input policy drop on WAN and WWAN, allow established,
    DHCP, ICMP and management from LAN only (zone-based firewall exists:
    `firewall zone`).
  - Or bind management to LAN: `service https listen-address`,
    `service ssh listen-address`.
  - PerleCLOUD needs no inbound port (the agent connects out), so closing
    WAN management costs cloud management nothing.

### 2.3 Z3: services nobody configured (Networks, High)

On .165 (`ss -tulpn`), listening on all addresses although not configured:

| Port | Service | Why it's there | Fix |
|---|---|---|---|
| 111 TCP/UDP | `rpcbind` (+ `rpc-statd-notify`) | Pulled in by `nfs-common` | Disable `rpcbind.socket` / `rpcbind.service` unless NFS is configured, or drop the package. rpcbind is a known amplification and information-leak service |
| 162/UDP | `snmptrapd.socket` (systemd socket activation) | Package default | Disable the socket unless an SNMP trap receiver is configured |
| 3784, 4784, 7784/UDP | `bfdd` (FRR) | FRR starts bfdd always | Bind to configured peers only, or filter by default (Z2) |

Also on .165: `kea-dhcp4` listens on the `wwan0` and `eth0` addresses,
although the DHCP server is configured only for `br0`'s subnet; to confirm
whether it answers there.

### 2.4 Z4, Z5: SSH and MFA (Identity, Medium)

- sshd on .165: `PasswordAuthentication yes`, `KbdInteractiveAuthentication
  yes`, `AuthenticationMethods any`, `MaxAuthTries 6`.
- Available but off by default:
  - `service ssh disable-password-authentication` (keys only);
  - `system login user <u> authentication otp` (TOTP second factor through
    PAM). The GUI already handles the OTP prompt for PAM users
    (flask-react-dev `app/auth/routes.py`, `login_mfa_paramiko`);
  - `service ssh dynamic-protection` (blocks repeated failed logins).
- **Fix options:** require MFA (OTP or keys) for administrator accounts, at
  least for access from outside the LAN; turn on `dynamic-protection` by
  default; document a hardening profile. Cloud GUI sessions rely on
  PerleCLOUD's own login and MFA (PerleCLOUD's decision).

### 2.5 Z6: operator least privilege (Identity, Medium)

- Factory configuration: `operator-group default command-policy allow "*"`
  and the same for `super-operator`. `vyos-op-run` still blocks
  `configure`, `commit`, `execute shell` and special characters, but every
  other operational command is allowed (reboot, image management, `reset`,
  `generate`, `show` of everything).
- **Fix:** ship narrow defaults: `default` = `show` commands only;
  `super-operator` = `show` plus a listed set of actions (e.g. `reset
  interface`, `ping`, `traceroute`). Customers widen them explicitly.

### 2.6 Z7: device identity (Devices, Medium)

- In place: the cloud agent's authorization token is sealed with the TPM
  (`systemd-creds --with-key=tpm2`, igos-cloud-proxy
  `src/proxy/core/tpm/tpm.py`), so copying `/config` to another unit does
  not move the identity; TLS to PerleCLOUD is verified
  (`VERIFY_CLOUD_SSL = True`).
- Gaps:
  - The identity is a bearer token from a 6-digit PIN registration, not a
    device certificate. Planned: factory-provisioned, EK-bound DevID and
    mTLS ([igos-tpm-pki-integration-design.md](igos-tpm-pki-integration-design.md)
    §3.11, not implemented).
  - `/config/igos/igos-cloud-proxy/.reg.key` (registration PIN) is mode
    0644: readable by every local user. Should be 0600, and deleted after a
    successful registration.
  - The TPM is a firmware TPM (OP-TEE). On unfused (HS-FS) parts its root
    secret may not be unique to the device; listed as open in the TPM-PKI
    design (OP-TEE HUK status). Until confirmed, TPM sealing is only as
    strong as that.

### 2.7 Z8: unauthenticated time (Devices, Medium)

- Factory NTP: `0-2.pool.ntp.org`, no NTS. Chrony on .165 syncs from pool
  servers. An attacker on the path can move the clock.
- Time decides: certificate validity (TLS, IPsec, RadSec), temporary
  accounts (`valid-until`), TOTP codes, GUI session lifetimes, log order.
- **Fix:** NTS is supported (`service ntp server <x> nts`); ship NTS
  servers by default (for example `time.cloudflare.com`, `nts.netnod.se`),
  keeping the clock floor and fallback sources from
  [igos-clock-design.md](igos-clock-design.md).
- **Done for IOLAN SDX1/2/4 (2026-12-18):** the factory config uses
  `time.cloudflare.com`, `nts.netnod.se` and `ptbtime1.ptb.de` (all with
  `nts`; three independent operators so chrony can outvote one bad source;
  NTS-KE on tcp 4460 checked from the workstation). The pool is dropped:
  `pool.ntp.org` has no NTS, and an unauthenticated source next to NTS ones
  would let an on-path attacker still move the clock. Cost: a network that
  blocks tcp 4460 or udp 123 gets no NTP, and the unit falls back to the
  HTTPS time source of the clock design. NTS checks certificate dates, so a
  unit whose clock is wrong (flat supercap) needs that HTTPS time first;
  chrony's `nocerttimecheck` is not exposed in `service ntp` yet. Not tested
  on a unit; other models and existing units still ship the pool.

### 2.8 Z9: boot integrity and attestation (Devices, Medium, partial)

- In place: signed images (G5; `IGOS_SIGNED_IMAGES=1` builds refuse
  unsigned images), signed boot chain and dm-verity hooks in vyos-build
  (`28-igos-dm-verity.binary`, `29-igos-sign-boot.binary`), TI HS-SE
  support (`IGOS_SECURE=1`, `-fused` u-boot payload).
- Gaps:
  - All of it depends on the build flags and on fused HS-SE parts; .165
    boots `root=UUID=…` with no verity on the command line (lab build).
  - Nothing reports the unit's boot state to PerleCLOUD. Zero trust wants
    the device's posture checked continuously: a TPM quote of the boot PCRs
    sent with the cloud long-poll, and the cloud refusing or flagging units
    that don't match.
- **Fix:** make the secure build the production build; add attestation
  (needs the DevID of Z7).

### 2.9 Z10: flat served networks (Networks, Medium)

- With no firewall, every LAN host, Wi-Fi client and VPN user reaches every
  other host and subnet the router routes. VPN users (IPsec, OpenVPN,
  WireGuard, OpenConnect) get network-level access, not per-application.
- Available: zone-based firewall, VRFs, per-interface rules, WPA-Enterprise
  (RADIUS) for Wi-Fi.
- Gaps: no default segmentation; no device posture check for VPN clients;
  no wired 802.1X/MAB authenticator for LAN ports.
- **Fix options:** default zones (LAN, guest, VPN, WAN) with
  deny-by-default between them; templates for "VPN users reach only these
  hosts"; wired 802.1X on switch-capable models.

### 2.10 Z11: loopback is trusted (Applications, Low)

- Flask (gunicorn) on `127.0.0.1:5000`, plain HTTP, reachable by any local
  process without going through nginx. The GUI accepts cloud sessions only
  from peer 127.0.0.1 (G9 fix), so the check is "came from loopback", which
  any local process satisfies (a valid cloud cookie is still needed).
- Redis on `127.0.0.1:6379` and `::1`, no password (`PING` from the `igos`
  user answers `PONG`). Installed as a dependency of `saml-sso`.
- FRR vty TCP ports on loopback (2601–2623).
- The router API local socket is done right: `/run/api-local.sock` is mode
  0600 root, so its `X-Igos-*` identity headers can only come from root.
- **Fix:** move gunicorn and Redis to Unix sockets with file permissions
  (same pattern as the API socket), or at least a Redis password.

### 2.11 Z12: trust in PerleCLOUD (Governance, Medium, partial)

- In place: cloud roles (G7), tunnel only to the router GUI (G8), cookies
  only on GUI responses (G9), local administrator can turn cloud access off
  (G10), tech-support output masked (G11), cloud GUI sessions logged,
  unsigned images refused for cloud callers (G5).
- Gap: whoever controls PerleCLOUD can still act as administrator on every
  registered unit. That is the purpose of central management, but zero trust
  limits the blast radius.
- **Fix options:**
  - Pin the PerleCLOUD CA (agent uses the system CA store today).
  - Signed commands for high-impact actions (configuration push, reboot,
    image install), verified on the unit with a key separate from the TLS
    key.
  - Optional local policy: "cloud may only read" or "cloud changes need
    local approval" for customers who want it.

### 2.12 Z13: logging and visibility (Visibility, Medium)

- In place: audit logging for API, GUI and cloud actions (with user, level
  and origin); alerting design
  ([igos-alerting-design.md](igos-alerting-design.md)).
- Gaps: factory syslog is local only (`system syslog local`); an attacker
  with root can erase the evidence; no central collection by default.
- **Fix:** remote syslog over TLS in the hardening profile; forward audit
  events to PerleCLOUD (fits central management).

### 2.13 Z14: secrets at rest (Data, Medium, partial)

- In place: config encryption (optional, TPM-bound), TPM-sealed cloud
  token.
- Gaps: config encryption is off by default; the writable overlay is not
  encrypted (design only:
  [igos-overlay-encryption-design.md](igos-overlay-encryption-design.md)).
  A unit taken from a site gives up its VPN PSKs, RADIUS secrets and keys.
- **Fix:** turn config encryption on by default on secure builds; implement
  overlay encryption.

## 3. In place (zero trust controls already done)

| Control | Where |
|---|---|
| No shared API key; API only on a root-only local socket | G1 |
| Per-unit GUI cookie key; permission checked on the server | G2 |
| Every GUI route needs a session; router-changing routes need administrator | G13, G14 |
| User levels enforced by the router, not only the GUI | G15, G19 |
| Temporary accounts expire (`valid-until`, max lifetime) | G16 |
| GUI idle timeout and 8 h maximum session | G20 (not yet verified on a unit) |
| Cloud: roles, GUI-only tunnel, TPM-sealed token, verified TLS | G7–G12, §2.6 |
| Signed images and secure boot chain (secure builds) | G5, §2.8 |
| Post-quantum key exchange (SSH, TLS, IPsec, OpenVPN) | [igos-post-quantum-design.md](igos-post-quantum-design.md) |
| FIPS 140-3 mode | [igos-fips-140-3-design.md](igos-fips-140-3-design.md) |
| MFA available (PAM OTP for SSH and GUI) | §2.4 |
| SMS commands treated as untrusted (token, verb tiers) | [igos-sms-command-gateway-design.md](igos-sms-command-gateway-design.md) |

## 4. Suggested order

1. **Quick wins (days):** Z3 (disable rpcbind and snmptrapd sockets), Z7
   PIN file mode, Z11 Redis password or socket, `dynamic-protection` on by
   default (Z4).
2. **Secure by default (weeks):** Z1 (per-unit or forced-change password),
   Z2 (factory firewall / management on LAN only), Z6 (narrow operator
   defaults), Z8 (NTS by default). These change the factory configuration,
   so they need migration rules for existing units.
3. **Hardening profile (weeks):** document and test a profile that requires
   MFA for administrators (Z5), remote TLS syslog (Z13), config encryption
   (Z14), default zones (Z10).
4. **Longer term:** DevID and mTLS to PerleCLOUD (Z7), boot attestation
   (Z9), signed cloud commands and CA pinning (Z12), overlay encryption
   (Z14).

## 5. How to check on a unit

```
# What listens, on which addresses
sudo ss -tulpn

# Firewall present?
show configuration commands | match firewall

# SSH policy
sudo sshd -T -f /run/sshd/sshd_config | grep -iE "^passwordauth|^authenticationmethods|^maxauthtries"

# Operator command policy
show configuration commands | match command-policy

# Time sources and NTS
chronyc -n sources; chronyc -N authdata

# Boot integrity
cat /proc/cmdline; ls /usr/share/vyos/keys/

# Loopback services
redis-cli -h 127.0.0.1 ping
ls -l /run/api-local.sock /config/igos/igos-cloud-proxy/
```

## 6. Change log

| Date | Change |
|---|---|
| 2026-12-08 | Document started: holes Z1–Z15 from code review and 10.10.50.165. |
| 2026-12-09 | Z1 corrected: per-device NVMEM sticker password exists; shared `igos` only when the cell isn't programmed (or x86, or chosen at install). |
| 2026-12-17 | Z2, Z3: design started in [igos-default-firewall-design.md](igos-default-firewall-design.md) (per-model factory firewall, rules-based or zone-based, profiles edge / device server / device server + Wi-Fi; migration for existing units; mask rpcbind/snmptrapd; auto-open ports later); also seen on 10.10.200.6. |
