#!/usr/bin/env python3
# Copyright (C) 2026 Perle Systems Limited
# SPDX-License-Identifier: GPL-2.0-or-later
#
# This program is free software; you can redistribute it and/or modify
# it under the terms of the GNU General Public License version 2 or later as
# published by the Free Software Foundation.

# Operator groups of RADIUS and TACACS+ users below the administrator level

import importlib.util
import pathlib
import sys
import types
import unittest
from unittest import mock

try:
    __import__('cracklib')
except ModuleNotFoundError:
    _cracklib = types.ModuleType('cracklib')
    _cracklib.VeryFascistCheck = lambda value: value
    sys.modules['cracklib'] = _cracklib

_SCRIPT = pathlib.Path(__file__).resolve().parents[1] / 'conf_mode' / 'system_login.py'
_spec = importlib.util.spec_from_file_location('system_login', _SCRIPT)
login_script = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(login_script)

GROUPS = {'ops': {'command_policy': {'allow': ['show *']}}}


class TestRemoteOperatorUsers(unittest.TestCase):
    def test_nothing_configured(self):
        self.assertEqual(login_script.remote_operator_users({}), {})
        self.assertEqual(
            login_script.remote_operator_users({'radius': {}, 'tacacs': {}}), {})

    def test_radius_maps_the_shared_account(self):
        login = {'radius': {'operator': {'group': ['ops', 'ro']}}}
        self.assertEqual(login_script.remote_operator_users(login),
                         {'radius_user': ['ops', 'ro']})

    def test_tacacs_maps_per_level(self):
        login = {'tacacs': {'operator': {'privilege_level': {
            '1': {'group': ['ro']},
            '7': {'group': ['ops']},
        }}}}
        self.assertEqual(login_script.remote_operator_users(login),
                         {'tacacs1': ['ro'], 'tacacs7': ['ops']})

    def test_level_without_group_is_not_mapped(self):
        login = {'tacacs': {'operator': {'privilege_level': {'3': {}}}}}
        self.assertEqual(login_script.remote_operator_users(login), {})


FACTORY = {'default': {}, 'super-operator': {'password_reset': {}}}


class TestDefaultMapping(unittest.TestCase):
    """Nothing configured: 14 is operator+, every other level an operator."""

    def users(self, **login):
        return login_script.remote_operator_users({'operator_group': FACTORY, **login})

    def test_tacacs_defaults(self):
        users = self.users(tacacs={})
        self.assertEqual(set(users), {f'tacacs{n}' for n in range(15)})
        self.assertEqual(users['tacacs14'], ['super-operator'])
        for level in range(14):
            self.assertEqual(users[f'tacacs{level}'], ['default'], level)
        # level 15 is the administrator: never mapped
        self.assertNotIn('tacacs15', users)

    def test_radius_default(self):
        self.assertEqual(self.users(radius={}), {'radius_user': ['default']})

    def test_no_backend_no_mapping(self):
        self.assertEqual(self.users(), {})

    def test_configured_level_replaces_only_its_default(self):
        users = self.users(tacacs={'operator': {'privilege_level': {
            '5': {'group': ['default', 'super-operator']}, '14': {'group': ['default']}}}})
        self.assertEqual(users['tacacs5'], ['default', 'super-operator'])
        self.assertEqual(users['tacacs14'], ['default'])
        self.assertEqual(users['tacacs6'], ['default'])
        self.assertEqual(users['tacacs0'], ['default'])

    def test_configured_radius_group_replaces_the_default(self):
        self.assertEqual(
            self.users(radius={'operator': {'group': ['super-operator']}}),
            {'radius_user': ['super-operator']})

    def test_default_skipped_when_its_group_is_gone(self):
        users = login_script.remote_operator_users(
            {'operator_group': {'default': {}}, 'tacacs': {}, 'radius': {}})
        self.assertNotIn('tacacs14', users)
        self.assertEqual(users['tacacs13'], ['default'])
        users = login_script.remote_operator_users(
            {'operator_group': {'super-operator': {}}, 'tacacs': {}, 'radius': {}})
        self.assertEqual(sorted(users), ['tacacs14'])


class TestRemoteOperatorUids(unittest.TestCase):
    def test_uids_come_from_the_passwd_file(self):
        import tempfile

        with tempfile.NamedTemporaryFile('w', suffix='.passwd') as passwd:
            passwd.write('radius_user:x:1000:1001::/home:/sbin/radius_shell\n'
                         'tacacs7:x:907:1000::/home:/bin/vbash\n')
            passwd.flush()
            login = {
                'radius': {'operator': {'group': ['ops']}},
                'tacacs': {'operator': {'privilege_level': {
                    '7': {'group': ['ro']}, '9': {'group': ['ro']}}}},
            }
            # tacacs9 has no account here: left out, never guessed
            self.assertEqual(
                login_script.remote_operator_uids(login, passwd.name),
                {'1000': ['ops'], '907': ['ro']})

    def test_nothing_configured(self):
        self.assertEqual(login_script.remote_operator_uids({}), {})


class TestVerify(unittest.TestCase):
    def verify(self, **extra):
        login = {'operator_group': GROUPS, **extra}
        with mock.patch.object(login_script, 'is_addr_assigned', return_value=True):
            return login_script.verify(login)

    def test_unknown_group_refused(self):
        with self.assertRaisesRegex(login_script.ConfigError,
                                    'Operator group nope does not exist'):
            self.verify(radius={'operator': {'group': ['nope']}})
        with self.assertRaisesRegex(login_script.ConfigError,
                                    'Operator group nope does not exist'):
            self.verify(tacacs={'operator': {'privilege_level': {
                '4': {'group': ['nope']}}}})

    def test_operator_without_group_refused(self):
        with self.assertRaisesRegex(login_script.ConfigError,
                                    'RADIUS operator is configured without'):
            self.verify(radius={'operator': {}})
        with self.assertRaisesRegex(login_script.ConfigError,
                                    'TACACS\\+ privilege level 4 is configured without'):
            self.verify(tacacs={'operator': {'privilege_level': {'4': {}}}})


if __name__ == '__main__':
    unittest.main()
