# igOS device identity: our own CA, keys held in the TPM

Status: **Draft (2026-12-16).** The enrollment recipe in section 4 was run end
to end on a **software TPM** (swtpm) on a development PC. It has **not** been
run on an igOS unit, and the hardware root of trust of the current units does
not yet make the key unit-bound (section 3.3).

Decided 2026-12-16 for production: units are fused to **HS-SE** by JTAG
before shipping; the eMMC is preprogrammed with igOS; the diagnostics are
installed over the network **after** fusing, run **from RAM** and have no TPM
support, leaving the eMMC image untouched; the unit can reach an isolated
factory network; the EEPROM is 512 bytes with the first 256 used. Section 9 is
the production flow that follows from this: after the diagnostics, the unit
reboots into a short **factory-mode boot of the igOS image on the eMMC** and
enrolls there (section 9.2, option B).

Scope: give every unit a certificate signed by Perle's own CA, so that
PerleCLOUD can trust the unit by certificate (mutual TLS), with a private key
that is generated inside the TPM and never leaves it. This is the detailed
recipe and the open problems behind `igos-tpm-pki-integration-design.md` §3.11
(device identity, DevID) and `igos-cloud-connectivity-design.md` §11.1. Related:
`igos-zero-trust-design.md` Z7, `igos-fips-140-3-design.md`.

---

## 1. Goal

| Item | Decision |
|---|---|
| Who is the CA | Perle, our own. The unit's certificate is signed by it. |
| What the cloud trusts | The CA certificate. A client certificate that chains to it, and whose serial number is in the cloud's roster, is a unit. |
| Where the private key lives | Generated inside the TPM; non-exportable; no copy anywhere. |
| What replaces the bearer token | Mutual TLS on the cloud channel. The registration PIN and token stay until the cloud supports certificates (`igos-cloud-connectivity-design.md` §20). |
| Operator access | None. The key is not in `config.boot`, not in the `pki` tree, not usable for anything but the cloud channel (TPM-PKI §3.11). |

## 2. Why the key does not have to be on the unit's disk

A TPM key is created by the TPM and leaves it only as a **wrapped blob**: the
private key encrypted under a key that exists only inside that TPM. The
`devid.tss2.pem` file below is such a blob. With attributes `fixedtpm` and
`fixedparent` the TPM refuses to export or duplicate the key even to a caller
that is root. Only the public key goes to the CA, in a certificate request.
The cloud never holds a unit secret.

### 2.1 How the blob is made

The blob is made **by the TPM, on the unit, at provisioning time** (section 9,
step 6). The CA, the factory service and the diagnostics never see it.

