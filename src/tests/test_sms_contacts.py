"""Shared inbound/outbound SMS contact resolution and upgrade contracts."""
import copy
import unittest

from vyos.alerts.sms import resolve_command_recipients
from vyos.alerts.migration import migrate_sms_command_recipients


class Tree:
    def __init__(self):
        self.values = {}

    def exists(self, path):
        return any(key[:len(path)] == tuple(path) for key in self.values)

    def list_nodes(self, path):
        return sorted({key[len(path)] for key in self.values
                       if key[:len(path)] == tuple(path) and len(key) > len(path)})

    def return_values(self, path):
        return self.values.get(tuple(path), [])

    def return_value(self, path):
        return next(iter(self.return_values(path)), None)

    def set(self, path, value=None, replace=True):
        key = tuple(path)
        if replace:
            self.values[key] = [value]
        elif value not in self.values.setdefault(key, []):
            self.values[key].append(value)

    def delete(self, path):
        self.values = {k: v for k, v in self.values.items()
                       if k[:len(path)] != tuple(path)}


class ContactTests(unittest.TestCase):
    def test_resolution_preserves_settings_and_ignores_outbound_enable(self):
        cfg = {'allow_recipient': ['alice', 'bob'], 'password_hash': 'secret',
               'privileged': {'allow_recipient': ['alice'], 'verb': ['reset']}}
        original = copy.deepcopy(cfg)
        contacts = {'alice': {'number': '+15555551234', 'enabled': False},
                    'bob': {'number': '+15555555678', 'enabled': True}}
        resolved = resolve_command_recipients(cfg, contacts)
        self.assertEqual(resolved['allow_from'], ['+15555551234', '+15555555678'])
        self.assertEqual(resolved['privileged']['allow_from'], ['+15555551234'])
        self.assertEqual(resolved['privileged']['verb'], ['reset'])
        self.assertEqual(cfg, original)
        contacts['alice']['number'] = '+15555559999'
        self.assertNotEqual(resolve_command_recipients(cfg, contacts), resolved)

    def test_invalid_references_and_permissions_rejected(self):
        for cfg, contacts in [
            ({'allow_recipient': ['missing']}, {}),
            ({'allow_recipient': ['alice']}, {'alice': {'number': '5551234'}}),
            ({'allow_recipient': []}, {}),
            ({'allow_recipient': ['alice'], 'privileged': {'allow_recipient': ['bob']}}, {}),
            ({'allow_recipient': ['alice'], 'allow_from': ['+15555551234']}, {}),
        ]:
            with self.subTest(cfg=cfg), self.assertRaises(ValueError):
                resolve_command_recipients(cfg, contacts)

    def test_migration_reuses_contacts_keeps_new_contacts_muted_and_is_idempotent(self):
        tree = Tree()
        contacts = ['system', 'sms', 'recipient']
        base = ['interfaces', 'wwan', 'wwan0', 'sms-command']
        tree.set(contacts + ['alice', 'number'], '+15555551234')
        tree.set(base + ['allow-from'], '+15555551234', replace=False)
        tree.set(base + ['allow-from'], '+15555555678', replace=False)
        tree.set(base + ['privileged', 'allow-from'], '+15555551234')
        tree.set(base + ['password-hash'], 'unchanged')
        migrate_sms_command_recipients(tree)
        self.assertEqual(tree.return_values(base + ['allow-recipient']),
                         ['alice', 'sms-15555555678'])
        self.assertEqual(tree.return_values(base + ['privileged', 'allow-recipient']), ['alice'])
        self.assertFalse(tree.exists(contacts + ['sms-15555555678', 'enable']))
        self.assertFalse(tree.exists(base + ['allow-from']))
        self.assertEqual(tree.return_value(base + ['password-hash']), 'unchanged')
        previous = copy.deepcopy(tree.values)
        migrate_sms_command_recipients(tree)
        self.assertEqual(previous, tree.values)

    def test_disjoint_legacy_privileged_lists_do_not_grant_actions(self):
        tree = Tree()
        base = ['interfaces', 'wwan', 'wwan0', 'sms-command']
        tree.set(base + ['allow-from'], '+15555551234')
        tree.set(base + ['privileged', 'allow-from'], '+15555555678')
        tree.set(base + ['privileged', 'verb'], 'reset')
        migrate_sms_command_recipients(tree)
        self.assertFalse(tree.exists(base + ['privileged', 'verb']))
