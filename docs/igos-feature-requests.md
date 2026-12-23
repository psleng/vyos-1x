# igOS Feature Requests (tracking)

Status: **Open — collecting requests (2026-11-18)**

Scope: feature requests and gaps for igOS (vyos-1x and related repos) that
don't yet have a design document of their own. Each entry records the
request, what the code supports today, and a proposed approach. When an
entry grows into real work, give it its own `igos-<topic>-design.md` and
leave a pointer here.

---

## 1. Summary

| ID | Feature | Area | Repos | Status |
|---|---|---|---|---|
| F1 | Bind an OpenVPN client certificate to a user (username must match certificate CN) | VPN / OpenVPN | vyos-1x | Proposed |
| F2 | Make the REST API form handler tolerate newer starlette (`_get_form` accepts extra keyword arguments) | HTTP API | vyos-1x | Deferred — do with the next vyos-http-api-tools bump |
| F3 | Web CLI in the GUI, at the privilege level the user logged in with | GUI / CLI | flask-react-dev, image build (vyos-build) | Proposed — GUI page largely built; ttyd and security pieces missing |
| F4 | Relative URLs in the modem-firmware and ISO image catalogs, so customers can host both on a private network | Updates | vyos-1x, vyos-build (catalog tools), ISO catalog publishing | Proposed |
| F5 | Catalog freshness: refuse an older signed catalog (replay) with an `issued` high-water mark | Updates / security | vyos-1x, vyos-build (catalog tools) | Proposed |
| F6 | Sign the ISO image catalog, and check the version `add system image latest` actually installs | Updates / security | vyos-1x, ISO catalog publishing | Proposed |
| F7 | Re-issue the firmware root CRL on a schedule (live CRL expires 2027-01-06 15:33 UTC) | Updates / operations | firmware signing key repository, publishing | **Due before 2027-01-06** |
| F8 | Size `/tmp` and `/var/tmp` by RAM, keep large temporary data off RAM, and protect the cellular stack under memory pressure | System / reliability | vyos-build, vyos-1x | Proposed |
| F9 | Clean up the Splunk output (`service monitoring telegraf splunk`): token handling, TLS CA, error text, smoketest | Monitoring | vyos-1x | Proposed — low priority until a Splunk customer needs it |
| F10 | GUI scheduler survives clock steps: a forward step must not freeze Flask, a backward step must not stall its jobs | GUI / reliability | flask-react-dev | Implemented in flask-jf (`fddefedd`); to be tested on a unit |
| F11 | Local password lifecycle: complexity policy on by default, forced change of the factory password, expiry, history, lockout | Identity / security | vyos-1x, flask-react-dev, perle-graphql, vyos-build | Proposed |
| F12 | Usable two-factor (TOTP) for local users: self-enrollment in the GUI, verified before it is enforced, recovery codes, a recognisable app entry, MFA required for administrators | Identity / GUI | vyos-1x, flask-react-dev | Proposed |

---

## 2. F1 — Bind an OpenVPN client certificate to a user

**Request.** In OpenVPN server mode, tie each client certificate to one user,
so a connection is accepted only when the user authenticating is the user
the certificate was issued to.

### 2.1 What exists today

Per-certificate configuration is keyed by the certificate Common Name (CN):

- `interfaces openvpn <if> server client <name>`: `<name>` is the client
  certificate's CN (`interface-definitions/interfaces_openvpn.xml.in`). It
  generates a client-config-dir file `/run/openvpn/ccd/<if>/<name>`
  (`data/templates/openvpn/client.conf.j2`) with the fixed `ip`, `subnet`
  (iroute), `push-route` and `disable` settings for that client.
- `server reject-unconfigured-clients` sets `ccd-exclusive`: only
  certificates whose CN is listed under `server client` may connect, even if
  the CA signed others. This acts as a per-user allow-list.
- `server client <name> disable` blocks one client; `tls crl` revokes
  certificates.
- `server mfa totp` loads the `openvpn-otp` plugin. `interfaces_openvpn.py`
  creates one TOTP secret per `server client <name>` in
  `/config/auth/openvpn/<if>-otp-secrets`. The client then authenticates
  with username `<name>` and the TOTP code as the password.

### 2.2 Gap

- **The username is never checked against the certificate.** The TOTP
  plugin checks only that the username/code pair is valid. A client holding
  alice's certificate who also has bob's TOTP code authenticates
  successfully, and gets alice's CCD settings, which are keyed by CN.
  Holders keep their TOTP secrets to themselves, so this is a missing
  enforcement rather than an open door, but nothing actually binds the
  certificate to the user.
- **No password authentication in server mode.** There is no check against
  local users, RADIUS or LDAP. `authentication username/password` is
  client-mode only, and server mode rejects it (`interfaces_openvpn.py`).
- The only workaround is raw `openvpn-option` (`auth-user-pass-verify`
  script or PAM plugin). The CLI does not validate it, it is not migrated,
  and it is easy to get wrong.

### 2.3 Proposed approach

1. New server option, for example
   `set interfaces openvpn <if> server username-match-certificate`
   (final name to be decided).
   - Render an `auth-user-pass-verify <script> via-env` that accepts the
     connection only when `$username` equals `$common_name`. Add
     `script-security 2`.
   - Requires the client to send a username: either with `mfa totp`, or with
     a password back end (item 2). Reject the option in `verify()` when
     there is nothing that asks for a username.
   - Keep the plugin order so TOTP and the match check both have to pass.
     Alternatively, do the comparison in a `client-connect` script, which
     runs after all authentication.
2. Optional, separate: server-side password authentication
   (`server authentication local-users | radius`), so that "user" can mean a
   real account and not only a TOTP identity. Larger; would need its own
   design.
3. Optional: `x509-username-field` selection (CN, or a SAN/e-mail field) for
   PKIs that don't put the user name in the CN.

### 2.4 Tests

- Smoketest: server with `mfa totp` and the new option; a client with
  certificate CN `alice` authenticating as `alice` connects, and as `bob` is
  rejected (log shows the reason).