1. **The parent.** The TPM holds a secret **seed** that never leaves it (on
   these units the firmware TPM keeps it in `/var/lib/tee`, encrypted under
   the chip's root secret, which is unique once the unit is HS-SE).
   `tpm2_createprimary` derives a storage key from that seed. It is
   deterministic: the same seed and the same template give the same parent
   every time, so the parent is **not stored anywhere**; the TPM recreates it
   on demand.
2. **The key.** `tpm2_create` (or `openssl genpkey -provider tpm2`) asks the
   TPM to generate a new key pair with its own random number generator
   (`sensitivedataorigin`). The private key exists in plain form only inside
   the TPM, for that moment.
3. **The wrap.** Before the TPM hands the key out, it encrypts the private
   part with a key derived from the parent and adds an integrity check. The
   result is the **private blob** (128 bytes in the test), `devid.priv`. The
   public part, `devid.pub`, is not secret.
4. **The file.** `tpm2_encodeobject` (or `genpkey`) packs the public part, the
   blob and the parent reference into one ASN.1 structure, the `TSS2 PRIVATE
   KEY` PEM. This is `devid.tss2.pem`. It holds no usable private key.
5. **Use.** When OpenSSL needs a signature, the provider sends the blob to
   the TPM (`TPM2_Load`). Only a TPM that can recreate the same parent, so one
   with the same seed, can unwrap it. The TPM signs and returns the
   signature; the key never comes out.

So the blob is "a key locked with something only this TPM can rebuild". If
the seed is lost (the TPM state is erased or the storage is reflashed), the
parent cannot be rebuilt and the blob is garbage: that is why identity
survival depends on the TPM's stored state (section 8, item 4), and why a
copy of the blob alone is useless on another unit but a copy of the blob plus
the TPM's state, on a unit with the same root secret, is a clone (section 3).

## 3. What "does not leak" can and cannot mean

### 3.1 Threats and what holds

Tested on the software TPM unless noted.

| Threat | Result |
|---|---|
| Someone reads the key file from the unit's flash | The file is a wrapped blob. Without the TPM it is not a key. Python's TLS library cannot load it without the provider, and with the provider it cannot use it elsewhere. |
| The key file is copied to a **different** unit | Fails: the blob is wrapped under a different TPM's seed (`load_cert_chain` errors). |
| The key file and the TPM's stored state are copied to **another unit with the same root secret** | **Works. The clone gets the identity.** Tested with a copy of the emulator's state. This is the case for a unit that is not fused (section 3.3). |
| An attacker has root on the running unit | Can ask the TPM to sign while the unit runs, so can impersonate it **while it is compromised**. Cannot take the key away. A reset or an EK/serial blocklist at the cloud ends it. |
| The cloud is breached | Exposes public material (certificates, EK public keys, roster). Not a unit secret. |
| The CA signing key is stolen | Anyone can mint a certificate. This is the most valuable secret: keep it offline, ideally in an HSM (section 6). |

### 3.2 Software TPM is not the unit's TPM

The recipe proves the method and the software. It does not prove the unit's
protection, which depends on section 3.3.

### 3.3 The root of trust on the current units

Taken from `igos-tpm-pki-integration-design.md` §3.14 (probed 2026-11-09):

- The units are TI AM64x **HS-FS** (field securable), not **HS-SE**. Perle's
  keys are not fused, so the device runs on TI's default keys.
- The TPM is `ms-tpm-20-ref` firmware in OP-TEE. Its secure storage is
  encrypted files in `/var/lib/tee`, keyed from the chip's root secret (HUK).
  On HS-FS that secret is **not unique to the unit**, so the stored seed and
  key blobs of one unit probably load on another (not confirmed on hardware:
  the portability test is listed in TPM-PKI §3.14). That is the clone case
  above.
- Making the key unit-bound needs one of: **fusing the unit to HS-SE**
  (irreversible, on the production line, before the identity is created), or a
  **discrete TPM** with its own hardware root and a vendor EK certificate.
  Neither is a TPM-software change.

Production units will be HS-SE (decided 2026-12-16), so the clone case applies
to development units only, **provided the identity is created after fusing**
(section 9.1) and the portability test in section 9.6 passes on a fused unit.
Until then the design protects against a casual file copy and against a disk
read of one unit placed in another, but not against a determined clone of a
development-grade unit.

## 4. Enrollment recipe (run at the factory, per unit)

Needs `tpm2-abrmd` running on the unit (section 5), `tpm2-tools` and
`tpm2-openssl` (both are in the image), and a way to reach the CA. In the test
the CA was a software stand-in on the same PC.

```
export TPM2TOOLS_TCTI="tabrmd:bus_type=system"      # session bus in the test
export TPM2OPENSSL_TCTI="tabrmd:bus_type=system"

# 1. The unit's endorsement key. Its public part goes into the cloud's roster
#    with the serial number. This is how the CA knows the TPM is real.
tpm2_createek -c ek.ctx -G ecc -u ek.pub
tpm2_flushcontext -t

# 2. A storage parent, kept at a persistent handle
tpm2_createprimary -C o -G ecc -g sha256 -c primary.ctx
tpm2_evictcontrol -C o -c primary.ctx 0x81000001
tpm2_flushcontext -t

# 3. The DevID key, created inside the TPM and never exportable
tpm2_create -C 0x81000001 -G ecc256:ecdsa-sha256 \
    -a "fixedtpm|fixedparent|sensitivedataorigin|userwithauth|sign" \
    -u devid.pub -r devid.priv
tpm2_flushcontext -t
tpm2_load -C 0x81000001 -u devid.pub -r devid.priv -c devid.ctx
tpm2_evictcontrol -C o -c devid.ctx 0x81010010     # persistent handle
tpm2_flushcontext -t

# 4. A key file for programs that need a file (Python's ssl module does).
#    -p is required: without it the file asks for a passphrase.
tpm2_encodeobject -C 0x81000001 -u devid.pub -r devid.priv -o devid.tss2.pem -p

# 5. Certificate request, signed by the TPM key through the OpenSSL provider.
#    The private key never touches the disk.
openssl req -new -provider tpm2 -provider default -key handle:0x81010010 \
    -subj "/O=Perle Systems/CN=<serial number>" -out devid.csr
```

At the CA (offline), with the EK public key from step 1 already in the roster
under that serial number:

```
# 6. Prove the key is in the genuine TPM (credential activation).
#    Unit: read the key's name and send it to the CA with the request
tpm2_readpublic -c 0x81010010 -n devid.name
#    CA side, needs no TPM (ek.pub from the roster, devid.name from the unit):
head -c 32 /dev/urandom > secret.in
tpm2_makecredential -T none -e ek.pub -s secret.in \
    -n "$(xxd -p devid.name | tr -d '\n')" -o mkcred.out
#    Unit side: only the TPM holding both the EK and the DevID key can open it
tpm2_createek -c ek2.ctx -G ecc
tpm2_startauthsession --policy-session -S sess.ctx
tpm2_policysecret -S sess.ctx -c e
tpm2_activatecredential -c 0x81010010 -C ek2.ctx -i mkcred.out \
    -o secret.out -P "session:sess.ctx"
#    CA side: sign only if secret.out equals secret.in

# 7. Sign the request with the CA (clientAuth only, no CA flag)
cat > devid.ext <<'EOF'
basicConstraints=critical,CA:FALSE
keyUsage=critical,digitalSignature
extendedKeyUsage=clientAuth
subjectKeyIdentifier=hash
authorityKeyIdentifier=keyid
EOF
openssl x509 -req -in devid.csr -CA ca.crt -CAkey ca.key -CAcreateserial \
    -days 3650 -sha256 -extfile devid.ext -out devid.crt
```

Then `devid.crt` and `ca.crt` go to the unit (section 5 says where).

## 5. Using the key on the unit

For `igos-cloud-proxy` (Python, `aiohttp`, so `ssl`), and for nginx or OpenVPN
later:

```
# openssl-tpm.cnf, pointed to by OPENSSL_CONF in the service's environment
openssl_conf = openssl_init
[openssl_init]
providers = provider_sect
[provider_sect]
default = default_sect
tpm2 = tpm2_sect
[default_sect]
activate = 1
[tpm2_sect]
activate = 1
```

```python
ctx = ssl.create_default_context(cafile="ca.crt")
ctx.load_cert_chain("devid.crt", "devid.tss2.pem")   # blob only; the TPM signs
```

Environment for the service: `OPENSSL_CONF=<the file above>` and
`TPM2OPENSSL_TCTI=tabrmd:bus_type=system`. The service user needs access to
the TPM resource manager (the `tss` group).

Things that cost time and are easy to miss:

- **A resource manager is required.** A TPM has only a few transient object
  slots (three on the emulator). The provider loads a parent and a key and duplicates the context, so
  without `tpm2-abrmd` the handshake fails with "out of memory for object
  contexts". Run `tpm2-abrmd` on the unit and connect through `tabrmd`.
- **Flush between `tpm2-tools` steps** (`tpm2_flushcontext -t`) for the same
  reason when scripting without a resource manager.
- **`tpm2_encodeobject` needs `-p`**, or the key file asks for a passphrase and
  OpenSSL reports "Could not read key".
- **Python needs a file, not a handle.** `ssl.load_cert_chain` takes a path.
  A `handle:0x81010010` URI works with the `openssl` command and with programs
  that use OpenSSL's store API (nginx 1.29+), not with Python's `ssl`.
- **The provider must be active** through `OPENSSL_CONF`. Without it the same
  key file fails to load, which is also what a copy on another machine sees.
- **Where the files live.** `devid.crt`, `ca.crt` and `devid.tss2.pem` must
  survive image upgrades and factory reset and must not be in `/config`
  (TPM-PKI §3.11, §3.13). The TPM's own stored state (`/var/lib/tee`) is
  carried across `add system image`.

## 6. The CA

- **Two levels.** An offline **root** (kept air-gapped, in an HSM) signs an
  **issuing CA** ("igOS Device CA"). The issuing CA signs unit certificates at
  the factory. The cloud trusts the root, so the issuing CA can be replaced
  without touching a unit.
- **Unit certificate:** `clientAuth` only; subject carries the unit serial
  number; no CA flag. Optional: the EK fingerprint in a subject alternative
  name, so the roster and the certificate can be matched.
- **Lifetime.** The recipe uses 10 years. A shorter lifetime needs renewal
  (EST over the TPM key, TPM-PKI §3.11); decide against the cost of a unit
  that cannot renew.
- **Revocation.** The cloud keeps the roster; a revoked or lost unit is
  blocked by serial number or EK. A CRL from the issuing CA is the backstop.
- **Cloud side.** The cloud verifies the chain, `clientAuth`, validity, that
  the serial number is in the roster, and that the same certificate is not
  presented from two places at once (a clone shows up this way).

## 7. Verified on 2026-12-16 (software TPM)

PC: aarch64, OpenSSL 3.0.13, tpm2-tools 5.6, tpm2-openssl 1.2.0, swtpm 0.7.3,
tpm2-abrmd, Python 3.12.

| Test | Result |
|---|---|
| EK created; DevID key created inside the TPM; wrapped blob is 128 bytes | Pass |
| CSR signed by the TPM key through the provider; CA signs; chain verifies | Pass |
| Mutual TLS, `openssl s_client` with `handle:0x81010010` | Pass (TLS 1.3) |
| Mutual TLS, Python `ssl` with `devid.tss2.pem` and `OPENSSL_CONF` | Pass |
| Same key file without the provider configuration | Fails (`PEM lib`) |
| Same key file on a TPM with a different seed | Fails |
| Same key file on a copy of the TPM's state | **Passes (a clone)** |
| Credential activation of the DevID key against the recorded EK | Pass |
| Without `tpm2-abrmd` (emulator directly) | Fails: out of object contexts |

## 8. Open items

1. **Hardware root.** Decided: fuse production units to HS-SE, then enroll
   (section 9). Still to prove on a fused unit: the key is unit-bound
   (section 9.6).
2. **On a unit:** repeat section 7 on an igOS unit: the image's OpenSSL
   (the build carries OpenSSL 3.5 and the FIPS provider) with the system
   Python, `tpm2-openssl`'s version, whether `tpm2-abrmd` is installed and
   started, and the `ms-tpm-20-ref` TPM's support for the same commands (ECC
   P-256 keys, credential activation).
