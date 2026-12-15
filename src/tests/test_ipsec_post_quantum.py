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

# IPsec hybrid post-quantum key exchange: "ike-group <x> post-quantum" and
# "ike-group <x> proposal <n> additional-key-exchange <n> dh-group"

import importlib
import os
import sys
import unittest

from vyos.base import ConfigError
from vyos.template import get_esp_cipher
from vyos.template import get_ike_cipher

try:
    vpn_ipsec = importlib.import_module('src.conf_mode.vpn_ipsec')
except ModuleNotFoundError:  # for unittest.main()
    sys.path.append(os.path.join(os.path.dirname(__file__), '../..'))
    vpn_ipsec = importlib.import_module('src.conf_mode.vpn_ipsec')


def ike_group(post_quantum=None, key_exchange='ikev2', **proposals):
    group = {'key_exchange': key_exchange, 'proposal': {}}
    if post_quantum:
        group['post_quantum'] = post_quantum
    for number, (dh_group, addke) in proposals.items():
        proposal = {'encryption': 'aes256gcm128', 'hash': 'sha384',
                    'dh_group': dh_group}
        if addke:
            proposal['additional_key_exchange'] = {
                n: {'dh_group': g} for n, g in addke.items()}
        group['proposal'][number.lstrip('p')] = proposal
    return group


class TestIkeProposals(unittest.TestCase):
    def test_unset_unchanged(self):
        group = ike_group(p10=('20', None), p20=('14', None))
        self.assertEqual(get_ike_cipher(group), [
            'aes256gcm128-sha384-ecp384', 'aes256gcm128-sha384-modp2048'])

    def test_additional_key_exchange_rendered_in_order(self):
        group = ike_group(p10=('20', {'2': '35', '1': '34'}))
        self.assertEqual(get_ike_cipher(group), [
            'aes256gcm128-sha384-ecp384-ke1_mlkem768-ke2_mlkem1024'])

    def test_prefer_hybrid_first_classic_fallback(self):
        group = ike_group('prefer', p10=('20', None), p20=('14', None))
        self.assertEqual(get_ike_cipher(group), [
            'aes256gcm128-sha384-ecp384-ke1_mlkem768',
            'aes256gcm128-sha384-modp2048-ke1_mlkem768',
            'aes256gcm128-sha384-ecp384',
            'aes256gcm128-sha384-modp2048'])

    def test_require_hybrid_only(self):
        group = ike_group('require', p10=('20', None), p20=('14', None))
        self.assertEqual(get_ike_cipher(group), [
            'aes256gcm128-sha384-ecp384-ke1_mlkem768',
            'aes256gcm128-sha384-modp2048-ke1_mlkem768'])

    def test_explicit_hybrid_kept_as_is(self):
        group = ike_group('prefer', p10=('20', {'1': '35'}), p20=('31', None))
        self.assertEqual(get_ike_cipher(group), [
            'aes256gcm128-sha384-ecp384-ke1_mlkem1024',
            'aes256gcm128-sha384-curve25519-ke1_mlkem768',
            'aes256gcm128-sha384-curve25519'])

    def test_esp_proposals_untouched(self):
        esp = {'pfs': 'dh-group19', 'proposal': {'10': {
            'encryption': 'aes256gcm128', 'hash': 'sha256'}}}
        self.assertEqual(get_esp_cipher(esp), ['aes256gcm128-sha256-ecp256'])


class TestVerify(unittest.TestCase):
    def test_needs_ikev2(self):
        for key_exchange in ('ikev1', None):
            group = ike_group('prefer', key_exchange=key_exchange, p10=('20', None))
            with self.assertRaisesRegex(ConfigError, 'ikev2'):
                vpn_ipsec.verify_post_quantum('pq', group)

    def test_additional_key_exchange_needs_classic_base(self):
        group = ike_group(p10=('34', {'1': '35'}))
        with self.assertRaisesRegex(ConfigError, 'classic group'):
            vpn_ipsec.verify_post_quantum('pq', group)

    def test_additional_key_exchange_needs_dh_group(self):
        group = ike_group(p10=('20', None))
        group['proposal']['10']['additional_key_exchange'] = {'1': {}}
        with self.assertRaisesRegex(ConfigError, 'needs a dh-group'):
            vpn_ipsec.verify_post_quantum('pq', group)

    def test_valid(self):
        vpn_ipsec.verify_post_quantum('pq', ike_group('require', p10=('20', None)))
        vpn_ipsec.verify_post_quantum('pq', ike_group(p10=('20', {'1': '34'})))

    def test_rejected_under_fips(self):
        for group in (ike_group('prefer', p10=('20', None)),
                      ike_group(p10=('20', {'1': '34'}))):
            with self.assertRaisesRegex(ConfigError, 'FIPS'):
                vpn_ipsec.verify({'fips': {}, 'ike_group': {'pq': group}})


if __name__ == '__main__':
    unittest.main()