- `verify()` rejects the option without an authentication method that
  supplies a username.
- Without the option, behaviour is unchanged.

### 2.5 Open questions

- Option name and location (`server` vs `server mfa` vs a new
  `server authentication` node).
- Case sensitivity of the comparison (CN `Alice` vs username `alice`).
- Whether the GUI should expose it.

---

## 3. F2 — REST API form handler: tolerate newer starlette

**Request.** Make the REST API's form handling robust against an upgrade of
the API's Python libraries (vyos-http-api-tools), so that an upgrade can't
break every form-based REST request, including the GUI's.

### 3.1 What exists today

- `src/services/api/rest/routers.py`, `MultipartRequest._get_form()`,
  overrides starlette's private `Request._get_form()` so it can turn form
  posts (`data=` + `key=`) into JSON for the endpoint models. Its signature
  accepts only `max_files` and `max_fields`.
- This code comes from upstream VyOS; it isn't igOS-specific.
- Units ship starlette 0.41.3 (fastapi 0.115.5) from vyos-http-api-tools,
  which calls `_get_form(max_files=..., max_fields=...)`. This works today.
- Upstream check (2026-11-27): `vyos/vyos-http-api-tools` `rolling` still
  pins fastapi 0.115.5 / starlette 0.41.3. Its 2026 updates (pyjwt,
  python-multipart, anyio, graphql-core) didn't touch fastapi or starlette,
  and no fastapi/starlette bump PR is open. Upstream vyos-1x `current` has
  the same `_get_form` signature, so it's exposed in the same way.

### 3.2 Gap

- Starlette 0.44.0 and later call `_get_form(..., max_part_size=...)`.
  The override doesn't accept that argument, so it raises `TypeError` and
  **every form-encoded REST request fails with 400**. JSON requests are not
  affected.
- Nothing breaks until vyos-http-api-tools is bumped to a fastapi/starlette
  that includes 0.44.0+, but then the failure is total and the first symptom
  would be the GUI's API calls failing.

### 3.3 Proposed approach

1. Add `**kwargs` to the override's signature (or an explicit
   `max_part_size` that is passed to the multipart parser where the
   installed starlette supports it). This is a one-line change.
2. Do it when vyos-http-api-tools is bumped, or at the next upstream merge
   if upstream hasn't already fixed it. Check upstream first to avoid a
   merge conflict.

### 3.4 Tests

- A unit test that calls `MultipartRequest._get_form()` with an extra
  keyword argument (`max_part_size=...`) and gets the converted form back.
- A form POST to `/retrieve` (`data=` + `key=`) returns 200 with the new
  libraries installed. Run it on a unit after the bump.

### 3.5 Open questions

- Whether upstream has already changed this override by the time we bump.

---

## 4. F3 — Web CLI in the GUI

**Request.** Customers run CLI commands from a terminal window in the GUI.
Each user gets the CLI **at the privilege level they logged in with**:

