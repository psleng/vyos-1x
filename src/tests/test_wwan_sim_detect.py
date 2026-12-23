# Copyright VyOS maintainers and contributors <maintainers@vyos.io>
#
# This program is free software; you can redistribute it and/or modify
# it under the terms of the GNU General Public License version 2 or later as
# published by the Free Software Foundation.

import os
import sys
import threading
import types
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import AsyncMock, Mock, patch

# Optional on developer workstations, but imported by vyos package startup.
try:
    __import__('cracklib')
except ModuleNotFoundError:
    cracklib = types.ModuleType('cracklib')
    cracklib.VeryFascistCheck = lambda value: value
    sys.modules['cracklib'] = cracklib

from vyos.hardware.base import Board, Pin
from vyos.hardware import api as hardware_api
from vyos.utils.wwan import interfaces_wwan_state_machine as state_machine
from vyos.utils.wwan.interfaces_wwan_state_machine import ModemState
from vyos.utils.wwan.interfaces_wwan_state_machine import ModemStateMachine
from vyos.utils.wwan.sim_controller import GpioMuxSimController


class _FakeEdge:
    def __init__(self, event_type, line_offset=52):
        self.event_type = event_type
        self.line_offset = line_offset
        self.timestamp_ns = 1


class _FakeRequest:
    def __init__(self, initial_value, edge_namespace):
        self.fd, self._write_fd = os.pipe()
        self._value = initial_value
        self._edge_namespace = edge_namespace
        self._events = []
        self._get_count = 0
        self.final_sampled = threading.Event()
        self._released = False

    def get_value(self, _line):
        self._get_count += 1
        if self._get_count > 1:
            self.final_sampled.set()
        return self._value

    def read_edge_events(self):
        os.read(self.fd, 4096)
        events, self._events = self._events, []
        return events

    def emit(self, event_type, final_value):
        self._value = final_value
        self._events.append(_FakeEdge(event_type))
        os.write(self._write_fd, b'x')

    def release(self):
        if self._released:
            return
        self._released = True
        os.close(self.fd)
        os.close(self._write_fd)


class _FakeGpiod:
    class _Value:
        ACTIVE = 1
        INACTIVE = 0

    class _Direction:
        INPUT = 'input'

    class _Edge:
        BOTH = 'both'

    class _Bias:
        PULL_UP = 'pull-up'
        PULL_DOWN = 'pull-down'
        AS_IS = 'as-is'

    class _EdgeType:
        RISING_EDGE = 'rising'
        FALLING_EDGE = 'falling'

    def __init__(self, initial_value):
        self.line = SimpleNamespace(
            Value=self._Value,
            Direction=self._Direction,
            Edge=self._Edge,
            Bias=self._Bias,
        )
        self.EdgeEvent = SimpleNamespace(Type=self._EdgeType)
        self.initial_value = initial_value
        self.request = None
        self.created = threading.Event()

    @staticmethod
    def LineSettings(**kwargs):
        return kwargs

    def request_lines(self, _path, *, consumer, config):
        del consumer, config
        self.request = _FakeRequest(self.initial_value, self.EdgeEvent)
        self.created.set()
        return self.request


class _WatchBoard(Board):
    NAME = 'test-watch-board'
    PINS = {
        'SIM1_DETECT': Pin(
            bank=0, line=52, dir='in', bias='pull-up', group='cell'
        ),
    }
    fake_gpiod = None

    @classmethod
    def _gpiod(cls):
        return cls.fake_gpiod

    def _resolve_bank(self, _bank):
        return '/dev/fake-gpiochip'


