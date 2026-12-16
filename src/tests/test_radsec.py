#!/usr/bin/env python3
#
# Copyright (C) 2026 Perle Systems Limited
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

# RadSec: "system radsec" servers and the per-consumer radsecproxy instance

import os
import subprocess
import tempfile
import unittest
from unittest import mock

from vyos import radsec
from vyos.base import ConfigError
from vyos.template import render_to_string

TEMPLATES = os.path.join(os.path.dirname(os.path.abspath(__file__)), '../../data/templates')


def _pki_body(pem: str) -> str:
    """PEM as stored in the VyOS pki tree: base64 only, no header lines."""
    return ''.join(line for line in pem.splitlines() if not line.startswith('-----'))


def _make_pki(directory):
    def run(*args):
        subprocess.run(['openssl', *args], cwd=directory, check=True,
                       capture_output=True)

    run('req', '-x509', '-newkey', 'ec', '-pkeyopt', 'ec_paramgen_curve:P-256',
        '-nodes', '-keyout', 'ca.key', '-out', 'ca.crt', '-subj', '/CN=Test CA',
        '-days', '2')
    run('req', '-newkey', 'ec', '-pkeyopt', 'ec_paramgen_curve:P-256', '-nodes',
        '-keyout', 'r.key', '-out', 'r.csr', '-subj', '/CN=router')
    run('x509', '-req', '-in', 'r.csr', '-CA', 'ca.crt', '-CAkey', 'ca.key',
        '-CAcreateserial', '-out', 'r.crt', '-days', '2')
    # not usable under FIPS: RSA-1024 client key, Ed25519 client key
    run('req', '-newkey', 'rsa:1024', '-nodes', '-keyout', 'weak.key', '-out',
        'weak.csr', '-subj', '/CN=weak')
    run('x509', '-req', '-in', 'weak.csr', '-CA', 'ca.crt', '-CAkey', 'ca.key',
        '-CAcreateserial', '-out', 'weak.crt', '-days', '2')
    run('req', '-newkey', 'ed25519', '-nodes', '-keyout', 'ed.key', '-out',
        'ed.csr', '-subj', '/CN=ed')
    run('x509', '-req', '-in', 'ed.csr', '-CA', 'ca.crt', '-CAkey', 'ca.key',
        '-CAcreateserial', '-out', 'ed.crt', '-days', '2')

    def read(name):
        with open(os.path.join(directory, name)) as f:
            return f.read()

    def entry(name):
        return {'certificate': _pki_body(read(f'{name}.crt')),
                'private': {'key': _pki_body(read(f'{name}.key'))}}

    return {
        'ca': {'lab-ca': {'certificate': _pki_body(read('ca.crt'))}},
        'certificate': {'router': entry('r'), 'weak': entry('weak'), 'ed': entry('ed')},
    }


