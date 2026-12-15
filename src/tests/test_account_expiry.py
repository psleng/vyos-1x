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

"""system login user <name> valid-until: temporary accounts (finding G16)."""

import importlib
import os
import sys
import unittest
from datetime import datetime
from unittest.mock import patch

from vyos.utils import account_expiry

try:
    system_login = importlib.import_module('src.conf_mode.system_login')
except ModuleNotFoundError:  # for unittest.main()
    sys.path.append(os.path.join(os.path.dirname(__file__), '../..'))
    system_login = importlib.import_module('src.conf_mode.system_login')

NOW = datetime(2026, 12, 7, 12, 0)


class TestApply(unittest.TestCase):
    def apply(self, valid_until):
        calls = []

        def run(command):
            calls.append(command)
            return 1  # pkill: no process left

        with patch.object(account_expiry, 'run', run), \
                patch.object(account_expiry, 'syslog'):
            account_expiry.apply('temp1', valid_until, now=NOW)
        return [c for c in calls if not c.startswith('systemctl')]

    def test_future_expiry_arms_a_timer(self):
        self.assertEqual(self.apply('2026-12-07T15:30'), [
            "usermod --expiredate '' temp1",
            "systemd-run --quiet --unit vyos-login-expire-temp1 "
            "--on-calendar '2026-12-07 15:30:00' --timer-property=AccuracySec=1s "
            "/usr/libexec/vyos/vyos-login-expire.py --user temp1",
        ])

    def test_passed_expiry_expires_the_account_and_ends_its_sessions(self):
        self.assertEqual(self.apply('2026-12-07T12:00'),
                         ['usermod --expiredate 1 temp1', 'pkill -HUP -u temp1'])

    def test_no_expiry_clears_a_previous_one(self):
        self.assertEqual(self.apply(None), ["usermod --expiredate '' temp1"])


class TestVerify(unittest.TestCase):
    def verify(self, users, changed=None, max_days=None):
        login = {'user': users}
        if changed is not None:
            login['valid_until_changed'] = changed
        if max_days is not None:
            login['temporary_account'] = {'max_lifetime': max_days}
        with patch.object(system_login, 'get_local_passwd_entries', return_value=[]), \
                patch.object(system_login, 'Warning'):
            system_login.verify(login)

    def test_temporary_administrator_beside_a_permanent_one(self):
        self.verify({'igos': {}, 'temp1': {'valid_until': '2099-01-01T00:00'}})

    def test_every_administrator_temporary_is_refused(self):
        with self.assertRaisesRegex(system_login.ConfigError, 'At least one administrator'):
            self.verify({'temp1': {'valid_until': '2099-01-01T00:00'},
                         'op1': {'operator': {'group': {'default': {}}}}})

    def test_lifetime_over_max_is_refused_when_set(self):
        def ahead(days):
            return (datetime.now() + account_expiry.timedelta(days=days, hours=1)).strftime('%Y-%m-%dT%H:%M')
        users = {'igos': {}, 'temp1': {'valid_until': ahead(30)}}
        with self.assertRaisesRegex(system_login.ConfigError, 'at most 30 days'):
            self.verify(users, changed=['temp1'])
        # an unchanged value (another commit, or the boot commit) is not re-checked
        self.verify(users, changed=[])
        # the cap follows system login temporary-account max-lifetime
        self.verify(users, changed=['temp1'], max_days='90')
        users['temp1']['valid_until'] = ahead(7)
        with self.assertRaisesRegex(system_login.ConfigError, 'at most 7 days'):
            self.verify(users, changed=['temp1'], max_days='7')

    def test_impossible_date_is_refused(self):
        with self.assertRaisesRegex(system_login.ConfigError, 'not a valid date'):
            self.verify({'igos': {}, 'temp1': {'valid_until': '2026-02-30T10:00'}})


if __name__ == '__main__':
    unittest.main()
