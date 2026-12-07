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

import importlib
import os
import sys
import unittest
from unittest.mock import patch

try:
    system_login = importlib.import_module('src.conf_mode.system_login')
except ModuleNotFoundError:  # for unittest.main()
    sys.path.append(os.path.join(os.path.dirname(__file__), '../..'))
    system_login = importlib.import_module('src.conf_mode.system_login')


class TestForceLogout(unittest.TestCase):
    def logout(self, pkill_results):
        calls = []

        def run(command):
            calls.append(command)
            return pkill_results.pop(0) if pkill_results else 1

        with patch.object(system_login, 'run', run), patch.object(system_login, 'sleep'):
            system_login.force_logout('op1')
        return calls

    def test_stale_login_record_does_not_hang_the_commit(self):
        # pkill finds no process (1): the user is already gone
        self.assertEqual(self.logout([1]), ['pkill -HUP -u op1'])

    def test_hangs_up_until_no_process_is_left(self):
        self.assertEqual(self.logout([0, 0, 1]), ['pkill -HUP -u op1'] * 3)

    def test_kills_processes_that_ignore_the_hangup(self):
        calls = self.logout([0] * 20)
        self.assertEqual(calls[-1], 'pkill -KILL -u op1')
        self.assertEqual(len(calls), 21)


if __name__ == '__main__':
    unittest.main()