class TestGPIOWatchFinalSampling(TestCase):
    def _run_watch(
        self,
        *,
        request_initial,
        caller_initial,
        edge_type=None,
        final_value=None,
    ):
        fake = _FakeGpiod(request_initial)
        _WatchBoard.fake_gpiod = fake
        board = _WatchBoard()
        stop_read, stop_write = os.pipe()
        observed = []
        observed_event = threading.Event()
        finished = threading.Event()

        def _collect():
            try:
                for event in board.watch_pins(
                    ['SIM1_DETECT'],
                    stop_fd=stop_read,
                    settle_ms=0,
                    initial_levels={'SIM1_DETECT': caller_initial},
                ):
                    observed.append(event)
                    observed_event.set()
            finally:
                finished.set()

        thread = threading.Thread(target=_collect, daemon=True)
        thread.start()
        self.assertTrue(fake.created.wait(1), 'GPIO request was not created')

        if edge_type is not None:
            fake.request.emit(edge_type, final_value)

        self.assertTrue(
            fake.request.final_sampled.wait(1),
            'watcher did not perform its final GPIO sample',
        )
        os.write(stop_write, b'x')
        self.assertTrue(finished.wait(1), 'GPIO watcher did not stop')
        thread.join(timeout=1)
        os.close(stop_read)
        os.close(stop_write)
        return observed, observed_event.is_set()

    def test_stale_falling_edge_is_suppressed_by_final_sample(self):
        observed, emitted = self._run_watch(
            request_initial=1,
            caller_initial=1,
            edge_type=_FakeGpiod._EdgeType.FALLING_EDGE,
            # The physical line recovered, but its rising edge was lost.
            final_value=1,
        )
        self.assertFalse(emitted)
        self.assertEqual(observed, [])

    def test_sustained_falling_edge_emits_absent_level(self):
        observed, emitted = self._run_watch(
            request_initial=1,
            caller_initial=1,
            edge_type=_FakeGpiod._EdgeType.FALLING_EDGE,
            final_value=0,
        )
        self.assertTrue(emitted)
        self.assertEqual([(name, level) for name, level, _ in observed], [
            ('SIM1_DETECT', 0),
        ])

    def test_initial_sample_watch_gap_is_reconciled(self):
        observed, emitted = self._run_watch(
            # Caller sampled present, but the line changed before the watcher
            # acquired its long-lived request.  No edge injection is needed.
            request_initial=0,
            caller_initial=1,
        )
        self.assertTrue(emitted)
        self.assertEqual([(name, level) for name, level, _ in observed], [
            ('SIM1_DETECT', 0),
        ])

    def test_periodic_sample_recovers_a_missed_edge(self):
        fake = _FakeGpiod(0)
        _WatchBoard.fake_gpiod = fake
        board = _WatchBoard()
        stop_read, stop_write = os.pipe()
        observed = []
        observed_event = threading.Event()

        def _collect():
            for event in board.watch_pins(
                ['SIM1_DETECT'],
                stop_fd=stop_read,
                settle_ms=0,
                initial_levels={'SIM1_DETECT': 0},
                verify_interval_ms=10,
            ):
                observed.append(event)
                observed_event.set()

        thread = threading.Thread(target=_collect, daemon=True)
        thread.start()
        self.assertTrue(fake.created.wait(1))
        # Physical line changed high, but no rising edge was delivered.
        fake.request._value = 1
        self.assertTrue(observed_event.wait(1))
        os.write(stop_write, b'x')
        thread.join(timeout=1)
        os.close(stop_read)
        os.close(stop_write)

        self.assertEqual([(name, level) for name, level, _ in observed], [
            ('SIM1_DETECT', 1),
        ])


class TestGpioMuxControllerWatch(TestCase):
    def test_watch_handoff_and_duplicate_state_suppression(self):
        class _Hardware:
            initial_levels = None

            @staticmethod
            def sim_detect_pins(_modem):
                return ['MODEM0_SIM_DETECT_0']

            @classmethod
            def watch_sim_detect(cls, _modem, **kwargs):
                cls.initial_levels = kwargs['initial_levels']
                yield 'MODEM0_SIM_DETECT_0', 'INSERTED', 1
                yield 'MODEM0_SIM_DETECT_0', 'INSERTED', 2

        fsm = SimpleNamespace(interface_number=0, _on_sim_detect_event=Mock())
        controller = GpioMuxSimController(fsm, 'MODEM0', _Hardware)
        controller._present[1] = False
        controller._known_slots.add(1)
        controller._loop = SimpleNamespace(
            call_soon_threadsafe=lambda callback, *args: callback(*args)
        )

        controller._watch_run()

        self.assertEqual(_Hardware.initial_levels, {
            'MODEM0_SIM_DETECT_0': 0,
        })
        self.assertTrue(controller._present[1])
        fsm._on_sim_detect_event.assert_called_once_with(1, True)

    def test_watch_sim_detect_uses_logical_active_low_level(self):
        board = SimpleNamespace(
            PINS={
                'SIM1_DETECT_N': Pin(
                    bank=0, line=1, dir='in', active_low=True
                ),
            },
            sim_detect_pins=Mock(return_value=['SIM1_DETECT_N']),
            watch_pins=Mock(return_value=iter([
                # Board.watch_pins already applies active_low through
                # libgpiod, so logical 1 means asserted/present.
                ('SIM1_DETECT_N', 1, 123),
            ])),
        )

        with patch.object(hardware_api, '_b', board):
            events = list(hardware_api.watch_sim_detect('MODEM0'))

        self.assertEqual(events, [
            ('SIM1_DETECT_N', 'INSERTED', 123),
        ])


