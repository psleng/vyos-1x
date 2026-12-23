#!/usr/bin/env python3
# Copyright (C) 2024-2026 Perle Systems Limited
# SPDX-License-Identifier: GPL-2.0-or-later
#
# This program is free software; you can redistribute it and/or modify
# it under the terms of the GNU General Public License version 2 or later as
# published by the Free Software Foundation.

"""Tests for lease-driven bearer reconciliation.

Covers the FSM reconciler (ModemStateMachine._reconcile_bearer_demand), the
lease-aware D-Bus disconnect_bearer(), and WLB's failover-lease selection.
The core invariant under test: with no leases, existing behaviour is unchanged.
"""

import sys
import types
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest import TestCase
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
from vyos.utils.wwan.bearer_lease import BearerLeaseRegistry
from vyos.utils.wwan.connection_manager import ConnectionManager
from vyos.utils.wwan.interfaces_wwan_config import InterfaceConfig
from vyos.utils.wwan.interfaces_wwan_state_machine import ModemEvent
from vyos.utils.wwan.interfaces_wwan_state_machine import ModemState
from vyos.utils.wwan.interfaces_wwan_state_machine import ModemStateMachine

IDLE = ModemState.REGISTERED_IDLE.value
CONNECTED = ModemState.CONNECTED.value


class _Clock:
    def __init__(self, t=1000.0):
        self.t = t

    def __call__(self):
        return self.t

    def advance(self, s):
        self.t += s


def _make_fsm(clock, mode='dial-on-demand', state=CONNECTED):
    """A ModemStateMachine with only the attributes the lease path touches."""
    fsm = ModemStateMachine.__new__(ModemStateMachine)
    fsm.interface_number = 0
    fsm.connection_mode = mode
    fsm.machine = SimpleNamespace(current_state=state)
    fsm.bearer_leases = BearerLeaseRegistry(clock=clock, max_ttl=None)
    fsm.bearer_requested = False
    fsm.user_disconnected = False
    fsm.connect_requested = False
    fsm._shutting_down = False
    fsm._admin_disabled = False
    fsm._airplane_mode_active = False
    fsm._airplane_mode_requested = False
    fsm._data_limit_hold = False
    fsm._lease_owns_bearer = False
    fsm._lease_idle_deadline = None
    fsm._lease_idle_grace = 5.0
    fsm._lease_sweep_interval = 1.0
    fsm._lease_sweep_task = None
    fsm._safe_create_task = Mock()
    fsm.transition = Mock()
    return fsm