3. **FIPS.** In FIPS mode TPM key operations are disabled (the firmware TPM is
   not validated; TPM-PKI decision 9). The cloud channel with a DevID cannot
   then use the TPM key. Decide: an exception for the cloud channel, keep the
   bearer token under FIPS, or the discrete validated TPM.
4. **Seed durability.** The fTPM's seeds are random files in `/var/lib/tee`,
   so a reflash loses the identity (TPM-PKI §3.13). Choose a reflash-proof
   location (RPMB or a dedicated partition) before shipping.
5. **Clone detection** at the cloud (section 6), and whether to add a periodic
   TPM quote of the boot state (zero-trust Z9).
6. **Factory tooling:** the enrollment service, the roster and the station
   step (section 9); throughput per unit; rework.
7. **Migration:** the cloud accepts certificate and bearer token side by side;
   a new `DEVID_MTLS` capability in the gate table of
   `igos-cloud-connectivity-design.md` §20.3. A unit with a certificate keeps
   the token until the cloud turns it off.
8. **Renewal** and certificate lifetime (section 6).
9. **GUI server certificate** from the same CA (TPM-PKI §3.12), a separate
   key, not this one.

---

## 9. Production provisioning

### 9.1 The order is fixed

```
 1  eMMC preprogrammed (signed boot chain, igOS image)   no TPM state, no identity
 2  JTAG: convert to HS-SE (eFuses)                      the chip's root secret is now unique
 3  first power-up on the line                           whichever Linux boots first; if it runs the TPM driver
                                                         and tee-supplicant, OP-TEE creates its storage here
 4  EEPROM provisioned (serial number)
 5  diagnostics installed over the network and run       no TPM support in this environment
 6  identity provisioning (new, sections 9.2-9.3)        reboot into igOS factory mode (eMMC image), enroll there
 7  verify (normal boot), ship
```

