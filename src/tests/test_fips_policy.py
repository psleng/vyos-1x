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

import hashlib
import os
import re
import tempfile

from unittest import TestCase

from vyos import fips

# Map each policy leaf to the grammar file + <leafNode> whose <completionHelp>
# <list> is its source of truth, so the allow-list cannot silently drift from
# the CLI tokens (igos-fips-140-3-design.md section 5.6.5).
GRAMMAR_SOURCES = {
    'service ssh cipher': ('interface-definitions/service_ssh.xml.in', 'cipher'),
    'service ssh mac': ('interface-definitions/service_ssh.xml.in', 'mac'),
    'service ssh key-exchange': (
        'interface-definitions/service_ssh.xml.in', 'key-exchange'),
    'service ssh hostkey-algorithm': (
        'interface-definitions/service_ssh.xml.in', 'hostkey-algorithm'),
    'service ssh pubkey-accepted-algorithm': (
        'interface-definitions/service_ssh.xml.in', 'pubkey-accepted-algorithm'),
    'vpn ipsec ike-group proposal encryption': (
        'interface-definitions/include/vpn-ipsec-encryption.xml.i', 'encryption'),
    'vpn ipsec ike-group proposal hash': (
        'interface-definitions/include/vpn-ipsec-hash.xml.i', 'hash'),
    'vpn ipsec ike-group proposal dh-group': (
        'interface-definitions/vpn_ipsec.xml.in', 'dh-group'),
    'vpn ipsec esp-group proposal encryption': (
        'interface-definitions/include/vpn-ipsec-encryption.xml.i', 'encryption'),
    'vpn ipsec esp-group proposal hash': (
        'interface-definitions/include/vpn-ipsec-hash.xml.i', 'hash'),
    'vpn ipsec esp-group pfs': (
        'interface-definitions/vpn_ipsec.xml.in', 'pfs'),
    'vpn ipsec remote-access connection authentication client-mode': (
        'interface-definitions/vpn_ipsec.xml.in', 'client-mode'),
    'interfaces openvpn encryption cipher': (
        'interface-definitions/interfaces_openvpn.xml.in', 'cipher'),
    'interfaces openvpn encryption data-ciphers': (
        'interface-definitions/interfaces_openvpn.xml.in', 'data-ciphers'),
    'interfaces openvpn encryption data-ciphers-fallback': (
        'interface-definitions/interfaces_openvpn.xml.in', 'data-ciphers-fallback'),
    'interfaces openvpn hash': (
        'interface-definitions/interfaces_openvpn.xml.in', 'hash'),
    'service https cipher-suite': (
        'interface-definitions/service_https.xml.in', 'cipher-suite'),
    'service https cipher-suite-tls13': (
        'interface-definitions/service_https.xml.in', 'cipher-suite-tls13'),
    'service https tls-groups': (
        'interface-definitions/include/tls-groups.xml.i', 'tls-groups'),
    'system openssl tls-groups': (
        'interface-definitions/include/tls-groups.xml.i', 'tls-groups'),
    'interfaces wireless security wpa cipher': (
        'interface-definitions/interfaces_wireless.xml.in', 'cipher'),
    'interfaces wireless security wpa group-cipher': (
        'interface-definitions/interfaces_wireless.xml.in', 'group-cipher'),
    # 'interfaces wireless security wpa mode' is intentionally omitted: the
    # grammar has several <leafNode name="mode"> and _grammar_tokens() matches
    # the first, so it cannot be uniquely resolved by name here.
    'service snmp v3 user auth type': (
        'interface-definitions/include/snmp/authentication-type.xml.i', 'type'),
    'service snmp v3 user privacy type': (
        'interface-definitions/include/snmp/privacy-type.xml.i', 'type'),
    'load-balancing haproxy global-parameters ssl-bind-ciphers': (
        'interface-definitions/load-balancing_haproxy.xml.in', 'ssl-bind-ciphers'),
    'service serial global-parameters tls template version': (
        'interface-definitions/include/serial/global/tls-global.xml.i', 'version'),
    'service serial global-parameters tls template cipher-options encryption': (
        'interface-definitions/include/serial/global/tls-global.xml.i', 'encryption'),
    'service serial global-parameters tls template cipher-options min-key-size': (
        'interface-definitions/include/serial/global/tls-global.xml.i', 'min-key-size'),
    'service serial global-parameters tls template cipher-options max-key-size': (
        'interface-definitions/include/serial/global/tls-global.xml.i', 'max-key-size'),
    'service serial global-parameters tls template cipher-options key-exchange': (
        'interface-definitions/include/serial/global/tls-global.xml.i', 'key-exchange'),
    'service serial global-parameters tls template cipher-options hmac': (
        'interface-definitions/include/serial/global/tls-global.xml.i', 'hmac'),
    'service dhcp-server dynamic-dns-update tsig-key algorithm': (
        'interface-definitions/include/dhcp/dhcp-server-common-config.xml.i',
        'algorithm'),
    'tls-version-min': (
        'interface-definitions/include/tls-version-min.xml.i', 'tls-version-min'),
}