class TestSimInsertionAlerts(IsolatedAsyncioTestCase):
    def make_fsm(self):
        fsm = SimpleNamespace(
            _sim_removed_slots=set(),
            _active_slot_for_alert=lambda slot: slot or 1,
            _emit_alert=Mock(),
            _read_slot_iccid=AsyncMock(return_value='12345'),
            interface_number=0,
        )
        fsm._emit_sim_inserted_alert = lambda *args, **kwargs: (
            ModemStateMachine._emit_sim_inserted_alert(fsm, *args, **kwargs))
        return fsm

    async def test_boot_presence_does_not_emit_insertion(self):
        fsm = self.make_fsm()
        await ModemStateMachine._emit_sim_inserted(fsm, 1)
        fsm._emit_alert.assert_not_called()
        fsm._read_slot_iccid.assert_not_awaited()


class TestActiveSimRemovalPolicy(IsolatedAsyncioTestCase):
    async def test_one_removal_edge_only_arms_confirmation(self):
        fsm = SimpleNamespace(
            sim_controller=SimpleNamespace(is_gpio_mux=True),
            _admin_disabled=False,
            current_active_sim=1,
            config={'primary_sim_slot': 1},
            interface_number=0,
            _active_sim_removal_grace_seconds=2,
            _arm_active_sim_removal_watchdog=Mock(),
            _safe_create_task=Mock(),
        )

        ModemStateMachine._on_sim_detect_event(fsm, 1, False)

        fsm._arm_active_sim_removal_watchdog.assert_called_once_with(1)
        fsm._safe_create_task.assert_not_called()

    async def test_removal_is_ignored_while_admin_disabled(self):
        fsm = SimpleNamespace(
            sim_controller=SimpleNamespace(is_gpio_mux=True),
            _admin_disabled=True,
            current_active_sim=1,
            config={'primary_sim_slot': 1},
            interface_number=0,
            _arm_active_sim_removal_watchdog=Mock(),
            _safe_create_task=Mock(),
        )

        ModemStateMachine._on_sim_detect_event(fsm, 1, False)

        fsm._arm_active_sim_removal_watchdog.assert_not_called()
        fsm._safe_create_task.assert_not_called()

    async def test_active_slot_return_cancels_confirmation(self):
        async def _handle_insertion(_slot):
            return None

        scheduled = []

        def _schedule(coro, *, name):
            scheduled.append(name)
            coro.close()

        fsm = SimpleNamespace(
            sim_controller=SimpleNamespace(is_gpio_mux=True),
            _admin_disabled=False,
            current_active_sim=1,
            config={'primary_sim_slot': 1},
            interface_number=0,
            _active_sim_removal_watchdog_slot=1,
            _cancel_active_sim_removal_watchdog=Mock(),
            _safe_create_task=_schedule,
            _handle_sim_detect_insertion=_handle_insertion,
        )

        ModemStateMachine._on_sim_detect_event(fsm, 1, True)

        fsm._cancel_active_sim_removal_watchdog.assert_called_once_with()
        self.assertEqual(scheduled, ['sim_detect_insertion'])

    async def test_alternate_slot_insertion_keeps_confirmation_armed(self):
        async def _handle_insertion(_slot):
            return None

        def _schedule(coro, *, name):
            del name
            coro.close()

        fsm = SimpleNamespace(
            sim_controller=SimpleNamespace(is_gpio_mux=True),
            _admin_disabled=False,
            current_active_sim=1,
            config={'primary_sim_slot': 1},
            interface_number=0,
            _active_sim_removal_watchdog_slot=1,
            _cancel_active_sim_removal_watchdog=Mock(),
            _safe_create_task=_schedule,
            _handle_sim_detect_insertion=_handle_insertion,
        )

        ModemStateMachine._on_sim_detect_event(fsm, 2, True)

        fsm._cancel_active_sim_removal_watchdog.assert_not_called()

    async def test_transient_absence_does_not_fail_over(self):
        fsm = SimpleNamespace(
            interface_number=0,
            _active_sim_removal_grace_seconds=2,
            _active_sim_removal_watchdog_task=None,
            _active_sim_removal_watchdog_slot=1,
            _sim_switch_in_progress=False,
            _sim_failover_in_progress=False,
            current_active_sim=1,
            config={'primary_sim_slot': 1},
            sim_controller=SimpleNamespace(is_present=AsyncMock(return_value=True)),
            machine=SimpleNamespace(current_state=ModemState.CONNECTED.value),
            _cancel_failed_retry=Mock(),
            _handle_sim_missing_failover=AsyncMock(),
        )

        with patch.object(state_machine.asyncio, 'sleep', new=AsyncMock()):
            await ModemStateMachine._active_sim_removal_failover_watchdog(
                fsm, 1
            )

        fsm._cancel_failed_retry.assert_not_called()
        fsm._handle_sim_missing_failover.assert_not_awaited()

    async def test_sustained_absence_fails_over_even_if_modem_is_connected(self):
        fsm = SimpleNamespace(
            interface_number=0,
            _active_sim_removal_grace_seconds=2,
            _active_sim_removal_watchdog_task=None,
            _active_sim_removal_watchdog_slot=1,
            _sim_switch_in_progress=False,
            _sim_failover_in_progress=False,
            current_active_sim=1,
            config={'primary_sim_slot': 1},
            sim_controller=SimpleNamespace(is_present=AsyncMock(return_value=False)),
            machine=SimpleNamespace(current_state=ModemState.CONNECTED.value),
            _emit_sim_removed_alert=Mock(),
            _cancel_failed_retry=Mock(),
            _handle_sim_missing_failover=AsyncMock(),
        )

        with patch.object(state_machine.asyncio, 'sleep', new=AsyncMock()):
            await ModemStateMachine._active_sim_removal_failover_watchdog(
                fsm, 1
            )

        fsm._cancel_failed_retry.assert_called_once_with()
        fsm._handle_sim_missing_failover.assert_awaited_once_with()

    async def test_old_confirmation_does_not_clear_replacement_task(self):
        replacement = SimpleNamespace(done=lambda: False)
        fsm = SimpleNamespace(
            interface_number=0,
            _active_sim_removal_grace_seconds=2,
            _active_sim_removal_watchdog_task=replacement,
            _active_sim_removal_watchdog_slot=2,
            _sim_switch_in_progress=True,
            _sim_failover_in_progress=False,
            current_active_sim=1,
            config={'primary_sim_slot': 1},
        )

        with patch.object(state_machine.asyncio, 'sleep', new=AsyncMock()):
            await ModemStateMachine._active_sim_removal_failover_watchdog(
                fsm, 1
            )

        self.assertIs(fsm._active_sim_removal_watchdog_task, replacement)
        self.assertEqual(fsm._active_sim_removal_watchdog_slot, 2)


