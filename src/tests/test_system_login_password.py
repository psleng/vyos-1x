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

import importlib.util
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / 'op_mode/system_login_password.py'
spec = importlib.util.spec_from_file_location('system_login_password', SCRIPT)
password = importlib.util.module_from_spec(spec)
spec.loader.exec_module(password)

OPERATORS = {
    'users': {'helpdesk': ['resetters'], 'op1': ['default']},
    'groups': {'resetters': {'password_reset': {}}, 'default': {}},
}


class TestPasswordResetPermission(unittest.TestCase):
    def check(self, caller, target, admin=False, exists=True):
        password.check_allowed(caller, target, admin, exists, OPERATORS)

    def test_who_may_set_whose_password(self):
        self.check('admin1', 'admin2', admin=True)
        self.check('helpdesk', 'op1')
        with self.assertRaises(PermissionError):
            self.check('helpdesk', 'admin1')  # not an operator user
        with self.assertRaises(PermissionError):
            self.check('op1', 'helpdesk')  # group without password-reset
        with self.assertRaises(LookupError):
            self.check('helpdesk', 'newuser', exists=False)
        with self.assertRaises(LookupError):
            self.check('admin1', 'newuser', admin=True, exists=False)

    def test_commit_leaves_config_writable_for_administrators(self):
        import os
        import sys
        import types
        from unittest import mock

        seen = {}

        class Session:
            def __init__(self, *args):
                seen['umask'] = os.umask(0o022)
                os.umask(seen['umask'])

            def set(self, *args, **kwargs):
                pass

            def commit(self):
                pass

        fake = types.ModuleType('vyos.configsession')
        fake.ConfigSession = Session
        old = os.umask(0o022)
        try:
            with mock.patch.dict(sys.modules, {'vyos.configsession': fake}), \
                 mock.patch.dict(os.environ):
                password.set_password('op1', 'pw', 'helpdesk')
        finally:
            os.umask(old)
        self.assertEqual(seen['umask'], 0o002)


if __name__ == '__main__':
    unittest.main()
