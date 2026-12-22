#!/usr/bin/env python3
#
# Copyright VyOS maintainers and contributors <maintainers@vyos.io>
#
# This program is free software; you can redistribute it and/or modify
# it under the terms of the GNU General Public License version 2 or later as
# published by the Free Software Foundation.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program.  If not, see <http://www.gnu.org/licenses/>.

import os
import sys
import shutil
import typing
import tabulate
import json
import secrets

from cryptography import x509
from cryptography.x509.oid import ExtendedKeyUsageOID
from cryptography.hazmat.primitives import serialization
from pathlib import Path
from tempfile import TemporaryDirectory

import vyos.opmode

from vyos.utils.io import ask_input
from vyos.utils.io import ask_yes_no
from vyos.utils.process import rc_cmd
from vyos.tpm import tpm_enabled
from vyos.fips import fips_enabled
from vyos.template import render
from vyos.pki import encode_certificate
from vyos.pki import get_certificate_fingerprint
from vyos.pki import load_certificate
from vyos.pki import load_certificate_request
from vyos.tpm_pki import make_tpm_pki_dir
from vyos.tpm_pki import get_tpm_pki_dir
from vyos.tpm_pki import get_path
from vyos.tpm_pki import get_path_str
from vyos.tpm_pki import get_tpm_list
from vyos.tpm_pki import clear_tpm_lockout
from vyos.tpm_pki import ask_passphrase
from vyos.tpm_pki import validate_tpm_private_key
from vyos.tpm_pki import validate_pki_private_key
from vyos.tpm_pki import validate_certificate
from vyos.tpm_pki import validate_csr
from vyos.tpm_pki import validate_public_key
from vyos.tpm_pki import validate_pub_key_against_priv_key
from vyos.tpm_pki import validate_certificate_against_tpm_priv_key
from vyos.tpm_pki import check_pki_key_algorithm
from vyos.tpm_pki import ensure_persistent_primary_handle
from vyos.tpm_pki import validate_san_list
from vyos.tpm_pki import get_tpm_pkcs11_key_info
from vyos.tpm_pki import export_tpm_pkcs11_public_key
from vyos.config import Config
from vyos.utils.misc import install_into_config

conf = Config()

ArgsPkiType = typing.Literal['cert', 'csr', 'kpair', 'ca', 'cert_with_tpm', 'pkcs11_key', 'pkcs11_cert']
ArgsFingerprint = typing.Literal['sha256', 'sha384', 'sha512']

TMPL_CERT: str = 'openssl/cert.cnf.j2'
TMPL_PKCS11_CSR='tpm2-pkcs11/pkcs11.csr.cnf.j2'
TPM2_PKCS11_STORE='/config/tpm2-pkcs11'
TPM2_PIN_FILE='/config/tpm2-pkcs11/pins.json'
TPM2_PKCS11_MODULE='/usr/lib/aarch64-linux-gnu/pkcs11/libtpm2_pkcs11.so'
TPM2_TOKEN_NAME='vyos'

# Codes to return from get_tpm_pkcs11_key_info()
PKCS11_KEY_FOUND = 0
PKCS11_KEY_NOT_FOUND = 1
PKCS11_KEY_ERROR = 2

# TODO: We will write pins to a file in the future in case tokens need it; AI recommends using random()
tpm2_pkcs11_pins = {
    "so_pin": secrets.token_hex(16),
    "user_pin": secrets.token_hex(16),
}

x509_default_values: dict[str, str] = {
    'country': 'CA',
    'state': 'ON',
    'locality': 'Toronto',
    'organization': 'ExampleOrg',
    'common_name': 'example.com'
}

# Helper Functions
def gather_tpm_common_config_info(name, pki_type, extensions_only=False):
    data = {}
    data['extensions_only'] = extensions_only
    if pki_type == 'csr':
        data['is_csr'] = True

    if pki_type != 'pkcs11_cert':
        key_type = ask_input(
            'Enter private key type: [rsa, ec]',
            default='rsa',
            valid_responses=['rsa', 'ec'],
        )

        data['key_type'] = key_type

        size_valid = []
        size_default = 0

        if key_type =='rsa':
            key_bits = 2048
            print('RSA private key bits 2048')
        if key_type == 'ec':
            size_default = 256
            size_valid = [256, 384]

            key_bits = ask_input(
                'Enter private key bits:',
                default=size_default,
                numeric_only=True,
                valid_responses=size_valid,
            )
        data['key_bits'] = key_bits

    if pki_type not in ['kpair', 'pkcs11_key']:
        while True:
            country = ask_input('Enter country code:', default=x509_default_values['country'])
            if len(country) != 2:
                print('Country name must be a 2 character country code')
                continue
            data['country'] = country
            break
        data['state'] = ask_input('Enter state:', default=x509_default_values['state'])
        data['locality'] = ask_input(
            'Enter locality:', default=x509_default_values['locality']
        )
        data['organization'] = ask_input(
            'Enter organization name:', default=x509_default_values['organization']
        )
        data['common_name'] = ask_input('Enter common name:', default=x509_default_values['common_name'])

        # https://docs.openssl.org/3.0/man5/x509v3_config/#subject-alternative-name
        san_list = None
        if ask_yes_no('Do you want to configure Subject Alternative Names?'):
            print(
                'Enter alternative names in a comma separate list, example: ipv4:1.1.1.1,ipv6:fe80::1,dns:igos.net,rfc822:user@igos.net'
            )
            san_list = ask_input('Enter Subject Alternative Names:')
            if not validate_san_list(san_list):
                return False
            data['san_list'] = san_list

        valid_days = None
        cert_type = None
        if pki_type != 'csr':
            valid_days = ask_input(
                'Enter how many days certificate will be valid:',
                default='365',
                numeric_only=True,
            )
            data['valid_days'] = valid_days

            cert_type = ask_input(
                'Enter certificate type: (client, server)',
                default='server',
                valid_responses=['client', 'server'],
            )
            data['cert_type'] = cert_type
            data['cert'] = get_path_str('cert', 'pem', name)
            data['key'] = get_path_str('cert', 'key', name)

    return data