class TestModemManagerActiveSlotPresence(TestCase):
    """Active-slot SIM presence on boards without SIM_DETECT lines."""

    present = staticmethod(ModemStateMachine._mm_active_slot_present)

    def test_no_sim_at_boot_is_absent(self):
        # ModemManager: FAILED / sim-missing, no SIM object, empty slot
        self.assertFalse(self.present(False, 2, {'present': False}))
        self.assertFalse(self.present(False, 2, {}))

    def test_no_evidence_is_absent(self):
        # Modem not found yet, or a single-slot modem without SimSlots
        self.assertFalse(self.present(False, 0, {}))

    def test_live_identity_is_present_even_if_mm_reports_missing(self):
        # Telit LE910C4 SIMDET quirk: sim-missing while the card is readable
        self.assertTrue(self.present(True, 2, {'present': False}))

    def test_sim_error_means_a_card_is_inserted(self):
        self.assertTrue(self.present(False, 3, {}))

    def test_falls_back_to_sim_slots(self):
        self.assertTrue(self.present(False, 0, {'present': True}))
        self.assertFalse(self.present(False, 0, {'present': False}))


class TestSimHomeMccMnc(IsolatedAsyncioTestCase):
    """APN lookup must key on the SIM's home MCC/MNC, not a 6-digit IMSI slice."""

    TELSTRA_IMSI = '505012345678901'

    def _make_fsm(self, sim_props):
        async def sim_call_get(_iface, prop):
            if prop not in sim_props:
                raise RuntimeError(f'no {prop}')
            return SimpleNamespace(value=sim_props[prop])

        sim_iface = Mock(call_get=AsyncMock(side_effect=sim_call_get))
        modem_iface = Mock(call_get=AsyncMock(
            return_value=SimpleNamespace(value='/org/freedesktop/ModemManager1/SIM/0')))

        fsm = ModemStateMachine.__new__(ModemStateMachine)
        fsm.interface_number = 0
        fsm.proxy = Mock(get_interface=Mock(return_value=modem_iface))
        fsm.bus = Mock(
            introspect=AsyncMock(return_value=None),
            get_proxy_object=Mock(return_value=Mock(
                get_interface=Mock(return_value=sim_iface))),
        )
        return fsm

    async def test_uses_modemmanager_operator_identifier(self):
        fsm = self._make_fsm({
            'Imsi': self.TELSTRA_IMSI, 'OperatorName': 'Telstra',
            'SimIdentifier': '8961', 'OperatorIdentifier': '50501',
        })
        info = await fsm._get_sim_information()
        self.assertEqual(info['mcc_mnc'], '50501')
        self.assertEqual(info['plmn'], '50501')
        self.assertEqual(info['mnc'], '01')

    async def test_imsi_fallback_respects_two_digit_mnc(self):
        fsm = self._make_fsm({
            'Imsi': self.TELSTRA_IMSI, 'OperatorName': 'Telstra',
            'SimIdentifier': '8961',
        })
        info = await fsm._get_sim_information()
        self.assertEqual(info['mcc_mnc'], '50501')

    async def test_imsi_fallback_keeps_three_digit_mnc(self):
        fsm = self._make_fsm({
            'Imsi': '310260123456789', 'OperatorName': 'T-Mobile',
            'SimIdentifier': '8901', 'OperatorIdentifier': '',
        })
        info = await fsm._get_sim_information()
        self.assertEqual(info['mcc_mnc'], '310260')


