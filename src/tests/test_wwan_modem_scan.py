#!/usr/bin/env python3
# Copyright (C) 2026 Perle Systems Limited
# SPDX-License-Identifier: GPL-2.0-or-later
#
# This program is free software; you can redistribute it and/or modify
# it under the terms of the GNU General Public License version 2 or later as
# published by the Free Software Foundation.

"""Tests for the no-modem ModemManager-restart recovery.

After a modem re-enumerates (reset, firmware flash, download-mode exit) MM can
expose it without the ``modem<N>`` UID; the FSM then never matches it.  Each MM
restart re-binds the bus and starts a fresh scan, so the restart cap must
survive rescans, and every restart must refresh udev so the UID is applied.
"""

import sys
import types
from pathlib import Path
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock
from unittest.mock import Mock
from unittest.mock import patch

try:
    __import__('cracklib')
except ModuleNotFoundError:
    _cracklib = types.ModuleType('cracklib')
    _cracklib.VeryFascistCheck = lambda value: value
    sys.modules['cracklib'] = _cracklib

from vyos.utils.wwan import interfaces_wwan_state_machine as state_machine
from vyos.utils.wwan import interfaces_wwan_util as wwan_util
from vyos.utils.wwan.interfaces_wwan_state_machine import ModemStateMachine


class _StopScan(Exception):
    pass


class _Clock:
    def __init__(self, t=1000.0):
        self.t = t

    def __call__(self):
        return self.t


def _make_scan_fsm(modems=None):
    fsm = ModemStateMachine.__new__(ModemStateMachine)
    fsm.interface_number = 0
    fsm._bus_generation = 0
    fsm._mm_restart_attempts = 0
    fsm._admin_disabled = False
    fsm._scan_last_progress_at = 0.0
    fsm._scan_stall_timeout = 120.0
    fsm._modem_reset_settle_seconds = 0
    # Keep the hardware-reset escalation out of these scans.
    fsm.reset_cooldown_seconds = 100000.0
    reply = SimpleNamespace(
        message_type=SimpleNamespace(name='METHOD_RETURN'), body=[modems or {}])
    fsm.bus = SimpleNamespace(call=AsyncMock(return_value=reply))
    return fsm