def sign_tpm_certificate(ca_name, csr_path, cert_path,
                         cfg_path, valid_days, ca_passin=''):

    ca_cert_path = get_path_str('cert', 'pem', ca_name)
    ca_key_path = get_path_str('cert', 'key', ca_name)

    if not Path(ca_cert_path).exists() or not Path(ca_key_path).exists():
        print(f"TPM CA certificate or key '{ca_name}' not found")
        return False

    # Verify the signing certificate is actually a CA.
    ca_cert = load_certificate(
        Path(ca_cert_path).read_text(),
        wrap_tags=False
    )

    if not ca_cert:
        print('Failed to load signing CA certificate')
        return False

    try:
        constraints = ca_cert.extensions.get_extension_for_class(
            x509.BasicConstraints
        ).value

        key_usage = ca_cert.extensions.get_extension_for_class(
            x509.KeyUsage
        ).value

        if not constraints.ca or not key_usage.key_cert_sign:
            print(f"Certificate '{ca_name}' cannot sign certificates")
            return False

    except x509.ExtensionNotFound:
        print(f"Certificate '{ca_name}' is missing CA extensions")
        return False

    serial = format(x509.random_serial_number(), 'x')

    cmd = [
        'openssl', 'x509',
        '-provider', 'tpm2',
        '-provider', 'default',
        '-propquery', '?provider=tpm2',
        '-req',
        '-in', str(csr_path),
        '-CA', ca_cert_path,
        '-CAkey', ca_key_path,
        '-days', str(valid_days),
        '-set_serial', f'0x{serial}',
        '-extfile', str(cfg_path),
        '-extensions', 'v3_cert',
        '-out', str(cert_path),
    ]

    if ca_passin:
        cmd.extend(['-passin', ca_passin])

    clear_tpm_lockout()

    code, output = rc_cmd(cmd)

    if code != 0:
        print(f'Error signing certificate: {output}')
        return False

    if not validate_certificate(str(cert_path)):
        print('Error : validating the certificate')
        return False

    return True

# Link certificate into the pkcs11 system
def import_tpm_pkcs11_certificate(name, cert_path):

    code, key_info = get_tpm_pkcs11_key_info(name)

    if code == PKCS11_KEY_ERROR:
        print(f"Error: Unexpected error when attempting to search for PKCS#11 key '{name}'")
        return False

    elif code == PKCS11_KEY_NOT_FOUND:
        print(f"Error: PKCS#11 key '{name}' not found; please generate first")
        return False

    key_id = key_info['id']

    if not validate_certificate(str(cert_path)):
        print('Invalid certificate')
        return False

    with open(TPM2_PIN_FILE, 'r', encoding='utf-8') as f:
        pins = json.load(f)

    userpin = pins['user_pin']

    if not userpin:
        print('Error: Empty token PIN')
        return False

    cmd = [
        'pkcs11-tool',
        '--module', TPM2_PKCS11_MODULE,
        '--token-label', TPM2_TOKEN_NAME,
        '--login',
        '--pin', userpin,
        '--write-object', str(cert_path),
        '--type', 'cert',
        '--label', name,
        '--id', key_id,
    ]

    env = os.environ.copy()
    env['TPM2_PKCS11_STORE'] = TPM2_PKCS11_STORE

    code, output = rc_cmd(cmd, env=env, shell=False)

    if code != 0:
        print(f'Error importing certificate: {output}')
        return False

    print(f"Certificate imported into PKCS#11 key '{name}'")
    return True

# Helper for pkcs11 tool to verify if certificate actually matches based on what we know
# TODO: one problem is that we don't actually have a way to delete things at this moment
def verify_pkcs11_certificate_key(name, cert_path):

    with TemporaryDirectory() as tmpdir:

        pubkey_path = Path(tmpdir) / 'public.pem'

        if not export_tpm_pkcs11_public_key(name, pubkey_path):
            print(f'Failed to retrieve PKCS#11 public key')
            return False

        try:
            # Load public key exported from PKCS#11.
            token_public_key = serialization.load_pem_public_key(
                pubkey_path.read_bytes()
            )

            # Load the certificate.
            cert = x509.load_pem_x509_certificate(
                Path(cert_path).read_bytes()
            )

            cert_public_key = cert.public_key()

            token_der = token_public_key.public_bytes(
                encoding=serialization.Encoding.DER,
                format=serialization.PublicFormat.SubjectPublicKeyInfo,
            )

            cert_der = cert_public_key.public_bytes(
                encoding=serialization.Encoding.DER,
                format=serialization.PublicFormat.SubjectPublicKeyInfo,
            )

            if token_der != cert_der:
                print(
                    f"Certificate public key does not match "
                    f"PKCS#11 key '{name}'"
                )
                return False

        except (ValueError, TypeError, OSError) as e:
            print(f'Failed to compare certificate public key: {e}')
            return False

    return True


def install_tpm_pkcs11_certificate(name, cert_path):

    cert = load_certificate(
        Path(cert_path).read_text(),
        wrap_tags=False
    )

    if not cert:
        print('Error: Failed to load certificate')
        return False

    cert_pem = ''.join(
        encode_certificate(cert).strip().split('\n')[1:-1]
    )

    base = f'pki certificate {name}'

    config_paths = [
        f"{base} certificate '{cert_pem}'",
        f"{base} backend pkcs11",
        f"{base} label-name {name}",
    ]

    install_into_config(conf, config_paths)

    return True


