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

# TLS key exchange groups: "system openssl tls-groups" (openssl.cnf) and
# "service https tls-groups" (nginx)

import importlib
import os
import sys
import unittest
from unittest.mock import MagicMock

from vyos.base import ConfigError
from vyos.template import render_to_string

try:
    importlib.import_module('vyos.system.grub_util')
except OSError:
    sys.modules['vyos.system.grub_util'] = MagicMock()

try:
    system_option = importlib.import_module('src.conf_mode.system_option')
except ModuleNotFoundError:  # for unittest.main()
    sys.path.append(os.path.join(os.path.dirname(__file__), '../..'))
    system_option = importlib.import_module('src.conf_mode.system_option')

TEMPLATES = os.path.join(os.path.dirname(os.path.abspath(__file__)), '../../data/templates')
FIPS_TLS = {'groups': 'P-256:P-384', 'tls_min_protocol': 'TLSv1.2',
            'dtls_min_protocol': 'DTLSv1.2', 'cipher_string': 'DEFAULT'}


class TestOpensslTlsGroups(unittest.TestCase):
    def openssl_cnf(self, options):
        return render_to_string('openssl/openssl.cnf.j2', options, location=TEMPLATES)

    def test_unset_keeps_openssl_defaults(self):
        self.assertNotIn('ssl_conf = ssl_sect', self.openssl_cnf({}))
        self.assertNotIn('Groups =', self.openssl_cnf({}))

    def test_groups_written_outside_fips(self):
        text = self.openssl_cnf({'tls_groups': 'X25519MLKEM768:SecP256r1MLKEM768'})
        self.assertIn('ssl_conf = ssl_sect', text)
        self.assertIn('Groups = X25519MLKEM768:SecP256r1MLKEM768', text)
        self.assertNotIn('default_properties = fips=yes', text)

    def test_fips_keeps_its_section(self):
        text = self.openssl_cnf({'fips': {}, 'fips_tls': FIPS_TLS})
        self.assertEqual(text.count('[system_default_sect]'), 1)
        self.assertIn('Groups = P-256:P-384', text)
        self.assertIn('TLS.MinProtocol = TLSv1.2', text)

    def test_fips_refuses_non_approved_groups(self):
        with self.assertRaisesRegex(ConfigError, "'X25519MLKEM768' not approved"):
            system_option.verify({'fips': {}, 'openssl_tls_groups': ['X25519MLKEM768']})

    def test_any_group_allowed_outside_fips(self):
        system_option.verify({'openssl_tls_groups': ['X25519MLKEM768']})


class TestHttpsTlsGroups(unittest.TestCase):
    def nginx(self, extra):
        return render_to_string('https/nginx.default.j2',
                                {'tls_version': ['1.2', '1.3'], **extra}, location=TEMPLATES)

    def test_groups_rendered_in_order(self):
        text = self.nginx({'tls_groups': ['X25519MLKEM768', 'SecP256r1MLKEM768']})
        self.assertIn('ssl_ecdh_curve X25519MLKEM768:SecP256r1MLKEM768;', text)

    def test_unset_leaves_groups_to_openssl(self):
        self.assertNotIn('ssl_ecdh_curve', self.nginx({}))


if __name__ == '__main__':
    unittest.main()
