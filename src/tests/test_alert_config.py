"""Conf/op-mode alert contracts, with appliance-only imports isolated."""

import importlib.util
import json
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import vyos
from vyos import ConfigError
from vyos.alerts.catalog import load_catalog
from vyos.alerts.record import History, read_history

REPO = Path(__file__).resolve().parents[2]


def load(path, name):
    spec = importlib.util.spec_from_file_location(name, REPO / path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def stub(name, **attributes):
    module = types.ModuleType(name)
    module.__dict__.update(attributes)
    return module


class ConfigTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        modules = {
            'vyos.config': stub('vyos.config', Config=Mock()),
            'vyos.airbag': stub('vyos.airbag', enable=lambda: None),
            'vyos.utils.dict': load('python/vyos/utils/dict.py', 'alert_dict'),
            'vyos.utils.process': stub('vyos.utils.process', call=Mock()),
            'vyos.utils.email': load('python/vyos/utils/email.py', 'alert_email'),
        }
        with (
            patch.dict(sys.modules, modules),
            patch.object(vyos, 'airbag', modules['vyos.airbag'], create=True),
        ):
            self.module = load('src/conf_mode/service_event-handler.py', 'alert_conf')
        self.module.service_conf = Path(self.temp.name) / 'runtime.json'
        self.module.load_catalog = lambda: load_catalog(
            REPO / 'data/alerts/catalog.json'
        )
        self.config = {
            'alert': {
                'x': {
                    'type': 'interface-down',
                    'interface': 'eth0',
                    'notify': {'email': ['ops']},
                }
            },
            '_email': {'profile': 'active', 'recipients': {'ops': {'enabled': True}}},
            '_wwan': ['wwan0'],
        }

    def test_get_config_uses_mangled_keys_and_preserves_tag_names(self):
        conf = Mock()
        conf.get_config_dict.return_value = {}
        conf.list_nodes.return_value = []
        conf.return_value.return_value = None
        self.module.get_config(conf)
        self.assertEqual(
            conf.get_config_dict.call_args.kwargs['key_mangling'], ('-', '_')
        )
        self.assertTrue(
            conf.get_config_dict.call_args.kwargs['no_tag_node_value_mangle']
        )

    def test_legacy_configuration_does_not_read_email_settings(self):
        conf = Mock()
        conf.get_config_dict.return_value = {
            'event': {
                'old': {
                    'filter': {'pattern': 'failure'},
                    'script': {'path': '/config/scripts/old.sh'},
                }
            }
        }
        conf.list_nodes.return_value = []
        conf.return_value.return_value = None
        with patch.object(self.module, 'email_settings') as settings:
            config = self.module.get_config(conf)
            settings.assert_not_called()
        self.module.verify(config)
        del config['event']['old']['script']
        with self.assertRaisesRegex(
            ConfigError, 'requires script path, notify or monitor-only'
        ):
            self.module.verify(config)

    def test_system_sms_recipients_are_loaded_for_alert_runtime(self):
        conf = Mock()
        conf.get_config_dict.return_value = {'alert': {'x': {'type': 'login-failed'}}}
        conf.exists.return_value = True
        conf.list_nodes.side_effect = lambda path: (
            ['on-call'] if path == ['system', 'sms', 'recipient'] else ['wwan0']
        )
        conf.return_value.side_effect = lambda path: (
            '+15551234567' if path[-1] == 'number' else 'wwan0'
        )
        config = self.module.get_config(conf)
        self.assertEqual(
            config['sms_recipient'],
            {
                'on-call': {
                    'number': '+15551234567',
                    'enabled': True,
                }
            },
        )
        self.assertEqual(config['sms_interface'], 'wwan0')
        self.module.generate(config)
        self.assertEqual(
            json.loads(self.module.service_conf.read_text())['sms_interface'], 'wwan0'
        )
        self.assertEqual(
            json.loads(self.module.service_conf.read_text())['sms_recipient'],
            config['sms_recipient'],
        )

    def test_sms_recipient_is_disabled_without_enable_leaf(self):
        from vyos.alerts.sms import sms_recipients

        conf = Mock()
        conf.list_nodes.return_value = ['muted']
        conf.return_value.side_effect = lambda path: (
            '+15551234567' if path[-1] == 'number' else None
        )
        conf.exists.return_value = False
        self.assertFalse(sms_recipients(conf)['muted']['enabled'])

    def test_system_sms_rejects_referenced_deletion_and_invalid_modem(self):
        modules = {
            'vyos.config': stub('vyos.config', Config=Mock()),
            'vyos.configdep': stub(
                'vyos.configdep', set_dependents=Mock(), call_dependents=Mock()
            ),
        }
        with patch.dict(sys.modules, modules):
            module = load('src/conf_mode/system_sms.py', 'system_sms_test')
        config = {'recipients': {}, 'interfaces': ['wwan0'], 'references': ['ops']}
        with self.assertRaises(ConfigError):
            module.verify(config)
        config['recipients']['ops'] = {'number': '+15551234567'}
        with self.assertRaises(ConfigError):
            module.verify(config)
        config['interface'] = 'wwan0'
        module.verify(config)
        config['interface'] = 'wwan9'
        with self.assertRaises(ConfigError):
            module.verify(config)
        config['interface'] = 'eth0'
        with self.assertRaises(ConfigError):
            module.verify(config)
        config['interface'] = 'wwan0'
        module.verify(config)
        module.apply(config)
        modules['vyos.configdep'].call_dependents.assert_called_once()

    def test_system_sms_refreshes_gateways_and_checks_inbound_references(self):
        dependents = Mock()
        modules = {
            'vyos.config': stub('vyos.config', Config=Mock()),
            'vyos.configdep': stub(
                'vyos.configdep', set_dependents=dependents, call_dependents=Mock()
            ),
        }
        with patch.dict(sys.modules, modules):
            module = load('src/conf_mode/system_sms.py', 'system_sms_contacts_test')
        conf = Mock()
        conf.list_nodes.side_effect = lambda path: {
            ('interfaces', 'wwan'): ['wwan0'],
            ('system', 'sms', 'recipient'): ['alice'],
        }.get(tuple(path), [])
        conf.exists.side_effect = lambda path: path[-1] == 'sms-command'
        conf.return_value.side_effect = lambda path: (
            '+15555551234' if path[-1] == 'number' else None
        )
        conf.get_config_dict.return_value = {'allow_recipient': ['alice']}
        config = module.get_config(conf)
        module.verify(config)  # Inbound-only use needs no outbound modem/enable.
        dependents.assert_any_call('sms_command', conf, 'wwan0')
        config['recipients'].clear()
        with self.assertRaises(ConfigError):
            module.verify(config)

    def test_recipient_deletion_or_missing_active_profile_is_rejected(self):
        self.module.verify(self.config)
        self.config['_email']['recipients'].clear()
        with self.assertRaises(ConfigError):
            self.module.verify(self.config)
        self.config['_email']['recipients']['ops'] = {}
        self.config['_email']['profile'] = None
        with self.assertRaises(ConfigError):
            self.module.verify(self.config)

    def test_sms_modem_deletion_and_reserved_environment_are_rejected(self):
        self.config['sms_recipient'] = {'oncall': {'number': '+15555551234'}}
        self.config['sms_interface'] = 'wwan1'
        with self.assertRaises(ConfigError):
            self.module.verify(self.config)
        self.config['sms_interface'] = 'wwan0'
        self.module.verify(self.config)
        self.config['event'] = {
            'custom': {
                'filter': {'pattern': '.*'},
                'script': {
                    'path': '/config/scripts/x.sh',
                    'environment': {'message': {'value': 'x'}},
                },
            }
        }
        with self.assertRaises(ConfigError):
            self.module.verify(self.config)

    def test_runtime_excludes_email_configuration_and_is_private(self):
        self.module.generate(self.config)
        runtime = json.loads(self.module.service_conf.read_text())
        self.assertNotIn('_email', runtime)
        self.assertEqual(self.module.service_conf.stat().st_mode & 0o777, 0o600)
        self.module.apply(self.config)
        self.module.call.assert_called_with(
            'systemctl restart vyos-event-handler.service'
        )
        self.module.generate({})
        self.assertFalse(self.module.service_conf.exists())
        self.module.apply({})
        self.module.call.assert_called_with('systemctl stop vyos-event-handler.service')

    def test_disabled_rule_parameters_are_still_verified(self):
        self.config['alert']['x']['disable'] = ''
        del self.config['alert']['x']['interface']
        with self.assertRaises(ConfigError):
            self.module.verify(self.config)


class RecipientUniquenessTests(unittest.TestCase):
    def test_duplicate_sms_numbers_are_rejected_even_when_muted(self):
        from vyos.alerts.sms import validate_recipients

        recipients = {
            'first': {'number': '+15199917438', 'enabled': True},
            'second': {'number': '15199917438', 'enabled': False},
        }
        with self.assertRaisesRegex(ValueError, 'same number'):
            validate_recipients(recipients, ['wwan0'], 'wwan0')
        recipients['second']['number'] = '+15199917439'
        validate_recipients(recipients, ['wwan0'], 'wwan0')

    def test_duplicate_email_addresses_are_rejected_even_when_muted(self):
        modules = {
            'vyos.config': stub('vyos.config', Config=Mock()),
            'vyos.fips': stub('vyos.fips', reject_feature=Mock()),
            'vyos.configdep': stub('vyos.configdep', set_dependents=Mock(), call_dependents=Mock()),
        }
        with (
            patch.dict(sys.modules, modules),
            patch.object(vyos, 'fips', modules['vyos.fips'], create=True),
        ):
            module = load('src/conf_mode/system_email.py', 'unique_email_test')
        config = {
            'active_profile': None,
            'profiles': {},
            'recipients': {
                'first': {'email': 'Ops@example.com', 'enabled': True},
                'second': {'email': 'ops@EXAMPLE.com', 'enabled': False},
            },
        }
        with self.assertRaisesRegex(ConfigError, 'same address'):
            module.verify(config)
        config['recipients']['second']['email'] = 'other@example.com'
        module.verify(config)


class LegacyRuntimeTests(unittest.TestCase):
    def test_schema_migration_leaves_existing_gui_events_untouched(self):
        from importlib.machinery import SourceFileLoader

        loader = SourceFileLoader(
            'noop_migration', str(REPO / 'src/migration-scripts/igos/1-to-2')
        )
        spec = importlib.util.spec_from_loader(loader.name, loader)
        migration = importlib.util.module_from_spec(spec)
        loader.exec_module(migration)
        config = Mock()
        config.exists.return_value = False
        migration.migrate(config)
        config.exists.assert_called_once_with(
            ['service', 'https', 'api', 'keys', 'id', 'myid', 'key']
        )
        config.set.assert_not_called()
        config.delete.assert_not_called()


class OpModeTests(unittest.TestCase):
    def setUp(self):
        with patch.dict(sys.modules, {'vyos.opmode': stub('vyos.opmode')}):
            self.module = load('src/op_mode/event_handler.py', 'alert_op')
        self.module.load_catalog = lambda: load_catalog(
            REPO / 'data/alerts/catalog.json'
        )

    def test_catalog_ids_are_values_to_survive_api_key_normalization(self):
        types = self.module.show(True, types=True)['types']
        self.assertIn('interface-down', [t['id'] for t in types])

    def test_paging_uses_persistent_sequence_and_includes_delivery_outcomes(self):
        with tempfile.TemporaryDirectory() as root:
            self.module.ROOT = Path(root)
            history = History(root)
            history.append({'id': 'a', 'kind': 'alert', 'severity': 'info'})
            history.append(
                {'id': 'd', 'kind': 'delivery', 'alert_id': 'a', 'result': 'sent'}
            )
            result = self.module.show(True, since=1, deliveries=True)
            self.assertEqual(result['records'][0]['sequence'], 2)
            self.assertEqual(result['history_id'], history.history_id)
            self.assertEqual(result['first_sequence'], 1)

    def test_cursor_pages_do_not_skip_bursts_or_late_outcomes(self):
        with tempfile.TemporaryDirectory() as root:
            self.module.ROOT = Path(root)
            history = History(root)
            for index in range(5):
                history.append({'id': str(index), 'kind': 'alert', 'severity': 'info'})
            history.append(
                {
                    'id': 'late',
                    'kind': 'delivery',
                    'alert_id': '0',
                    'channel': 'email:ops',
                    'result': 'sent',
                }
            )
            cursor, seen = 0, []
            while True:
                page = self.module.show(True, since=cursor, count=2)
                seen.extend(r['sequence'] for r in page['records'])
                cursor = page['next_since']
                if not page['has_more']:
                    break
            self.assertEqual(seen, [1, 2, 3, 4, 5, 6])
            self.assertEqual(self.module.show(True, since=cursor)['next_since'], 6)
            filtered = self.module.show(True, since=5, severity='info')
            self.assertEqual(filtered['records'][0]['id'], 'late')

    def test_text_history_displays_delivery_results_and_overflow_gap(self):
        with tempfile.TemporaryDirectory() as root:
            self.module.ROOT = Path(root)
            history = History(root, size=1)
            for identifier in ['old', 'new']:
                history.append(
                    {
                        'id': identifier,
                        'kind': 'alert',
                        'severity': 'info',
                        'timestamp': 'now',
                        'rule': 'test',
                        'message': 'link',
                        'suppressed': 0,
                    }
                )
            history.append(
                {
                    'id': 'delivery',
                    'kind': 'delivery',
                    'alert_id': 'new',
                    'channel': 'email:ops',
                    'result': 'retrying',
                    'error': 'OSError',
                }
            )
            self.assertIn('email:ops: retrying (OSError)', self.module.show(False))
            self.assertTrue(self.module.show(True, since=0)['gap'])

    def test_clear_preserves_sequence_across_daemon_restarts(self):
        with tempfile.TemporaryDirectory() as root:
            history = History(root)
            history.sequence = 7
            from vyos.alerts.record import atomic_json

            atomic_json(
                Path(root) / 'state.json',
                {'history_id': history.history_id, 'last_sequence': 7},
            )
            self.module.ROOT = Path(root)
            self.module.clear()
            self.assertEqual(read_history(root), [])
            self.assertEqual(History(root).sequence, 7)


if __name__ == '__main__':
    unittest.main()
