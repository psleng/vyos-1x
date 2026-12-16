#!/usr/bin/env python3
#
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
import tempfile
import unittest
from unittest import mock

from vyos.utils import clock

SYNCED = ('A7A0BBB3,167.160.187.179,4,1796661019.159280160,0.000304092,-0.000354834,'
          '0.002138422,6.463,-0.010,0.237,0.017386103,0.002006084,1037.6,Normal')
UNSYNCED = ('00000000,,0,0.000000000,0.000000000,0.000000000,0.000000000,0.000,'
            '0.000,0.000,1.000000000,1.000000000,0.0,Not synchronised')
MMCLI_TIME = '{"modem":{"time":{"current":"2026-12-07T11:36:10-05","dst-offset":"--"}}}'

BUILD = 1796500000   # 2026-12-05
SAVED = 1796600000   # 2026-12-06


class ClockFiles(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        paths = {name: os.path.join(self.dir.name, name)
                 for name in ('saved', 'build', 'source.json')}
        for attr, name in (('SAVED_FILE', 'saved'), ('BUILD_FILE', 'build'),
                           ('SOURCE_FILE', 'source.json')):
            patcher = mock.patch.object(clock, attr, paths[name])
            patcher.start()
            self.addCleanup(patcher.stop)
        self.paths = paths
        self.touch('build', BUILD)
        self.run = mock.patch.object(clock.subprocess, 'run').start()
        self.addCleanup(mock.patch.stopall)

    def touch(self, name, epoch):
        open(self.paths[name], 'a').close()
        os.utime(self.paths[name], (epoch, epoch))

    def stepped_to(self):
        return [c.args[0][-1] for c in self.run.call_args_list if c.args[0][0] == 'date']


class TestFloor(ClockFiles):
    def test_lost_rtc_starts_at_the_saved_time(self):
        self.touch('saved', SAVED)
        self.assertEqual(clock.apply_floor(now=946684800, rtc_valid=False), 'saved')
        self.assertEqual(self.stepped_to(), [f'@{SAVED}'])
        self.assertFalse(clock.recorded()['source'] in clock.TRUSTED_SOURCES)

    def test_without_a_saved_time_the_build_time_is_the_floor(self):
        self.assertEqual(clock.apply_floor(now=946684800, rtc_valid=False), 'build')
        self.assertEqual(self.stepped_to(), [f'@{BUILD}'])

    def test_a_kept_rtc_is_left_alone_and_trusted(self):
        self.touch('saved', SAVED)
        self.assertEqual(clock.apply_floor(now=SAVED + 600, rtc_valid=True), 'rtc')
        self.assertEqual(self.stepped_to(), [])

    def test_save_is_hourly_and_follows_a_clock_set_back(self):
        clock.save(now=SAVED)
        self.assertFalse(clock.save_due(now=SAVED + 600))
        self.assertTrue(clock.save_due(now=SAVED + 3600))
        self.assertTrue(clock.save_due(now=SAVED - 86400))


class TestSources(unittest.TestCase):
    def test_chrony_tracking(self):
        self.assertEqual(clock.parse_chrony_tracking(SYNCED), (True, '167.160.187.179'))
        self.assertEqual(clock.parse_chrony_tracking(UNSYNCED)[0], False)
        self.assertEqual(clock.parse_chrony_tracking('506 Cannot talk to daemon'), (False, ''))

    def test_modem_network_time(self):
        self.assertEqual(clock.parse_mmcli_time(MMCLI_TIME), 1796661370)
        self.assertIsNone(clock.parse_mmcli_time('{"modem":{"time":{"current":"--"}}}'))
        self.assertIsNone(clock.parse_mmcli_time('not json'))

    def test_gnss_rmc(self):
        nmea = ('$GPGGA,163610.00,,,,,0,00,99.99,,,,,,*64\n'
                '$GPRMC,163610.00,V,,,,,,,071226,,,N*7A\n'
                '$GNRMC,163611.00,A,4340.1,N,07923.2,W,0.0,,071226,,,A*6C')
        self.assertEqual(clock.parse_nmea_rmc(nmea), 1796661371)
        self.assertIsNone(clock.parse_nmea_rmc('$GPRMC,163610.00,V,,,,,,,071226,,,N*7A'))


class TestFallback(ClockFiles):
    def test_not_while_ntp_is_synchronised_or_just_refreshed(self):
        self.assertFalse(clock.fallback_needed({'ntp_synchronised': True}))
        recent = {'source': 'cellular', 'set_at': SAVED, 'ntp_synchronised': False}
        self.assertFalse(clock.fallback_needed(recent, now=SAVED + 600))
        self.assertTrue(clock.fallback_needed(recent, now=SAVED + 3600))
        self.assertTrue(clock.fallback_needed(recent, now=SAVED - 86400))
        self.assertTrue(clock.fallback_needed({'source': 'saved', 'ntp_synchronised': False}))

    def test_first_plausible_source_wins(self):
        sources = [('gnss', 'modem', lambda: None),
                   ('cellular', 'modem', lambda: 946684800),   # modem default, 2000
                   ('https', 'a.example', lambda: SAVED + 5)]
        self.assertEqual(clock.fallback(sources=sources), ('https', 'a.example', SAVED + 5))

    def test_tick_steps_the_clock_and_records_the_source(self):
        with mock.patch.object(clock, 'ntp_status', return_value=(False, '')), \
             mock.patch.object(clock, 'fallback', return_value=('cellular', 'modem', SAVED)), \
             mock.patch.object(clock.time, 'time', return_value=SAVED - 3600):
            message = clock.tick(lambda: (True, [], True), now=SAVED - 3600)
        self.assertIn('cellular network time', message)
        self.assertEqual(self.stepped_to()[0], f'@{SAVED}')
        self.assertEqual(clock.recorded()['source'], 'cellular')

    def test_tick_does_nothing_when_disabled(self):
        with mock.patch.object(clock, 'ntp_status', return_value=(False, '')), \
             mock.patch.object(clock, 'fallback') as fallback:
            clock.tick(lambda: (False, [], False), now=SAVED)
        fallback.assert_not_called()
        # chrony is asked to resolve its servers again while not synchronised
        self.assertIn(['chronyc', 'refresh'], [c.args[0] for c in self.run.call_args_list])

    def test_config_is_not_read_while_ntp_is_synchronised(self):
        get_config = mock.Mock()
        with mock.patch.object(clock, 'ntp_status', return_value=(True, 'ntp1')):
            clock.tick(get_config, now=SAVED)
        get_config.assert_not_called()

    def test_cellular_left_to_the_wwan_manager(self):
        with mock.patch.object(clock, 'gnss_time', return_value=None), \
             mock.patch.object(clock, 'cellular_time', return_value=SAVED) as cellular:
            self.assertIsNone(clock.fallback(https=(), cellular=False))
        cellular.assert_not_called()


if __name__ == '__main__':
    unittest.main()


class TestWwanNetworkTime(unittest.TestCase):
    """interfaces wwan <if> network-time: on by default, off with disable"""

    def setUp(self):
        import importlib.util
        path = os.path.join(os.path.dirname(__file__), '..', 'conf_mode', 'interfaces_wwan.py')
        spec = importlib.util.spec_from_file_location('interfaces_wwan', path)
        self.wwan = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.wwan)

    def enabled(self, network_time):
        # get_config's defaults always create network_time (update-interval)
        config = {'_user_set': {}, 'network_time': network_time}
        return self.wwan.build_fsm_config(config)['network_time_enabled']

    def test_on_by_default_off_with_disable(self):
        self.assertTrue(self.enabled({'update_interval': '3600'}))
        self.assertFalse(self.enabled({'update_interval': '3600', 'disable': {}}))


