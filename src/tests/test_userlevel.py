#!/usr/bin/env python3
# Copyright (C) 2026 Perle Systems Limited
# SPDX-License-Identifier: GPL-2.0-or-later
#
# This program is free software; you can redistribute it and/or modify
# it under the terms of the GNU General Public License version 2 or later as
# published by the Free Software Foundation.

# The level of a user: administrator, operator+, operator or none

import json
import pathlib
import subprocess
import sys
import tempfile
import unittest

from vyos import userlevel

PASSWD = """\
root:x:0:0:root:/root:/bin/bash
igos:x:1002:100::/home/igos:/bin/vbash
helpdesk:x:1010:100::/home/helpdesk:/bin/vbash
op1:x:1011:100::/home/op1:/bin/vbash
orphan:x:1012:100::/home/orphan:/bin/vbash
bare:x:1013:100::/home/bare:/bin/vbash
radius_user:x:1000:1001::/home:/sbin/radius_shell
radius_priv_user:x:1001:1001::/home:/sbin/radius_shell
tacacs0:x:900:1000::/home:/bin/vbash
tacacs5:x:905:1000::/home:/bin/vbash
tacacs15:x:915:1000::/home:/bin/vbash
primary:x:1020:102::/home:/bin/vbash
"""

# igos is a listed member of vyattacfg, radius_priv_user and tacacs15 too;
# "primary" is one through its primary group (gid 102)
GROUP = """\
users:x:100:
vyattacfg:x:102:igos,radius_priv_user,tacacs15
operator:x:103:
"""

OPERATORS = {
    'users': {
        'helpdesk': ['resetters'],
        'op1': ['default'],
        'orphan': ['undefined-group'],
        'bare': [],
        'radius_user': ['default'],
        'tacacs5': ['default', 'resetters'],
    },
    'groups': {'resetters': {'password_reset': {}}, 'default': {'command_policy': {'allow': [['*']]}}},
}


class TestLevelOf(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        directory = pathlib.Path(self.tmp.name)
        self.operators = str(directory / 'operators.json')
        self.passwd = str(directory / 'passwd')
        self.group = str(directory / 'group')
        pathlib.Path(self.operators).write_text(json.dumps(OPERATORS))
        pathlib.Path(self.passwd).write_text(PASSWD)
        pathlib.Path(self.group).write_text(GROUP)

    def level(self, account):
        return userlevel.level_of(account, self.operators, self.passwd, self.group)

    def test_administrators_are_in_vyattacfg(self):
        for account in ('igos', 'radius_priv_user', 'tacacs15', 'primary'):
            self.assertEqual(self.level(account), 'administrator', account)

    def test_password_reset_group_is_operator_plus(self):
        self.assertEqual(self.level('helpdesk'), 'operator+')
        self.assertEqual(self.level('tacacs5'), 'operator+')

    def test_other_operator_groups_are_operator(self):
        self.assertEqual(self.level('op1'), 'operator')
        self.assertEqual(self.level('radius_user'), 'operator')

    def test_no_permissions(self):
        for account in ('orphan', 'bare', 'tacacs0', 'nobody-here', 'root'):
            self.assertIsNone(self.level(account), account)

    def test_unreadable_operators_file_gives_no_permissions(self):
        pathlib.Path(self.operators).write_text('{')
        self.assertIsNone(self.level('op1'))
        self.assertEqual(self.level('igos'), 'administrator')
        self.assertIsNone(userlevel.level_of('op1', self.operators + '.missing',
                                             self.passwd, self.group))

    def test_missing_account_files_give_no_permissions(self):
        self.assertIsNone(userlevel.level_of('igos', self.operators, self.passwd + '.x', self.group))
        # no group file: nobody is an administrator
        self.assertIsNone(userlevel.level_of('igos', self.operators, self.passwd, self.group + '.x'))

    def test_local_uid_reads_the_passwd_file(self):
        self.assertEqual(userlevel.local_uid('radius_user', self.passwd), 1000)
        self.assertEqual(userlevel.local_uid('tacacs5', self.passwd), 905)
        self.assertIsNone(userlevel.local_uid('nobody-here', self.passwd))
        self.assertIsNone(userlevel.local_uid('igos', self.passwd + '.missing'))


class TestRadiusLevel(TestLevelOf):
    """RADIUS: the Perle Super-Operator value raises an operator to operator+."""

    def level(self, account=None, **kwargs):
        return userlevel.radius_level(operators_file=self.operators,
                                      passwd_file=self.passwd,
                                      group_file=self.group, **kwargs)

    def test_perle_super_operator_raises_an_operator(self):
        # radius_user is an operator (group default, no password-reset)
        self.assertEqual(self.level(), 'operator')
        self.assertEqual(self.level(perle_level=2), 'operator')
        self.assertEqual(self.level(perle_level=5), 'operator+')

    def test_administrators_and_no_permissions_are_not_changed(self):
        self.assertEqual(self.level(privileged=True), 'administrator')
        self.assertEqual(self.level(privileged=True, perle_level=5), 'administrator')
        pathlib.Path(self.operators).write_text(json.dumps({'users': {}, 'groups': {}}))
        self.assertIsNone(self.level(perle_level=5))

    # the inherited account tests do not apply here
    test_administrators_are_in_vyattacfg = test_password_reset_group_is_operator_plus = None
    test_other_operator_groups_are_operator = test_no_permissions = None
    test_unreadable_operators_file_gives_no_permissions = None
    test_missing_account_files_give_no_permissions = None
    test_local_uid_reads_the_passwd_file = None


class TestRemoteAccount(unittest.TestCase):
    def test_accounts(self):
        self.assertEqual(userlevel.remote_account(tacacs_level=0), 'tacacs0')
        self.assertEqual(userlevel.remote_account(tacacs_level=15), 'tacacs15')
        self.assertEqual(userlevel.remote_account(radius=True), 'radius_user')
        self.assertEqual(userlevel.remote_account(radius=True, privileged=True),
                         'radius_priv_user')

    def test_invalid(self):
        for kwargs in ({'tacacs_level': 16}, {'tacacs_level': -1},
                       {'tacacs_level': True}, {}):
            with self.assertRaises(ValueError):
                userlevel.remote_account(**kwargs)


class TestHelper(unittest.TestCase):
    ROOT = pathlib.Path(__file__).resolve().parents[2]

    def run_helper(self, *args):
        return subprocess.run(
            [sys.executable, str(self.ROOT / 'src/helpers/vyos-user-level.py'), *args],
            capture_output=True, text=True,
            env={'PYTHONPATH': str(self.ROOT / 'python'), 'PATH': '/usr/bin:/bin'})

    def test_json_output(self):
        # an unknown account has no permissions; the JSON names the account
        result = self.run_helper('--user', 'no-such-account-xyz')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout),
                         {'account': 'no-such-account-xyz', 'level': None})
        result = self.run_helper('--tacacs-level', '7')
        self.assertEqual(json.loads(result.stdout)['account'], 'tacacs7')
        result = self.run_helper('--radius', '--privileged')
        self.assertEqual(json.loads(result.stdout)['account'], 'radius_priv_user')
        result = self.run_helper('--radius', '--perle-level', '5')
        self.assertEqual(json.loads(result.stdout)['account'], 'radius_user')

    def test_bad_arguments(self):
        for args in (('--tacacs-level', '16'), ('--privileged',), ('--perle-level', '5'),
                     ('--user', 'a', '--radius'), ()):
            self.assertEqual(self.run_helper(*args).returncode, 2, args)


if __name__ == '__main__':
    unittest.main()