- **administrator** → full CLI, including `configure`;
- **operator** → operational mode only (and only the commands their operator
  group's command policy allows).

Security requirements are in `igos-gui-security-findings.md` G6; this entry
is the feature view. **Prerequisite:** G2 (per-unit cookie-signing key,
permission from the server-side session) must ship first; otherwise a
forged administrator cookie would give a terminal.

### 4.1 What exists today (flask-react-dev, checked 2026-11-27)

- `main`:
  - terminal page `react/src/components/cli-ui/XTerm.tsx` at `/cli`, plus a
    full-screen `/web-cli`. It's an xterm.js terminal speaking ttyd's
    protocol, with recording and save-to-file;
  - nginx `location /cli/shell/ws` → `127.0.0.1:7681`; Flask `/cli/shell`
    and `/cli/shell/token` proxy to ttyd (administrator only);
  - the toolbar button is switched off (`{false && …}` in
    `MainLayout.tsx`); the pages can still be reached by URL and search.
- Branch `origin/web-cli` (Duc Nguyen, March 2026): 13 commits, 3 files
  (`XTerm.tsx`, `xterm.css`, `MainLayout.tsx`). It turns the button on and
  blocks `configure` unless an "Allow configure" box is ticked. It is 1,282
  commits behind `main` but a trial merge has no conflicts. The local copy
  is from 2026-03-25; ask the author whether there is newer work.
- **Missing:** ttyd itself (no package, unit or build step; Debian has it
  only in forky/sid), and all of G6's security pieces. On a unit today the
  WebSocket gets 502 and the page keeps trying to reconnect.

### 4.2 Gap: GUI level vs. router level

The GUI and the router decide a user's level separately, and they can
disagree:

| GUI login | GUI level comes from | Router account level |
|---|---|---|
| Local account via PAM, no RADIUS level | **administrator** by default, unless Flask's database records a lower level (`login_pam` in `flask/app/auth/routes.py`) | admin, or operator if `system login user <u> operator group <g>` is set |
| RADIUS via PAM | privilege level: ≥10 administrator, ≥5 operator+, else operator | set by the router's RADIUS mapping (separate thresholds) |
| SAML | IdP role: admin / super_operator / operator | JIT account role (`system login saml jit`) |
| Flask database only | database | **no router account** |

The GUI also has an **operator+** level that has no direct equivalent in a
router shell.

The `configure` block on the `web-cli` branch runs only in the browser and
can be bypassed, so it can't enforce the level.

### 4.3 Proposed approach

Level rule: **the CLI runs at the lower of the GUI level and the router
account level**, enforced on the router, never in the browser.

1. **Package ttyd ≥ 1.7.0** for the image (vyos-build), as a systemd service
   on a Unix socket with `-W -O -H X-Igos-User` (G6 item 1).
2. **nginx + Flask** (G6 items 2–3): `auth_request` to a Flask endpoint that
   checks the session, the `Origin`, and returns the user **and the GUI
   level** (for example `X-Igos-User`, `X-Igos-Level`); nginx always
   overwrites those headers.
3. **Wrapper** run by ttyd (G6 item 4):
   - check the user name, and refuse users with no router account;
   - GUI level administrator → `exec login -f <user>`. The router account
     decides: an admin account gets the full CLI, an operator account gets
     operational mode. So a GUI administrator whose router account is an
     operator still gets only operational mode;
   - GUI level operator or operator+ → start the **operational-mode-only**
     shell, even if the router account is an admin. Use the same restricted
     shell that `system login user <u> operator` gives. If that can't be
     forced per session, refuse the CLI for that user rather than give a
     full shell.
   - Because it's a real login session, `who`/`last`, AAA accounting,
     `system login timeout` and the commit log all name the user.
4. **GUI:**
   - merge or rebase the `web-cli` branch;
   - `wss://` URL derived from the page;
   - show the button to every level that may use the CLI, not only
     administrator. Flask's `/cli/shell` routes currently require
     administrator; widen them to match;
   - keep "Allow configure" only as a convenience for administrators; hide
     it for operators.
5. **PerleCLOUD:** not supported until igos-cloud-proxy forwards WebSockets
   and passes the cloud user's role (cloud doc §0.6, §16; G7). Until then,
   cloud users are refused (the GUI user `PerleCLOUD` has no router
   account).

### 4.4 Tests

- No cookie → 401/403 on `/cli/shell/ws` (curl check in G6).
- Admin on both sides → full CLI; `configure`, `commit` works; `show system
  commit` and `who` show the user.
- Operator on both sides → operational mode only; `configure` not
  available; commands outside the operator group's policy refused.
- GUI administrator with a router operator account → operational mode only.
- GUI operator (or operator+) with a router admin account → operational
  mode only.
- Flask-database-only user → refused.
- WebSocket from a different `Origin` with a valid cookie → refused.
- Logout or idle timeout ends the terminal session.

### 4.5 Open questions

- **operator+**: proposed to get the operator CLI (operational mode only).
  Confirm, or decide whether operator+ should get more.
- How to force an operational-mode-only shell for an admin account (§4.3
  item 3), or whether to refuse instead.
- GUI default of administrator for local PAM users with no level (§4.2):
  should the GUI instead derive the level from the router account (as
  `check_permission()` does with group `vyattacfg`)? That would remove most
  mismatches. Track in the GUI security/accounting work.
- TACACS/RADIUS-mapped users: confirm `login -f` works and accounting
  records are sent.
- Ending terminals when the GUI session ends (logout, idle, reboot).
- Where ttyd, its unit and the wrapper are packaged.

---

## 5. F4 — Relative URLs in the update catalogs (self-hosted mirrors)

**Request.** Customers on private networks need to host the modem-firmware
catalog and the ISO image catalog themselves, without re-signing anything.

### 5.1 What exists today

- **Modem firmware.** `modem-firmware.json` is signed (`.sig` + `.crl`), and
  every release `url` is absolute
  (`https://download.perle.com/Engineering/updates/igos/cloud/modem-firmware/telit/...`).
  The generator builds it as `base_url + "/" + relative path`
  (vyos-build `scripts/firmware-build/build.py`, `add_catalog_release`), and
  `wwan-firmware-sign` checks that every URL starts with the base URL. The
  router's `parse_catalog` (`python/vyos/utils/wwan/interfaces_wwan_firmware.py`)
  refuses any `url` that is not absolute HTTP(S).
- **ISO images.** The catalog at `system update-check url` lists `version`
  and an absolute `url`. It is used for update notices and by
  `add system image latest`. The ISO itself is checked with its `.minisig`.
- Archive integrity does not depend on location: each archive's SHA-256 is
  pinned in the signed catalog, and each ISO has its own minisign signature.

### 5.2 Gap

A signature covers a file's contents, not where it is served from, so a
customer can copy the catalog with its `.sig` and `.crl`. But to serve the
archives from their own server they must edit the absolute URLs, which
breaks the signature. Self-hosting the modem catalog is not possible today;
private-network customers can only use standalone signed archives
(`update firmware wwan <wwanN> archive <path>`).

### 5.3 Proposed approach

1. **Router (vyos-1x).** Accept a relative `url` and resolve it against the
   catalog's own URL (`urljoin`). Refuse anything that leaves the catalog's
   directory or uses another scheme. Keep accepting absolute URLs. Do the
   same for the ISO catalog (latest-image helper, `compare_system_version`).
2. **Generator (vyos-build).** Write release URLs relative to the catalog
   (`telit/FN920C04-WW/1.10/M0V.060002/<archive>.tar`); relax the signing
   tool's base-URL check. The ISO catalog writer does the same.
3. **Rollout order.** Routers in the field reject relative URLs, and one bad
   URL fails the whole catalog. Ship step 1 first, then publish the
   relative-URL catalogs at **new file names** (for example
   `modem-firmware-v2.json`, possibly `"schema": 2`) and make them the default
   in new images. Keep the existing absolute-URL files published, unchanged,
   for older images.
4. Mirroring then becomes copying the directory (catalog, `.sig`, `.crl`,
   archives) and pointing `system update-check ... url` at it.

**Stopgap (vyos-1x only).** A `mirror <base-url>` option that replaces the
scheme and host of the signed absolute URLs after verification. Works with
today's catalogs, but is one more setting for customers.

### 5.4 Tests

- A catalog with relative URLs fetched from two different hosts installs
  the same archive; the SHA-256 is still enforced.
- `../`, absolute paths and other schemes in a relative `url` are refused.
- Absolute-URL catalogs keep working.

### 5.5 Open questions

- New file name vs. `"schema": 2` for the relative-URL catalogs.
- Whether to also ship the `mirror` stopgap.
- Who generates the ISO catalog today (not found in vyos-build or
  nexus-build).

---

## 6. F5 — Catalog freshness (replay protection)

**Request.** A router must not accept an older signed catalog after it has
seen a newer one.

### 6.1 What exists today

- The modem catalog signature proves Perle made it, but not that it is the
  latest. It contains only `{"schema": 1, "cellular-firmware": [...]}`; no
  date, sequence or expiry.
- The CRL has rollback protection: `_record_revocations` keeps the highest
  CRL number seen in `/config/firmware-signing/revocations.json`. The CRL is
  a separate file and is not tied to a catalog.
- Fixed 2026-12-10: when the running firmware is not in the catalog,
  `update firmware wwan` treats the target like a downgrade (asks on a
  terminal; `now` and the API refuse). Before that, an old catalog that
  omitted the running release flashed without the downgrade guard.

### 6.2 Gap

Anyone who controls the download server, a mirror, or an `http://` catalog
URL can serve an older genuinely-signed catalog: hide new releases,
re-offer withdrawn firmware, and suppress update notices.

### 6.3 Proposed approach

1. **Generator.** Add an increasing `"issued"` value (UTC build time,
   `YYYYmmddHHMMSS`) inside the signed JSON. Routers in the field ignore
   unknown top-level keys, so this can be published first.
2. **Router.** After the signature check, compare `issued` with the highest
   value accepted so far (kept in `/config`, like the CRL floor): higher →
   accept and store; equal with the same content → accept; lower, or equal
   with different content → refuse. Accept a catalog without `issued` only
   while no floor has been stored.
3. **Seed new units.** Ship an initial floor in the image (the catalog's
   `issued` at image build time), so a fresh unit never accepts anything
   older than its own image.
4. **Mirrors (F4).** A lagging mirror is refused on routers that saw a newer
   catalog; the error must say the mirror is behind.

### 6.4 Tests

- Newer accepted and stored; older refused; same value with different
  content refused; the cached copy still loads.
- Floor survives reboot and image upgrade.

### 6.5 Open questions

- Date vs. sequence number (date proposed: no counter to keep in the build).
- Whether to warn when the catalog is older than N days (needs a correct
  router clock).

---

## 7. F6 — Signed ISO image catalog

**Request.** Protect the ISO image catalog the same way as the modem
catalog.

### 7.1 What exists today

- `compare_system_version` (`python/vyos/utils/update_status.py`) and the
  latest-image helper used by `add system image latest`
  (`src/op_mode/image_installer.py`) read `[0].version` and `[0].url` from
  the JSON with no signature check.
- The ISO is checked with minisign. Builds made with `IGOS_SIGNED_IMAGES=1`
  refuse a missing or invalid signature; other builds ask.

### 7.2 Gap

Whoever controls that JSON can show fake "update available" notices, hide
real updates, and make `add system image latest` install an **older genuine
Perle image** labelled as a newer version: its signature is valid, and the
version shown comes from the JSON, not the ISO.

### 7.3 Proposed approach

1. **Check the installed version (router only).** After the signature
   check, read the version inside the downloaded ISO. For `latest`, refuse it
   if it does not match the advertised version, and treat an older version
   like a downgrade (confirm on a terminal, refuse with `now`). Closes the
   downgrade even while the JSON is unsigned.
2. **Sign the JSON** with the firmware signing root (`.sig` + `.crl`), verify
   it before reading `version`/`url` (reuse `verify_file` and `load_catalog`),
   and add the F5 `issued` floor. Closes fake and hidden notices.
3. Use relative URLs (F4) so signing does not prevent self-hosting.

### 7.4 Tests

- `latest` pointing at an older signed ISO is refused with `now` and asks on
  a terminal.
- Advertised version different from the ISO's own version is refused.
- Unsigned or tampered JSON is refused once signing is required.

### 7.5 Open questions

- Same signing root as modem firmware, or a separate one for images.
- Transition for images that still expect an unsigned JSON.

---

## 8. F7 — Scheduled CRL re-issue

**Request.** Keep the firmware root CRL current, so routers keep accepting
the modem catalog.

### 8.1 What exists today

- The router refuses any CRL outside its validity window
  (`last_update <= now < next_update`, `_validated_crls`), for the catalog
  and for the cached copy.
- The live `modem-firmware.json.crl` was issued 2026-12-07 15:28 UTC, with
  next update **2027-01-06 15:33 UTC** (30 days).
- The signing tool only copies the CRL from the key repository ("CRLs are
  refreshed independently"). The `.crl` next to each archive is frozen at
  signing time.

### 8.2 Gap

Nothing re-issues the CRL. After 2027-01-06 every router rejects the
catalog (update checks and catalog installs stop everywhere at once), and
standalone archive installs from a URL fail the same way.

### 8.3 Proposed approach

1. A scheduled job (well inside 30 days, for example weekly) re-issues the
   CRL with the root key, increments its CRL number, and republishes
   `modem-firmware.json.crl` and every archive's `.crl`.
2. Monitor the published CRL's next-update date; alert at least 7 days
   before expiry.
3. Consider a longer CRL lifetime if the root key's custody makes frequent
   re-issue hard.

### 8.4 Tests

- A router accepts the catalog with the re-issued CRL; the CRL number floor
  increases.
- A router refuses an expired CRL with a clear message.

### 8.5 Open questions

- Who owns the job, and where the root key used for CRL signing lives.

---

## 9. F8 — Memory-safe temporary filesystems

**Request.** A large temporary file must not be able to starve the unit.
Size the RAM-backed temporary filesystems for the machine they run on,
keep large temporary data on flash, and protect the cellular stack if
memory runs short anyway.

### 9.1 What exists today

- live-boot's `9990-fstab.sh` adds `tmpfs /tmp` and `tmpfs /var/tmp` to
  `/etc/fstab` at boot with no `size=`, so each defaults to **50% of RAM**.
  Together they can take all of RAM, and the units have no swap.
- The script only adds the lines when fstab doesn't already have them.
- Any shell user can write to both. `add system image` is not affected: it
  downloads to `/var/cache/vyos/image-downloads` on flash.
- On a 1.8 GB unit (10.10.50.165) the system uses about 900 MB at rest.

### 9.2 Gap

Observed 2026-12-10 on 10.10.50.165: loading a 280 MB compressed container
image with `podman load` filled `/var/tmp` with 849 MB of temporary layer
copies. Available memory fell to 175 MB and the load average rose to 24.
tmpfs pages cannot be reclaimed without swap, so the unit starved:
`qmi_wwan ... nonzero urb status received: -EPIPE` USB stalls on the modem,
then ModemManager crashed twice (SEGV, ABRT) and the cellular link cycled.
Freeing `/var/tmp` recovered the unit.

### 9.3 Proposed approach

1. **Size by RAM (vyos-build).** Ship `/etc/fstab` lines with percentage
   sizes, which the kernel resolves on each machine at mount time:
   `tmpfs /tmp tmpfs nosuid,nodev,size=10% 0 0` and
   `tmpfs /var/tmp tmpfs nosuid,nodev,size=15% 0 0` (25% of RAM together).
   live-boot then leaves them alone.

   | RAM | `/tmp` | `/var/tmp` | Total |
   |---|---|---|---|
   | 1 GB | ~100 MB | ~150 MB | ~250 MB |
   | 2 GB | ~190 MB | ~280 MB | ~470 MB |
   | 4 GB | ~400 MB | ~600 MB | ~1 GB |
   | 8 GB | ~800 MB | ~1.2 GB | ~2 GB |

   Alternative: a boot-time oneshot that measures the resting system and
   remounts with `size = (RAM - baseline) x 50%`, split between the two,
   with a 64 MB floor each. More precise, more moving parts.
2. **Large temporary data on flash (vyos-1x).** Point podman's temporary
   directory (`image_copy_tmp_dir` in `containers.conf`) at the persistence
   partition. Consider moving `/var/tmp` to flash altogether; by convention
   it holds larger temporary files that survive reboots. `/tmp` stays in RAM
   with the cap above.
3. **Protect the cellular stack (vyos-1x).** `MemoryMin=` and a negative
   `OOMScoreAdjust=` for ModemManager and igos-wwan-manager, so other
   processes give way first.
4. **Early warning.** Alert when a tmpfs passes ~80% of its size, through
   the alerting design (`docs/igos-alerting-design.md`).

### 9.4 Tests

- `fallocate`/`dd` a file larger than the `/tmp` cap: the write fails with
  "No space left on device"; available memory stays above the baseline;
  ModemManager and the cellular link are unaffected.
- `podman load` of a 280 MB image on a 2 GB unit with cellular up: completes
  (temporary data on flash); no `-EPIPE`, no ModemManager restart.
- Fresh boot on 1 GB, 2 GB and 4 GB units: `findmnt /tmp /var/tmp` shows
  the expected sizes.
- Memory pressure (a process allocating until refused): ModemManager and
  igos-wwan-manager survive.

### 9.5 Open questions

- Percentages vs. a measured-baseline formula.
- `/var/tmp` on flash: eMMC wear from occasional large writes vs. RAM
  safety.
- Whether any component relies on `/var/tmp` being RAM (speed, or cleared
  at boot).

---

## 10. F9 — Splunk output clean-up

**Request.** Make the Splunk metrics output safe and tested enough to offer
to a customer who runs Splunk. Review of 2026-12-11; nothing here has been
run against a Splunk server.

### 10.1 What exists today

This is unchanged upstream VyOS code, with no igOS-specific parts.

- `service monitoring telegraf splunk url <url> authentication token
  <token> [authentication insecure]` (`interface-definitions/
  service_monitoring_telegraf.xml.in`, `vrf` supported).
- `src/conf_mode/service_monitoring_telegraf.py` requires `url` and `token`.
- `data/templates/telegraf/telegraf.j2` renders an `[[outputs.http]]`
  section posting Splunk HTTP Event Collector (HEC) metrics
  (`data_format = "splunkmetric"`, `splunkmetric_hec_routing = true`).
- `data/templates/telegraf/syslog_telegraf.j2` widens the syslog feed to
  `*.info` when Splunk (or Loki) is configured.
- Logs can also reach Splunk through `system syslog remote` (RFC 5424, TCP,
  `tls` block).

### 10.2 Gap

- **No test.** `smoketest/scripts/cli/test_service_monitoring_telegraf.py`
  covers InfluxDB and Loki, not Splunk.
- **Token written into the config file.** The template inlines
  `Authorization = "Splunk <token>"`. The InfluxDB output avoids this
  (`token = "$INFLUX_TOKEN"`, from the environment).
- **TLS has only an off switch.** `insecure` skips verification entirely;
  there is no CA file, certificate pinning or client certificate.
- **Wrong error text.** The check says "Authentication "organization and
  token" are mandatory!", copied from InfluxDB; Splunk has no organization.
- **Token reused as the channel ID.** `X-Splunk-Request-Channel` is set to
  the token; HEC expects a unique GUID per sender.
- **No routing options.** No CLI setting for index, source or sourcetype.
- **Metrics only.** No logs or alerts go through HEC (logs need the syslog
  route), and no igOS-specific metrics (cellular, GPS) are sent.
- **Post-quantum not covered.** Telegraf is a Go program, so
  `system openssl tls-groups` does not apply to it. Add it to the exposures
  table in [igos-post-quantum-design.md](igos-post-quantum-design.md) once
  the Go version in the image is checked (Go 1.24+ offers `X25519MLKEM768`
  by default).

### 10.3 Proposed approach

1. Smoketest `test_04_splunk`: set `url` and `token`, commit, check the
   rendered `outputs.http` section and the headers; missing `url` or
   `token` refused.
2. Pass the token through the environment as InfluxDB does, so it is not in
   `telegraf.conf`.
3. Fix the error text; generate a per-unit GUID for the channel header.
4. Add `authentication ca-certificate <pki name>` (and optionally a client
   certificate) mapped to `tls_ca` / `tls_cert` / `tls_key`; keep
   `insecure`, and warn when it is set.
5. Optional `index`, `source` and `sourcetype` leaves.
6. Optional, if a customer asks: a HEC log/alert output on the alerting
   dispatcher ([igos-alerting-design.md](igos-alerting-design.md)), instead
   of relying on remote syslog.

### 10.4 Tests

- Smoketest above, plus a CA-certificate case checking `tls_ca` in the
  rendered config.
- Commit refused without `url` or `token`; the message names the Splunk
  fields.
- Against a Splunk (or HEC mock) endpoint: metrics arrive in the chosen
  index; a bad token is refused; a wrong CA is refused.
- `grep` of `/run/telegraf/telegraf.conf` finds no token.

### 10.5 Open questions

- Is there a Splunk customer, and do they want metrics, logs or alerts?
- Does the Telegraf in the image ship the `splunkmetric` serializer and
  which Go version built it?
- Whether syslog over TLS is enough and the HEC work can be dropped.

---

## 11. F10 — GUI scheduler survives clock steps

**Request.** A step of the system clock must not freeze or exhaust the
memory of the GUI (flask-react-web). Found 2026-12-15 on 10.10.50.165.

### 11.1 What exists today

- `flask/app/scheduler/__init__.py` registers every background job with
  `trigger="interval"` (`schedule_jobs`), with `coalesce=True`,
  `max_instances=1` and a short `misfire_grace_time`. The intervals come from
  `flask/app/config/scheduler_constants.py` and include 5 s
  (`refresh_cloud_sessions`) and 10 s (`fetch_os_config`).
- APScheduler 3.11.0 with Flask-APScheduler 1.13.1; gunicorn runs the app
  with the gevent worker, so the scheduler thread is a greenlet.
- A unit starts Flask before NTP has synchronised, with the clock at the
  saved time or the image build time (`docs/igos-clock-design.md`). The first
  NTP, GNSS, cellular or HTTPS time then steps the clock forward.

### 11.2 Gap

- **Forward step.** `Job._get_run_times` walks every missed run, one per
  interval, building a list before `coalesce` collapses it. Reproduced by
  starting Flask with the clock at 1982 and stepping to the real time: the
  worker grew about 64 MB every 15 s at 55-75 % CPU and stopped answering
  HTTP. A stack dump (`SIGSEGV` with `PYTHONFAULTHANDLER=1`) was in
  `apscheduler/triggers/interval.py:get_next_fire_time`, called from
  `_get_run_times`. The loop is CPU-bound, so under gevent it blocks the
  whole worker.
- **Size of the risk (estimates from the measured rate, not tests).** A step
  of hours is harmless. About a month freezes the GUI for tens of seconds,
  three months for about a minute and a few hundred MB, and a year for
  minutes and about 1 GB, which can exhaust this unit's 1.8 GB. It happens
  after a long power-off with a dead RTC (the supercap lasts about a day) and
  on a first boot of an image built months earlier.
- **Backward step (not tested).** Jobs are scheduled for the old future time,
  so they probably stop until the clock catches up. With the clock stepped
  back 90 days on a running Flask, the worker's memory and CPU stayed flat,
  consistent with jobs not running.
- Not caused by the clock design itself: a modem time of 1980 (fixed in
  vyos-1x, `wwan: ignore implausible modem network time`) was only the
  trigger that exposed it.

### 11.3 Approach (implemented in flask-react-dev, branch flask-jf, `fddefedd`)

- `flask/app/scheduler/clock_step.py` has `ClockStepSafeIntervalTrigger`, an
  `IntervalTrigger` that, when the previous fire time is more than two
  intervals behind `now`, jumps to the latest boundary at or before `now`.
  `coalesce` ran the missed runs once anyway, so nothing is lost. Every
  interval job uses it: `schedule_jobs` and the four reschedules in
  `socket_manager.py`.
- `ClockStepWatchdog` runs in its own thread (a job of the scheduler would be
  stalled by the same step), every 2 s. When wall-clock time and
  `time.monotonic()` differ by 2 s or more it logs the step, moves every
  job's `next_run_time` back by a backward step, and wakes the scheduler. A
  forward step needs no job moved, since the trigger handles it.
- Not done: a memory limit for `flask.service`. The worker steadies at about
  154 MB (about 185 MB with the gunicorn master) and the smallest designs
  can give the GUI 100 MB, so the limit is part of the plan in
  `igos-gui-design.md`. The "stop-sigterm timed out" message is by design in
  `builds/FILES/DEBIAN/flask.service` (`TimeoutStopSec=2s`), not a defect.

### 11.4 Tests

- `flask/app/test/test_clock_step.py` (pytest): the trigger returns a time
  just after `now` for a previous fire time a year behind, and APScheduler's
  `_get_run_times` returns one run in well under a second; the watchdog moves
  jobs back for a backward step, only wakes the scheduler for a forward step,
  skips paused jobs, and ignores small slews. Run against APScheduler 3.11.0,
  and they fail with the plain `IntervalTrigger`.
- Still to do, on a unit: start Flask with the clock set to the build date
  (and to 1982), step it forward by days, weeks and months, and confirm HTTP
  stays up and memory stays flat; then step it back and confirm jobs still
  run (`/var/log/flask-react-web` shows `[job] executed`).

### 11.5 Open questions

- Whether to also delay the first scheduled run until the clock is trusted
  (`vyos-clock.py status`).
- Whether other flask-react-dev code keeps its own timers or timestamps that
  a clock step breaks (web sessions, idle timeouts, cloud session refresh).

---

## 12. F11 — Local password lifecycle (reset and rotation policy)

**Request.** A password policy for local users that onboarding sets up and
the router enforces: not only complexity at the time a password is set, but
a forced change of the factory password, optional expiry, reuse limits and
lockout after repeated failures. Asked 2026-12-18 while reviewing the
factory defaults for the IOLAN SDX models. Related: Z1 and Z4 in
[igos-zero-trust-design.md](igos-zero-trust-design.md).

### 12.1 What exists today

- **Onboarding** (`flask/app/core/api/http/srv/onboarding.py`, router side
  the `SetIgosOnboarding` mutation in perle-graphql) sets the first password
  and the time zone. With "enhanced security" ticked it writes
  `system login enhanced-policy password` with `minimum-length`,
  `minimum-uppercase`, `minimum-digit` and `minimum-special` (vyos-1x
  defaults 9, 1, 1, 1); unticked, it removes the node.
- **Enforcement** is in `system_login.py` (`verify()`,
  `password_policy_check()`): a plaintext password set on commit is checked
  against that policy (and cracklib). The policy applies only when the node
  exists, and no model's `default-config` has it.
- **Who may reset passwords:** the `password-reset` flag on an
  `operator-group` (operator+ in the GUI) lets members set operator users'
  passwords. It is a permission, not a policy. The SDX factory configs have
  it on `super-operator` since 2026-12-18; the other models do not.
- **Factory password:** while `encrypted-password` is `!`, `system_login.py`
  applies the NVMEM sticker password, or `igos` when the cell is blank,
  without writing it to the config (Z1).

### 12.2 Gap

- **No expiry or maximum age.** Local passwords never expire (`chage -l igos`
  on 10.10.50.165). There is no `chage` handling in vyos-1x and nothing in
  `system_login.xml.in` for it.
- **No forced change of the factory password.** The sticker or `igos`
  password is applied as a normal, non-expired password; the comment at
  `system_login.py:788` says forced change on first login is "a separate
  enforcement stage", which does not exist. Onboarding changes it through
  the GUI, but the router does not require that, so SSH or the serial
  console with the factory password keeps working until someone changes it.
- **No history (reuse limit) and no lockout** after failed logins for local
  users (`sshguard` covers SSH only, `igos-default-firewall-design.md`
  §4.10; no `pam_faillock` or `pwhistory` configuration found).
- **Complexity is opt-in.** A unit that skips the "enhanced security" box,
  or is reset to factory defaults, has no complexity rules beyond cracklib.

### 12.3 Proposed approach

1. **Default policy.** Ship `system login enhanced-policy password` with the
   defaults in every model's `default-config` (SDX first), so a factory
   reset keeps the rules, and let onboarding only tighten them.
2. **Forced change of the factory password.** A per-user flag (for example
   `system login user <name> authentication must-change`, or `chage -d 0`
   applied by the factory branch of `system_login.py`) cleared when the user
   sets a new password. The GUI login and onboarding must handle the
   "password expired" state; SSH and the console get PAM's own prompt.
3. **Optional expiry and history.** `system login enhanced-policy password`
   gains `max-age` (days, off by default) with `warn-days`, and `history`
   (number of previous passwords refused), implemented with `chage` and
   `pam_pwhistory`. Service accounts and the temporary accounts (which have
   `valid-until`) are exempt.
4. **Lockout.** `pam_faillock` with a count and unlock time, off by default,
   with a documented way for an administrator to unlock (and not applied to
   the console or the factory-reset path, so a lockout cannot brick a unit).
5. **GUI.** The onboarding and "Users" pages show and edit the same values
   (they already read `enhanced-policy` through `command_password_policy.py`).
6. Migration: existing units are not changed (as with the login timeout,
   VyOS cannot tell "never set" from "off").

### 12.4 Tests

- vyos-1x unit tests (`src/tests`) for the new `verify()` and apply paths;
  smoketest additions in `smoketest/scripts/cli/test_system_login.py`.
- On a unit: factory login forces a change on the console, SSH and GUI;
  expiry and warning appear on the configured dates; reuse and lockout are
  refused and logged; an administrator can unlock; factory reset keeps the
  policy.

### 12.5 Open questions

- Is the first-password change mandatory for every model, or only where the
  NVMEM sticker password is not programmed (Z1)?
- Is expiry wanted at all? NIST SP 800-63B recommends against periodic
  rotation without evidence of compromise, though some customer standards
  (for example PCI DSS, IEC 62443 profiles) still ask for it.
- Lockout versus denial of service on a unit managed over one Ethernet
  port: per-source-address lockout, or per-user?
- Does the `SetIgosOnboarding` mutation (perle-graphql) need new fields, and
  who owns the change?

---

## 13. F12 — Usable two-factor authentication for local users

**Request.** Local users can already use a TOTP authenticator app (Google
Authenticator, Microsoft Authenticator, Duo Mobile, Authy, a YubiKey in TOTP
mode). Make it practical to roll out: a user enrols their own app, the
enrolment is checked before it locks anyone in, lost phones are recoverable,
and administrators can be required to use it. Asked 2026-12-18. Related: F11
(password lifecycle) and Z5 in
[igos-zero-trust-design.md](igos-zero-trust-design.md).

### 13.1 What exists today

- `system login user <name> authentication otp key <base32>` (with
  `rate-limit`, `rate-time`, `window-size`) configures a TOTP factor through
  `libpam-google-authenticator` (`data/templates/login/pam_otp_ga.conf.j2`;
  `DISALLOW_REUSE` and `TOTP_AUTH` are always set).
- An administrator creates the key with
  `generate system login username <name> otp-key hotp-time`
  (`src/op_mode/generate_system_login_user.py`): a random 160-bit key, an
  `otpauth://totp/<user>@<host>?secret=…&digits=…&period=…` URL, a terminal
  QR code (`qrencode -t ansiutf8`), and the `set` commands to apply it.
  `src/op_mode/otp.py` can show the key, QR code or URL of an existing user.
- The GUI login handles the OTP prompt for PAM users (`login_mfa_paramiko`,
  `otp_store` in flask-react-dev `app/auth/`; `LoginPage.tsx`). SSH and the
  console prompt through PAM.
- Verified by reading code and the Duo Mobile documentation, not on a unit.

### 13.2 Gap

- **No self-enrolment.** Only an administrator can generate and apply a key,
  and the secret passes through that administrator. I found no enrolment
  page in the GUI (only the login prompt).
- **The QR code is terminal text.** `ansiutf8` output is unusable in a
  browser; a GUI needs an image (SVG or PNG) or a client-side QR render of
  the `otpauth://` URL.
- **Nothing checks the enrolment.** The key is applied as soon as it is
  committed. A user who scanned the wrong code, or whose phone clock is off,
  finds out at the next login, locked out of SSH and the GUI.
- **No recovery codes.** `pam_otp_ga.conf.j2` writes no emergency scratch
  codes. A lost or wiped phone means an administrator must delete the key
  (and, for the only administrator, use the console or factory reset).
- **Entries look the same in the app.** The URL has no `issuer=` and the
  label is `<user>@<hostname>`; most units are called `igos`, so a user with
  several units sees identical rows. The URL also carries no `algorithm`
  (SHA-1 is the default for every common app, so this is only explicit).
- **TOTP needs a correct clock.** The RTC lasts about a day on its supercap
  (`igos-clock-design.md`), so a unit that was off for a while may reject
  every code until NTP, HTTPS or cellular time sets the clock. The login
  page does not say why.
- **Not required for anyone**, not even administrators (Z5), and the secret
  sits in `config.boot` in plaintext unless config encryption is on (Z14).
- No way to see which users have a factor (a column in the users list), or
  to reset one without reading the secret.

### 13.3 Proposed approach

1. **Self-enrolment in the GUI** (Profile or Users page): after the password
   is confirmed, the router generates the key (a new local-socket API
   operation, so the secret does not pass through an administrator), the GUI
   shows a QR image, the base32 key and the `otpauth://` URL.
2. **Verify before activating.** The key stays "pending" until the user
   enters one valid code; only then is it committed to `authentication otp
   key`. A pending key expires after a few minutes. Applies to
   administrator-initiated enrolment as well.
3. **Recovery codes.** Generate eight single-use scratch codes at
   enrolment (`pam_google_authenticator` supports them), shown once, stored
   hashed if the module allows it, with "regenerate" and a count remaining.
4. **Better URL.** Add `issuer=` (for example `igOS <hostname>` or the serial
   number, so units differ), keep `algorithm=SHA1`, `digits=6`, `period=30`
   for compatibility with Google, Microsoft and Duo Mobile.
5. **Clock warning.** When the clock is untrusted (`vyos-clock.py status`),
   the login page says "time not synchronised: codes may be rejected"; the
   console and a documented break-glass path stay available.
6. **Administrator reset.** An administrator (or operator+, with the
   `password-reset` flag) can remove a user's factor and require
   re-enrolment at next login, without seeing the old secret; logged in the
   commit log.
7. **Require MFA** (Z5): a policy setting (for example `system login
   enhanced-policy mfa required-for administrators`, off by default) that
   refuses an administrator login without a factor and sends them to
   enrolment, with an exemption for the serial console so a unit cannot be
   locked out.
8. **Show status.** `show system login` and the Users page list who has a
   factor and when it was enrolled.
9. **Later, for push approval (Duo, Microsoft, Okta):** RADIUS or RadSec in
   front of the provider's proxy, or SAML for the GUI. These replace local
   accounts and need an on-unit test first; out of scope here.

### 13.4 Tests

- vyos-1x: unit tests for generate, verify, activate and expire; recovery
  code use and regeneration; smoketest for `authentication otp` commits.
- flask-react-dev: enrolment, wrong-code and expired-pending paths.
- On a unit, with Google Authenticator, Microsoft Authenticator and Duo Mobile:
  scan, log in on SSH, console and GUI; reuse of a code is refused; a recovery
  code works once; clock stepped by a few minutes (window) and by hours
  (rejected, banner shown); an administrator reset; the unit stays reachable
  from the console with MFA required.

### 13.5 Open questions

- Where is the pending secret kept before verification (memory in the GUI
  process, a root-only file, a temporary node in the config session)?
- Can recovery codes be stored hashed with `pam_google_authenticator`, or
  must they stay plaintext in `~/.google_authenticator`-style files?
- Should enrolment be offered during onboarding (first administrator) so a
  new unit starts with MFA?
- Which clock-error window is acceptable (`window-size` default 3 allows one
  30 s step either side)?

---

## Revision notes

- 2026-11-18: Document created; F1 (OpenVPN certificate-to-user binding)
  added.
- 2026-11-27: F2 (REST API form handler vs newer starlette) added; deferred
  until the next vyos-http-api-tools bump.
- 2026-11-27: F3 (web CLI in the GUI) added: users get the CLI at the
  level they logged in with (administrator full, operator operational mode);
  enforced on the router as the lower of GUI and router level.
- 2026-12-10: F4 (relative catalog URLs for self-hosted mirrors), F5
  (catalog freshness / replay protection), F6 (signed ISO image catalog and
  `latest` version check) and F7 (scheduled CRL re-issue, due before
  2027-01-06) added, from the review of the modem firmware update feature.
- 2026-12-10: F8 (memory-safe temporary filesystems) added, after a large
  `podman load` filled the RAM-backed `/var/tmp` on 10.10.50.165, starved the
  unit and crashed ModemManager.
- 2026-12-11: F9 (Splunk output clean-up) added, from a review of the
  existing `service monitoring telegraf splunk` support.
- 2026-12-15: F10 (GUI scheduler survives clock steps) added, after a forward clock
  step froze Flask on 10.10.50.165. Implemented the same day in flask-jf
  (`fddefedd`); on-unit test pending.
- 2026-12-18: F11 (local password lifecycle: default complexity policy,
  forced change of the factory password, expiry, history, lockout) added,
  from the review of the IOLAN SDX factory defaults.
- 2026-12-18: F12 (usable TOTP two-factor for local users: GUI self-enrolment,
  verify before activating, recovery codes, issuer in the app entry, clock
  warning, administrator reset, MFA required for administrators) added.
