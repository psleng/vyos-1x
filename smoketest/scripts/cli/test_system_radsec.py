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

import json
import os
import tempfile
import unittest

from base_vyostest_shim import VyOSUnitTestSHIM

from vyos.configsession import ConfigSessionError
from vyos.utils.file import read_file
from vyos.utils.process import cmd
from vyos.utils.process import is_systemd_service_active

base_path = ['system', 'radsec']
login_radius = ['system', 'login', 'radius']
ca_name = 'smoketest-radsec-ca'
cert_name = 'smoketest-radsec-client'
unit = 'vyos-radsecproxy@login.service'
instance_conf = '/run/radsecproxy/login/radsecproxy.conf'
pam_conf = '/etc/pam_radius_auth.conf'
op_script = '/usr/libexec/vyos/op_mode/radsec.py'
op_wrapper = '/opt/vyatta/bin/vyatta-op-cmd-wrapper'


def pki_body(path):
    return ''.join(line for line in read_file(path).splitlines()
                   if not line.startswith('-----'))


class TestSystemRadsec(VyOSUnitTestSHIM.TestCase):
    @classmethod
    def setUpClass(cls):
        super(TestSystemRadsec, cls).setUpClass()
        cls.cli_delete(cls, login_radius)
        cls.cli_delete(cls, base_path)

        with tempfile.TemporaryDirectory() as tmp:
            cmd(f'openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:P-256 '
                f'-nodes -keyout {tmp}/ca.key -out {tmp}/ca.crt -subj /CN=ca -days 2')
            cmd(f'openssl req -newkey ec -pkeyopt ec_paramgen_curve:P-256 -nodes '
                f'-keyout {tmp}/c.key -out {tmp}/c.csr -subj /CN=router')
            cmd(f'openssl x509 -req -in {tmp}/c.csr -CA {tmp}/ca.crt '
                f'-CAkey {tmp}/ca.key -CAcreateserial -out {tmp}/c.crt -days 2')
            cls.ca = pki_body(f'{tmp}/ca.crt')
            cls.cert = pki_body(f'{tmp}/c.crt')
            cls.key = pki_body(f'{tmp}/c.key')

    def setUp(self):
        self.cli_set(['pki', 'ca', ca_name, 'certificate', self.ca])
        self.cli_set(['pki', 'certificate', cert_name, 'certificate', self.cert])
        self.cli_set(['pki', 'certificate', cert_name, 'private', 'key', self.key])

    def tearDown(self):
        self.cli_delete(login_radius)
        self.cli_delete(base_path)
        self.cli_delete(['pki', 'ca', ca_name])
        self.cli_delete(['pki', 'certificate', cert_name])
        self.cli_commit()

        self.assertFalse(is_systemd_service_active(unit))
        self.assertFalse(os.path.exists(instance_conf))
        super().tearDown()

    def set_server(self, name, address):
        self.cli_set(base_path + ['server', name, 'address', address])
        self.cli_set(base_path + ['server', name, 'ca-certificate', ca_name])
        self.cli_set(base_path + ['server', name, 'certificate', cert_name])

    def test_login_over_radsec(self):
        self.set_server('rs1', '192.0.2.10')
        self.cli_set(base_path + ['server', 'rs1', 'server-name', 'radius.example.com'])
        self.set_server('rs2', '192.0.2.11')
        self.cli_set(base_path + ['server', 'rs2', 'port', '2084'])
        self.cli_set(base_path + ['timeout', '7'])
        self.cli_set(login_radius + ['radsec-server', 'rs1'])
        self.cli_set(login_radius + ['radsec-server', 'rs2'])

        # RADIUS servers over UDP and RadSec are exclusive
        self.cli_set(login_radius + ['server', '192.0.2.5', 'key', 'secret'])
        with self.assertRaises(ConfigSessionError):
            self.cli_commit()
        self.cli_delete(login_radius + ['server'])
        self.cli_commit()

        self.assertTrue(is_systemd_service_active(unit))
        tmp = cmd(f'sudo cat {instance_conf}')
        self.assertIn('ListenUDP 127.0.0.1:18120', tmp)
        self.assertIn('Host 192.0.2.10\n    Port 2083', tmp)
        self.assertIn('Host 192.0.2.11\n    Port 2084', tmp)
        self.assertIn('ServerName radius.example.com', tmp)
        realm = tmp.split('realm * {')[1]
        self.assertLess(realm.index('Server rs1'), realm.index('Server rs2'))
        self.assertIn('StatusServer auto', tmp)
        self.assertIn('TCPKeepalive on', tmp)
        self.assertNotIn('IdleTimeout', tmp)

        pam = cmd(f'sudo cat {pam_conf}')
        self.assertRegex(pam, r'\n127\.0\.0\.1:18120 [0-9a-f]{48}\s+7\n')

        # a server in use cannot be removed
        self.cli_delete(base_path + ['server', 'rs2'])
        with self.assertRaises(ConfigSessionError):
            self.cli_commit()
        self.cli_discard()

        # changing a server alone restarts the login instance
        self.cli_set(base_path + ['server', 'rs2', 'port', '2085'])
        self.cli_commit()
        self.assertIn('Port 2085', cmd(f'sudo cat {instance_conf}'))

        # keepalive: Status-Server every 25 s, optional idle close
        self.cli_set(base_path + ['server', 'rs2', 'status-server', 'on'])
        self.cli_set(base_path + ['server', 'rs2', 'idle-timeout', '300'])
        self.cli_commit()
        rs2 = cmd(f'sudo cat {instance_conf}').split('server rs2 {')[1].split('}')[0]
        self.assertIn('StatusServer on', rs2)
        self.assertIn('IdleTimeout 300', rs2)

    def test_login_source_address_and_timeout(self):
        self.set_server('rs1', '192.0.2.10')
        self.cli_set(login_radius + ['radsec-server', 'rs1'])
        self.cli_set(login_radius + ['source-address', '127.0.0.1'])
        self.cli_set(login_radius + ['timeout', '9'])
        # the shared source-address is not used while login has its own
        self.cli_set(base_path + ['source-address', '2001:db8::1'])
        self.cli_set(base_path + ['timeout', '7'])
        self.cli_commit()

        tmp = cmd(f'sudo cat {instance_conf}')
        self.assertIn('SourceTLS 127.0.0.1\n', tmp)
        self.assertNotIn('2001:db8::1', tmp)
        self.assertRegex(cmd(f'sudo cat {pam_conf}'),
                         r'\n127\.0\.0\.1:18120 [0-9a-f]{48}\s+9\n')

        # without its own source-address, login uses the shared one, which
        # must suit the server's IP version
        self.cli_delete(login_radius + ['source-address'])
        with self.assertRaises(ConfigSessionError):
            self.cli_commit()
        self.cli_discard()
        self.cli_delete(base_path + ['source-address'])
        self.cli_delete(login_radius + ['timeout'])
        self.cli_commit()
        self.assertRegex(cmd(f'sudo cat {pam_conf}'),
                         r'\n127\.0\.0\.1:18120 [0-9a-f]{48}\s+7\n')

        # timeout belongs to radsec-server only
        self.cli_delete(login_radius + ['radsec-server'])
        self.cli_set(login_radius + ['server', '192.0.2.5', 'key', 'secret'])
        self.cli_set(login_radius + ['timeout', '9'])
        with self.assertRaises(ConfigSessionError):
            self.cli_commit()
        self.cli_discard()

    def test_show_servers(self):
        self.set_server('rs1', '192.0.2.10')
        self.cli_set(login_radius + ['radsec-server', 'rs1'])
        self.cli_commit()

        # nothing listens on 192.0.2.10: connecting or failed, never connected
        raw = json.loads(cmd(f'{op_script} show_servers --raw'))
        login = raw['consumers'][0]
        self.assertEqual(login['consumer'], 'login')
        self.assertEqual(login['proxy']['state'], 'active')
        server = login['servers'][0]
        self.assertEqual((server['name'], server['address'], server['port']),
                         ('rs1', '192.0.2.10', 2083))
        self.assertIn(server['state'], ('connecting', 'failed'))
        self.assertEqual(server['ca_certificate']['name'], ca_name)
        self.assertEqual(server['certificate']['name'], cert_name)
        self.assertGreater(server['certificate']['days_left'], 0)

        for command in ('show system radsec', 'show system radsec consumer login'):
            out = cmd(f'{op_wrapper} {command}')
            self.assertIn('Consumer: login', out)
            self.assertIn('rs1', out)

    def test_verify(self):
        self.cli_set(base_path + ['server', 'rs1', 'address', '192.0.2.10'])
        self.cli_set(login_radius + ['radsec-server', 'rs1'])
        # ca-certificate and certificate are required
        with self.assertRaises(ConfigSessionError):
            self.cli_commit()
        self.set_server('rs1', '192.0.2.10')

        # source-address must match the server's IP version
        self.cli_set(base_path + ['source-address', '2001:db8::1'])
        with self.assertRaises(ConfigSessionError):
            self.cli_commit()
        self.cli_delete(base_path + ['source-address'])

        # undefined RadSec server
        self.cli_set(login_radius + ['radsec-server', 'missing'])
        with self.assertRaises(ConfigSessionError):
            self.cli_commit()
        self.cli_delete(login_radius + ['radsec-server', 'missing'])

        self.cli_commit()
        self.assertTrue(is_systemd_service_active(unit))


if __name__ == '__main__':
    unittest.main(verbosity=2)