Why this order:

- **The key must be created after step 2.** Before fusing, the root secret is
  TI's default and shared, so a key made then can be cloned (section 3.3).
- **The eMMC image must contain no TPM state and no identity files.** The
  TPM's seeds and key blobs are created on first use. A preprogrammed image
  that already held them would give every unit the same ones.
- **The unit must not run a TPM-capable Linux before fusing,** or the TPM's storage is
  created under the shared default secret. Step 6 therefore erases the TEE
  storage (`/var/lib/tee`) and restarts the TPM before it creates anything,
  which is safe because no identity exists yet. Section 9.6 tests what the
  firmware does when storage made before fusing is found afterwards.
- **The serial number comes first** (step 4); the certificate carries it and
  the factory service checks it.

### 9.2 Where the TPM code runs

The diagnostics environment has no TPM support (stated 2026-12-16), so the
identity step cannot simply be added to it. What the step needs, in whatever
Linux runs it:

| # | Needed | In igOS today |
|---|---|---|
| 1 | Boot firmware with OP-TEE and the firmware TPM (fTPM) | Built by the BSP build (`ti-bdebstrap/scripts/build_bsp.sh`: `optee_ftpm`, `ms-tpm-20-ref`). Part of the signed boot chain, so every fused unit has it, whatever Linux boots. Whether the fTPM is embedded in OP-TEE or loaded as a file from the root file system is to be checked |
| 2 | Linux kernel with the OP-TEE driver and the TPM driver, and the device-tree node `microsoft,ftpm` | Yes: `CONFIG_TCG_FTPM_TEE=m`, node in the igOS device tree |
| 3 | `tee-supplicant` running: OP-TEE's storage daemon | Yes, in the image (confirm it is started in the early boot) |
| 4 | `tpm2-tools`, `tpm2-openssl`, `openssl`, and for the Python path `tpm2-abrmd` | `tpm2-openssl` is in the image package list; the rest is to be confirmed |
| 5 | **A persistent `/var/lib/tee` on the eMMC, the same one igOS uses** | Yes in igOS |