class TestReconcileBearerDemand(TestCase):
    def setUp(self):
        self.clock = _Clock()
        patcher = patch.object(state_machine.time, 'monotonic', self.clock)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _tick(self, fsm, seconds=1.0):
        self.clock.advance(seconds)
        fsm._reconcile_bearer_demand()

    # ---- invariant: no leases => no behaviour change -----------------------

    def test_no_leases_never_idles_dial_on_demand_boot_bearer(self):
        # dial-on-demand connects at boot with bearer_requested False; the
        # reconciler must leave that bearer alone.
        fsm = _make_fsm(self.clock, state=CONNECTED)
        for _ in range(30):
            self._tick(fsm)
        fsm.transition.assert_not_called()
        self.assertFalse(fsm._lease_owns_bearer)

    def test_no_leases_never_connects_idle_bearer(self):
        fsm = _make_fsm(self.clock, state=IDLE)
        fsm.bearer_requested = True  # operator intent is the existing path's job
        for _ in range(5):
            self._tick(fsm)
        fsm.transition.assert_not_called()
        self.assertFalse(fsm.connect_requested)

    def test_always_on_ignores_leases(self):
        fsm = _make_fsm(self.clock, mode='always-on', state=IDLE)
        fsm.bearer_leases.acquire(0, 'failover', ttl=15)
        fsm._reconcile_bearer_demand()
        fsm.transition.assert_not_called()

    # ---- lease brings the bearer up ----------------------------------------

    def test_lease_connects_from_registered_idle(self):
        fsm = _make_fsm(self.clock, state=IDLE)
        fsm.user_disconnected = True
        fsm.bearer_leases.acquire(0, 'failover', ttl=15)
        fsm._reconcile_bearer_demand()
        fsm.transition.assert_called_once_with(ModemEvent.CONNECT)
        self.assertTrue(fsm._lease_owns_bearer)
        self.assertFalse(fsm.user_disconnected)

    def test_lease_queues_connect_from_failed(self):
        fsm = _make_fsm(self.clock, state=ModemState.FAILED.value)
        fsm.bearer_leases.acquire(0, 'failover', ttl=15)
        fsm._reconcile_bearer_demand()
        fsm.transition.assert_not_called()
        self.assertTrue(fsm.connect_requested)

    def test_transitional_state_defers(self):
        fsm = _make_fsm(self.clock, state=ModemState.CONNECTING.value)
        fsm.bearer_leases.acquire(0, 'failover', ttl=15)
        fsm._reconcile_bearer_demand()
        fsm.transition.assert_not_called()
        self.assertFalse(fsm.connect_requested)

    # ---- lease lapse idles only a bearer the lease owns --------------------

    def test_release_idles_owned_bearer_after_grace(self):
        fsm = _make_fsm(self.clock, state=IDLE)
        fsm.bearer_leases.acquire(0, 'failover', ttl=15)
        fsm._reconcile_bearer_demand()
        fsm.machine.current_state = CONNECTED
        fsm.transition.reset_mock()

        fsm.bearer_leases.release(0, 'failover')
        self._tick(fsm, 0)         # arms the grace deadline
        self._tick(fsm, 4)         # still inside the 5s grace
        fsm.transition.assert_not_called()
        self._tick(fsm, 2)         # grace elapsed
        fsm.transition.assert_called_once_with(ModemEvent.ENTER_IDLE)
        self.assertFalse(fsm._lease_owns_bearer)

    def test_expired_lease_idles_owned_bearer(self):
        fsm = _make_fsm(self.clock, state=IDLE)
        fsm.bearer_leases.acquire(0, 'failover', ttl=15)
        fsm._reconcile_bearer_demand()
        fsm.machine.current_state = CONNECTED
        fsm.transition.reset_mock()
        self._tick(fsm, 16)        # lease lapsed (crashed client); arm grace
        self._tick(fsm, 6)
        fsm.transition.assert_called_once_with(ModemEvent.ENTER_IDLE)

    def test_lease_adopts_already_connected_bearer(self):
        fsm = _make_fsm(self.clock, state=CONNECTED)
        fsm.bearer_leases.acquire(0, 'failover', ttl=15)
        fsm._reconcile_bearer_demand()
        fsm.transition.assert_not_called()
        self.assertTrue(fsm._lease_owns_bearer)
        fsm.bearer_leases.release(0, 'failover')
        self._tick(fsm, 0)
        self._tick(fsm, 6)
        fsm.transition.assert_called_once_with(ModemEvent.ENTER_IDLE)

    def test_new_lease_during_grace_cancels_teardown(self):
        fsm = _make_fsm(self.clock, state=CONNECTED)
        fsm._lease_owns_bearer = True
        self._tick(fsm, 0)         # arm grace
        fsm.bearer_leases.acquire(0, 'failover', ttl=15)
        self._tick(fsm, 10)
        fsm.transition.assert_not_called()
        self.assertIsNone(fsm._lease_idle_deadline)

    def test_operator_request_takes_over_on_release(self):
        fsm = _make_fsm(self.clock, state=CONNECTED)
        fsm._lease_owns_bearer = True
        fsm.bearer_requested = True
        self._tick(fsm, 0)
        self._tick(fsm, 10)
        fsm.transition.assert_not_called()
        self.assertFalse(fsm._lease_owns_bearer)

    def test_ownership_ends_when_bearer_already_down(self):
        fsm = _make_fsm(self.clock, state=IDLE)
        fsm._lease_owns_bearer = True
        self._tick(fsm)
        fsm.transition.assert_not_called()
        self.assertFalse(fsm._lease_owns_bearer)

    # ---- vetoes ------------------------------------------------------------

    def test_data_limit_hold_vetoes_lease(self):
        fsm = _make_fsm(self.clock, state=IDLE)
        fsm._data_limit_hold = True
        fsm.user_disconnected = True
        fsm.bearer_leases.acquire(0, 'failover', ttl=15)
        fsm._reconcile_bearer_demand()
        fsm.transition.assert_not_called()
        self.assertFalse(fsm.connect_requested)
        self.assertTrue(fsm.user_disconnected)

    def test_airplane_vetoes_lease(self):
        fsm = _make_fsm(self.clock, state=IDLE)
        fsm._airplane_mode_active = True
        fsm.bearer_leases.acquire(0, 'failover', ttl=15)
        fsm._reconcile_bearer_demand()
        fsm.transition.assert_not_called()

    def test_hold_lift_with_live_lease_connects(self):
        fsm = _make_fsm(self.clock, state=IDLE)
        fsm._data_limit_hold = True
        fsm.bearer_leases.acquire(0, 'failover', ttl=15)
        fsm._reconcile_bearer_demand()
        fsm._data_limit_hold = False
        self._tick(fsm)
        fsm.transition.assert_called_once_with(ModemEvent.CONNECT)

    # ---- sweeper lifecycle -------------------------------------------------

    def test_acquire_starts_sweeper(self):
        fsm = _make_fsm(self.clock, state=IDLE)
        fsm.bearer_lease_acquire('failover', ttl=15, reason='t')
        fsm._safe_create_task.assert_called_once()
        fsm._safe_create_task.call_args.args[0].close()  # silence never-awaited


