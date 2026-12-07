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

try:
    host_name = importlib.import_module('src.conf_mode.system_host-name')
except ModuleNotFoundError:  # for unittest.main()
    sys.path.append(os.path.join(os.path.dirname(__file__), '../..'))
    host_name = importlib.import_module('src.conf_mode.system_host-name')


class FakeHostsd:
    def __init__(self, tags):
        self.tags = list(tags)

    def get_name_server_tags_system(self):
        return list(self.tags)

    def delete_name_server_tags_system(self, tags):
        self.tags = [tag for tag in self.tags if tag not in tags]

    def add_name_server_tags_system(self, tags):
        self.tags += [tag for tag in tags if tag not in self.tags]


class TestSystemNameServerTags(unittest.TestCase):
    def test_commit_keeps_cellular_dns_and_rederives_its_own_tags(self):
        hc = FakeHostsd(['system', 'wwan0', 'dhcp-eth0', 'dhcpv6-eth0'])
        host_name.set_system_name_server_tags(
            hc, {'nameservers_dhcp_interfaces': {'eth1': {}}})
        self.assertEqual(sorted(hc.tags),
                         ['dhcp-eth1', 'dhcpv6-eth1', 'system', 'wwan0'])


if __name__ == '__main__':
    unittest.main()