class TestRoamingNetworkName(IsolatedAsyncioTestCase):
    """While roaming, MM reports the SIM's SPN; the visited name comes from QMI."""

    MODEM_PROPS = {'Ports': [('cdc-wdm0', 6)]}
    SERVING_SYSTEM = (
        "[/dev/cdc-wdm0] Successfully got serving system:\n"
        "\tRoaming status: 'on'\n"
        "\tCurrent PLMN:\n"
        "\t\tMCC: '302'\n"
        "\t\tMNC: '220'\n"
        "\t\tDescription: 'TELUS'\n"
    )
    OPERATOR_NAME = (
        "[/dev/cdc-wdm0] Successfully got operator name data\n"
        "Service Provider Name\n"
        "\tName             : 'Telstra'\n"
        "NITZ information:\n"
        "\tLong Name:  'Rogers'\n"
        "\tShort Name: 'Rogers'\n"
    )

    def _fsm(self):
        fsm = ModemStateMachine.__new__(ModemStateMachine)
        fsm.interface_number = 0
        fsm._serving_network_cache = ('', '')
        return fsm

    def _qmicli(self, outputs):
        calls = []

        async def fake_exec(*args, **_kwargs):
            calls.append(args[-1])
            return SimpleNamespace(
                returncode=0,
                communicate=AsyncMock(return_value=(outputs[args[-1]].encode(), b'')))
        return calls, patch.object(state_machine.asyncio, 'create_subprocess_exec',
                                   side_effect=fake_exec)

    async def test_reads_visited_network_and_caches_per_operator_code(self):
        fsm = self._fsm()
        calls, exec_patch = self._qmicli({'--nas-get-serving-system': self.SERVING_SYSTEM})
        with patch.object(state_machine.shutil, 'which', return_value='/usr/bin/qmicli'), exec_patch:
            self.assertEqual(
                await fsm._qmi_get_serving_network_name(self.MODEM_PROPS, '302220'), 'TELUS')
            self.assertEqual(
                await fsm._qmi_get_serving_network_name(self.MODEM_PROPS, '302220'), 'TELUS')
        self.assertEqual(calls, ['--nas-get-serving-system'])

    async def test_plmn_mismatch_falls_back_to_nitz_name(self):
        fsm = self._fsm()
        _calls, exec_patch = self._qmicli({
            '--nas-get-serving-system': self.SERVING_SYSTEM,
            '--nas-get-operator-name': self.OPERATOR_NAME,
        })
        with patch.object(state_machine.shutil, 'which', return_value='/usr/bin/qmicli'), exec_patch:
            self.assertEqual(
                await fsm._qmi_get_serving_network_name(self.MODEM_PROPS, '302720'), 'Rogers')