class TestLeaseSweepLoop(IsolatedAsyncioTestCase):
    async def test_loop_exits_with_no_lease_and_no_ownership(self):
        clock = _Clock()
        fsm = _make_fsm(clock, state=CONNECTED)
        await fsm._lease_sweep_loop()  # must return, not spin forever
        fsm.transition.assert_not_called()


class TestLeaseIdleStaysDown(IsolatedAsyncioTestCase):
    """A lease-lapse idle must not be redialled by the resting-state watchdog
    (dial-on-demand's resting policy is "desired UP")."""

    async def test_watchdog_does_not_redial_after_lease_expiry(self):
        clock = _Clock()
        fsm = _make_fsm(clock, mode='dial-on-demand', state=IDLE)
        fsm._read_mm_state_bounded = AsyncMock(return_value=8)  # REGISTERED
        fsm._resting_divergence_count = 0
        with patch.object(state_machine.time, 'monotonic', clock):
            fsm.bearer_leases.acquire(0, 'dod-traffic', ttl=15)
            fsm._reconcile_bearer_demand()
            fsm.machine.current_state = CONNECTED
            clock.advance(16)      # lease lapsed; arm grace
            fsm._reconcile_bearer_demand()
            clock.advance(6)       # grace elapsed -> idle
            fsm._reconcile_bearer_demand()
        self.assertEqual(fsm.transition.call_args.args[0], ModemEvent.ENTER_IDLE)

        fsm.machine.current_state = IDLE
        fsm.transition.reset_mock()
        await fsm._reconcile_resting_state(IDLE)
        fsm.transition.assert_not_called()


class TestLeaseAwareDisconnectBearer(IsolatedAsyncioTestCase):
    def _iface(self, fsm):
        return SimpleNamespace(fsm=fsm, interface_number=0,
                               _save_runtime_state=Mock())

    async def test_no_lease_behaves_as_before(self):
        fsm = _make_fsm(_Clock(), state=CONNECTED)
        fsm.bearer_requested = True
        result = await InterfaceConfig.disconnect_bearer.__wrapped__(self._iface(fsm))
        self.assertEqual(result, 'accepted')
        self.assertTrue(fsm.user_disconnected)
        self.assertFalse(fsm.bearer_requested)
        fsm.transition.assert_called_once_with(ModemEvent.ENTER_IDLE)

    async def test_live_lease_suppresses_teardown(self):
        fsm = _make_fsm(_Clock(), state=CONNECTED)
        fsm.bearer_requested = True
        fsm.bearer_leases.acquire(0, 'failover', ttl=15)
        await InterfaceConfig.disconnect_bearer.__wrapped__(self._iface(fsm))
        self.assertFalse(fsm.user_disconnected)
        self.assertFalse(fsm.bearer_requested)
        fsm.transition.assert_not_called()


class TestOndemandIdleTeardown(IsolatedAsyncioTestCase):
    """The on-demand idle teardown returns the Linux interface to its
    mode-correct baseline: connect-on-demand goes link DOWN with no address,
    dial-on-demand keeps the link UP (interface untouched)."""

    def _fsm(self, mode):
        fsm = _make_fsm(_Clock(), mode=mode, state=CONNECTED)
        fsm._disconnect_bearer = AsyncMock(return_value=True)
        fsm._clear_interface_addresses = AsyncMock()
        fsm._set_interface_down = AsyncMock()
        return fsm

    async def test_connect_on_demand_flushes_and_downs_link(self):
        fsm = self._fsm('connect-on-demand')
        result = await ModemStateMachine._ondemand_idle_teardown(fsm)
        self.assertTrue(result)
        fsm._disconnect_bearer.assert_awaited_once()
        fsm._clear_interface_addresses.assert_awaited_once_with('wwan0')
        fsm._set_interface_down.assert_awaited_once()

    async def test_dial_on_demand_leaves_link_untouched(self):
        fsm = self._fsm('dial-on-demand')
        result = await ModemStateMachine._ondemand_idle_teardown(fsm)
        self.assertTrue(result)
        fsm._disconnect_bearer.assert_awaited_once()
        fsm._clear_interface_addresses.assert_not_awaited()
        fsm._set_interface_down.assert_not_awaited()

    async def test_propagates_failed_disconnect_result(self):
        fsm = self._fsm('connect-on-demand')
        fsm._disconnect_bearer = AsyncMock(return_value=False)
        result = await ModemStateMachine._ondemand_idle_teardown(fsm)
        self.assertFalse(result)


