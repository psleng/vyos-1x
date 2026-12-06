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

import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

OP_RUN = Path(__file__).resolve().parents[1] / \
    'opt/vyatta/share/vyatta-op/functions/interpreter/vyatta-op-run'


class TestOpCommandLogging(unittest.TestCase):
    def log(self, *words, ssh_client=None):
        """Run _vyatta_op_log_cmd with a logger stub; return what it logged."""
        source = OP_RUN.read_text()
        function = re.search(r'^_vyatta_op_log_cmd \(\)\n\{.*?^\}\n', source,
                             re.M | re.S).group(0)
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / 'logged'
            stub = Path(tmp) / 'logger'
            stub.write_text(f'#!/bin/sh\nprintf "%s\\n" "$*" >> {out}\n')
            stub.chmod(0o755)
            env = dict(os.environ)
            env.pop('SSH_CLIENT', None)
            if ssh_client:
                env['SSH_CLIENT'] = ssh_client
            script = function.replace('/usr/bin/logger', str(stub)) + \
                '_vyatta_op_log_cmd "$@"\n'
            subprocess.run(['bash', '-c', script, 'bash', *words], env=env,
                           check=True, stdin=subprocess.DEVNULL)
            return out.read_text() if out.exists() else ''

    def test_actions_are_logged_with_the_user(self):
        logged = self.log('reset', 'ip', 'bgp', 'all', ssh_client='192.0.2.7 5555 22')
        self.assertIn('-t vyos-op-cmd -p auth.notice --', logged)
        self.assertRegex(logged, r'user \S+.* from 192\.0\.2\.7: reset ip bgp all$')

    def test_read_only_commands_and_shell_settings_are_not_logged(self):
        for words in (('show', 'version'), ('monitor', 'log'), ('configure',),
                      ('set', 'terminal', 'length', '0')):
            self.assertEqual(self.log(*words), '', words)
        self.assertIn('set system login user op1 password',
                      self.log('set', 'system', 'login', 'user', 'op1', 'password'))

    def test_a_command_cannot_forge_extra_log_lines(self):
        logged = self.log('clear', 'counters\nuser admin on tty1: reboot')
        self.assertEqual(len(logged.splitlines()), 1)


if __name__ == '__main__':
    unittest.main()