Item 5 is the one that is easy to get wrong. OP-TEE keeps the TPM's seeds,
persistent keys and NV data as encrypted files that `tee-supplicant` writes
into `/var/lib/tee` of the file system it runs on. If the identity is created
in an environment that runs from RAM, or whose `/var/lib/tee` is not the
eMMC directory igOS reads at the next boot, the key disappears at the next
reboot or is not the key igOS sees.

So there are three ways to get the step done, depending on how the
diagnostics are installed and run:

| Option | What it is | When it fits | Verdict |
|---|---|---|---|
| **A. Diagnostics run inside igOS** (copied onto the eMMC root file system and started there) | The identity script is pushed beside them and runs on the igOS userland | Items 1-5 already exist | Only the script is new |
| **B. A "factory mode" boot of the igOS image on the eMMC** (**chosen 2026-12-16**: the diagnostics run from RAM and leave the eMMC image alone) | After the diagnostics, the unit is told to reboot into a minimal igOS factory target: network, `tee-supplicant`, `tpm2-abrmd`, SSH, nothing else (no configuration commit, so much shorter than a normal boot). The line controller runs the script there, then the unit reboots to normal | The diagnostics are RAM-based or on their own partition, and the igOS image stays on the eMMC | One extra reboot; a small factory target in igOS; a flag set by the diagnostics (for example in the EEPROM or the U-Boot environment). No TPM code in the diagnostics |
| C. Add items 2-5 to the diagnostics environment | Kernel modules, `tee-supplicant`, the TPM tools and the provider; bind the eMMC's `/var/lib/tee` into place | The diagnostics must stay a different OS and a reboot per unit is too slow | Duplicates what igOS already has; the diagnostics then carry a second copy of the TPM stack to keep in step |
| D. Enroll at first customer use (PIN claim) | The unit enrolls after the customer registers it | No factory step | The CA cannot know the key came from a genuine fused unit: anyone with a PIN and a software TPM can enroll. Fallback only |