class TestBearerPathValidation(TestCase):
    def test_valid_bearer_path(self):
        self.assertTrue(state_machine.is_valid_bearer_path(
            '/org/freedesktop/ModemManager1/Bearer/3'))

    def test_invalid_bearer_paths(self):
        for bad in (None, '', 'None', '/', 3, 3.0, [],
                    '/org/freedesktop/ModemManager1/Modem/0'):
            self.assertFalse(state_machine.is_valid_bearer_path(bad),
                             msg=f'{bad!r} should be invalid')


class TestNoConcurrentApnCascade(TestCase):
    """A failed attempt takes MM CONNECTING -> REGISTERED; while that attempt
    (or the failed-state retry running it) is in flight, the event must not
    start a second cascade or leave FAILED (which cancels the retry)."""

    def _fsm(self, fsm_state, depth=0, retry_started=0.0):
        fsm = ModemStateMachine.__new__(ModemStateMachine)
        fsm.interface_number = 0
        fsm.machine = SimpleNamespace(current_state=fsm_state)
        fsm._admin_disabled = False
        fsm._sim_switch_in_progress = False
        fsm.initial_configuration_in_progress = False
        fsm.connection_mode = 'always-on'
        fsm.user_disconnected = False
        fsm._apn_cascade_depth = depth
        fsm._failed_retry_operation_started_at = retry_started
        fsm._ensure_network_time_started = Mock()
        fsm.transition = Mock()
        fsm._safe_create_task = Mock(side_effect=lambda coro, **_kw: coro.close())
        return fsm

    def test_failed_retry_in_flight_is_left_alone(self):
        fsm = self._fsm(ModemState.FAILED.value, retry_started=100.0)
        fsm.handle_modem_event(8, None)
        fsm.transition.assert_not_called()
        fsm._safe_create_task.assert_not_called()

    def test_cascade_in_flight_is_left_alone(self):
        fsm = self._fsm(ModemState.CONNECTING.value, depth=1)
        fsm.handle_modem_event(8, None)
        fsm._safe_create_task.assert_not_called()

    def test_stale_failed_state_still_restarts_when_idle(self):
        fsm = self._fsm(ModemState.FAILED.value)
        fsm.handle_modem_event(8, None)
        fsm._safe_create_task.assert_called_once()

    def test_service_option_not_subscribed_tries_next_apn(self):
        classify = ConnectionManager._classify_connect_failure
        self.assertEqual(classify(Exception(
            'Requested service option not subscribed')), 'apn_rejected')
        self.assertEqual(classify(Exception(
            'Service option not supported')), 'apn_rejected')
        self.assertEqual(classify(Exception(
            'Roaming not allowed')), 'connection_failed')


class TestPassthroughOwnProbes(IsolatedAsyncioTestCase):
    """With ip-passthrough the replies to the router's own pings are routed
    to the LAN device, so the pings say nothing about the bearer."""

    def _fsm(self, passthrough_active):
        fsm = ModemStateMachine.__new__(ModemStateMachine)
        fsm.interface_number = 0
        fsm.connection_mode = 'always-on'
        fsm.bearer_path = '/org/freedesktop/ModemManager1/Bearer/1'
        fsm._passthrough = SimpleNamespace(
            cfg=SimpleNamespace(is_active=lambda: passthrough_active))
        fsm._test_connectivity = AsyncMock()
        return fsm

    async def test_signal_failover_cross_check_is_inconclusive(self):
        fsm = self._fsm(passthrough_active=True)
        self.assertTrue(await fsm._quick_connectivity_ok())
        fsm._test_connectivity.assert_not_awaited()

    def test_probes_usable_without_passthrough(self):
        self.assertFalse(self._fsm(passthrough_active=False)._own_probes_unreachable())


class TestConnectivityEvaluation(TestCase):
    """An untested family must not count as working."""

    def _eval(self, v4, v6, test_ipv6=False, require_both=False):
        fsm = ModemStateMachine.__new__(ModemStateMachine)
        fsm.interface_number = 0
        results = {
            'ipv4': {'tested': True, 'success': v4, 'details': ['8.8.8.8']},
            'ipv6': {'tested': test_ipv6, 'success': v6,
                     'details': ['2001:4860:4860::8888'] if test_ipv6 else []},
        }
        return fsm._evaluate_connectivity_results(results, require_both, True, test_ipv6)

    def test_default_ipv4_only_failure_is_detected(self):
        self.assertFalse(self._eval(v4=False, v6=False))
        self.assertTrue(self._eval(v4=True, v6=False))

    def test_either_family_or_both(self):
        self.assertTrue(self._eval(v4=False, v6=True, test_ipv6=True))
        self.assertFalse(self._eval(v4=False, v6=True, test_ipv6=True,
                                    require_both=True))