def _grammar_tokens(path, leaf):
    with open(path) as f:
        text = f.read()
    # The first <list> inside the named leafNode's completionHelp.
    m = re.search(
        rf'<leafNode name="{re.escape(leaf)}">.*?<completionHelp>.*?'
        rf'<list>(.*?)</list>',
        text, re.DOTALL)
    if not m:
        return None
    return set(m.group(1).split())


class _FakeConf:
    """Minimal Config stand-in for features_present(): a set of configured paths."""

    def __init__(self, paths):
        self._paths = [tuple(p) for p in paths]

    def exists(self, path):
        t = tuple(path)
        return any(p[: len(t)] == t for p in self._paths)

    def list_nodes(self, path):
        t = tuple(path)
        return sorted({p[len(t)] for p in self._paths if len(p) > len(t) and p[: len(t)] == t})


class TestFipsPolicy(TestCase):
    def test_approved_known_and_unknown(self):
        self.assertIn('aes256-ctr', fips.approved('service ssh cipher'))
        self.assertIsNone(fips.approved('service ssh does-not-exist'))

    def test_features_present_detects_fixed_and_tagnode_paths(self):
        conf = _FakeConf([
            ['interfaces', 'wireguard', 'wg0'],
            ['system', 'login', 'radius', 'server', '1.2.3.4'],
            ['interfaces', 'wireless', 'wlan0', 'security', 'wpa', 'radius', 'server', 'x'],
        ])
        present = fips.features_present(conf)
        self.assertIn('WireGuard', present)
        self.assertIn('RADIUS over UDP (system login; use radsec-server)', present)
        self.assertIn('RADIUS (wireless WPA-Enterprise)', present)
        self.assertNotIn('PPTP VPN', present)

    def test_radsec_login_does_not_block_fips(self):
        conf = _FakeConf([['system', 'login', 'radius', 'radsec-server', 'rs1']])
        self.assertEqual(fips.features_present(conf), [])

    def test_features_present_empty_when_nothing_configured(self):
        self.assertEqual(fips.features_present(_FakeConf([])), [])

    def test_reject_feature_raises(self):
        from vyos import ConfigError
        with self.assertRaises(ConfigError):
            fips.reject_feature('WireGuard')

    def test_remove_nodes(self):
        self.assertEqual(
            fips.remove_nodes(),
            ['interfaces wireguard', 'vpn pptp', 'interfaces pppoe', 'interfaces sstpc',
             'system email'])

    def test_reject_unapproved_flags_bad_values(self):
        config = {
            'cipher': ['aes256-ctr', 'chacha20-poly1305@openssh.com'],
            'mac': ['hmac-sha2-256'],
        }
        key_to_leaf = {'cipher': 'service ssh cipher', 'mac': 'service ssh mac'}
        messages = fips.reject_unapproved(config, key_to_leaf)
        self.assertEqual(len(messages), 1)
        self.assertIn('chacha20-poly1305@openssh.com', messages[0])

    def test_reject_unapproved_accepts_approved(self):
        config = {'encryption': 'aes256', 'hash': 'sha512', 'dh_group': '19'}
        key_to_leaf = {
            'encryption': 'vpn ipsec ike-group proposal encryption',
            'hash': 'vpn ipsec ike-group proposal hash',
            'dh_group': 'vpn ipsec ike-group proposal dh-group',
        }
        self.assertEqual(fips.reject_unapproved(config, key_to_leaf), [])

    def test_reject_unapproved_ignores_unset(self):
        self.assertEqual(
            fips.reject_unapproved({}, {'cipher': 'service ssh cipher'}), [])

    def test_ipsec_client_mode_rejects_mschapv2(self):
        key_to_leaf = {
            'client_mode': 'vpn ipsec remote-access connection authentication client-mode',
        }
        messages = fips.reject_unapproved({'client_mode': 'eap-mschapv2'}, key_to_leaf)
        self.assertEqual(len(messages), 1)
        self.assertIn('eap-mschapv2', messages[0])
        for mode in ('x509', 'eap-tls'):
            self.assertEqual(
                fips.reject_unapproved({'client_mode': mode}, key_to_leaf), [])

    def test_apply_fips_defaults_fills_only_when_absent(self):
        policy = {
            'leaf': {
                'some leaf': {'approved': ['a', 'b'], 'default': ['b', 'a']},
                'no default leaf': {'approved': ['a']},
            }
        }
        # Absent -> filled with the policy default.
        config = {}
        fips.apply_fips_defaults(config, {'val': 'some leaf'}, policy)
        self.assertEqual(config['val'], ['b', 'a'])
        # Present (even non-approved) -> left untouched, so verify() can reject it.
        config = {'val': ['x']}
        fips.apply_fips_defaults(config, {'val': 'some leaf'}, policy)
        self.assertEqual(config['val'], ['x'])
        # Leaf without a declared default -> absent key stays absent.
        config = {}
        fips.apply_fips_defaults(config, {'val': 'no default leaf'}, policy)
        self.assertNotIn('val', config)

    def test_policy_defaults_are_subset_of_approved(self):
        # A declared default must only contain approved tokens, otherwise the
        # generated config would drift from the allow-list it is validated against.
        policy = fips.load_policy()
        for leaf, entry in policy.get('leaf', {}).items():
            if 'default' not in entry:
                continue
            approved = entry.get('approved')
            self.assertIsNotNone(approved, f"'{leaf}' has a default but no approved set")
            drift = [t for t in entry['default'] if t not in approved]
            self.assertEqual(
                drift, [], f"'{leaf}' default is not a subset of approved: {drift}")

    def test_sshd_template_has_no_hardcoded_fips_algorithms(self):
        # The FIPS algorithm lists must be emitted from the policy via
        # get_config, never hardcoded in the template (single source of truth).
        with open('data/templates/ssh/sshd_config.j2') as f:
            text = f.read()
        for token in ('aes256-gcm@openssh.com', 'hmac-sha2-512-etm@openssh.com',
                      'ecdh-sha2-nistp521', 'rsa-sha2-512'):
            self.assertNotIn(
                token, text,
                f"sshd_config.j2 hardcodes '{token}'; FIPS algorithm lists must be "
                f"policy-driven (data/fips/approved-algorithms.toml)")

    def test_policy_tokens_exist_in_grammar(self):
        # Every approved token must still be a valid grammar <completionHelp>
        # token; otherwise the allow-list has drifted from the CLI.
        for leaf, (path, node) in GRAMMAR_SOURCES.items():
            approved = fips.approved(leaf)
            self.assertIsNotNone(approved, f"policy leaf '{leaf}' missing")
            tokens = _grammar_tokens(path, node)
            self.assertIsNotNone(
                tokens, f"could not read grammar tokens for '{leaf}' ({path})")
            drift = [t for t in approved if t not in tokens]
            self.assertEqual(
                drift, [],
                f"policy '{leaf}' has tokens not in grammar {path}: {drift}")


