"""Cross-component validation uses the proposed tree, including disabled rules."""
import unittest
from unittest.mock import Mock

from vyos import ConfigError
from vyos.alerts.references import verify_references


class ReferenceTests(unittest.TestCase):
    def setUp(self):
        self.nodes = {
            ('system', 'email', 'recipient', 'ops'),
            ('system', 'email', 'profile', 'smtp'),
            ('system', 'sms', 'recipient', 'ops'),
            ('interfaces', 'wwan', 'wwan0'),
        }
        self.values = {
            ('system', 'email', 'active-profile'): 'smtp',
            ('system', 'sms', 'interface'): 'wwan0',
            ('service', 'event-handler', 'alert', 'test', 'type'): 'wwan-bearer-down',
            ('service', 'event-handler', 'alert', 'test', 'interface'): 'wwan0',
        }
        self.notify = {'email': ['ops'], 'sms': ['ops']}
        self.config = Mock()
        self.config.list_nodes.side_effect = lambda p: ['test'] if p[-1] == 'alert' else []
        self.config.return_values.side_effect = lambda p: self.notify.get(p[-1], [])
        self.config.return_value.side_effect = lambda p: self.values.get(tuple(p))
        self.config.exists.side_effect = lambda p: tuple(p) in self.nodes

    def test_references_resolve_against_proposed_configuration(self):
        verify_references(self.config)

    def test_deleting_email_recipient_is_rejected(self):
        self.nodes.remove(('system', 'email', 'recipient', 'ops'))
        with self.assertRaisesRegex(ConfigError, 'Email recipient ops'):
            verify_references(self.config)

    def test_removing_active_profile_is_rejected(self):
        self.values[('system', 'email', 'active-profile')] = None
        with self.assertRaisesRegex(ConfigError, 'Active email profile'):
            verify_references(self.config)

    def test_deleting_sms_modem_is_rejected(self):
        self.nodes.remove(('interfaces', 'wwan', 'wwan0'))
        with self.assertRaisesRegex(ConfigError, 'System SMS modem'):
            verify_references(self.config)

    def test_deleting_selected_wwan_alert_interface_is_rejected(self):
        self.notify = {}
        self.values.pop(('system', 'sms', 'interface'))
        self.nodes.remove(('interfaces', 'wwan', 'wwan0'))
        with self.assertRaisesRegex(ConfigError, 'WWAN interface wwan0'):
            verify_references(self.config)

    def test_removing_references_in_same_commit_allows_deletion(self):
        self.notify = {}
        self.values = {}
        self.nodes = set()
        verify_references(self.config)