def install_tpm_pkcs11_key_pair(name):
    base = f'pki key-pair {name}'

    # Note that unlike pki, because generated keys already exist in the tpm-pkcs11 store
    # The main purpose of installing is ensuring that evenutally vpn_ipsec can read these
    config_paths = [
        f'{base} backend pkcs11',
        f'{base} label-name {name}',
    ]

    install_into_config(conf, config_paths)

    return True


def setup_tpm_pkcs11():
    # Need to possibly create directory, init, create a token, then can generate a key
    if not os.path.exists(TPM2_PKCS11_STORE):
        Path(TPM2_PKCS11_STORE).mkdir(parents=True, exist_ok=True)

    cmd = f"tpm2_ptool listprimaries --path={TPM2_PKCS11_STORE}"
    code, output = rc_cmd(cmd)
    if code != 0:
        if isinstance(output, str) and output.strip():
            print(f'Error: {output.splitlines()[0]}')
        return False
    else:
        # If no output, assume we need to init first, then rerun original listprimaries command
        if not output:
            init_cmd = f"tpm2_ptool init --path={TPM2_PKCS11_STORE}"
            init_code, init_output = rc_cmd(init_cmd)
            if init_code != 0:
                if isinstance(init_output, str) and init_output.strip():
                    print(f'Error: {output.splitlines()[0]}')
                return False
            code, output = rc_cmd(cmd)
            if code != 0:
                if isinstance(output, str) and output.strip():
                    print(f'Error: {output.splitlines()[0]}')
                return False

        pid = None
        for line in output.splitlines():
            line = line.strip()
            if line.startswith("id:"):
                pid = line.split(":", 1)[1].strip()
                break

    cmd = f"tpm2_ptool listtokens\
        --path={TPM2_PKCS11_STORE}\
        --pid {pid}\
    "
    code, output = rc_cmd(cmd)
    if code != 0:
        if isinstance(output, str) and output.strip():
            print(f'Error: {output.splitlines()[0]}')
        return False
    else:
        token_exists = any(
            TPM2_TOKEN_NAME in line
            for line in output.splitlines()
        )
        if not token_exists:
            cmd = f"tpm2_ptool addtoken\
                --path={TPM2_PKCS11_STORE}\
                --pid={pid}\
                --sopin={tpm2_pkcs11_pins['so_pin']}\
                --userpin={tpm2_pkcs11_pins['user_pin']}\
                --label={TPM2_TOKEN_NAME}\
            "
            code, output = rc_cmd(cmd)
            if code != 0:
                if isinstance(output, str) and output.strip():
                    print(f'Error: {output.splitlines()[0]}')
                return False

            fd = os.open(TPM2_PIN_FILE, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w") as f:
                json.dump(tpm2_pkcs11_pins, f, indent=4)


    return True


# Generation functions
def generate_tpm_private_key(name, key_type, key_bits, pki_type):
    data = {}
    passphrase = ask_passphrase()
    if passphrase is False:
        print('Error: Invalid passphrase')
        return False
    passphrase_cmd = ''
    passin_pw = ''
    if passphrase:
        passphrase_cmd = f' -pkeyopt user-auth:{passphrase}'
        passin_pw = f'--passin pass:{passphrase}'

    keyopt = None
    if key_type == 'rsa':
        keyopt = f'bits:{key_bits}'
    elif key_type == 'ec':
        keyopt = f'ec_paramgen_curve:P-{key_bits}'

    key_file_path = get_path(pki_type, 'key', name)

    if key_file_path.exists():
        if not ask_yes_no(
            'Do you want to overwrite the existing files?'
        ):
            return False

    clear_tpm_lockout()

    cmd = f"openssl genpkey\
        -provider tpm2\
        -propquery '?provider=tpm2'\
        -algorithm {key_type}\
        -out {str(key_file_path)}\
        -pkeyopt {keyopt}\
        {passphrase_cmd}\
    "

    code, output = rc_cmd(cmd)

    if code != 0:
        if isinstance(output, str) and output.strip():
            print(f'Error: {output.splitlines()[0]}')
        return False
    else:
        clear_tpm_lockout()
        if not validate_tpm_private_key(str(key_file_path), passin_pw):
            return False
    return passin_pw

def generate_certificate_selfsign(name):
    data = gather_tpm_common_config_info(name, 'cert')
    if not data:
        return False

    make_tpm_pki_dir('cert', name)

    passin_pw = generate_tpm_private_key(name, data['key_type'], data['key_bits'], 'cert')
    if passin_pw is False:
        return False

    render(get_path_str('cert', 'cfg', name), TMPL_CERT, data)

    clear_tpm_lockout()

    cmd = f"openssl req\
        -provider tpm2\
        -provider default\
        -propquery '?provider=tpm2'\
        -key {get_path_str('cert', 'key', name)}\
        {passin_pw}\
        -x509 -days {data['valid_days']}\
        -config {get_path_str('cert', 'cfg', name)}\
        -extensions v3_req\
        -out {get_path_str('cert', 'pem', name)}\
    "

    code, output = rc_cmd(cmd)
    if code != 0:
        if isinstance(output, str) and output.strip():
            print(f'Error: {output.splitlines()[0]}')
        return False
    else:
        if not validate_certificate(get_path_str('cert', 'pem', name)):
            return False

        print(f"File written to {get_path_str('cert', 'pem', name)}")
        print(f"File written to {get_path_str('cert', 'key', name)}")

def generate_tpm_csr(name, for_cert=False):
    data = gather_tpm_common_config_info(name, 'csr')
    if not data:
        return False

    make_tpm_pki_dir('csr', name)

    render(get_path_str('csr', 'cfg', name), TMPL_CERT, data)

    passin_pw = generate_tpm_private_key(name, data['key_type'], data['key_bits'], 'csr')
    if passin_pw is False:
        return False

    clear_tpm_lockout()

    cmd = f"openssl req\
        -provider tpm2\
        -provider default\
        -propquery '?provider=tpm2'\
        -new\
        -key {get_path_str('csr', 'key', name)}\
        {passin_pw}\
        -config {get_path_str('csr', 'cfg', name)}\
        -out {get_path_str('csr', 'pem', name)}\
    "

    code, output = rc_cmd(cmd)

    if code != 0:
        if isinstance(output, str) and output.strip():
            print(f'Error: {output.splitlines()[0]}')
        return False
    else:
        if not validate_csr(get_path_str('csr', 'pem', name)):
            return False

        print(f"File written to {get_path_str('csr', 'pem', name)}")
        print(f"File written to {get_path_str('csr', 'key', name)}")

def generate_keypair(name):
    data = gather_tpm_common_config_info(name, 'kpair')
    if not data:
        return False

    make_tpm_pki_dir('kpair', name)

    passin_pw = generate_tpm_private_key(name, data['key_type'], data['key_bits'], 'kpair')
    if passin_pw is False:
        return False

    clear_tpm_lockout()

    cmd = f"openssl pkey\
        -provider tpm2\
        -provider default\
        -propquery '?provider=tpm2'\
        -in {get_path_str('kpair', 'key', name)}\
        {passin_pw}\
        -pubout \
        -out {get_path_str('kpair', 'pem', name)}\
    "

    code, output = rc_cmd(cmd)

    if code != 0:
        if isinstance(output, str) and output.strip():
            print(f'Error: {output.splitlines()[0]}')
        return False
    else:
        if not validate_public_key(get_path_str('kpair', 'pem', name)):
            return False

        print(f"File written to {get_path_str('kpair', 'pem', name)}")
        print(f"File written to {get_path_str('kpair', 'key', name)}")


# Generation function for pkcs11
def generate_tpm_pkcs11_private_key(name, install=False):
    data = gather_tpm_common_config_info(name, 'pkcs11_key')
    if not data:
        return False

    keyopt = ''
    if data['key_type'] == 'rsa':
        keyopt = f'--algorithm rsa{data["key_bits"]}'
    elif data['key_type'] == 'ec':
        keyopt = f'--algorithm ecc{data["key_bits"]}'

    # key_file_path = get_path(pki_type, 'key', name)

    # if key_file_path.exists():
    #     if not ask_yes_no(
    #         'Do you want to overwrite the existing files?'
    #     ):
    #         return False

    clear_tpm_lockout()

    init_res = setup_tpm_pkcs11()
    if not init_res:
        print('Error with setting up tpm2-pkcs11, exiting')
        return False

    code, key_info = get_tpm_pkcs11_key_info(name)

    if code == PKCS11_KEY_ERROR:
        print(f"Error: Unexpected error when attempting to search for PKCS#11 key '{name}', exiting early")
        return False

    elif code == PKCS11_KEY_FOUND:
        print(f"Error: PKCS#11 key '{name}' already exists, exiting")
        return False

    pins = {}
    with open(TPM2_PIN_FILE, 'r') as f:
        pins = json.load(f)

    userpin = ""
    if pins:
        userpin = pins["user_pin"]

    if not userpin:
        print('Error: Could not get token PIN')
        return False

    cmd = f"tpm2_ptool addkey\
        --path={TPM2_PKCS11_STORE}\
        --label={TPM2_TOKEN_NAME}\
        --key-label={name}\
        --userpin={userpin}\
        {keyopt}\
    "
        # cmd = f" TPM2_PKCS11_STORE={TPM2_PKCS11_STORE}\
        #     --module ={TPM2_PKCS11_MODULE}\
        #     -provider tpm2\
        #     -propquery '?provider=tpm2'\
        #     -algorithm {key_type}\
        #     -out {str(key_file_path)}\
        #     -pkeyopt {keyopt}\
        #     {passphrase_cmd}\
        # "

    code, output = rc_cmd(cmd)
    if code != 0:
        if isinstance(output, str) and output.strip():
            print(f'Error: {output.splitlines()[0]}')
        return False

    if install:
        install_tpm_pkcs11_key_pair(name)

    return True


# Generation function for pkcs11 csr
def generate_tpm_pkcs11_csr(name, data=None, install=False):

    if install:
        print('Installing TPM-provider keys into the standard PKI configuration is not supported')
        return False

    code, key_info = get_tpm_pkcs11_key_info(name)

    if code == PKCS11_KEY_ERROR:
        print(f"Error: Unexpected error when attempting to search for PKCS#11 key '{name}'")
        return False

    elif code == PKCS11_KEY_NOT_FOUND:
        print(f"Error: PKCS#11 key '{name}' not found; please generate first")
        return False

    if not data:
        data = gather_tpm_common_config_info(name, 'pkcs11_csr')
        if not data:
            return False

    clear_tpm_lockout()
    pins = {}
    with open(TPM2_PIN_FILE, 'r') as f:
        pins = json.load(f)

    render(get_path_str('pkcs11_csr', 'cfg', name), TMPL_PKCS11_CSR, data)

    # For security purposes, it was recommended to use the pin as environment variable rather than pass into shell
    userpin = ""
    if pins:
        userpin = pins["user_pin"]

    if not userpin:
        print('Error: Could not get token PIN')
        return False

    env = os.environ.copy()
    env['TPM2_PKCS11_STORE'] = TPM2_PKCS11_STORE
    env['GNUTLS_PIN'] = userpin


    # Generate CSR
    key_uri = (
        f'pkcs11:token={TPM2_TOKEN_NAME};'
        f'object={name};type=private'
    )

    cmd = [
        'certtool',
        '--generate-request',
        '--template', get_path_str('pkcs11_csr', 'cfg', name),
        '--load-privkey', key_uri,
        '--outfile', get_path_str('pkcs11_csr', 'pem', name),
    ]

    code, output = rc_cmd(cmd, env=env, shell=False)
    if code != 0:
        if isinstance(output, str) and output.strip():
            print(f'Error: {output.splitlines()[0]}')
        return False

    return True


# Generation function for pkcs11 certificate signed by given CA
def generate_tpm_pkcs11_certificate_sign(name, ca_name, install=False):

    status, key_info = get_tpm_pkcs11_key_info(name)

    if status != PKCS11_KEY_FOUND:
        if status == PKCS11_KEY_NOT_FOUND:
            print(f"PKCS#11 key '{name}' not found")
        return False

    data = gather_tpm_common_config_info(name, 'pkcs11_cert')
    if not data:
        return False

    data['key_type'] = key_info['key_type']
    data['key_bits'] = key_info['key_bits']
    data['is_ca'] = False
    data['is_sub_ca'] = False
    data['extensions_only'] = True

    make_tpm_pki_dir('pkcs11_cert', name)

    cert_path = get_path_str('pkcs11_cert', 'pem', name)
    csr_path = get_path_str('pkcs11_csr', 'pem', name)
    cfg_path = get_path_str('pkcs11_cert', 'cfg', name)

    if not generate_tpm_pkcs11_csr(name, data=data):
        print('Error: Could not generate CSR required for certificate')
        return False

    # render(cfg_path, TMPL_PKCS11_CSR, data)
    render(cfg_path, TMPL_CERT, data)

    ca_passphrase = ask_input(
        f'Enter signing CA key passphrase for {ca_name} (blank if none):'
    )
    ca_passin = ''
    if ca_passphrase:
        ca_passin = 'pass:' + ca_passphrase
    if not sign_tpm_certificate(ca_name, csr_path, cert_path, cfg_path, data['valid_days'], ca_passin):
        print(f'Error: failed to sign tpm certificate with CA named {ca_name}')
        return False

    if not verify_pkcs11_certificate_key(name, cert_path):
        print('Error: failed to verify key matching with certificate, exiting')
        return False

    if not import_tpm_pkcs11_certificate(name, cert_path):
        print('Error: failed to import certificate to pkcs11 store')
        return False

    if install:
        install_tpm_pkcs11_certificate(name, cert_path)

    return True


# Generation function for pkcs11 certificate that is self signed
def generate_tpm_pkcs11_certificate_selfsign(name, install=False):

    if install:
        print('Installing TPM-provider keys into the standard PKI configuration is not supported')
        return False

    status, key_info = get_tpm_pkcs11_key_info(name)

    if status != PKCS11_KEY_FOUND:
        if status == PKCS11_KEY_NOT_FOUND:
            print(f"PKCS#11 key '{name}' not found")
        return False

    data = gather_tpm_common_config_info(name, 'pkcs11_cert')
    if not data:
        return False

    data['key_type'] = key_info['key_type']
    data['key_bits'] = key_info['key_bits']
    data['is_ca'] = False

    make_tpm_pki_dir('pkcs11_cert', name)

    cfg_path = get_path_str('pkcs11_cert', 'cfg', name)
    cert_path = get_path_str('pkcs11_cert', 'pem', name)

    render(cfg_path, TMPL_PKCS11_CSR, data)

    with open(TPM2_PIN_FILE, 'r', encoding='utf-8') as f:
        userpin = json.load(f)['user_pin']

    env = os.environ.copy()
    env['TPM2_PKCS11_STORE'] = TPM2_PKCS11_STORE
    env['GNUTLS_PIN'] = userpin

    key_uri = (
        f'pkcs11:token={TPM2_TOKEN_NAME};'
        f'object={name};type=private'
    )

    cmd = [
        'certtool',
        '--generate-self-signed',
        '--template', cfg_path,
        '--load-privkey', key_uri,
        '--outfile', cert_path,
    ]

    clear_tpm_lockout()

    code, output = rc_cmd(cmd, env=env, shell=False)
    if code != 0:
        if isinstance(output, str) and output.strip():
            print(f'Error generating certificate: {output.splitlines()[0]}')
        return False

    if not verify_pkcs11_certificate_key(name, cert_path):
        print('Error: failed to verify key matching with certificate, exiting')
        return False

    if not import_tpm_pkcs11_certificate(name, cert_path):
        print('Error: failed to import certificate to pkcs11 store')
        return False

    return True


def generate_ca_certificate(name, install=False, file=False):
    if install:
        print('Installing TPM-provider keys into the standard PKI configuration is not supported')
        return False

    data = gather_tpm_common_config_info(name, 'cert')
    if not data:
        return False

    data['is_ca'] = True
    data['is_sub_ca'] = False

    make_tpm_pki_dir('cert', name)
    passin_pw = generate_tpm_private_key(
        name, data['key_type'], data['key_bits'], 'cert'
    )
    if passin_pw is False:
        return False

    render(get_path_str('cert', 'cfg', name), TMPL_CERT, data)
    key_path = get_path_str('cert', 'key', name)
    cert_path = get_path_str('cert', 'pem', name)
    cfg_path = get_path_str('cert', 'cfg', name)
    cmd = (
        f"openssl req -provider tpm2 -provider default "
        f"-propquery '?provider=tpm2' -new -x509 -key {key_path} "
        f"{passin_pw} -days {data['valid_days']} "
        f"-config {cfg_path} -extensions v3_req -out {cert_path}"
    )

    clear_tpm_lockout()
    code, output = rc_cmd(cmd)
    if code != 0:
        if isinstance(output, str) and output.strip():
            print(f'Error: {output.splitlines()[0]}')
        return False
    if not validate_certificate(get_path_str('cert', 'pem', name)):
        return False

    if file:
        print(f"File written to {get_path_str('cert', 'pem', name)}")
        print(f"File written to {get_path_str('cert', 'key', name)}")
    else:
        print(get_path('cert', 'pem', name).read_text(), end='')
        print(f"File written to {get_path_str('cert', 'key', name)}")
    return True


def generate_ca_certificate_sign(name, ca_name, install=False, file=False):
    if install:
        print('Installing TPM-provider keys into the standard PKI configuration is not supported')
        return False

    ca_cert_path = get_path('cert', 'pem', ca_name)
    ca_key_path = get_path('cert', 'key', ca_name)
    if not ca_cert_path.exists() or not ca_key_path.exists():
        print(f"TPM CA certificate or private key for '{ca_name}' not found")
        return False

    ca_cert = load_certificate(ca_cert_path.read_text(), wrap_tags=False)
    if not ca_cert:
        print('Failed to load signing CA certificate, aborting')
        return False
    try:
        basic_constraints = ca_cert.extensions.get_extension_for_class(
            x509.BasicConstraints
        ).value
    except x509.ExtensionNotFound:
        basic_constraints = None
    if not basic_constraints or not basic_constraints.ca:
        print(f"Certificate '{ca_name}' is not a CA certificate")
        return False
    if name == ca_name:
        print('The new CA name must differ from the signing CA name')
        return False

    ca_passphrase = ask_input(
        f'Enter signing CA key passphrase for {ca_name} (blank if none):'
    )
    ca_passin = ''
    if ca_passphrase:
        ca_passin = ' -passin pass:' + ca_passphrase
    ca_cert_arg = str(ca_cert_path)
    ca_key_arg = str(ca_key_path)
    code, ca_public_key = rc_cmd(
        f'openssl x509 -in {ca_cert_arg} -pubkey -noout'
    )
    if code != 0:
        print('Failed to read the signing CA public key')
        return False
    clear_tpm_lockout()
    code, key_public_key = rc_cmd(
        f"openssl pkey -provider tpm2 -provider default "
        f"-propquery '?provider=tpm2' -in {ca_key_arg}{ca_passin} -pubout"
    )
    clear_tpm_lockout()
    if code != 0 or ca_public_key.strip() != key_public_key.strip():
        print('Signing CA certificate and TPM private key do not match')
        return False

    data = gather_tpm_common_config_info(name, 'cert')
    if not data:
        return False

    data['is_ca'] = True
    data['is_sub_ca'] = True

    make_tpm_pki_dir('cert', name)
    make_tpm_pki_dir('csr', name)
    passin_pw = generate_tpm_private_key(
        name, data['key_type'], data['key_bits'], 'cert'
    )
    if passin_pw is False:
        return False

    render(get_path_str('cert', 'cfg', name), TMPL_CERT, data)
    key_path = get_path_str('cert', 'key', name)
    csr_path = get_path_str('csr', 'pem', name)
    cfg_path = get_path_str('cert', 'cfg', name)
    cert_path = get_path_str('cert', 'pem', name)

    cmd = (
        f"openssl req -provider tpm2 -provider default "
        f"-propquery '?provider=tpm2' -new -key {key_path} "
        f"{passin_pw} -config {cfg_path} -out {csr_path}"
    )
    clear_tpm_lockout()
    code, output = rc_cmd(cmd)
    if code != 0:
        if isinstance(output, str) and output.strip():
            print(f'Error: {output.splitlines()[0]}')
        return False
    if not validate_csr(get_path_str('csr', 'pem', name)):
        return False

    serial = format(x509.random_serial_number(), 'x')
    cmd = (
        f"openssl x509 -provider tpm2 -provider default "
        f"-propquery '?provider=tpm2' -req -in {csr_path} "
        f"-CA {ca_cert_arg} -CAkey {ca_key_arg}{ca_passin} "
        f"-days {data['valid_days']} -set_serial 0x{serial} "
        f"-extfile {cfg_path} -extensions v3_req -out {cert_path}"
    )
    clear_tpm_lockout()
    code, output = rc_cmd(cmd)
    if code != 0:
        if isinstance(output, str) and output.strip():
            print(f'Error: {output.splitlines()[0]}')
        return False
    if not validate_certificate(get_path_str('cert', 'pem', name)):
        return False

    if file:
        print(f"File written to {get_path_str('cert', 'pem', name)}")
        print(f"TPM-backed private key stored at {get_path_str('cert', 'key', name)}")
    else:
        print(get_path('cert', 'pem', name).read_text(), end='')
        print(f"TPM-backed private key stored at {get_path_str('cert', 'key', name)}")
    return True

# Import functions
def import_routine(name, pki_type, path=None, key_path=None):
    algorithm = ''
    pki_str = ''

    if path:
        if not os.path.exists(path):
            print(f'Error: File not found at {path}')
            return False

        if pki_type == 'cert':
            if not validate_certificate(path):
                return False
            pki_str = 'certificate'
        elif pki_type == 'csr':
            if not validate_csr(path):
                return False
            pki_str = 'CSR'
        elif pki_type == 'kpair':
            if not validate_public_key(path):
                return False
            pki_str = 'public key'
    else:
        print(f'Error: Missing absolute path of {pki_str} file')
        return False

    if key_path:
        if not os.path.exists(key_path):
            print(f'Error: Key file not found at {key_path}')
            return False

        passwd_str = validate_pki_private_key(key_path)
        if passwd_str == False:
            return False

        algorithm = check_pki_key_algorithm(key_path, passwd_str)
        if not algorithm:
            return False
    else:
        print('Error: Missing absolute path of private key file')
        return False

    if not validate_pub_key_against_priv_key(pki_type, path, key_path, passwd_str):
        print('Error: Imported 2 files do not match')
        return False

    make_tpm_pki_dir(pki_type, name)

    if get_path(pki_type, 'key', name).exists():
        if not ask_yes_no(
            'Do you want to overwrite the existing files?'
        ):
            return False

    if path != get_path_str(pki_type, 'pem', name):
        shutil.copy(path, get_path(pki_type, 'pem', name))
    else:
        print('Error: Import source and destination are the same')
        return False

    tmp_pub_path = get_tpm_pki_dir()/pki_type/name/'import.pub'
    tmp_priv_path = get_tpm_pki_dir()/pki_type/name/'import.priv'

    handle = get_path(is_handle=True).read_text().strip()

    auth_value_str = ''
    if passwd_str:
        auth_value_str = f'-p {passwd_str.split(":", 1)[1]}'

    cmd = f'tpm2_import -C {handle} -G {algorithm} -i {key_path}\
        {passwd_str} -u {str(tmp_pub_path)} -r {str(tmp_priv_path)}\
        {auth_value_str}\
    '

    clear_tpm_lockout()
    code, output = rc_cmd(cmd)

    if code != 0:
        if isinstance(output, str) and output.strip():
            print(f'Error: {output.splitlines()[0]}')
        return False

    cmd = f"tpm2_encodeobject -C {handle}\
        -u {str(tmp_pub_path)} -r {str(tmp_priv_path)}\
        -o {get_path_str(pki_type, 'key', name)}\
    "

    clear_tpm_lockout()
    code, output = rc_cmd(cmd)

    if code != 0:
        if isinstance(output, str) and output.strip():
            print(f'Error: {output.splitlines()[0]}')
        return False
    else:
        tmp_pub_path.unlink(missing_ok=True)
        tmp_priv_path.unlink(missing_ok=True)

        if not validate_tpm_private_key(get_path_str(pki_type, 'key', name), passwd_str):
            return False

        print(f"File imported to {get_path_str(pki_type, 'pem', name)}")
        print(f"File imported to {get_path_str(pki_type, 'key', name)}")

def import_cert_with_tpm_key(name, path=None, key_path=None):
    if path:
        if not os.path.exists(path):
            print(f'Error: File not found at {path}')
            return False
        if not validate_certificate(path):
            return False
    else:
        print('Error: Missing absolute path of certificate file')
        return False

    if key_path:
        if not os.path.exists(key_path):
            print(f'Error: TPM key file not found at {key_path}')
            return False

        passwd_str = validate_tpm_private_key(key_path, '')
        if passwd_str == False:
            return False
    else:
        print('Error: Missing absolute path of TPM private key file')
        return False

    if not validate_certificate_against_tpm_priv_key(path, key_path):
        print('Error: Imported 2 files do not match')
        return False

    make_tpm_pki_dir('cert', name)
    if path != get_path_str('cert', 'pem', name):
        shutil.copy(path, get_path('cert', 'pem', name))
        shutil.copy(key_path, get_path('cert', 'key', name))
    else:
        print('Error: Import source and destination are the same')
        return False

    print(f"File imported to {get_path_str('cert', 'pem', name)}")
    print(f"File imported to {get_path_str('cert', 'key', name)}")

def show_csr(
    raw: bool, name: typing.Optional[str] = None, pem: typing.Optional[bool] = False
):
    headers = [
        'Name',
        'Subject',
        'Private Key',
    ]
    data = []
    csrs = get_tpm_list('csr')
    if csrs:
        for item in csrs:
            if name and name != item:
                continue

            if name and pem:
                content = get_path('csr', 'pem', item).read_text()
                print(content, end='')
                return

            lines = get_path('csr', 'pem', item).read_text().splitlines()

            clean = "".join(
                line.strip()
                for line in lines
                if "BEGIN CERTIFICATE REQUEST" not in line and "END CERTIFICATE REQUEST" not in line
            )
            csr = load_certificate_request(clean)

            if not csr:
                continue

            csr_subject_cn = csr.subject.rfc4514_string().split(',')[0]

            have_private = 'No'
            if get_path('csr', 'key', item).exists():
                key_info = check_pki_key_algorithm(get_path_str('csr', 'key', item), '--passin pass:', get_size=True, for_tpm=True)
                if key_info:
                    have_private = f'Yes ({key_info})'
                else:
                    return

            data.append(
                [
                    item,
                    csr_subject_cn,
                    have_private,
                ]
            )

    print('Certificate Signing Requests:')
    print(tabulate.tabulate(data, headers))

def show_certificate(
    raw: bool,
    name: typing.Optional[str] = None,
    pem: typing.Optional[bool] = False,
    fingerprint: typing.Optional[ArgsFingerprint] = None,
):
    headers = [
        'Name',
        'Type',
        'Subject CN',
        'Issuer CN',
        'Issued',
        'Expiry',
        'Private Key',
    ]
    data = []
    certs = get_tpm_list('cert')

    if certs:
        for item in certs:
            if name and name != item:
                continue

            lines = get_path('cert', 'pem', item).read_text().splitlines()

            clean = "".join(
                line.strip()
                for line in lines
                if "BEGIN CERTIFICATE" not in line and "END CERTIFICATE" not in line
            )
            cert = load_certificate(clean)

            if not cert:
                continue

            if name and pem:
                print(encode_certificate(cert))
                return
            elif name and fingerprint:
                print(get_certificate_fingerprint(cert, fingerprint))
                return

            cert_subject_cn = cert.subject.rfc4514_string().split(',')[0]
            cert_issuer_cn = cert.issuer.rfc4514_string().split(',')[0]
            cert_type = 'Unknown'

            try:
                ext = cert.extensions.get_extension_for_class(x509.ExtendedKeyUsage)
                if ext and ExtendedKeyUsageOID.SERVER_AUTH in ext.value:
                    cert_type = 'Server'
                elif ext and ExtendedKeyUsageOID.CLIENT_AUTH in ext.value:
                    cert_type = 'Client'
            except Exception:
                pass

            cert_path_str = get_path_str('cert', 'pem', item)
            if name and pem:
                content = get_path('cert', 'pem', item).read_text()
                print(content, end='')
                return
            elif name and fingerprint:
                print(get_certificate_fingerprint(cert_path_str, fingerprint))
                return

            have_private = 'No'
            if get_path('cert', 'key', item).exists():
                key_info = check_pki_key_algorithm(get_path_str('cert', 'key', item), '--passin pass:', get_size=True, for_tpm=True)
                if key_info:
                    have_private = f'Yes ({key_info})'
                else:
                    return

            data.append(
                [
                    item,
                    cert_type,
                    cert_subject_cn,
                    cert_issuer_cn,
                    cert.not_valid_before,
                    cert.not_valid_after,
                    have_private,
                ]
            )

    print('Certificates:')
    print(tabulate.tabulate(data, headers))

def show_kpair(
    raw: bool, name: typing.Optional[str] = None, pem: typing.Optional[bool] = False
):
    headers = [
        'Name',
        'Private Key',
    ]
    data = []
    kpairs = get_tpm_list('kpair')
    if kpairs:
        for item in kpairs:
            if name and name != item:
                continue

            if name and pem:
                content = get_path('kpair', 'key', item).read_text()
                print(content, end='')
                return

            have_private = 'No'
            if get_path('kpair', 'key', item).exists():
                key_info = check_pki_key_algorithm(get_path_str('kpair', 'key', item), '--passin pass:', get_size=True, for_tpm=True)
                if key_info:
                    have_private = f'Yes ({key_info})'
                else:
                    return

            data.append(
                [
                    item,
                    have_private,
                ]
            )

    print('Key-pairs:')
    print(tabulate.tabulate(data, headers))

def generate_tpm(
    raw: bool,
    tpm_pki_type: ArgsPkiType,
    name: typing.Optional[str],
    file: typing.Optional[bool],
    sign: typing.Optional[str],
    self_sign: typing.Optional[bool],
    install: typing.Optional[bool]
):
    if not tpm_enabled():
        print('Invalid action: TPM is disabled')
        return

    # FIPS 140-3 (§6.1): TPM-resident key generation/signing runs in the TPM,
    # not the validated OpenSSL module. On an uncertified fTPM this is outside
    # the FIPS boundary, so TPM-backed PKI generation is refused under FIPS.
    if fips_enabled():
        print('Invalid action: TPM-backed PKI generation is not FIPS-approved '
              '(the TPM is outside the validated boundary). Disable '
              '"system option fips" to use it.')
        return

    [(get_tpm_pki_dir() / d).mkdir(parents=True, exist_ok=True)
        for d in ('cert', 'csr', 'kpair')]

    try:
        if tpm_pki_type == 'cert':
            if self_sign:
                generate_certificate_selfsign(name)
        elif tpm_pki_type == 'ca':
            if self_sign:
                generate_ca_certificate(name, file=bool(file))
            elif sign:
                generate_ca_certificate_sign(name, sign, file=bool(file))
        elif tpm_pki_type == 'csr':
            generate_tpm_csr(name)
        elif tpm_pki_type == 'kpair':
            generate_keypair(name)
        elif tpm_pki_type == 'pkcs11_key':
            generate_tpm_pkcs11_private_key(name, install=install)
        elif tpm_pki_type == 'pkcs11_cert':
            if self_sign:
                generate_tpm_pkcs11_certificate_selfsign(name, install=install)
            elif sign:
                generate_tpm_pkcs11_certificate_sign(name, sign, install=install)

    except KeyboardInterrupt:
        print('Aborted')
        sys.exit(0)

def import_tpm(
    tpm_pki_type: ArgsPkiType,
    name: typing.Optional[str],
    path: typing.Optional[str],
    kpath: typing.Optional[str]
):
    if not tpm_enabled():
        print('Invalid action: TPM is disabled')
        return

    # FIPS 140-3 (§6.1): importing a key into the TPM makes the TPM the crypto
    # operator for it -- outside the validated OpenSSL boundary on an uncertified
    # fTPM. Refused under FIPS.
    if fips_enabled():
        print('Invalid action: TPM-backed PKI import is not FIPS-approved '
              '(the TPM is outside the validated boundary). Disable '
              '"system option fips" to use it.')
        return

    [(get_tpm_pki_dir() / d).mkdir(parents=True, exist_ok=True)
        for d in ('cert', 'csr', 'kpair')]

    if not ensure_persistent_primary_handle():
        return

    try:
        if tpm_pki_type == 'cert_with_tpm':
            import_cert_with_tpm_key(name, path=path, key_path=kpath)
        else:
            import_routine(name, tpm_pki_type, path=path, key_path=kpath)
        return
    except KeyboardInterrupt:
        print('Aborted')
        sys.exit(0)

def show_all(raw):
    show_csr(raw)
    print('\n')
    show_certificate(raw)
    print('\n')
    show_kpair(raw)

if __name__ == '__main__':
    try:
        res = vyos.opmode.run(sys.modules[__name__])
        if res:
            print(res)
    except (ValueError, vyos.opmode.Error) as e:
        print(e)
        sys.exit(1)
