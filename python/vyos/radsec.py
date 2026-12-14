# Copyright (C) 2026 Perle Systems Limited
#
# This library is free software; you can redistribute it and/or
# modify it under the terms of the GNU Lesser General Public
# License as published by the Free Software Foundation; either
# version 2.1 of the License, or (at your option) any later version.
#
# This library is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the GNU
# Lesser General Public License for more details.
#
# You should have received a copy of the GNU Lesser General Public
# License along with this library.  If not, see <http://www.gnu.org/licenses/>.

"""RadSec (RADIUS over TLS) through local radsecproxy instances.

Each RADIUS consumer (system login, ...) gets its own radsecproxy instance
(systemd unit vyos-radsecproxy@<instance>): the consumer keeps speaking
classic RADIUS, to 127.0.0.1:<local port> with a generated secret, and the
instance forwards to the consumer's "system radsec server" entries over TLS.
One instance per consumer because radsecproxy identifies clients by source
address only, so a shared instance could not route each consumer to its own
servers.

The instance's files (config, certificates, key) are passed to the
DynamicUser service as systemd credentials, so they stay root-only on disk.
"""

import os
import secrets

from vyos import ConfigError
from vyos.template import is_ip
from vyos.template import is_ipv4
from vyos.template import render_to_string
from vyos.utils.dict import dict_search
from vyos.utils.file import makedir
from vyos.utils.file import read_file
from vyos.utils.file import write_file
from vyos.utils.process import call
from vyos.utils.process import is_systemd_service_active

RUN_DIR = '/run/radsecproxy'
LOCAL_ADDRESS = '127.0.0.1'
# Local listener per consumer instance; accounting uses port + 1
LOCAL_PORTS = {'login': 18120}
# Seconds a consumer waits for an answer from its local proxy, unless
# "system radsec timeout" is set
DEFAULT_TIMEOUT = 5
CREDENTIAL_ID = 'rsp'
CONFIG_FILE = 'radsecproxy.conf'

# Consumer instance -> CLI path of its radsec-server list
CONSUMER_PATHS = {
    'login': ['system', 'login', 'radius', 'radsec-server'],
}


def unit_name(instance: str) -> str:
    return f'vyos-radsecproxy@{instance}.service'


def instance_dir(instance: str) -> str:
    return os.path.join(RUN_DIR, instance)


def credential_path(instance: str, filename: str) -> str:
    """Where the service sees an instance file (systemd LoadCredential)."""
    return f'/run/credentials/{unit_name(instance)}/{CREDENTIAL_ID}_{filename}'


def local_port(instance: str) -> int:
    return LOCAL_PORTS[instance]


def local_secret(instance: str) -> str:
    """Shared secret between the consumer and its local proxy instance.

    Random, created on first use and kept in /run, so it is new after every
    boot and never appears in the configuration.
    """
    path = os.path.join(RUN_DIR, f'{instance}.secret')
    if os.path.isfile(path):
        secret = read_file(path)
        if secret:
            return secret
    makedir(RUN_DIR)
    os.chmod(RUN_DIR, 0o700)
    secret = secrets.token_hex(24)
    write_file(path, secret, mode=0o600)
    return secret


# Consumer instance -> CLI path of its own source-address, which overrides
# "system radsec source-address" for its proxy instance
CONSUMER_SOURCE_PATHS = {
    'login': ['system', 'login', 'radius', 'source-address'],
}


def consumer_source_addresses(conf, instance: str) -> list:
    path = CONSUMER_SOURCE_PATHS[instance]
    return conf.return_values(path) if conf.exists(path) else []


def consumers(conf) -> dict:
    """{instance: [radsec server names]} for every consumer using RadSec."""
    result = {}
    for instance, path in CONSUMER_PATHS.items():
        names = conf.return_values(path)
        if names:
            result[instance] = names
    return result


# FIPS 140-3: keys and signatures the validated module accepts for TLS
FIPS_EC_CURVES = ('secp256r1', 'secp384r1', 'secp521r1')
FIPS_MIN_RSA_BITS = 2048
FIPS_SIGNATURE_HASHES = ('sha224', 'sha256', 'sha384', 'sha512')


