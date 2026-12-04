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

import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'src/services'))

from api import audit  # noqa: E402
from api.caller import Caller, caller_scope  # noqa: E402


class TestApiAudit(unittest.TestCase):
    def logged(self, caller, action, data=None):
        lines = []
        with patch.object(audit.syslog, 'syslog', lambda prio, msg: lines.append(msg)), \
             caller_scope(caller):
            audit.log_action(action, data)
        return lines

    def test_operational_actions_are_logged_with_the_caller(self):
        gui = Caller(local=True, user='igos', via='gui', level='administrator')
        self.assertEqual(self.logged(gui, '/reboot', SimpleNamespace(op='reboot', path=['now'])),
                         ['user igos via gui (level administrator): /reboot reboot now'])
        cloud = Caller(local=True, user='PerleCLOUD', via='cloud', level='operator')
        self.assertEqual(self.logged(cloud, 'graphql ResetIpBgp', {'path': ['all']}),
                         ['user PerleCLOUD via cloud (level operator): graphql ResetIpBgp all'])
        self.assertEqual(self.logged(Caller(key_id='ops'), '/reset', SimpleNamespace(op='reset', path=['conntrack'])),
                         ['API key ops: /reset reset conntrack'])
        self.assertEqual(self.logged(Caller(local=True, via='gui'), '/config-file',
                                     SimpleNamespace(op='save', file=None)),
                         ['system job via gui: /config-file save'])

    def test_no_secrets_or_bodies_are_logged(self):
        data = SimpleNamespace(op='add', url='https://joe:s3cret@images.example/igos.iso',
                               string='set system login user x ...', passphrase='p4ss')
        (line,) = self.logged(Caller(local=True, user='igos', via='gui'), '/image', data)
        self.assertIn('url=https://images.example/igos.iso', line)
        for secret in ('s3cret', 'joe', 'p4ss', 'set system login'):
            self.assertNotIn(secret, line)
        (line,) = self.logged(Caller(local=True, user='a\nb', via='gui'), '/reboot')
        self.assertNotIn('\n', line)


if __name__ == '__main__':
    unittest.main()
