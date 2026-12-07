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
import tempfile
import unittest
from unittest.mock import patch

try:
    service_cloud = importlib.import_module('src.conf_mode.service_cloud')
except ModuleNotFoundError:  # for unittest.main()
    sys.path.append(os.path.join(os.path.dirname(__file__), '../..'))
    service_cloud = importlib.import_module('src.conf_mode.service_cloud')


class TestCloudAgentRestart(unittest.TestCase):
    def commit(self, cloud):
        calls = []
        with patch.object(service_cloud, 'call', calls.append), \
                patch.object(service_cloud, 'run', calls.append):
            service_cloud.generate(cloud)
            service_cloud.apply(cloud)
        return calls

    def test_agent_restarted_only_when_its_config_changes(self):
        with tempfile.TemporaryDirectory() as tmp, \
                patch.object(service_cloud, 'config_file', f'{tmp}/agent/agent.conf'), \
                patch.object(service_cloud, 'persistent_config_file', f'{tmp}/persist.conf'):
            name = service_cloud.service_name
            reset = f'systemctl reset-failed {name}'
            self.assertEqual(self.commit({'enabled': {}}), [reset, f'systemctl restart {name}'])
            self.assertEqual(self.commit({'enabled': {}}), [reset, f'systemctl start {name}'])
            changed = {'enabled': {}, 'override_device_url': 'https://cloud.example/'}
            self.assertEqual(self.commit(changed), [reset, f'systemctl restart {name}'])
            self.assertEqual(self.commit(None), [f'systemctl stop {name}'])


if __name__ == '__main__':
    unittest.main()