def fips_certificate_problems(pem: str, with_key: str = None) -> list:
    """Why a certificate (and optionally its private key) isn't FIPS-usable."""
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives.asymmetric import rsa
    from vyos.pki import load_certificate
    from vyos.pki import load_private_key

    problems = []
    cert = load_certificate(pem, wrap_tags=True)
    hash_alg = cert.signature_hash_algorithm
    if hash_alg is None or hash_alg.name not in FIPS_SIGNATURE_HASHES:
        name = hash_alg.name if hash_alg else 'none (EdDSA)'
        problems.append(f'signature hash {name} is not approved (SHA-2 required)')

    keys = [cert.public_key()]
    if with_key:
        keys.append(load_private_key(with_key, passphrase=None, wrap_tags=True))
    for key in keys:
        if isinstance(key, (rsa.RSAPublicKey, rsa.RSAPrivateKey)):
            if key.key_size < FIPS_MIN_RSA_BITS:
                problems.append(f'RSA key of {key.key_size} bits (minimum {FIPS_MIN_RSA_BITS})')
        elif isinstance(key, (ec.EllipticCurvePublicKey, ec.EllipticCurvePrivateKey)):
            if key.curve.name not in FIPS_EC_CURVES:
                problems.append(f'EC curve {key.curve.name} is not approved (P-256, P-384, P-521)')
        else:
            kind = type(key).__name__.lstrip('_').replace('PublicKey', '').replace('PrivateKey', '')
            problems.append(f'{kind} keys are not approved (RSA or ECDSA required)')
    return list(dict.fromkeys(problems))


def source_addresses(radsec: dict, own=None) -> list:
    """Source addresses of the TLS leg: the consumer's own, else system radsec's."""
    addresses = own or (radsec or {}).get('source_address') or []
    return [addresses] if isinstance(addresses, str) else list(addresses)


def verify_server(name: str, server: dict, pki: dict, source_address=None,
                  fips_mode: bool = False):
    if 'address' not in server:
        raise ConfigError(f'RadSec server "{name}": address is required')
    for key, label, section in (('ca_certificate', 'ca-certificate', 'ca'),
                                ('certificate', 'certificate', 'certificate')):
        if key not in server:
            raise ConfigError(f'RadSec server "{name}": {label} is required')
        pki_name = server[key]
        entry = dict_search(f'{section}.{pki_name}', pki or {})
        if not entry or 'certificate' not in entry:
            raise ConfigError(
                f'RadSec server "{name}": {label} "{pki_name}" not found in pki')
    cert = pki['certificate'][server['certificate']]
    if not dict_search('private.key', cert):
        raise ConfigError(
            f'RadSec server "{name}": certificate "{server["certificate"]}" '
            'has no private key in pki')
    if 'password_protected' in cert.get('private', {}):
        raise ConfigError(
            f'RadSec server "{name}": password-protected private keys are not supported')
    if fips_mode:
        checks = [('ca-certificate', server['ca_certificate'],
                   pki['ca'][server['ca_certificate']]['certificate'], None),
                  ('certificate', server['certificate'], cert['certificate'],
                   cert['private']['key'])]
        for label, pki_name, pem, key in checks:
            problems = fips_certificate_problems(pem, key)
            if problems:
                raise ConfigError(
                    f'FIPS 140-3: RadSec server "{name}" {label} "{pki_name}": '
                    + '; '.join(problems))

    verify_source_family(name, server, source_addresses({}, source_address))


def verify_source_family(name: str, server: dict, sources: list):
    """A server given by IP needs a source address of its IP version."""
    address = server['address']
    if sources and is_ip(address) and not any(
            is_ipv4(source) == is_ipv4(address) for source in sources):
        raise ConfigError(
            f'RadSec server "{name}": address {address} and source-address '
            f'{", ".join(sources)} are of different IP versions')


def verify_consumer(label: str, names: list, radsec: dict, pki: dict,
                    fips_mode: bool = False, own_source_addresses=None):
    """Checks for a consumer that lists radsec-server entries.

    own_source_addresses: the consumer's own source-address, which replaces
    "system radsec source-address" for its proxy instance.
    """
    servers = (radsec or {}).get('server', {})
    sources = source_addresses(radsec, own_source_addresses)
    for name in names:
        if name not in servers:
            raise ConfigError(
                f'{label}: RadSec server "{name}" is not defined under "system radsec server"')
        verify_server(name, servers[name], pki, sources, fips_mode)
    if all('disable' in servers[name] for name in names):
        raise ConfigError(f'{label}: all RadSec servers are disabled')