#### 9.2.1 Factory mode (option B) in detail

- **The flag.** At the end of step 5 the diagnostics write a "factory boot
  requested" bit in the EEPROM (they already write the EEPROM) and reboot. U-Boot
  boots the igOS image from the eMMC as usual.
- **What igOS does with it.** An early service reads the EEPROM. With the bit
  set and "identity provisioned" clear, it isolates a small
  `igos-factory.target`: network on the factory port, `tee-supplicant`,
  `tpm2-abrmd`, SSH for the line controller. It skips the configuration
  commit, the cloud agent, the GUI and every customer service, so it is much
  faster than a normal boot (a normal boot is 3 minutes to the GUI, section 7
  of `igos-gui-design.md`; the configuration was mounted at 90 s on the
  2026-12-15 console log, so the factory target should be ready sooner than
  that: not measured).
- **Cost per unit.** One extra boot, in parallel across the line's slots. The
  rest of the step is the TPM operations (section 9.6, item 4).
- **After the step.** The script clears the flag, sets "identity provisioned"
  and reports to the line controller, which reboots the unit into a normal
  boot for the final check, or ships it as is.
- **Why a flag in customer firmware is acceptable.** The flag only starts a
  boot target; it grants nothing. A customer with root who sets it gets a unit
  that offers SSH on its factory port and then fails to enroll, because the
  factory service enrolls only a serial for which the line controller opened a
  window (section 9.4). Keep the factory target inert unless the factory service
  answers, and log its use.
- **Nothing is written to the eMMC by the diagnostics that igOS needs to
  tolerate:** the diagnostics run from RAM, so any TPM state they might have
  touched is lost with the power. If a unit ever runs igOS before fusing, step
  6 erases `/var/lib/tee` first (section 9.1).

### 9.3 The step, in order

On the unit in factory mode (the script is part of the igOS image's factory
target; the line controller starts it), with the line controller present:

1. Read the serial number from the EEPROM. Refuse if the EEPROM already says
   "identity provisioned" (one-shot; rework needs an authorized reset).
2. Erase the TEE storage, restart `tee-supplicant`, `tpm2-abrmd`; check the
   TPM answers.
3. Create the EK, the storage parent and the DevID key; make the key file and
   the CSR (section 4, steps 1-5).
4. Send the serial number, the EK public key, the key's name and the CSR to
   the **factory enrollment service** (below), over TLS to a pinned server
   certificate that the line controller supplies at run time (not stored in the
   customer image).
5. Do the credential activation the service returns (section 4, step 6) and
   send the secret back.
6. Receive the certificate and the CA chain. Store them (section 9.5).
7. Test: open a mutual-TLS connection to the factory's test cloud with the TPM
   key (the Python path of section 5). Only then write the "identity
   provisioned" marker to the EEPROM and report success to the line
   controller.

### 9.4 The factory enrollment service (new)

A small service on the isolated factory network, next to the CA signing key
(an HSM or an offline signing host):

- **Opens an enrollment window per unit.** The line controller tells it "serial
  X is in slot Y, address A now"; it accepts an enrollment only for X, from A,
  once. A rogue device on the factory network cannot get a certificate.
- **Checks** the serial against the production order and that it is not
  already enrolled.
- **Does the credential activation** (section 4, step 6) against the EK it was
  just given, so the key is proven to be in the same TPM; **signs** the
  request with the issuing CA key; **records** the roster row: serial, EK
  public key hash, certificate serial, time, station.