class TestNoModemRestartCap(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.clock = _Clock()
        self.limit = None

        async def fake_sleep(seconds):
            self.clock.t += seconds
            if self.limit is not None and self.clock.t > self.limit:
                raise _StopScan

        for target, name, value in (
                (state_machine.time, 'monotonic', self.clock),
                (state_machine.asyncio, 'sleep', fake_sleep)):
            patcher = patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    async def _scan_rounds(self, fsm, rounds):
        """Run successive scans, as the manager does after each MM restart."""
        for _ in range(rounds):
            self.limit = self.clock.t + 600.0
            try:
                await fsm.scan_for_modem()
            except _StopScan:
                pass

    async def test_restart_cap_survives_rescans(self):
        fsm = _make_scan_fsm()

        async def restart(interface_number, reenumerate_timeout):
            # A real restart re-binds the bus, which ends this scan.
            fsm._bus_generation += 1
            return True

        restart_mock = AsyncMock(side_effect=restart)
        with patch.object(state_machine, 'restart_modemmanager_only', restart_mock):
            await self._scan_rounds(fsm, rounds=5)

        self.assertEqual(restart_mock.await_count, 2)

    async def test_matching_modem_clears_restart_count(self):
        fsm = _make_scan_fsm()
        fsm._mm_restart_attempts = 2
        proxy = SimpleNamespace(get_interface=lambda name: SimpleNamespace(
            call_get=AsyncMock(return_value=SimpleNamespace(value='modem0'))))
        fsm.bus.call.return_value.body = [
            {'/org/freedesktop/ModemManager1/Modem/0': {state_machine.MODEM_INTERFACE: {}}}]
        fsm.bus.introspect = AsyncMock(return_value=None)
        fsm.bus.get_proxy_object = lambda *args: proxy
        fsm.connection_manager = SimpleNamespace(set_proxy=lambda proxy: None)
        fsm.machine = SimpleNamespace(current_state=state_machine.ModemState.MODEM_FOUND.value)
        fsm._enable_signal_monitoring = AsyncMock()
        fsm._log_initial_modem_state = AsyncMock()
        fsm.on_modem_found = AsyncMock()

        await fsm.scan_for_modem()

        self.assertEqual(fsm._mm_restart_attempts, 0)
        fsm.on_modem_found.assert_awaited_once()

    async def _escalations_for_unmatched(self, failed_reason):
        """Hardware resets issued while MM exposes a FAILED modem without our UID."""
        path = '/org/freedesktop/ModemManager1/Modem/0'
        fsm = _make_scan_fsm({path: {state_machine.MODEM_INTERFACE: {
            'State': SimpleNamespace(value=-1),
            'StateFailedReason': SimpleNamespace(value=failed_reason)}}})
        fsm.reset_cooldown_seconds = 100.0
        fsm._is_reset_allowed = lambda: True
        fsm._record_reset = lambda: None
        device = SimpleNamespace(value='/sys/devices/platform/usb1/1-1')
        proxy = SimpleNamespace(get_interface=lambda name: SimpleNamespace(
            call_get=AsyncMock(return_value=device)))
        fsm.bus.introspect = AsyncMock(return_value=None)
        fsm.bus.get_proxy_object = lambda *args: proxy

        reset_mock = AsyncMock(return_value=False)
        with patch.object(state_machine, 'restart_modemmanager_only',
                          AsyncMock(return_value=False)), \
                patch.object(state_machine, 'modem_reset', reset_mock):
            await self._scan_rounds(fsm, rounds=1)
        return reset_mock.await_count

    async def test_unmatched_modem_without_sim_is_not_reset(self):
        self.assertEqual(await self._escalations_for_unmatched(2), 0)

    async def test_unmatched_modem_with_modem_fault_is_reset(self):
        self.assertGreater(await self._escalations_for_unmatched(4), 0)


class TestRestartRefreshesUdev(IsolatedAsyncioTestCase):
    async def test_udev_retriggered_before_modemmanager_start(self):
        commands = []

        async def fake_exec(*argv, **kwargs):
            commands.append(argv)
            return SimpleNamespace(
                returncode=0, communicate=AsyncMock(return_value=(b'', b'')))

        with patch.object(wwan_util.asyncio, 'create_subprocess_exec', fake_exec), \
                patch.object(wwan_util.asyncio, 'sleep', AsyncMock()), \
                patch.object(wwan_util, '_wait_for_modemmanager_reenumeration',
                             AsyncMock(return_value=True)):
            self.assertTrue(await wwan_util.restart_modemmanager_only(0))

        trigger = commands.index(
            ('udevadm', 'trigger', '--action=change', '--subsystem-match=usb'))
        start = commands.index(('sudo', 'systemctl', 'start', 'ModemManager'))
        self.assertLess(trigger, start)


class TestLinkGuard(IsolatedAsyncioTestCase):
    """A SIM-less unit lost its default route: the always-configured FRR
    default via wwanN became active whenever something raised the link."""

    def setUp(self):
        from tempfile import TemporaryDirectory
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.sysfs = Path(tmp.name)
        (self.sysfs/'wwan0').mkdir()
        for target, name, value in ((state_machine, 'SYSFS_NET', str(self.sysfs)),
                                    (state_machine.subprocess, 'run', Mock())):
            patcher = patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.run = state_machine.subprocess.run

    def fsm(self, link_up=True, owned=False, mode='always-on'):
        (self.sysfs/'wwan0'/'flags').write_text('0x1091\n' if link_up else '0x1090\n')
        fsm = ModemStateMachine.__new__(ModemStateMachine)
        fsm.interface_number = 0
        fsm.connection_mode = mode
        fsm._bearer_link_owned = owned
        return fsm

    def lowered(self):
        return [call.args[0] for call in self.run.call_args_list] == [
            ['ip', 'link', 'set', 'dev', 'wwan0', 'down']]

    def test_link_up_without_bearer_is_set_down(self):
        self.fsm()._enforce_link_guard('test')
        self.assertTrue(self.lowered())

    def test_link_owned_by_bearer_is_left_up(self):
        self.fsm(owned=True)._enforce_link_guard('test')
        self.run.assert_not_called()

    def test_dial_on_demand_keeps_link_for_redial(self):
        self.fsm(mode='dial-on-demand')._enforce_link_guard('test')
        self.run.assert_not_called()

    def test_link_already_down_is_left_alone(self):
        self.fsm(link_up=False)._enforce_link_guard('test')
        self.run.assert_not_called()

    def test_bearer_down_releases_and_lowers_link(self):
        fsm = self.fsm(owned=True)
        for name, value in (('bearer_disconnect_count', 0), ('registration_loss_count', 0),
                            ('reconnect_attempt_count', 0), ('_bearer_down_since', None)):
            setattr(fsm, name, value)
        fsm._emit_alert = Mock()
        fsm._record_bearer_down('bearer_disconnect')
        self.assertFalse(fsm._bearer_link_owned)
        self.assertTrue(self.lowered())

    async def test_fsm_does_not_raise_link_without_bearer(self):
        fsm = self.fsm(link_up=False)
        fsm.interface_management_enabled = True
        with patch.object(state_machine.asyncio, 'create_subprocess_exec', AsyncMock()) as spawn:
            await fsm._ensure_interface_up()
        spawn.assert_not_called()

    def test_netlink_link_event_is_parsed(self):
        import struct

        def newlink(name, flags):
            attr = struct.pack('=HH', 4 + len(name) + 1, 3) + name.encode() + b'\0'
            attr += b'\0' * (-len(attr) % 4)
            body = struct.pack('=BxHiII', 0, 0, 3, flags, 0) + attr
            return struct.pack('=IHHII', 16 + len(body), 16, 0, 0, 0) + body

        data = newlink('eth0', 0x1003) + newlink('wwan0', 0x1091)
        self.assertEqual(list(ModemStateMachine._link_events(data)), [('eth0', 0x1003), ('wwan0', 0x1091)])