class TestFipsProviderIdentity(TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.module = os.path.join(self._tmp.name, 'fips.so')
        self.manifest = os.path.join(self._tmp.name, 'fips.so.manifest')
        with open(self.module, 'wb') as f:
            f.write(b'validated provider build')
        self.sha = hashlib.sha256(b'validated provider build').hexdigest()
        self._write_manifest(f'# comment\nversion=3.1.2\nsha256={self.sha}\n')

    def tearDown(self):
        self._tmp.cleanup()

    def _write_manifest(self, text):
        with open(self.manifest, 'w') as f:
            f.write(text)

    def test_matching_module_verifies(self):
        self.assertEqual(fips.verify_provider_module(self.module, self.manifest), [])
        self.assertEqual(fips.read_provider_manifest(self.manifest),
                         {'version': '3.1.2', 'sha256': self.sha})

    def test_substituted_module_rejected(self):
        with open(self.module, 'wb') as f:
            f.write(b'unvalidated 3.5 provider')
        errors = fips.verify_provider_module(self.module, self.manifest)
        self.assertEqual(len(errors), 1)
        self.assertIn('not the validated FIPS provider build', errors[0])

    def test_missing_or_incomplete_manifest_rejected(self):
        missing = os.path.join(self._tmp.name, 'absent.manifest')
        self.assertIn('manifest not found',
                      fips.verify_provider_module(self.module, missing)[0])
        self._write_manifest('version=3.1.2\n')
        self.assertIn('incomplete',
                      fips.verify_provider_module(self.module, self.manifest)[0])

    def test_parse_providers(self):
        out = (
            'Providers:\n'
            '  base\n'
            '    name: OpenSSL Base Provider\n'
            '    version: 3.5.7\n'
            '    status: active\n'
            '  fips\n'
            '    name: OpenSSL FIPS Provider\n'
            '    version: 3.1.2\n'
            '    status: active\n'
        )
        providers = fips.parse_providers(out)
        self.assertEqual(providers['fips']['version'], '3.1.2')
        self.assertEqual(providers['fips']['status'], 'active')
        self.assertEqual(providers['base']['version'], '3.5.7')