class TestRadsec(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.pki = _make_pki(cls.tmp.name)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def setUp(self):
        self.run_dir = tempfile.TemporaryDirectory()
        patcher = mock.patch.object(radsec, 'RUN_DIR', self.run_dir.name)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self.run_dir.cleanup)
        render = mock.patch.object(
            radsec, 'render_to_string',
            lambda tmpl, ctx: render_to_string(tmpl, ctx, location=TEMPLATES))
        render.start()
        self.addCleanup(render.stop)

    def server(self, **extra):
        return {'address': '192.0.2.10', 'port': '2083',
                'ca_certificate': 'lab-ca', 'certificate': 'router', **extra}

    def test_instance_config(self):
        conf = {'server': {
            'rs1': self.server(server_name='radius.example.com'),
            'rs2': self.server(address='2001:db8::10', port='2084'),
            'off': self.server(disable={}),
        }, 'source_address': '192.0.2.1'}
        files = radsec.instance_files('login', ['rs1', 'off', 'rs2'], conf, self.pki)
        text = files['radsecproxy.conf']

        self.assertIn('ListenUDP 127.0.0.1:18120\n', text)
        self.assertIn('ListenUDP 127.0.0.1:18121\n', text)
        self.assertIn('SourceTLS 192.0.2.1\n', text)
        self.assertIn(f'Secret {radsec.local_secret("login")}\n', text)
        self.assertIn('ServerName radius.example.com', text)
        self.assertIn('Host [2001:db8::10]\n    Port 2084', text)
        cred = '/run/credentials/vyos-radsecproxy@login.service/rsp_'
        self.assertIn(f'CACertificateFile {cred}ca-rs1.pem', text)
        self.assertIn(f'CertificateKeyFile {cred}key-rs2.pem', text)
        # disabled servers are left out; order is kept for fail-over
        self.assertNotIn('server off', text)
        self.assertNotIn('ca-off', text)
        realm = text.split('realm * {')[1]
        self.assertLess(realm.index('Server rs1'), realm.index('Server rs2'))
        self.assertEqual(sorted(files), [
            'ca-rs1.pem', 'ca-rs2.pem', 'cert-rs1.pem', 'cert-rs2.pem',
            'key-rs1.pem', 'key-rs2.pem', 'radsecproxy.conf'])
        self.assertIn('BEGIN PRIVATE KEY', files['key-rs1.pem'])
        self.assertIn('BEGIN CERTIFICATE', files['ca-rs1.pem'])

    def test_source_addresses(self):
        conf = {'server': {'rs1': self.server()}, 'source_address': '192.0.2.1'}
        text = radsec.instance_files('login', ['rs1'], conf, self.pki)['radsecproxy.conf']
        self.assertIn('SourceTLS 192.0.2.1\n', text)

        # the consumer's own addresses (one per IP version) replace the shared one
        files = radsec.instance_files('login', ['rs1'], conf, self.pki,
                                      ['198.51.100.1', '2001:db8::1'])
        text = files['radsecproxy.conf']
        self.assertIn('SourceTLS 198.51.100.1\nSourceTLS [2001:db8::1]\n', text)
        self.assertNotIn('SourceTLS 192.0.2.1\n', text)

        text = radsec.instance_files('login', ['rs1'], {'server': conf['server']},
                                     self.pki)['radsecproxy.conf']
        self.assertNotIn('SourceTLS', text)

    def test_source_address_changes_instance(self):
        conf = {'server': {'rs1': self.server()}}
        self.assertTrue(radsec.write_instance('login', ['rs1'], conf, self.pki))
        self.assertFalse(radsec.write_instance('login', ['rs1'], conf, self.pki))
        self.assertTrue(radsec.write_instance('login', ['rs1'], conf, self.pki,
                                              ['192.0.2.1']))

    def server_block(self, text, name):
        return text.split(f'server {name} {{')[1].split('}')[0]

    def test_keepalive_options(self):
        conf = {'server': {
            'plain': self.server(),
            'kept': self.server(status_server='on', idle_timeout='300'),
        }}
        text = radsec.instance_files('login', ['plain', 'kept'], conf, self.pki)['radsecproxy.conf']
        plain = self.server_block(text, 'plain')
        kept = self.server_block(text, 'kept')
        # default stays as before; TCP keepalive always on
        self.assertIn('StatusServer auto\n', plain)
        self.assertIn('TCPKeepalive on\n', plain)
        self.assertNotIn('IdleTimeout', plain)
        self.assertIn('StatusServer on\n', kept)
        self.assertIn('IdleTimeout 300\n', kept)

    def test_local_secret_stable_and_private(self):
        first = radsec.local_secret('login')
        self.assertEqual(first, radsec.local_secret('login'))
        self.assertGreaterEqual(len(first), 32)
        path = os.path.join(radsec.RUN_DIR, 'login.secret')
        self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)

    def test_write_instance_reports_changes(self):
        conf = {'server': {'rs1': self.server()}}
        self.assertTrue(radsec.write_instance('login', ['rs1'], conf, self.pki))
        self.assertFalse(radsec.write_instance('login', ['rs1'], conf, self.pki))
        conf['server']['rs1']['port'] = '2090'
        self.assertTrue(radsec.write_instance('login', ['rs1'], conf, self.pki))
        directory = radsec.instance_dir('login')
        self.assertEqual(os.stat(directory).st_mode & 0o777, 0o700)
        for name in os.listdir(directory):
            self.assertEqual(os.stat(os.path.join(directory, name)).st_mode & 0o777, 0o600)

    def test_verify_server(self):
        radsec.verify_server('rs1', self.server(), self.pki)
        cases = [
            ({'address': None}, 'address is required'),
            ({'ca_certificate': 'nope'}, 'ca-certificate "nope" not found'),
            ({'certificate': 'nope'}, 'certificate "nope" not found'),
        ]
        for change, message in cases:
            server = {k: v for k, v in {**self.server(), **change}.items() if v is not None}
            with self.assertRaisesRegex(ConfigError, message):
                radsec.verify_server('rs1', server, self.pki)
        with self.assertRaisesRegex(ConfigError, 'different IP versions'):
            radsec.verify_server('rs1', self.server(address='2001:db8::1'),
                                 self.pki, '192.0.2.1')
        no_key = {'ca': self.pki['ca'], 'certificate': {'router': {
            'certificate': self.pki['certificate']['router']['certificate']}}}
        with self.assertRaisesRegex(ConfigError, 'no private key'):
            radsec.verify_server('rs1', self.server(), no_key)

    def test_verify_consumer_source_address(self):
        conf = {'server': {'rs1': self.server()}, 'source_address': '2001:db8::1'}
        # the shared IPv6 source doesn't suit an IPv4 server ...
        with self.assertRaisesRegex(ConfigError, 'different IP versions'):
            radsec.verify_consumer('login', ['rs1'], conf, self.pki)
        # ... unless the consumer brings its own, or one of each version
        radsec.verify_consumer('login', ['rs1'], conf, self.pki,
                               own_source_addresses=['192.0.2.1'])
        radsec.verify_consumer('login', ['rs1'], conf, self.pki,
                               own_source_addresses=['2001:db8::1', '192.0.2.1'])
        with self.assertRaisesRegex(ConfigError, 'different IP versions'):
            radsec.verify_consumer('login', ['rs1'], {'server': conf['server']},
                                   self.pki, own_source_addresses=['2001:db8::1'])
        # a server given by name has no IP version to compare
        named = {'server': {'rs1': self.server(address='radius.example.com')}}
        radsec.verify_consumer('login', ['rs1'], named, self.pki,
                               own_source_addresses=['2001:db8::1'])

    def test_consumer_source_addresses_from_config(self):
        class Conf:
            def exists(self, path):
                return path == ['system', 'login', 'radius', 'source-address']

            def return_values(self, path):
                return ['192.0.2.1']

        self.assertEqual(radsec.consumer_source_addresses(Conf(), 'login'), ['192.0.2.1'])

        class Empty(Conf):
            def exists(self, path):
                return False

        self.assertEqual(radsec.consumer_source_addresses(Empty(), 'login'), [])

    def test_client_settings_timeout(self):
        self.assertEqual(radsec.client_settings('login', {})['timeout'], 5)
        settings = radsec.client_settings('login', {'timeout': '12'})
        self.assertEqual(settings['timeout'], 12)
        self.assertEqual(settings['port'], 18120)
        self.assertEqual(settings['secret'], radsec.local_secret('login'))
        # the consumer's own timeout wins over "system radsec timeout"
        self.assertEqual(radsec.client_settings('login', {'timeout': '12'}, '20')['timeout'], 20)
        self.assertEqual(radsec.client_settings('login', {'timeout': '12'}, None)['timeout'], 12)

    def test_fips_certificate_checks(self):
        radsec.verify_server('rs1', self.server(), self.pki, fips_mode=True)
        for cert, message in (('weak', 'RSA key of 1024 bits'),
                              ('ed', 'Ed25519 keys')):
            server = self.server(certificate=cert)
            radsec.verify_server('rs1', server, self.pki)
            with self.assertRaisesRegex(ConfigError, f'(?s)FIPS 140-3: .*{message}'):
                radsec.verify_server('rs1', server, self.pki, fips_mode=True)

    def test_verify_consumer(self):
        conf = {'server': {'rs1': self.server(disable={})}}
        with self.assertRaisesRegex(ConfigError, 'not defined'):
            radsec.verify_consumer('login', ['missing'], conf, self.pki)
        with self.assertRaisesRegex(ConfigError, 'all RadSec servers are disabled'):
            radsec.verify_consumer('login', ['rs1'], conf, self.pki)


class TestPamRadiusTemplate(unittest.TestCase):
    def render(self, login):
        return render_to_string('login/pam_radius_auth.conf.j2', login, location=TEMPLATES)

    def test_radsec_points_at_local_proxy(self):
        text = self.render({
            'radius': {'radsec_server': ['rs1']},
            'radsec_client': {'address': '127.0.0.1', 'port': 18120,
                              'secret': 'abc123', 'timeout': 15},
        })
        self.assertIn('127.0.0.1:18120 abc123', text)
        self.assertNotIn(':1812 ', text)

    def test_classic_unchanged(self):
        text = self.render({'radius': {'server': {'192.0.2.5': {
            'port': '1812', 'key': 'secret', 'timeout': '2', 'priority': '255'}}}})
        self.assertIn('192.0.2.5:1812 secret', text)


if __name__ == '__main__':
    unittest.main()
