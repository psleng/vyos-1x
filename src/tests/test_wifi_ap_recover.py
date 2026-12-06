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

"""Wireless access points come back after the Wi-Fi driver resets the
firmware and re-creates the interfaces (vyos-wifi-ap-recover)."""

import importlib.util
import os
import tempfile
import unittest
from unittest.mock import patch

from vyos.utils import nxpwifiutils

_path = os.path.join(os.path.dirname(__file__), '../helpers/vyos-wifi-ap-recover.py')
_spec = importlib.util.spec_from_file_location('vyos_wifi_ap_recover', _path)
recover = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(recover)


class _Clock:
    def __init__(self):
        self.now = 0.0

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


class TestWifiApRecover(unittest.TestCase):
    def setUp(self):
        self.clock = _Clock()
        for name in ('monotonic', 'sleep'):
            patcher = patch.object(recover.time, name, getattr(self.clock, name))
            patcher.start()
            self.addCleanup(patcher.stop)
        self.systemctl = []
        patcher = patch.object(recover, 'systemctl',
                               lambda *args: self.systemctl.append(args) or 0)
        patcher.start()
        self.addCleanup(patcher.stop)
        patcher = patch.object(recover, 'log', lambda *args: None)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _stopped(self, now='7', started='7', conf=True, booted=True, commit=False):
        self.systemctl.clear()
        with patch.object(recover, 'ifindex', lambda i: now), \
             patch.object(recover, 'started_ifindex', lambda i: started), \
             patch.object(recover.os.path, 'exists', lambda p: conf), \
             patch.object(recover, 'boot_complete', lambda: booted), \
             patch.object(recover, 'commit_in_progress', lambda: commit):
            recover.stopped('wlan1')
        return self.systemctl

    def test_only_a_removed_or_recreated_interface_starts_recovery(self):
        start = [('start', '--no-block', recover.RECOVER_UNIT)]
        self.assertEqual(self._stopped(now=None), start)            # gone
        # re-created under the same name before hostapd finished stopping
        self.assertEqual(self._stopped(now='12'), start)
        self.assertEqual(self._stopped(), [])                # commit, shutdown, own exit
        self.assertEqual(self._stopped(started=None), [])    # started before the record
        self.assertEqual(self._stopped(now=None, started=None), start)
        self.assertEqual(self._stopped(now=None, conf=False), [])   # no longer an AP
        self.assertEqual(self._stopped(now=None, commit=True), [])  # the commit deleted it
        self.assertEqual(self._stopped(now=None, booted=False), [])

    def test_waits_until_the_reset_has_settled(self):
        before = (('mwiphy1', ('muap0',)),)
        after = (('mwiphy1', ('wlan1',)),)
        # deleted, re-created, renamed by udev, then stable
        snapshots = iter([(), before, before, after] + [after] * 20)
        with patch.object(recover, 'wifi_snapshot', lambda: next(snapshots)), \
             patch.object(recover, 'commit_in_progress', lambda: False):
            self.assertTrue(recover.wait_for_radios(60))
        self.assertEqual(self.clock.now, 3 + recover.SETTLE_SECONDS)

        with patch.object(recover, 'wifi_snapshot', lambda: ()), \
             patch.object(recover, 'commit_in_progress', lambda: False):
            self.assertFalse(recover.wait_for_radios(60))

    def _recover(self, active, radios_back=(True,)):
        applied = []
        back = iter(radios_back)
        self.clock.now = 0.0
        with tempfile.TemporaryDirectory() as tmp, \
             patch.object(recover, 'LOCK_FILE', tmp + '/lock'), \
             patch.object(recover, 'configured_access_points', lambda: ['wlan0', 'wlan1']), \
             patch.object(recover, 'wait_for_radios', lambda timeout: next(back)), \
             patch.object(recover, 'hostapd_active', lambda i: i in active), \
             patch.object(recover, 'commit_in_progress', lambda: False), \
             patch.object(recover, 'reapply',
                          lambda i: applied.append((i, self.clock.now)) or True):
            result = recover.recover()
        return result, applied

    def test_reapplies_stopped_access_points_one_scan_apart(self):
        result, applied = self._recover(active={'wlan0'})
        self.assertEqual((result, applied), (0, [('wlan1', 0.0)]))

        _, applied = self._recover(active=set())
        self.assertEqual(applied, [('wlan0', 0.0), ('wlan1', recover.SCAN_GAP_SECONDS)])

    def test_reloads_the_driver_once_if_the_radios_stay_gone(self):
        result, applied = self._recover(active=set(), radios_back=(False, True))
        self.assertIn(('restart', recover.DRIVER_UNIT), self.systemctl)
        self.assertEqual((result, len(applied)), (0, 2))

        self.systemctl.clear()
        result, applied = self._recover(active=set(), radios_back=(False, False))
        self.assertEqual(self.systemctl.count(('restart', recover.DRIVER_UNIT)), 1)
        self.assertEqual((result, applied), (1, []))


class TestResolvePhy(unittest.TestCase):
    def test_configured_phy_finds_the_radio_after_a_firmware_reset(self):
        with tempfile.TemporaryDirectory() as sysfs:
            for name in ('phy0', 'mwiphy1'):
                os.mkdir(os.path.join(sysfs, name))
            self.assertEqual(nxpwifiutils.resolve_phy('phy0', sysfs), 'phy0')
            self.assertEqual(nxpwifiutils.resolve_phy('phy1', sysfs), 'mwiphy1')
            # nothing to map to: left as configured, verify() reports it
            self.assertEqual(nxpwifiutils.resolve_phy('phy2', sysfs), 'phy2')


if __name__ == '__main__':
    unittest.main()