class TestSimScopedStateOnSlotChange(TestCase):
    """Per-SIM state must not carry over to the other SIM after a slot change."""

    def _fsm(self, slot=1):
        fsm = ModemStateMachine.__new__(ModemStateMachine)
        fsm.interface_number = 0
        fsm.sim_slot_info_cache = {}
        fsm._clear_persisted_apn = Mock()
        fsm.current_active_sim = slot
        fsm.connected_apn = {'name': 'telstra.internet'}
        fsm.requested_apn = 'telstra.internet'
        fsm.negotiated_apn = 'telstra.internet'
        return fsm

    def test_switch_clears_apns(self):
        fsm = self._fsm()
        fsm.current_active_sim = 2
        self.assertIsNone(fsm.connected_apn)
        self.assertEqual((fsm.requested_apn, fsm.negotiated_apn), ('', ''))
        fsm._clear_persisted_apn.assert_called_once()

    def test_first_slot_assignment_and_same_slot_keep_apns(self):
        fsm = ModemStateMachine.__new__(ModemStateMachine)
        fsm._clear_persisted_apn = Mock()
        fsm.current_active_sim = None
        fsm.connected_apn = {'name': 'restored'}
        fsm.current_active_sim = 1
        fsm.current_active_sim = 1
        self.assertEqual(fsm.connected_apn, {'name': 'restored'})
        fsm._clear_persisted_apn.assert_not_called()

    def test_transient_none_does_not_hide_a_change(self):
        fsm = self._fsm()
        fsm.current_active_sim = None
        fsm.current_active_sim = 2
        self.assertIsNone(fsm.connected_apn)

    def test_pin_unlock_state_is_per_slot(self):
        fsm = self._fsm()
        fsm._pin_unlock_attempted = True
        fsm._pin_unlock_failed = True
        fsm._pin_retries_remaining = 2

        fsm.current_active_sim = 2
        self.assertFalse(fsm._pin_unlock_attempted)
        self.assertFalse(fsm._pin_unlock_failed)
        self.assertEqual(fsm._pin_retries_remaining, -1)

        fsm._puk_unlock_attempted = True
        fsm.current_active_sim = 1
        self.assertTrue(fsm._pin_unlock_attempted)
        self.assertTrue(fsm._pin_unlock_failed)
        self.assertFalse(fsm._puk_unlock_attempted)
        self.assertEqual(fsm._pin_retries_remaining, -1)

        fsm.current_active_sim = 2
        self.assertTrue(fsm._puk_unlock_attempted)
        self.assertFalse(fsm._pin_unlock_attempted)

    def test_cached_identity_only_for_its_slot(self):
        fsm = self._fsm()
        fsm.last_known_sim_info = {'imsi': '505012009219713'}
        self.assertEqual(fsm._cached_sim_identity(), {'imsi': '505012009219713'})
        fsm.current_active_sim = 2
        self.assertEqual(fsm._cached_sim_identity(), {})
        fsm.current_active_sim = 1
        self.assertEqual(fsm._cached_sim_identity(), {'imsi': '505012009219713'})

    def test_live_identity_replaces_cached_as_a_whole(self):
        status = {'sim_imsi': 'old', 'sim_iccid': 'old', 'sim_operator': 'Telstra',
                  'sim_mcc_mnc': '50501'}
        live = {'imsi': '302720123', 'sim_identifier': '8930', 'operator_name': '',
                'mcc_mnc': ''}
        self.assertTrue(ModemStateMachine._apply_live_sim_identity(status, live))
        self.assertEqual(status, {'sim_imsi': '302720123', 'sim_iccid': '8930',
                                  'sim_operator': '', 'sim_mcc_mnc': ''})

    def test_live_read_without_identity_keeps_cached(self):
        status = {'sim_imsi': 'cached', 'sim_iccid': 'cached', 'sim_operator': 'Telstra',
                  'sim_mcc_mnc': '50501'}
        before = dict(status)
        self.assertFalse(
            ModemStateMachine._apply_live_sim_identity(status, {'operator_name': 'Rogers'}))
        self.assertEqual(status, before)

    def test_slot_cache_dropped_for_a_different_card(self):
        fsm = self._fsm()
        old = {'iccid': 'A', 'operator': 'Telstra'}
        fsm.sim_slot_info_cache[2] = dict(old)
        self.assertEqual(fsm._slot_cache_for_probe(2, dict(old), {'iccid': 'A'}), old)
        self.assertEqual(fsm._slot_cache_for_probe(2, dict(old), {}), old)
        self.assertEqual(fsm._slot_cache_for_probe(2, dict(old), {'iccid': 'B'}), {})
        self.assertNotIn(2, fsm.sim_slot_info_cache)