def _cert_chain(pem: str, pki: dict) -> str:
    from vyos.pki import encode_certificate
    from vyos.pki import find_chain
    from vyos.pki import load_certificate

    cas = [load_certificate(ca['certificate'])
           for ca in (pki.get('ca') or {}).values() if 'certificate' in ca]
    chain = find_chain(load_certificate(pem), cas)
    return '\n'.join(encode_certificate(cert) for cert in chain)


def _private_key(pem: str) -> str:
    from vyos.pki import encode_private_key
    from vyos.pki import load_private_key

    key = load_private_key(pem, passphrase=None, wrap_tags=True)
    return encode_private_key(key, passphrase=None)


def instance_files(instance: str, names: list, radsec: dict, pki: dict,
                   own_source_addresses=None) -> dict:
    """{filename: content} for the instance directory."""
    files = {}
    servers = []
    for name in names:
        server = radsec['server'][name]
        if 'disable' in server:
            continue
        ca_file = f'ca-{name}.pem'
        cert_file = f'cert-{name}.pem'
        key_file = f'key-{name}.pem'
        files[ca_file] = _cert_chain(pki['ca'][server['ca_certificate']]['certificate'], pki)
        cert = pki['certificate'][server['certificate']]
        files[cert_file] = _cert_chain(cert['certificate'], pki)
        files[key_file] = _private_key(cert['private']['key'])
        servers.append({
            'name': name,
            'address': server['address'],
            'port': int(server.get('port', 2083)),
            'server_name': server.get('server_name'),
            'status_server': server.get('status_server', 'auto'),
            'idle_timeout': int(server['idle_timeout']) if 'idle_timeout' in server else None,
            'ca_file': credential_path(instance, ca_file),
            'cert_file': credential_path(instance, cert_file),
            'key_file': credential_path(instance, key_file),
        })

    context = {
        'owner': 'vyos.radsec',
        'instance': instance,
        'local_address': LOCAL_ADDRESS,
        'local_port': local_port(instance),
        'local_secret': local_secret(instance),
        'servers': servers,
    }
    context['source_addresses'] = source_addresses(radsec, own_source_addresses)
    files[CONFIG_FILE] = render_to_string('radsecproxy/radsecproxy.conf.j2', context)
    return files


def write_instance(instance: str, names: list, radsec: dict, pki: dict,
                   own_source_addresses=None) -> bool:
    """Write the instance directory; True if anything changed."""
    files = instance_files(instance, names, radsec, pki, own_source_addresses)
    directory = instance_dir(instance)
    makedir(RUN_DIR)
    os.chmod(RUN_DIR, 0o700)
    makedir(directory)
    os.chmod(directory, 0o700)

    changed = False
    for filename in os.listdir(directory):
        if filename not in files:
            os.unlink(os.path.join(directory, filename))
            changed = True
    for filename, content in files.items():
        path = os.path.join(directory, filename)
        if os.path.isfile(path) and read_file(path) == content.strip():
            continue
        write_file(path, content, mode=0o600)
        changed = True
    return changed


def client_settings(instance: str, radsec: dict, timeout=None) -> dict:
    """What the consumer's RADIUS client is configured with.

    timeout: the consumer's own, else "system radsec timeout", else the default.
    """
    return {
        'address': LOCAL_ADDRESS,
        'port': local_port(instance),
        'secret': local_secret(instance),
        'timeout': int(timeout or (radsec or {}).get('timeout', DEFAULT_TIMEOUT)),
    }


def start_instance(instance: str, changed: bool):
    unit = unit_name(instance)
    if changed or not is_systemd_service_active(unit):
        call(f'systemctl restart {unit}')


def remove_instance(instance: str):
    unit = unit_name(instance)
    if is_systemd_service_active(unit):
        call(f'systemctl stop {unit}')
    directory = instance_dir(instance)
    if os.path.isdir(directory):
        for filename in os.listdir(directory):
            os.unlink(os.path.join(directory, filename))
        os.rmdir(directory)
    secret = os.path.join(RUN_DIR, f'{instance}.secret')
    if os.path.isfile(secret):
        os.unlink(secret)
