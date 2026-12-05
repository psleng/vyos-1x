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

"""A bridge commit must not restart an access point hostapd already runs as
configured (restarting both radios mid-scan hung the NXP 88W9098 firmware),
and a commit must start hostapd even after its restart limit was hit."""

import importlib
import os
import sys
import tempfile
import types
import unittest
from unittest.mock import patch

try:
    __import__('hurry.filesize')
except ModuleNotFoundError:
    # Imported by vyos.ifconfig (WireGuard) at package load; unused here.
    _hurry = types.ModuleType('hurry')
    _filesize = types.ModuleType('hurry.filesize')
    _filesize.size = lambda value, **kwargs: str(value)
    _filesize.alternative = []
    _hurry.filesize = _filesize
    sys.modules['hurry'] = _hurry
    sys.modules['hurry.filesize'] = _filesize

try:
    wireless = importlib.import_module('src.conf_mode.interfaces_wireless')
except ModuleNotFoundError:  # for unittest.main()
    sys.path.append(os.path.join(os.path.dirname(__file__), '../..'))
    wireless = importlib.import_module('src.conf_mode.interfaces_wireless')


def _ap(**extra):
    return {'ifname': 'wlan0', 'type': 'access-point', 'mac': '02:00:00:00:00:01',
            'is_bridge_member': {'br1': {}}, **extra}


class TestHostapdRestart(unittest.TestCase):
    def test_generate_reports_whether_the_hostapd_config_changed(self):
        rendered = {'text': 'ssid=a\n'}

        def render(path, template, wifi):
            with open(path, 'w') as f:
                f.write(rendered['text'])

        with tempfile.TemporaryDirectory() as tmp, \
             patch.object(wireless, 'hostapd_conf', tmp + '/{ifname}.conf'), \
             patch.object(wireless, 'hostapd_accept_station_conf', tmp + '/{ifname}_a.conf'), \
             patch.object(wireless, 'hostapd_deny_station_conf', tmp + '/{ifname}_d.conf'), \
             patch.object(wireless, 'check_kmod'), \
             patch.object(wireless, 'render', render):
            for text, changed in (('ssid=a\n', True), ('ssid=a\n', False), ('ssid=b\n', True)):
                rendered['text'] = text
                wifi = _ap()
                wireless.generate(wifi)
                self.assertEqual(wifi['hostapd_config_changed'], changed, text)

    def test_running_unchanged_ap_in_its_bridge_is_left_alone(self):
        def serving(wifi, active=True, master='br1'):
            with patch.object(wireless, 'is_systemd_service_active', lambda unit: active), \
                 patch.object(wireless, '_bridge_master', lambda ifname: master):
                return wireless.hostapd_already_serving(wifi)

        self.assertTrue(serving(_ap(hostapd_config_changed=False)))
        self.assertFalse(serving(_ap(hostapd_config_changed=True)))
        self.assertFalse(serving(_ap()))                                  # generate did not run
        self.assertFalse(serving(_ap(hostapd_config_changed=False), active=False))
        self.assertFalse(serving(_ap(hostapd_config_changed=False), master=None))
        self.assertFalse(serving(_ap(hostapd_config_changed=False, disable={})))
        self.assertFalse(serving(_ap(hostapd_config_changed=False, type='station')))
        # left the bridge: hostapd must restart to leave it too
        self.assertFalse(serving(_ap(hostapd_config_changed=False, is_bridge_member={})))

    def _apply(self, dependent, serving):
        calls = []
        with patch.object(wireless, 'called_as_dependent', lambda: dependent), \
             patch.object(wireless, 'hostapd_already_serving', lambda wifi: serving), \
             patch.object(wireless, 'call', calls.append), \
             patch.object(wireless, 'run', calls.append), \
             patch.object(wireless, 'is_systemd_service_running', lambda unit: False), \
             patch.object(wireless, 'is_systemd_service_active', lambda unit: False), \
             patch.object(wireless, 'interface_exists', lambda ifname: True), \
             patch.object(wireless, 'WiFiIf'):
            wireless.apply(_ap())
        return calls

    def test_bridge_commit_does_not_restart_a_serving_ap(self):
        self.assertEqual(self._apply(dependent=True, serving=True), [])

    def test_commit_restarts_the_ap_and_clears_its_restart_limit(self):
        expected = [
            'systemctl stop hostapd-retry@wlan0.service',
            'systemctl stop hostapd@wlan0.service',
            'systemctl stop wpa_supplicant@wlan0.service',
            'systemctl reset-failed hostapd@wlan0.service',
            'systemctl start hostapd@wlan0.service',
        ]
        self.assertEqual(self._apply(dependent=False, serving=True), expected)
        self.assertEqual(self._apply(dependent=True, serving=False), expected)


if __name__ == '__main__':
    unittest.main()
