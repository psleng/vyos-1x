# igOS device identity: our own CA, keys held in the TPM

Status: **Draft (2026-12-16).** The enrollment recipe in section 4 was run end
to end on a **software TPM** (swtpm) on a development PC. It has **not** been
run on an igOS unit, and the hardware root of trust of the current units does
not yet make the key unit-bound (section 3.3).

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

Until then the design still protects against a casual file copy and against
a disk read of one unit placed in another, but not against a determined clone
of a development-grade unit.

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

1. **Hardware root.** Fuse production units to HS-SE before creating the
   identity, or choose a discrete TPM (section 3.3). Decide, and make the
   factory flow fuse first, then enroll.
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
6. **Factory tooling:** the jig, the roster, the CA service, throughput per
   unit, and what happens to a unit whose enrollment fails halfway.
7. **Migration:** the cloud accepts certificate and bearer token side by side;
   a new `DEVID_MTLS` capability in the gate table of
   `igos-cloud-connectivity-design.md` §20.3. A unit with a certificate keeps
   the token until the cloud turns it off.
8. **Renewal** and certificate lifetime (section 6).
9. **GUI server certificate** from the same CA (TPM-PKI §3.12), a separate
   key, not this one.

---

## Revision notes

- 2026-12-16: Document created. Recipe verified end to end on a software TPM;
  clone behaviour demonstrated; hardware root and FIPS recorded as open.