class TestWwanNitz(unittest.TestCase):
    """Modem network time (NITZ) never overrides NTP or a clock that is right,
    and a modem with no (or an old) time is made to attach again"""

    NOW = 1797373000   # 2026-12-15 21:56 UTC, after BUILD

    def run_nitz(self, readings, ntp=(False, False), state=11, floor=BUILD,
                 firmware=False, last_reattach=None, fail=()):
        """readings: what the modem's clock says on each read (a string repeats).
        ntp: NTPSynchronized before reading the modem, and again before the set.
        Returns (result, the `date` calls, the AT commands sent)."""
        import asyncio
        import sys
        import types
        from types import SimpleNamespace
        try:
            __import__('cracklib')
        except ModuleNotFoundError:
            stub = types.ModuleType('cracklib')
            stub.VeryFascistCheck = lambda value: value
            sys.modules['cracklib'] = stub
        from vyos.utils.wwan import interfaces_wwan_state_machine as state_machine
        from vyos.utils.wwan.interfaces_wwan_state_machine import ModemStateMachine

        values = [readings] if isinstance(readings, str) else list(readings)
        reads = iter(values)
        commands = []

        async def get_network_time():
            return next(reads, values[-1])

        async def command(text, timeout):
            commands.append(text)
            if text in fail:
                raise RuntimeError('command failed')
            return ''

        async def get_property(interface, name):
            return SimpleNamespace(value=state)

        interfaces = {
            'org.freedesktop.ModemManager1.Modem.Time':
                SimpleNamespace(call_get_network_time=get_network_time),
            'org.freedesktop.ModemManager1.Modem':
                SimpleNamespace(call_command=command),
            'org.freedesktop.DBus.Properties':
                SimpleNamespace(call_get=get_property),
        }
        fsm = ModemStateMachine.__new__(ModemStateMachine)
        fsm.interface_number = 0
        fsm.config = {'network_time_enabled': True}
        fsm._network_time_applied = False
        fsm._network_time_reattach_at = last_reattach
        fsm.proxy = SimpleNamespace(get_interface=lambda name: interfaces[name])
        answers = iter(ntp)

        async def ntp_synchronized():
            return next(answers)

        fsm._is_ntp_synchronized = ntp_synchronized
        fsm._emit_alert = mock.Mock()
        proc = mock.Mock(returncode=0)
        proc.communicate = mock.AsyncMock(return_value=(b'', b''))
        spawned = mock.AsyncMock(return_value=proc)
        with mock.patch.object(clock, 'plausible', side_effect=lambda e: e >= BUILD), \
             mock.patch.object(clock, 'floor_time', return_value=floor), \
             mock.patch.object(clock, 'record'), \
             mock.patch.object(ModemStateMachine, '_firmware_update_running',
                               return_value=firmware), \
             mock.patch.object(state_machine.time, 'time', return_value=self.NOW), \
             mock.patch('asyncio.sleep', mock.AsyncMock()), \
             mock.patch('asyncio.create_subprocess_exec', spawned):
            result = asyncio.run(fsm._maybe_set_system_time_from_network())
        return result, spawned, commands

    @staticmethod
    def iso(epoch):
        import datetime
        return datetime.datetime.fromtimestamp(
            epoch, datetime.timezone.utc).isoformat()

    POWER_ON = '1980-01-05T19:21:39+00:00'
    REATTACH = ['AT+COPS=2', 'AT+COPS=0']

    def test_clock_that_is_wrong_is_stepped(self):
        result, spawned, commands = self.run_nitz(self.iso(self.NOW + 3600))
        self.assertTrue(result)
        self.assertEqual(spawned.await_args_list[0].args[:3],
                         ('date', '-s', f'@{self.NOW + 3600}'))
        self.assertEqual(commands, [])

    def test_clock_that_is_nearly_right_is_not_stepped(self):
        for offset in (-5, 0, 5):
            result, spawned, _ = self.run_nitz(self.iso(self.NOW + offset))
            self.assertTrue(result)
            spawned.assert_not_called()
        result, spawned, _ = self.run_nitz(self.iso(self.NOW + 6))
        spawned.assert_awaited()

    def test_ntp_synchronised_while_reading_the_modem_is_not_overridden(self):
        result, spawned, _ = self.run_nitz(self.iso(self.NOW + 3600), ntp=(False, True))
        self.assertTrue(result)
        spawned.assert_not_called()

    def test_ntp_synchronised_before_reading_is_not_overridden(self):
        result, spawned, commands = self.run_nitz(self.POWER_ON, ntp=(True,))
        self.assertTrue(result)
        spawned.assert_not_called()
        self.assertEqual(commands, [])

    def test_power_on_default_makes_the_modem_attach_again_and_uses_the_new_time(self):
        fresh = self.iso(self.NOW + 3600)
        result, spawned, commands = self.run_nitz([self.POWER_ON, self.POWER_ON, fresh])
        self.assertEqual(commands, self.REATTACH)
        self.assertTrue(result)
        self.assertEqual(spawned.await_args_list[0].args[:3],
                         ('date', '-s', f'@{self.NOW + 3600}'))

    def test_new_time_that_matches_the_clock_is_not_stepped(self):
        result, spawned, commands = self.run_nitz(
            [self.POWER_ON, self.iso(self.NOW + 1)])
        self.assertEqual(commands, self.REATTACH)
        self.assertTrue(result)
        spawned.assert_not_called()

    def test_network_that_sends_no_time_leaves_the_clock_alone(self):
        result, spawned, commands = self.run_nitz(self.POWER_ON)
        self.assertEqual(commands, self.REATTACH)
        self.assertFalse(result)
        spawned.assert_not_called()

    def test_restored_old_time_after_the_build_is_not_used(self):
        # yesterday evening: after the build, before the saved clock
        old = self.iso(self.NOW - 17 * 3600)
        result, spawned, commands = self.run_nitz(old, floor=self.NOW - 3600)
        self.assertEqual(commands, self.REATTACH)
        self.assertFalse(result)
        spawned.assert_not_called()

    def test_restored_old_time_is_replaced_by_the_network_time(self):
        old = self.iso(self.NOW - 17 * 3600)
        fresh = self.iso(self.NOW + 2)
        result, spawned, commands = self.run_nitz([old, fresh], floor=self.NOW - 3600)
        self.assertEqual(commands, self.REATTACH)
        self.assertTrue(result)
        spawned.assert_not_called()

    def test_no_attach_again_when_one_was_done_recently(self):
        import time
        result, spawned, commands = self.run_nitz(self.POWER_ON,
                                                  last_reattach=time.monotonic())
        self.assertEqual(commands, [])
        self.assertFalse(result)

    def test_attach_again_after_the_interval(self):
        import time
        from vyos.utils.wwan import interfaces_wwan_state_machine as state_machine
        last = time.monotonic() - state_machine.NETWORK_TIME_REATTACH_INTERVAL_SECONDS - 1
        _, _, commands = self.run_nitz(self.POWER_ON, last_reattach=last)
        self.assertEqual(commands, self.REATTACH)

    def test_no_attach_again_during_a_firmware_update(self):
        result, spawned, commands = self.run_nitz(self.POWER_ON, firmware=True)
        self.assertEqual(commands, [])
        self.assertFalse(result)

    def test_no_attach_again_while_the_modem_is_not_registered(self):
        result, spawned, commands = self.run_nitz(self.POWER_ON, state=6)
        self.assertEqual(commands, [])
        self.assertFalse(result)

    def test_detach_that_fails_is_not_followed_by_a_register(self):
        result, spawned, commands = self.run_nitz(self.POWER_ON, fail=('AT+COPS=2',))
        self.assertEqual(commands, ['AT+COPS=2'])
        self.assertFalse(result)

    def test_register_is_tried_even_if_it_is_the_one_that_fails(self):
        result, spawned, commands = self.run_nitz(self.POWER_ON, fail=('AT+COPS=0',))
        self.assertEqual(commands, self.REATTACH)
        self.assertFalse(result)
        spawned.assert_not_called()
