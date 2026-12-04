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
from unittest.mock import MagicMock, patch

# grub_util reads the running image's version.json when imported, which the
# package build environment does not have; this test does not use it
try:
    importlib.import_module('vyos.system.grub_util')
except OSError:
    sys.modules['vyos.system.grub_util'] = MagicMock()

try:
    system_option = importlib.import_module('src.conf_mode.system_option')
except ModuleNotFoundError:  # for unittest.main()
    sys.path.append(os.path.join(os.path.dirname(__file__), '../..'))
    system_option = importlib.import_module('src.conf_mode.system_option')


class TestServiceState(unittest.TestCase):
    def changes(self, currently_enabled, enable):
        commands = []
        with patch.object(system_option, 'run', lambda c: 0 if currently_enabled else 1), \
             patch.object(system_option, 'cmd', commands.append):
            system_option.set_service_enabled('x.service', enable)
        return commands

    def test_unit_is_only_changed_when_its_state_differs(self):
        # each enable/disable reloads systemd: nothing to do, no call
        self.assertEqual(self.changes(currently_enabled=False, enable=False), [])
        self.assertEqual(self.changes(currently_enabled=True, enable=True), [])
        self.assertEqual(self.changes(currently_enabled=True, enable=False),
                         ['systemctl disable x.service'])
        self.assertEqual(self.changes(currently_enabled=False, enable=True),
                         ['systemctl enable x.service'])


if __name__ == '__main__':
    unittest.main()