class TestModemManagerAlternateSlotWhileWaiting(IsolatedAsyncioTestCase):
    """WAITING_FOR_SIM on a modem-managed dual-SIM: a SIM hot-inserted into
    another slot only shows up in SimSlots (no MM state change)."""

    SIM = '/org/freedesktop/ModemManager1/SIM/8'

    def _fsm(self, sim_slots, selected=1, failover='enabled'):
        fsm = ModemStateMachine.__new__(ModemStateMachine)
        fsm.interface_number = 0
        fsm._sim_switch_in_progress = False
        fsm._sim_failover_in_progress = False
        fsm.sim_controller = SimpleNamespace(is_gpio_mux=False)
        fsm.config = {'primary_sim_slot': 1, 'sim_failover': failover}
        fsm.current_active_sim = selected
        values = {'SimSlots': sim_slots, 'PrimarySimSlot': selected}
        props = SimpleNamespace(call_get=AsyncMock(
            side_effect=lambda _iface, name: SimpleNamespace(value=values[name])))
        fsm.proxy = SimpleNamespace(get_interface=lambda _name: props)
        fsm._handle_sim_missing_failover = Mock(return_value='failover-coro')
        fsm._safe_create_task = Mock()
        fsm.last_failover_time = 0
        fsm.failover_count = 0
        fsm.max_failovers_before_backoff = 3
        fsm.failover_cooldown_seconds = 600
        fsm.failover_backoff_seconds = 3600
        fsm._waiting_sim_cooldown_noted = None
        return fsm

    async def test_sim_in_other_slot_fails_over(self):
        fsm = self._fsm(['/', self.SIM])
        self.assertFalse(await fsm._check_sim_insertion())
        # A task, not awaited: the check runs under a 15 s timeout that
        # would otherwise cancel the switch and the connect after it.
        fsm._safe_create_task.assert_called_once()
        self.assertEqual(fsm._safe_create_task.call_args.args[0], 'failover-coro')

    async def test_sim_in_configured_slot_while_on_other_slot_fails_over(self):
        # Running on slot 2 after a failover, its SIM pulled, a SIM in the
        # configured slot 1: the modem must be switched back, not "resumed"
        # on the empty selected slot.
        fsm = self._fsm([self.SIM, '/'], selected=2)
        self.assertFalse(await fsm._check_sim_insertion())
        fsm._safe_create_task.assert_called_once()

    async def test_sim_back_in_selected_slot_is_not_a_failover(self):
        fsm = self._fsm(['/', self.SIM], selected=2)
        self.assertFalse(await fsm._check_sim_insertion())
        fsm._safe_create_task.assert_not_called()

    async def test_no_sim_anywhere_keeps_waiting(self):
        fsm = self._fsm(['/', '/'])
        self.assertFalse(await fsm._check_sim_insertion())
        fsm._safe_create_task.assert_not_called()

    async def test_failover_disabled_keeps_waiting(self):
        fsm = self._fsm(['/', self.SIM], failover='disabled')
        self.assertFalse(await fsm._check_sim_insertion())
        fsm._safe_create_task.assert_not_called()

    async def test_cooldown_waits_quietly_then_fails_over(self):
        fsm = self._fsm(['/', self.SIM])
        fsm.last_failover_time = state_machine.time.time()
        with self.assertLogs(state_machine.logger, 'INFO') as logs:
            for _ in range(3):
                self.assertFalse(await fsm._check_sim_insertion())
        fsm._safe_create_task.assert_not_called()
        self.assertEqual(len([m for m in logs.output if 'cooldown ends' in m]), 1)
        fsm.last_failover_time = 0
        await fsm._check_sim_insertion()
        fsm._safe_create_task.assert_called_once()