- **Never** sees or stores a unit secret. The CA signing key is in an HSM
  or offline signing host with an audit log; two people for CA operations.
- **Exports** the roster and the CA chain to PerleCLOUD (serial to EK hash,
  certificate serials), so the cloud can check serials and spot a duplicate.

### 9.5 What is stored where

| Item | Where | Notes |
|---|---|---|
| Key (inside the TPM) | the fTPM's storage (`/var/lib/tee`), persistent handle | Unit-bound by the HS-SE root. Lost on a reflash of that storage (section 8, item 4) |
| `devid.tss2.pem` (wrapped blob) | a durable, non-`/config` location (section 8, item 4) | Useless without this TPM |
| `devid.crt`, CA chain | next to the key file | Public. Can be re-issued from the factory's records |
| EEPROM | a marker, the CA identifier and the **SHA-256 of the certificate** (about 48 bytes) | The EEPROM has 256 bytes free; a P-256 certificate is about 500 bytes and does not fit. A larger EEPROM on the next board revision could hold it |
| TPM NV index (optional) | the certificate | The TCG convention for an IDevID certificate; travels with the TPM state |

### 9.6 What to test on one fused unit before committing

1. **The fTPM works on the production image** at step 6: `tee-supplicant`,
   `tpm2-abrmd`, `tpm2-tools`, `tpm2-openssl` present and started; ECC P-256
   keys; credential activation; OpenSSL 3.5 with the system Python.
2. **The key is unit-bound:** copy `/var/lib/tee` and the key file from a
   fused unit to a second fused unit; the handshake must fail. Repeat on an
   unfused unit; it should pass (the clone). This is the test TPM-PKI §3.14
   lists as "HUK confirmation".
3. **Storage made before fusing:** boot a unit, fuse it, boot again. What
   does OP-TEE do with the old encrypted files? (Step 6 erases them either
   way; the test shows whether a unit that skipped the erase would fail
   safely.)
4. **Time per unit** for step 6 on the fTPM, and the time to reach the factory
   target after the reboot (neither measured; the software TPM times are not
   representative).
5. **Rework:** a unit reflashed after enrollment gets a new TPM state and so a
   new EK. The reset and re-enrollment path, who authorizes it, and what the
   roster does with the old row.
6. **The EEPROM flag (section 9.2.1):** the diagnostics can write the "factory
   boot requested" bit and the "identity provisioned" marker (the EEPROM is
   512 bytes, 256 free), and igOS can read it early enough in the boot to
   choose the factory target. Where the bits go in the layout, and whether the
   later write from igOS (clearing the flag) is allowed.
7. **Failure halfway:** the service, the network or the unit fails between
   steps 3 and 7; the unit must be re-enrollable and the service must not leave
   a half-issued certificate.

### 9.7 What has to be built

| Piece | Repository / owner | Size |
|---|---|---|
| Provisioning script (steps 1-7), run on the unit in factory mode | vyos-1x (`src/helpers`) | Small: shell and `openssl`, about 100 lines |
| `igos-factory.target`, the early service that reads the EEPROM flag, the guards (section 9.2.1) | vyos-1x and vyos-build | Small to medium |
| Diagnostics: write the EEPROM flag and reboot at the end of step 5 | production test software | Small |
| Factory enrollment service, roster, HSM signing | factory tooling | Medium |
| Line-controller step: open the enrollment window, give the unit the factory service address and certificate pin, start the script, read the result | production test software | Small |
| Cloud: trust the CA chain, import the roster, check mutual TLS (`DEVID_MTLS`, cloud design §20.3) | PerleCLOUD | Medium |
| Agent: use the certificate (section 5) | igos-cloud-proxy | Small |

---

## Revision notes

- 2026-12-16: Production flow (section 9) added: units are fused to HS-SE by
  JTAG, diagnostics are installed over the network after fusing, the unit can
  reach a factory network, the EEPROM is 512 bytes (256 used).
- 2026-12-16: Document created. Recipe verified end to end on a software TPM;
  clone behaviour demonstrated; hardware root and FIPS recorded as open.