class TestGpioMuxAlternateSlotWhileWaiting(IsolatedAsyncioTestCase):
    """GPIO-mux: WAITING_FOR_SIM (both slots were empty) and a SIM is then
    inserted into the slot the mux does not select."""

    def _fsm(self, present, selected=1, state=ModemState.WAITING_FOR_SIM.value):
        fsm = ModemStateMachine.__new__(ModemStateMachine)
        fsm.interface_number = 0
        fsm._sim_switch_in_progress = False
        fsm._sim_failover_in_progress = False
        fsm.config = {'primary_sim_slot': 1, 'sim_failover': 'enabled'}
        fsm.current_active_sim = selected
        fsm.primary_sim_slot = 1
        fsm.is_on_failover_sim = False
        fsm.machine = SimpleNamespace(current_state=state)
        fsm.sim_controller = SimpleNamespace(
            is_gpio_mux=True,
            is_present=AsyncMock(side_effect=lambda slot: slot in present),
            present_slots=AsyncMock(return_value=set(present)),
            current_selected_slot=AsyncMock(return_value=selected))
        fsm._emit_sim_inserted = AsyncMock()
        fsm._handle_sim_missing_failover = AsyncMock(return_value=True)
        fsm._resume_after_sim_available = AsyncMock(return_value=True)
        fsm._cancel_failed_retry = Mock()
        fsm._safe_create_task = Mock(side_effect=lambda coro, **_kw: coro.close())
        fsm.last_failover_time = 0
        fsm.failover_count = 0
        fsm.max_failovers_before_backoff = 3
        fsm.failover_cooldown_seconds = 600
        fsm.failover_backoff_seconds = 3600
        fsm._waiting_sim_cooldown_noted = None
        return fsm

    async def test_detect_edge_on_other_slot_fails_over(self):
        fsm = self._fsm(present={2})
        await fsm._handle_sim_detect_insertion(2)
        fsm._handle_sim_missing_failover.assert_awaited_once()

    async def test_poll_backstop_fails_over(self):
        # missed edge, or the edge's failover was blocked by the cooldown
        fsm = self._fsm(present={2})
        self.assertFalse(await fsm._check_sim_insertion())
        fsm._safe_create_task.assert_called_once()
        fsm._resume_after_sim_available.assert_not_awaited()

    async def test_sim_back_in_configured_slot_after_failover_switches(self):
        # on slot 2 after a failover, its SIM pulled, a SIM in slot 1
        fsm = self._fsm(present={1}, selected=2)
        self.assertFalse(await fsm._check_sim_insertion())
        fsm._safe_create_task.assert_called_once()
        fsm._resume_after_sim_available.assert_not_awaited()

    async def test_sim_in_selected_configured_slot_resumes(self):
        fsm = self._fsm(present={1})
        self.assertTrue(await fsm._check_sim_insertion())
        fsm._resume_after_sim_available.assert_awaited_once()
        fsm._safe_create_task.assert_not_called()
