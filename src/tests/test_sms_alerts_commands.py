# Copyright (C) 2026 Perle Systems Limited
# SPDX-License-Identifier: GPL-2.0-or-later
"""Core SMS command and alert regression tests.

Covers authorization, confirmation, masking, lifecycle, matching, delivery,
history, references, email transport and upgrade persistence without a modem.
Run: PYTHONPATH=python python3 -m unittest discover -s src/tests -p test_sms_alerts_commands.py
"""

from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import AsyncMock
from unittest.mock import MagicMock
from unittest.mock import Mock
from unittest.mock import patch
import ast
import asyncio
import contextlib
import copy
import datetime
import importlib.util
import io
import json
import logging
import os
import re
import shutil
import sys
import tempfile
import time
import types
import unittest
import vyos


# Sms Command
# Copyright (C) 2026 Perle Systems Limited
# SPDX-License-Identifier: GPL-2.0-or-later


try:
    __import__('cracklib')
except ModuleNotFoundError:
    cracklib_stub = types.ModuleType('cracklib')
    cracklib_stub.ASCII_UPPERCASE = 'ABCDEFGHIJKLMNOPQRSTUVWXYZ'
    cracklib_stub.ASCII_LOWERCASE = 'abcdefghijklmnopqrstuvwxyz'

    def unavailable(_password):
        raise RuntimeError('cracklib unavailable on this workstation')

    cracklib_stub.FascistCheck = unavailable
    sys.modules['cracklib'] = cracklib_stub


from passlib.hash import sha512_crypt
from vyos import ConfigError
from vyos.alerts.catalog import compile_fields
from vyos.alerts.catalog import expand
from vyos.alerts.catalog import load_catalog
from vyos.alerts.catalog import match_fields
from vyos.alerts.delivery import Delivery
from vyos.alerts.engine import Engine
from vyos.alerts.record import History
from vyos.alerts.record import read_history
from vyos.alerts.references import verify_references
from vyos.alerts.scripts import validate_script_path
from vyos.alerts.sms import resolve_command_recipients
from vyos.utils import auth
from vyos.utils.wwan import sms_command as sms


ROOT = Path(__file__).resolve().parents[2]
NUMBER = '+15555551234'
PASSWORD = 'X4!rT9qW2zH7'
HASH = sha512_crypt.using(rounds=1000).hash(PASSWORD)


def settings(**overrides):
    return {
        'allow_from': [NUMBER],
        'password_hash': HASH,
        'rate_limit': 5,
        'timeout': 20,
        'max_reply_segments': 4,
        **overrides,
    }


def extracted_class(path, classname, names, namespace):
    tree = ast.parse((ROOT / path).read_text())
    source = next(
        n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == classname
    )
    methods = [
        copy.deepcopy(n)
        for n in source.body
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name in names
    ]
    for method in methods:
        method.decorator_list = []
    cls = ast.ClassDef(
        name=classname, bases=[], keywords=[], body=methods, decorator_list=[]
    )
    module = ast.fix_missing_locations(ast.Module(body=[cls], type_ignores=[]))
    exec(compile(module, str(ROOT / path), 'exec'), namespace)  # noqa: S102 - trusted repository source
    return namespace[classname]


class CatalogAndReplyTests(unittest.TestCase):
    def test_catalog_default_and_action_confirmation(self):
        catalog = sms.load_catalog()
        self.assertEqual(catalog['show']['tier'], 'read-only')
        self.assertTrue(
            all(e['tier'] == 'privileged' for v, e in catalog.items() if v != 'show')
        )

    def test_invalid_catalog_fails_closed(self):
        for entry in (
            {'wrapper_verb': 'reset', 'tier': 'read-only'},
            {'wrapper_verb': 'reset', 'tier': 'privileged', 'confirm': False},
            {'wrapper_verb': 'reset', 'tier': 'privileged', 'default_args': 'now'},
            {'wrapper_verb': 'reset', 'tier': 'privileged', 'default_args': ['; reboot']},
            {'wrapper_verb': 'reset', 'tier': 'privileged', 'default_args': [None]},
        ):
            sms.load_catalog.cache_clear()
            body = json.dumps(
                {
                    'verbs': {
                        'show': {'wrapper_verb': 'show', 'tier': 'read-only'},
                        'reset': entry,
                    }
                }
            )
            with (
                patch.object(Path, 'read_text', return_value=body),
                self.assertRaises(ValueError),
            ):
                sms.load_catalog()
        sms.load_catalog.cache_clear()


    def test_allowlist_requires_e164_but_modem_may_omit_plus(self):
        for number in (
            '442079460018',
            '00442079460018',
            '+44 2079460018',
            '+44-2079460018',
            '+0123456789',
            '+1',
        ):
            with self.subTest(number=number), self.assertRaises(ValueError):
                sms.runtime_config(settings(allow_from=[number]))
        self.assertTrue(sms.number_allowed('442079460018', ['+442079460018']))

    def test_gsm_output_bounded_including_extensions(self):
        for text in ('x' * 10000, '^' * 10000, '\nline' * 10000):
            payload, parts = sms.bound_reply(text, 4)
            self.assertEqual(parts, 4)
            self.assertTrue(payload.endswith('...'))
            self.assertLessEqual(
                sum(2 if c in '^{}\\[~]|€' else 1 for c in payload), 600
            )

    def test_unicode_output_bounds_use_utf16_units(self):
        for text in ('界' * 10000, '🙂' * 10000):
            payload, parts = sms.bound_reply(text, 4)
            self.assertEqual(parts, 4)
            self.assertTrue(payload.endswith('...'))
            self.assertLessEqual(len(payload.encode('utf-16-be')) // 2, 268)


class PasswordAndConfigTests(unittest.TestCase):
    def test_real_hash_verification(self):
        self.assertTrue(auth.verify_password(PASSWORD, HASH))
        self.assertFalse(auth.verify_password('incorrect', HASH))
        for invalid in ('!', '*', '', '$6$broken', HASH[:-1], '$1$bad$bad'):
            self.assertFalse(auth.verify_password(PASSWORD, invalid))


    def test_sha256_hash_and_invalid_imports(self):
        from passlib.hash import sha256_crypt

        hashed = sha256_crypt.using(rounds=1000).hash(PASSWORD)
        auth.validate_password_hash(hashed)
        self.assertTrue(auth.verify_password(PASSWORD, hashed))
        for invalid in (None, 123, '$6$$' + 'a' * 86, hashed[:-1]):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                auth.validate_password_hash(invalid)
            self.assertFalse(auth.verify_password(PASSWORD, invalid))


    def test_configuration_defaults_and_disabled_verbs(self):
        cfg = sms.runtime_config({'allow_from': [NUMBER], 'password_hash': HASH})
        self.assertEqual(cfg['timeout'], 20)
        self.assertEqual(cfg['rate_limit'], 5)
        self.assertNotIn('privileged', cfg)

    def test_bad_config_fails_closed(self):
        for cfg in (
            settings(allow_from=[]),
            settings(timeout=0),
            settings(rate_limit=0),
            settings(privileged={'verb': ['configure']}),
            settings(privileged={'verb': ['show']}),
            settings(allow_from=['not-a-number']),
            settings(password_hash='!'),
            settings(password=PASSWORD),
        ):
            with self.subTest(cfg=cfg), self.assertRaises(ValueError):
                sms.runtime_config(cfg)

    def test_disabled_login_policy_skips_sms_strength_checks(self):
        with patch.object(auth, 'evaluate_strength') as strength:
            for password in ('igos', 'a', 'longpasswordonly'):
                sms.verify_config(settings(password=password))
            strength.assert_not_called()
        for password in ('', 'With spaces123!'):
            with self.assertRaises(ValueError):
                sms.verify_config(settings(password=password))

    def test_enabled_login_policy_enforces_defaults_and_custom_thresholds(self):
        with patch.object(
            auth,
            'evaluate_strength',
            return_value={'strength': auth.EPasswdStrength.STRONG},
        ):
            with self.assertRaises(ValueError):
                sms.verify_config(settings(password='igos'), {})
            sms.verify_config(settings(password=PASSWORD), {})
            with self.assertRaises(ValueError):
                sms.verify_config(settings(password=PASSWORD), {'minimum_length': 40})
            for policy in (
                {'minimum_digit': 5},
                {'minimum_uppercase': 10},
                {'minimum_special': 5},
            ):
                with self.subTest(policy=policy), self.assertRaises(ValueError):
                    sms.verify_config(settings(password=PASSWORD), policy)


class GatewayTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.fsm = SimpleNamespace(
            config={'sms_command': settings()},
            interface_number=0,
            _sms_command_armed=True,
            sms_send=AsyncMock(),
            _safe_create_task=lambda coro, name=None: asyncio.create_task(coro),
        )
        self.gateway = sms.SmsCommandGateway(self.fsm, self.fsm.config['sms_command'])
        self.runner = AsyncMock(return_value='version output')
        self.patch = patch.object(sms, 'run_command', self.runner)
        self.patch.start()
        self.addCleanup(self.patch.stop)

    async def asyncTearDown(self):
        self.gateway.close()
        if self.gateway.tasks:
            await asyncio.gather(*self.gateway.tasks, return_exceptions=True)

    async def request(self, body, number=NUMBER):
        self.gateway.submit(number, body)
        tasks = list(self.gateway.tasks)
        if tasks:
            await asyncio.gather(*tasks)
        await asyncio.sleep(0)

    def enable_action(self):
        self.gateway.config['privileged'] = {'verb': ['reset']}
        self.fsm.config['sms_command'] = copy.deepcopy(self.gateway.config)

    def pending_for(self, number=NUMBER):
        sender = sms.normalize_number(number)
        return next(
            item
            for (owner, _nonce), item in self.gateway.pending.items()
            if owner == sender
        )

    async def test_show_dispatches_exact_argv(self):
        await self.request(PASSWORD + ' show version')
        self.runner.assert_awaited_once_with(
            [sms.WRAPPER, 'show', 'version'], 20, max_reply_segments=4
        )

    async def test_bad_password_and_sender_silent(self):
        await self.request('incorrect show version')
        await self.request(PASSWORD + ' show version', '+15555556789')
        self.runner.assert_not_awaited()
        self.fsm.sms_send.assert_not_awaited()

    async def test_malformed_messages_audited_without_execution_or_reply(self):
        for body in ('', ' \t ', PASSWORD, 'show', ' ' + PASSWORD + ' '):
            with self.subTest(body=body):
                with self.assertLogs(sms.logger, level='INFO') as logs:
                    await self.request(body)
                self.assertEqual(len(logs.output), 1)
                self.assertIn('outcome=denied-authentication', logs.output[0])
                self.assertIn('sender=' + NUMBER, logs.output[0])
                self.assertNotIn(PASSWORD, logs.output[0])
                self.runner.assert_not_awaited()
                self.fsm.sms_send.assert_not_awaited()

    async def test_explicit_verb_and_disabled_actions(self):
        await self.request(PASSWORD + ' interfaces wwan wwan0')
        await self.request(PASSWORD + ' reboot now')
        self.runner.assert_not_awaited()
        self.fsm.sms_send.assert_not_awaited()

    async def test_all_shell_control_characters_rejected(self):
        for char in (';', '|', '`', '$', '\\', '>', '<', '&', '*', '?', '\n'):
            # Direct handle bypasses admission limits to test each parser input.
            await self.gateway.handle(
                NUMBER, sms.normalize_number(NUMBER), PASSWORD + f' show "a{char}b"'
            )
        self.runner.assert_not_awaited()


    async def test_action_requires_single_use_confirmation(self):
        self.enable_action()
        await self.request(PASSWORD + ' reset vpn ipsec')
        self.runner.assert_not_awaited()
        nonce = self.pending_for().nonce
        await self.request(PASSWORD + ' CONFIRM ' + nonce)
        self.runner.assert_awaited_once_with(
            [sms.WRAPPER, 'reset', 'vpn', 'ipsec'], 20, max_reply_segments=4
        )
        await self.request(PASSWORD + ' CONFIRM ' + nonce)
        self.assertEqual(self.runner.await_count, 1)

    async def test_bare_power_actions_confirm_exact_noninteractive_command(self):
        for verb in ('reboot', 'poweroff'):
            with self.subTest(verb=verb):
                self.gateway.config['privileged'] = {'verb': [verb]}
                self.fsm.config['sms_command'] = copy.deepcopy(self.gateway.config)
                self.runner.reset_mock()
                await self.request(PASSWORD + ' ' + verb)
                self.runner.assert_not_awaited()
                pending = self.pending_for()
                self.assertEqual(pending.words, [verb, 'now'])
                await self.request(PASSWORD + ' CONFIRM ' + pending.nonce)
                self.runner.assert_awaited_once_with(
                    [sms.WRAPPER, verb, 'now'], 20, max_reply_segments=4
                )
                await self.request(PASSWORD + ' CONFIRM ' + pending.nonce)
                self.assertEqual(self.runner.await_count, 1)
                self.gateway.rates.clear()

    async def test_explicit_power_schedule_is_preserved(self):
        self.gateway.config['privileged'] = {'verb': ['reboot']}
        self.fsm.config['sms_command'] = copy.deepcopy(self.gateway.config)
        await self.request(PASSWORD + ' reboot in 5')
        pending = self.pending_for()
        self.assertEqual(pending.words, ['reboot', 'in', '5'])
        await self.request(PASSWORD + ' CONFIRM ' + pending.nonce)
        self.runner.assert_awaited_once_with(
            [sms.WRAPPER, 'reboot', 'in', '5'], 20, max_reply_segments=4
        )

    async def test_expired_confirmation(self):
        self.enable_action()
        await self.request(PASSWORD + ' reset vpn')
        key = next(iter(self.gateway.pending))
        _, nonce, command = self.gateway.pending[key]
        self.gateway.pending[key] = sms.PendingAction(0, nonce, command)
        await self.request(PASSWORD + ' CONFIRM ' + nonce)
        self.runner.assert_not_awaited()
        self.assertNotIn(key, self.gateway.pending)

    async def test_confirmation_is_bound_to_sender(self):
        self.enable_action()
        other = '+15555556789'
        self.gateway.config['allow_from'].append(other)
        self.fsm.config['sms_command'] = copy.deepcopy(self.gateway.config)
        await self.request(PASSWORD + ' reset vpn')
        nonce = self.pending_for().nonce
        await self.request(PASSWORD + ' CONFIRM ' + nonce, other)
        self.runner.assert_not_awaited()
        self.assertIn((sms.normalize_number(NUMBER), nonce), self.gateway.pending)


    async def test_parallel_confirmation_replay_executes_once(self):
        self.enable_action()
        await self.request(PASSWORD + ' reset vpn')
        nonce = self.pending_for().nonce
        for _ in range(2):
            self.gateway.submit(NUMBER, PASSWORD + ' CONFIRM ' + nonce)
        await asyncio.gather(*self.gateway.tasks)
        self.runner.assert_awaited_once()


    async def test_privileged_allowlist_further_restricts(self):
        self.enable_action()
        self.gateway.config['privileged']['allow_from'] = ['+15555556789']
        self.fsm.config['sms_command'] = copy.deepcopy(self.gateway.config)
        with patch.object(self.gateway, 'audit') as audit:
            await self.request(PASSWORD + ' reset vpn')
        audit.assert_any_call(NUMBER, 'denied-privileged-sender', 'reset', 'privileged')
        self.assertFalse(self.gateway.pending)
        self.fsm.sms_send.assert_not_awaited()
        self.runner.assert_not_awaited()

    async def test_plus_variants_share_rate_limit_identity(self):
        self.gateway.config['rate_limit'] = 1
        self.fsm.config['sms_command'] = copy.deepcopy(self.gateway.config)
        await self.request(PASSWORD + ' show uptime', NUMBER)
        await self.request(PASSWORD + ' show uptime', NUMBER[1:])
        self.runner.assert_awaited_once()
        self.assertEqual(list(self.gateway.rates), [NUMBER[1:]])

    async def test_country_prefix_collision_cannot_authorize(self):
        await self.request(PASSWORD + ' show uptime', '+25555551234')
        self.runner.assert_not_awaited()
        self.fsm.sms_send.assert_not_awaited()


    async def test_rate_limit_counts_confirmation(self):
        self.enable_action()
        self.gateway.config['rate_limit'] = 2
        self.fsm.config['sms_command'] = copy.deepcopy(self.gateway.config)
        await self.request(PASSWORD + ' reset vpn')
        nonce = self.pending_for().nonce
        await self.request(PASSWORD + ' CONFIRM ' + nonce)
        await self.request(PASSWORD + ' show version')
        self.assertEqual(self.runner.await_count, 1)

    async def test_config_removal_and_disarm_prevent_execution(self):
        self.fsm.config = {}
        await self.request(PASSWORD + ' show version')
        self.fsm.config = {'sms_command': settings()}
        self.fsm._sms_command_armed = False
        await self.request(PASSWORD + ' show version')
        self.runner.assert_not_awaited()

    async def test_password_rotation_during_authentication(self):
        async def rotate(*_args, **_kwargs):
            self.fsm.config = {'sms_command': settings(password_hash='changed')}
            return True

        with patch.object(asyncio, 'to_thread', rotate):
            await self.request(PASSWORD + ' show version')
        self.runner.assert_not_awaited()


    async def test_send_failure_no_retry(self):
        self.fsm.sms_send.side_effect = RuntimeError('send failed')
        await self.request(PASSWORD + ' show version')
        self.assertEqual(self.fsm.sms_send.await_count, 1)

    async def test_own_number_dropped(self):
        self.fsm._sms_command_own_numbers = [NUMBER]
        await self.request(PASSWORD + ' show version')
        self.runner.assert_not_awaited()


class ProcessTests(unittest.IsolatedAsyncioTestCase):
    async def test_stderr_and_nonzero_exit(self):
        out = await sms.run_command(
            [
                sys.executable,
                '-c',
                'import sys; print("bad command", file=sys.stderr); sys.exit(2)',
            ],
            2,
        )
        self.assertIn('bad command', out)

    async def test_large_output_is_bounded(self):
        out = await sms.run_command([sys.executable, '-c', 'print("a" * 1000000)'], 2)
        self.assertLess(len(out), 4 * sms.GSM_SEGMENT_SIZE * 4 + 20)
        self.assertIn('...', out)


    async def test_timeout_kills_descendants_and_loop_stays_responsive(self):
        with tempfile.TemporaryDirectory() as directory:
            marker = Path(directory) / 'child-ran'
            code = (
                'import os,time,pathlib; pid=os.fork(); '
                f'time.sleep(1 if pid == 0 else 10); pathlib.Path({str(marker)!r}).write_text("bad")'
            )
            ticks = 0

            async def ticker():
                nonlocal ticks
                for _ in range(10):
                    ticks += 1
                    await asyncio.sleep(0.02)

            out, _ = await asyncio.gather(
                sms.run_command([sys.executable, '-c', code], 0.15), ticker()
            )
            self.assertIn('timed out', out)
            self.assertGreaterEqual(ticks, 10)
            await asyncio.sleep(1)
            self.assertFalse(marker.exists())

    async def test_cancellation_kills_process(self):
        with tempfile.TemporaryDirectory() as directory:
            marker = Path(directory) / 'ran'
            code = f'import time,pathlib; time.sleep(.7); pathlib.Path({str(marker)!r}).touch()'
            task = asyncio.create_task(
                sms.run_command([sys.executable, '-c', code], 10)
            )
            await asyncio.sleep(0.1)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
            await asyncio.sleep(0.8)
            self.assertFalse(marker.exists())


class SmsHostIntegrationTests(unittest.TestCase):
    def setUp(self):
        namespace = {
            'json': json,
            'os': __import__('os'),
            'SMS_MAX_MESSAGES': 100,
            'logger': logging.getLogger('sms-tests'),
        }
        cls = extracted_class(
            'python/vyos/utils/wwan/interfaces_wwan_state_machine.py',
            'ModemStateMachine',
            {
                '_sms_load',
                '_sms_save',
                '_sms_append',
                '_cleanup_sms_listener',
                'sms_send',
                'sms_list',
                'sms_read',
                'sms_delete',
                'sms_delete_all',
            },
            namespace,
        )
        self.host = sms.with_sms_commands(cls)()
        self.host.config = {}
        self.host.interface_number = 0
        self.host.modem_path = '/modem/0'
        self.host._sms_messaging_iface = None
        self.host._sms_added_handler = None
        self.host._sms_listener_bound_path = None
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / 'sms.json'
        self.host._sms_storage_path = lambda: str(self.path)


    def test_unconfigured_sms_uses_original_storage_without_creating_runtime(self):
        records = [{'id': 1, 'direction': 'incoming', 'text': 'TEST USER'}]
        with patch.object(sms, 'runtime_for') as runtime:
            self.host._sms_save(copy.deepcopy(records))
            self.assertEqual(self.host._sms_load(), records)
            runtime.assert_not_called()
        self.assertFalse(hasattr(self.host, '_sms_command_runtime'))

    def test_configured_storage_delegates_and_masks_without_replacing_host_methods(
        self,
    ):
        records = [
            {'id': 1, 'direction': 'incoming', 'text': PASSWORD + ' show uptime'}
        ]
        self.path.write_text(json.dumps(records))
        self.host.config = {'sms_command': settings()}
        original = self.host._sms_load.__func__
        self.assertEqual(self.host._sms_load()[0]['text'], '******** show uptime')
        runtime = self.host._sms_command_runtime
        self.assertIsInstance(runtime, sms.SmsCommandRuntime)
        self.assertIs(runtime.host, self.host)
        self.assertIs(self.host._sms_load.__func__, original)
        self.assertNotIn(PASSWORD, self.path.read_text())

    def test_disabling_gateway_closes_command_state_and_restores_original_storage(self):
        self.host.config = {'sms_command': settings()}
        self.host._sms_save([])
        gateway = self.host._sms_command_gateway = Mock()
        sms.configuration_changed(self.host, {})
        gateway.close.assert_called_once()
        self.assertFalse(hasattr(self.host, '_sms_command_runtime'))
        self.host.config = {}
        records = [{'id': 1, 'direction': 'incoming', 'text': 'TEST USER'}]
        self.host._sms_save(records)
        self.assertEqual(self.host._sms_load(), records)


class SmsLifecycleTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        namespace = {
            'asyncio': asyncio,
            'logging': logging,
            'time': time,
            'Variant': lambda _signature, value: SimpleNamespace(value=value),
            'datetime': datetime,
            'os': __import__('os'),
            'json': json,
            'SMS_MAX_MESSAGES': 100,
            'MODEM_MANAGER_SERVICE': 'mm',
            'SMS_INTERFACE': 'sms',
            'MESSAGING_INTERFACE': 'messaging',
            'MODEM_INTERFACE': 'modem',
            'logger': logging.getLogger('sms-tests'),
            'submit': lambda *args: sms.submit(*args),
            'mask_password': sms.mask_password,
            'PASSWORD_MASK': sms.PASSWORD_MASK,
            'SMS_RECEIVE_ATTEMPTS': 3,
            'SMS_RETRY_BACKOFF': 0.5,
            'SMS_STATE_RECEIVING': 2,
            'SMS_STATE_RECEIVED': 3,
        }
        from vyos.utils.wwan.wwan_configuration import ConfigurationLoader

        states = SimpleNamespace(
            CONNECTED=SimpleNamespace(value='CONNECTED'),
            REGISTERED_IDLE=SimpleNamespace(value='REGISTERED_IDLE'),
        )
        namespace.update(
            ModemState=states, reconfigure_logging=Mock(return_value='journal')
        )
        self.config_loader = ConfigurationLoader(0)
        base = extracted_class(
            'python/vyos/utils/wwan/interfaces_wwan_state_machine.py',
            'ModemStateMachine',
            {
                '_apply_parsed_configuration',
                '_sms_load',
                '_sms_save',
                '_sms_append',
                'sms_send',
                'sms_list',
                'sms_read',
                'sms_delete',
                'sms_delete_all',
                '_handle_incoming_sms',
                '_setup_sms_listener',
                '_cleanup_sms_listener',
                '_drain_existing_sms',
            },
            namespace,
        )
        cls = sms.with_sms_commands(base)
        protocol = SimpleNamespace(
            MODEM_MANAGER_SERVICE='mm',
            SMS_INTERFACE='sms',
            MESSAGING_INTERFACE='messaging',
            MODEM_INTERFACE='modem',
        )
        patcher = patch.multiple(
            sms,
            logger=namespace['logger'],
            _modem_constants=lambda: protocol,
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.fsm = cls()
        self.fsm._sms_storage_path = lambda: str(Path(self.directory.name) / 'sms.json')
        self.fsm.config = {'sms_command': settings()}
        self.fsm.interface_number = 0
        self.fsm.modem_path = '/modem/0'
        self.fsm._sms_command_armed = True
        self.fsm._sms_command_generation = 'generation'
        trust = patch.object(sms, '_clock_is_trusted', return_value=True)
        trust.start()
        self.addCleanup(trust.stop)
        self.fsm._sms_command_armed_clock_trusted = True
        self.fsm._sms_command_armed_at = datetime.datetime.now(datetime.UTC).replace(
            microsecond=0
        )
        self.fsm._sms_listener_bound_path = None
        self.fsm._sms_messaging_iface = None
        self.fsm._sms_added_handler = None
        self.values = {
            'Number': NUMBER,
            'Text': PASSWORD + ' show version',
            'Timestamp': datetime.datetime.now(datetime.UTC).isoformat(),
            'State': 3,
            'Messages': [],
            'OwnNumbers': [],
        }
        self.props = Mock()
        self.props.call_get = AsyncMock(
            side_effect=lambda iface, key: SimpleNamespace(value=self.values[key])
        )
        self.messaging = Mock(
            call_delete=AsyncMock(), call_create=AsyncMock(return_value='/sms/outgoing')
        )
        self.sms_iface = Mock(call_send=AsyncMock())
        self.proxy = Mock()
        self.proxy.get_interface.side_effect = lambda name: (
            self.messaging
            if name == 'messaging'
            else self.sms_iface
            if name == 'sms'
            else self.props
        )
        self.fsm.bus = SimpleNamespace(
            introspect=AsyncMock(), get_proxy_object=Mock(return_value=self.proxy)
        )
        self.tasks = []

        def create(coro, name=None):
            task = asyncio.create_task(coro, name=name)
            self.tasks.append(task)
            return task

        self.fsm._safe_create_task = create
        self.submit = Mock()
        patcher = patch.object(sms, 'submit', self.submit)
        patcher.start()
        self.addCleanup(patcher.stop)

    async def asyncTearDown(self):
        for task in self.tasks:
            if not task.done():
                task.cancel()
        if self.tasks:
            await asyncio.gather(*self.tasks, return_exceptions=True)
        self.fsm._cleanup_sms_listener()

    async def receive(self, path='/sms/1', **kwargs):
        return await self.fsm._handle_incoming_sms(
            path, generation='generation', **kwargs
        )


    async def test_live_complete_claim_saved_before_dispatch_and_password_masked(self):
        def check(*args):
            records = self.fsm._sms_load()
            self.assertTrue(records[0]['command_consumed'])
            self.assertEqual(records[0]['text'], '******** show version')

        self.submit.side_effect = check
        await self.receive(command_eligible=True)
        self.submit.assert_called_once()
        self.messaging.call_delete.assert_awaited_once()
        await self.receive(command_eligible=True)
        self.submit.assert_called_once()

    async def test_drain_never_executes_and_masks_password(self):
        await self.receive(drained=True)
        self.submit.assert_not_called()
        self.assertTrue(self.fsm._sms_load()[0]['drained'])
        self.assertEqual(self.fsm._sms_load()[0]['text'], '******** show version')

    async def test_configured_history_masks_ordinary_and_unauthorized_sms(self):
        for index, (number, text) in enumerate(
            (
                (NUMBER, 'Hello from my phone'),
                ('+447911123456', 'Carrier or unauthorized message'),
                (NUMBER, 'WrongPassword show version'),
            )
        ):
            self.values.update(Number=number, Text=text)
            await self.receive(path=f'/sms/plain-{index}', command_eligible=True)
            record = self.fsm._sms_load()[-1]
            self.assertEqual(record['text'], '******** ' + text.split(None, 1)[1])
            self.assertEqual(record['number'], number)


    async def test_partial_completion_updates_same_record(self):
        self.values['State'] = 2
        self.values['Text'] = PASSWORD + ' show'
        await self.receive(command_eligible=True)
        self.submit.assert_not_called()
        self.messaging.call_delete.assert_not_awaited()
        handler = self.props.on_properties_changed.call_args.args[0]
        self.values.update(State=3, Text=PASSWORD + ' show version')
        handler('sms', {'State': SimpleNamespace(value=3)}, [])
        await asyncio.gather(*self.tasks)
        self.submit.assert_called_once_with(
            self.fsm, NUMBER, PASSWORD + ' show version'
        )
        self.assertEqual(len(self.fsm._sms_load()), 1)
        self.assertEqual(self.fsm._sms_load()[0]['status'], 'received')


    async def test_drained_partial_stays_stale_on_completion(self):
        self.values['State'] = 2
        await self.receive(drained=True)
        handler = self.props.on_properties_changed.call_args.args[0]
        self.values['State'] = 3
        handler('sms', {'State': SimpleNamespace(value=3)}, [])
        await asyncio.gather(*self.tasks)
        self.submit.assert_not_called()

    async def test_live_sms_with_clock_ahead_can_execute_when_untrusted(self):
        self.fsm._sms_command_armed_at += datetime.timedelta(days=30)
        with patch.object(sms, '_clock_is_trusted', return_value=False):
            await self.receive(command_eligible=True)
        self.submit.assert_called_once()

    async def test_untrusted_arm_time_is_not_compared_after_clock_sync(self):
        self.fsm._sms_command_armed_clock_trusted = False
        self.fsm._sms_command_armed_at += datetime.timedelta(days=30)
        await self.receive(command_eligible=True)
        self.submit.assert_called_once()

    async def test_clock_trust_probe_does_not_block_modem_loop(self):
        finished = False
        ticks = 0
        def slow_probe():
            nonlocal finished
            time.sleep(0.1)
            finished = True
            return True
        async def monitor():
            nonlocal ticks
            while not finished:
                ticks += 1
                await asyncio.sleep(0.01)
        with patch.object(sms, '_clock_is_trusted', side_effect=slow_probe):
            await asyncio.gather(self.receive(command_eligible=True), monitor())
        self.assertGreater(ticks, 0)
        self.submit.assert_called_once()

    async def test_untrusted_clock_never_admits_backlog_or_prearm_messages(self):
        with patch.object(sms, '_clock_is_trusted', return_value=False):
            await self.receive(path='/sms/backlog', drained=True, command_eligible=True)
            await self.receive(path='/sms/prearm', command_eligible=False)
        self.submit.assert_not_called()

    async def test_old_or_invalid_timestamp_cannot_execute(self):
        for index, stamp in enumerate(('2000-01-01T00:00:00+00:00', '', 'invalid')):
            self.values['Timestamp'] = stamp
            await self.receive(path=f'/sms/{index}', command_eligible=True)
        self.submit.assert_not_called()


    async def test_unconfigured_keeps_normal_sms_body_no_gateway(self):
        self.fsm.config = {}
        await self.fsm._handle_incoming_sms('/sms/1')
        self.assertEqual(self.fsm._sms_load()[0]['text'], self.values['Text'])
        self.submit.assert_not_called()

    async def test_failed_persistence_prevents_execution(self):
        self.fsm._sms_save = Mock(side_effect=OSError('disk full'))
        await self.receive(command_eligible=True)
        self.submit.assert_not_called()
        self.messaging.call_delete.assert_not_awaited()

    async def test_listener_arms_after_drain_and_reconnect_drains_again(self):
        self.values['Messages'] = ['/sms/1']
        await self.fsm._setup_sms_listener()
        self.assertTrue(self.fsm._sms_command_armed)
        self.assertTrue(self.fsm._sms_load()[0]['drained'])
        self.submit.assert_not_called()
        generation = self.fsm._sms_command_generation
        self.fsm._cleanup_sms_listener()
        await self.fsm._setup_sms_listener()
        self.assertNotEqual(self.fsm._sms_command_generation, generation)
        self.assertEqual(len(self.fsm._sms_load()), 2)
        self.submit.assert_not_called()

    async def test_password_absent_from_storage_and_receive_logs(self):
        with self.assertLogs('sms-tests', level='DEBUG') as captured:
            await self.receive(command_eligible=True)
        self.assertNotIn(PASSWORD, Path(self.fsm._sms_storage_path()).read_text())
        self.assertNotIn(PASSWORD, '\n'.join(captured.output))
        self.submit.assert_called_once_with(self.fsm, NUMBER, self.values['Text'])


    async def test_overlapping_notifications_store_and_execute_once(self):
        await asyncio.gather(*(self.receive(command_eligible=True) for _ in range(3)))
        self.assertEqual(len(self.fsm._sms_load()), 1)
        self.submit.assert_called_once()

    async def test_old_callback_after_reattach_is_ignored(self):
        await self.fsm._setup_sms_listener()
        old_callback = self.fsm._sms_added_handler
        self.fsm._cleanup_sms_listener()
        await self.fsm._setup_sms_listener()
        old_callback('/sms/stale', True)
        self.assertFalse(self.tasks)
        self.submit.assert_not_called()

    async def test_listener_uses_real_dbus_signal_signature_validation(self):
        from dbus_next.proxy_object import BaseProxyInterface

        proxy = Mock()
        proxy._signal_handlers = {}
        interface = SimpleNamespace()
        signal = SimpleNamespace(name='Added', args=[object(), object()])
        BaseProxyInterface._add_signal(proxy, signal, interface)
        self.messaging.on_added.side_effect = interface.on_added
        self.messaging.off_added.side_effect = interface.off_added

        await self.fsm._setup_sms_listener()
        self.assertTrue(self.fsm._sms_command_armed)
        self.assertEqual(proxy._signal_handlers['Added'], [self.fsm._sms_added_handler])

        self.fsm._sms_command_armed = False
        await self.fsm._setup_sms_listener()
        self.assertTrue(self.fsm._sms_command_armed)
        self.assertEqual(proxy._signal_handlers['Added'], [self.fsm._sms_added_handler])


    async def test_registered_without_bearer_arms_gateway(self):
        self.fsm._sms_command_armed = False
        sms.runtime_for(self.fsm).state_changed('REGISTERED_IDLE')
        await asyncio.gather(*self.tasks)
        self.assertTrue(self.fsm._sms_command_armed)


    async def test_failed_drain_never_arms(self):
        self.fsm._drain_existing_sms = AsyncMock(return_value=False)
        await self.fsm._setup_sms_listener()
        self.assertFalse(self.fsm._sms_command_armed)

    async def test_cleanup_disarms_and_invalidates_pending(self):
        gateway = self.fsm._sms_command_gateway = Mock()
        self.fsm._cleanup_sms_listener()
        gateway.close.assert_called_once()
        self.assertFalse(self.fsm._sms_command_armed)
        self.assertNotEqual(self.fsm._sms_command_generation, 'generation')


class ConfModeTests(unittest.TestCase):
    def setUp(self):
        path = ROOT / 'src/conf_mode/interfaces_wwan.py'
        tree = ast.parse(path.read_text())
        names = {
            'get_config',
            'generate',
            'build_fsm_config',
            '_leaf',
            '_leaf_int',
            '_leaf_exists',
            '_csv_to_list',
            '_build_ipv6_bridging',
            '_build_ipv6_management_address',
            '_build_ip_passthrough',
        }
        functions = [
            node
            for node in tree.body
            if isinstance(node, ast.FunctionDef) and node.name in names
        ]
        self.namespace = {
            'verify_references': Mock(),
            'set_dependents': Mock(),
            'ConfigError': ConfigError,
            'cellular_firmware_check_wanted': Mock(return_value=False),
            '_dial_on_demand_active': Mock(return_value=False),
            '_detect_passthrough_conflicts': Mock(return_value=[]),
            '_detect_ipv6_bridging_conflicts': Mock(return_value=[]),
        }
        module = ast.fix_missing_locations(ast.Module(body=functions, type_ignores=[]))
        exec(compile(module, str(path), 'exec'), self.namespace)  # noqa: S102 - trusted repository source

    @staticmethod
    def cli_settings():
        config = settings()
        del config['allow_from']
        config['allow_recipient'] = ['alice']
        return config

    def read_config(self, explicit, sms_config, policy=None):
        conf = Mock()
        policy_path = ['system', 'login', 'enhanced-policy', 'password']
        conf.exists.side_effect = lambda path: (
            explicit
            if path[-1] == 'sms-command'
            else policy is not None and path == policy_path
        )
        conf.get_config_dict.return_value = policy
        conf.list_nodes.side_effect = lambda path: (
            ['alice'] if path == ['system', 'sms', 'recipient'] else []
        )
        conf.return_value.side_effect = lambda path: (
            NUMBER if path == ['system', 'sms', 'recipient', 'alice', 'number'] else None
        )
        self.namespace['get_interface_dict'] = Mock(
            return_value=('wwan0', {'ifname': 'wwan0', 'sms_command': sms_config})
        )
        return self.namespace['get_config'](conf)

    def test_recursive_defaults_do_not_activate_gateway(self):
        wwan = self.read_config(False, {'timeout': 20, 'rate_limit': 5})
        self.assertNotIn('sms_command', wwan)
        with patch.object(sms, 'load_catalog') as loader:
            output = self.namespace['build_fsm_config'](wwan)
        self.assertNotIn('sms_command', output)
        loader.assert_not_called()

    def test_sms_reads_actual_login_policy_path(self):
        policy = {'minimum_length': '14', 'minimum_special': '2'}
        self.assertEqual(
            self.read_config(True, self.cli_settings(), policy)['_sms_password_policy'], policy
        )
        self.assertEqual(
            self.read_config(True, self.cli_settings(), {})['_sms_password_policy'], {}
        )
        self.assertIsNone(self.read_config(True, self.cli_settings())['_sms_password_policy'])


    def test_missing_shared_recipient_rejected(self):
        config = self.cli_settings()
        config['allow_recipient'] = ['missing']
        with self.assertRaisesRegex(ConfigError, 'recipient missing does not exist'):
            self.read_config(True, config)

    def test_generate_writes_hash_and_removes_password(self):
        wwan = {'ifname': 'wwan0', 'sms_command': settings(password=PASSWORD)}
        with (
            patch('vyos.utils.configfs.add_cli_node') as add,
            patch('vyos.utils.configfs.delete_cli_node') as delete,
        ):
            self.namespace['generate'](wwan)
        base = ['interfaces', 'wwan', 'wwan0', 'sms-command']
        self.assertEqual(add.call_args.args[0], base + ['password-hash'])
        hashed = add.call_args.kwargs['value']
        self.assertTrue(auth.verify_password(PASSWORD, hashed))
        delete.assert_called_once_with(base + ['password'])
        self.assertNotIn('password', wwan['sms_command'])
        self.assertEqual(wwan['sms_command']['password_hash'], hashed)


class DbusConfigTests(unittest.IsolatedAsyncioTestCase):
    async def test_unconfigured_manager_and_apply_never_import_gateway(self):
        import builtins

        class NativeHost:
            def __init__(self, *args, **kwargs):
                self.config = {}
                self.initialize = AsyncMock()
                self.apply_config = Mock()

        manager_cls = extracted_class(
            'python/vyos/utils/wwan/interfaces_wwan_service_manager.py',
            'ConfigServiceManager', {'add_interface'},
            {'logger': logging.getLogger('sms-tests'), 'ModemStateMachine': NativeHost,
             'InterfaceConfig': lambda number, fsm: fsm},
        )
        manager = manager_cls()
        manager.bus = Mock()
        manager.interface_objects = {}
        manager.modem_state_machines = {}
        manager.emit_alert = Mock()
        config_cls = extracted_class(
            'python/vyos/utils/wwan/interfaces_wwan_config.py',
            'InterfaceConfig', {'_apply_config_impl'},
            {'logger': logging.getLogger('sms-tests'), 'DBusError': RuntimeError},
        )
        original_import = builtins.__import__

        def guarded_import(name, *args, **kwargs):
            if name == 'vyos.utils.wwan.sms_command':
                raise AssertionError('Unconfigured path imported the SMS gateway')
            return original_import(name, *args, **kwargs)

        with patch.object(builtins, '__import__', side_effect=guarded_import):
            await manager.add_interface(0)
            host = manager.modem_state_machines[0]
            self.assertIs(type(host), NativeHost)
            obj = config_cls()
            obj.DEFAULT_CONFIG = {}
            obj.interface_number = 0
            obj.fsm = host
            obj._validate_configuration = Mock()
            obj._save_configuration = Mock()
            await obj._apply_config_impl({})
        self.assertFalse(hasattr(host, '_sms_command_runtime'))

    async def test_attach_preserves_identity_and_disable_restores_native_class(self):
        class NativeHost:
            def __init__(self):
                self.config = {}

            def apply_config(self, config):
                self.config = config

            def _cleanup_sms_listener(self):
                pass

        host = NativeHost()
        identity = id(host)
        sms.attach_sms_commands(host)
        hooked = type(host)
        sms.attach_sms_commands(host)
        self.assertIs(type(host), hooked)
        host.machine = SimpleNamespace(current_state='CONNECTED')
        with patch.object(sms.SmsCommandRuntime, 'state_changed') as changed:
            host.apply_config({'sms_command': settings()})
        changed.assert_called_once_with('CONNECTED')
        del host.machine
        self.assertIsInstance(host._sms_command_runtime, sms.SmsCommandRuntime)
        host.apply_config({})
        self.assertIs(type(host), NativeHost)
        self.assertEqual(id(host), identity)
        self.assertFalse(hasattr(host, '_sms_command_runtime'))
        sms.attach_sms_commands(host)
        host.apply_config({'sms_command': settings()})
        self.assertIs(type(host), hooked)


    async def test_invalid_sms_credentials_never_reach_fsm_or_cache(self):
        cls = extracted_class(
            'python/vyos/utils/wwan/interfaces_wwan_config.py',
            'InterfaceConfig',
            {'_apply_config_impl'},
            {'logger': logging.getLogger('sms-tests'), 'DBusError': RuntimeError},
        )
        obj = cls()
        obj.DEFAULT_CONFIG = {}
        obj.interface_number = 0
        obj.fsm = type('ConfigHost', (), {'config': {}})()
        obj.fsm.apply_config = Mock()
        obj._extract_variant_value = lambda value: value
        obj._validate_configuration = Mock()
        obj._save_configuration = Mock()
        for config in (settings(password=PASSWORD), settings(password_hash='!')):
            with self.subTest(config_keys=list(config)), self.assertRaises(RuntimeError):
                await obj._apply_config_impl({'sms_command': config})
        obj.fsm.apply_config.assert_not_called()
        obj._save_configuration.assert_not_called()


    async def test_sms_key_is_forwarded_and_omission_removes_it(self):
        cls = extracted_class(
            'python/vyos/utils/wwan/interfaces_wwan_config.py',
            'InterfaceConfig',
            {'set_configuration', '_apply_config_impl'},
            {'logger': logging.getLogger('sms-tests'), 'DBusError': RuntimeError},
        )
        obj = cls()
        obj.DEFAULT_CONFIG = {}
        obj.interface_number = 0
        obj.fsm = type('ConfigHost', (), {'config': {}})()
        obj.fsm.apply_config = Mock()
        obj._extract_variant_value = lambda value: value
        obj._validate_configuration = Mock()
        obj._save_configuration = Mock()
        await obj.set_configuration({'sms_command': settings()})
        first = obj.fsm.apply_config.call_args.args[0]
        self.assertIn('sms_command', first)
        obj.fsm.config = first
        await obj.set_configuration({})
        self.assertNotIn('sms_command', obj.fsm.apply_config.call_args.args[0])


# Alert Catalog


_spec = importlib.util.spec_from_file_location(
    'alert_email', Path(__file__).resolve().parents[2] / 'python/vyos/utils/email.py'
)
alert_email = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(alert_email)
send_mail = alert_email.send_mail

CATALOG = Path(__file__).resolve().parents[2] / 'data/alerts/catalog.json'


class AlertTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.catalog = load_catalog(CATALOG)
        self.now = 1000
        self.delivered = []
        self.config = {
            'alert': {
                'down': {
                    'type': 'interface-down',
                    'interface': 'eth0',
                    'notify': {'email': ['ops'], 'sms': ['oncall']},
                }
            }
        }
        self.history = History(self.root)
        self.delivery = Delivery(
            self.config,
            self.root,
            clock=lambda: self.now,
            handlers={
                c: lambda r, t: self.delivered.append((r, t))
                for c in ('email', 'sms', 'script')
            },
        )

    def engine(self, config=None, **kwargs):
        return Engine(
            config or self.config,
            self.history,
            self.delivery,
            self.catalog,
            clock=lambda: self.now,
            **kwargs,
        )

    def link(self, engine, state='DOWN', interface='eth0'):
        engine.process_message(
            {
                'SYSLOG_IDENTIFIER': 'vyos-netlinkd',
                'MESSAGE': f'RTM_NEWLINK -> {interface}, state={state}, mac=00:11:22:33:44:55',
            }
        )

    def test_every_catalog_type_matches_sample_and_rejects_wrong_source(self):
        samples = {
            'login-success': (
                'sshd',
                'Accepted publickey for admin from 192.0.2.1 port 22 ssh2',
            ),
            'login-success-console': (
                'login',
                'pam_unix(login:session): session opened for user admin(uid=1000)',
            ),
            'login-failed': (
                'sshd',
                'Failed password for invalid user admin from 192.0.2.1 port 22 ssh2',
            ),
            'vrrp-state': (
                'keepalived-fifo.py',
                'INSTANCE router changed state to MASTER',
            ),
            'dhcp-server-lease': (
                'kea-dhcp4',
                'INFO DHCP4_LEASE_ALLOC [hw] lease 192.0.2.2 has been allocated for 600 seconds',
            ),
            'dhcp-server-release': (
                'kea-dhcp4',
                'INFO DHCP4_RELEASE [hw] address 192.0.2.2 was released properly.',
            ),
            'dhcp-client-bound': (
                'dhclient',
                'bound to 192.0.2.2 -- renewal in 300 seconds.',
            ),
            'dhcp-client-release': (
                'dhclient',
                'DHCPRELEASE of 192.0.2.2 on eth0 to 192.0.2.1 port 67',
            ),
        }
        for typ, definition in self.catalog['types'].items():
            with self.subTest(typ=typ):
                cfg = {'type': typ}
                for key in definition['parameters']:
                    cfg[key] = {
                        'interface': 'wwan0' if typ.startswith('wwan') else 'eth0',
                        'service': 'ssh.service',
                        'group': 'router',
                    }[key]
                rule = expand('x', cfg, self.catalog)
                entry = {k: v for k, v in rule['match'].items() if k != 'MESSAGE'}
                if typ in samples:
                    entry['SYSLOG_IDENTIFIER'], entry['MESSAGE'] = samples[typ]
                elif typ.startswith('interface-'):
                    entry['MESSAGE'] = (
                        f'RTM_NEWLINK -> eth0, state={typ.split("-")[1].upper()}, mac=aa'
                    )
                else:
                    entry['MESSAGE'] = 'source event'
                fields = compile_fields(rule['match'])
                self.assertIsNotNone(match_fields(fields, entry))
                for key in rule['match']:
                    wrong = dict(entry, **{key.removesuffix('_RE'): 'unrelated'})
                    self.assertIsNone(match_fields(fields, wrong))

    def test_edge_observes_opposite_state_and_exact_interface(self):
        engine = self.engine()
        self.link(engine, interface='veth0')
        self.link(engine)
        self.link(engine)
        self.assertEqual(len(read_history(self.root)), 1)
        self.now += 61
        self.link(engine, 'UP')
        self.link(engine)
        self.assertEqual(len(read_history(self.root)), 2)

    def test_hold_down_history_and_queue_count(self):
        config = {
            'event': {
                'x': {'filter': {'pattern': 'failure'}, 'notify': {'email': ['ops']}}
            }
        }
        engine = self.engine(config)
        for _ in range(100):
            engine.process_message({'MESSAGE': 'failure'})
        records = read_history(self.root)
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]['suppressed'], 99)
        self.assertEqual(self.delivery.queues['email'][0]['record']['suppressed'], 99)
        self.assertEqual(self.delivered, [])
        self.delivery.step('email')
        self.assertEqual(self.delivered[0][0]['suppressed'], 99)

    def test_failure_queues_retry_without_blocking_other_channels(self):
        self.delivery.handlers['email'] = lambda r, t: (_ for _ in ()).throw(OSError())
        self.link(self.engine())
        self.delivery.step('email')
        self.delivery.step('sms')
        self.assertEqual(len(self.delivery.queues['email']), 1)
        self.assertEqual(len(self.delivery.queues['sms']), 0)
        restored = Delivery(
            self.config,
            self.root,
            clock=lambda: self.now,
            handlers=self.delivery.handlers,
        )
        self.assertEqual(restored.queues['email'][0]['attempts'], 1)
        self.now += 3
        restored.handlers['email'] = lambda r, t: None
        restored.step('email')
        self.assertEqual(restored.queues['email'], [])

    def test_ssh_pam_failure_uses_observed_message(self):
        engine = self.engine({'alert': {'failed': {'type': 'login-failed'}}})
        engine.process_message(
            {
                'SYSLOG_IDENTIFIER': 'sshd-session',
                'MESSAGE': 'error: PAM: Authentication failure for igos from 10.10.200.61',
            }
        )
        record = read_history(self.root)[0]
        self.assertEqual(record['object'], 'igos@10.10.200.61')
        self.assertEqual(
            record['message'], 'SSH login failed for igos from 10.10.200.61'
        )
        engine.process_message(
            {
                'SYSLOG_IDENTIFIER': 'sudo',
                'MESSAGE': 'error: PAM: Authentication failure for igos from 10.10.200.61',
            }
        )
        self.assertEqual(len(read_history(self.root)), 1)

    def test_ssh_login_accepts_legacy_and_session_identifiers(self):
        messages = {
            'login-success': 'Accepted keyboard-interactive/pam for igos from 10.10.200.61 port 59372 ssh2',
            'login-failed': 'Failed keyboard-interactive/pam for igos from 10.10.200.61 port 59372 ssh2',
        }
        for type_id, message in messages.items():
            rule = expand('login', {'type': type_id}, self.catalog)
            fields = compile_fields(rule['match'])
            for identifier in ('sshd', 'sshd-session'):
                self.assertIsNotNone(
                    match_fields(
                        fields, {'SYSLOG_IDENTIFIER': identifier, 'MESSAGE': message}
                    )
                )
            for identifier in ('sudo', 'login', 'sshd-other'):
                self.assertIsNone(
                    match_fields(
                        fields, {'SYSLOG_IDENTIFIER': identifier, 'MESSAGE': message}
                    )
                )

    def test_no_sudo_login_or_alert_feedback(self):
        engine = self.engine({'alert': {'login': {'type': 'login-success'}}})
        engine.process_message(
            {
                'SYSLOG_IDENTIFIER': 'sudo',
                'MESSAGE': 'pam_unix(sudo:session): session opened for user root',
            }
        )
        self.assertEqual(read_history(self.root), [])
        engine = self.engine(
            {'event': {'all': {'filter': {'pattern': '.*'}, 'monitor_only': ''}}}
        )
        engine.process_message({'SYSLOG_IDENTIFIER': 'igos-alert', 'MESSAGE': 'hello'})
        self.assertEqual(read_history(self.root), [])

    def test_service_alerts_match_decoded_journal_message_ids(self):
        from uuid import UUID

        for type_id in ('service-start', 'service-stop', 'service-failed'):
            with self.subTest(type_id=type_id):
                rule = expand(
                    'manager',
                    {'type': type_id, 'service': 'igos-wwan-manager.service'},
                    self.catalog,
                )
                entry = dict(rule['match'], MESSAGE='Service transition')
                entry['MESSAGE_ID'] = UUID(entry['MESSAGE_ID'])
                self.assertIsNotNone(match_fields(compile_fields(rule['match']), entry))
                entry['UNIT'] = 'other.service'
                self.assertIsNone(match_fields(compile_fields(rule['match']), entry))

    def test_commit_suppresses_start_but_not_failure(self):
        config = {
            'alert': {
                t: {'type': t, 'service': 'ssh.service'}
                for t in ('service-start', 'service-failed')
            }
        }
        engine = self.engine(config, committing=lambda: True)
        for typ in config['alert']:
            entry = dict(
                self.catalog['types'][typ]['match'],
                UNIT='ssh.service',
                MESSAGE='systemd message',
            )
            engine.process_message(entry)
        self.assertEqual(
            [r['type'] for r in read_history(self.root)], ['service-failed']
        )

    def test_wwan_selector_and_source_severity(self):
        engine = self.engine(
            {'alert': {'w': {'type': 'wwan-bearer-down', 'interface': 'wwan0'}}}
        )
        entry = {
            'SYSLOG_IDENTIFIER': 'igos-wwan-alertbus',
            'MESSAGE': 'lost bearer',
            'WWAN_ALERT_CODE': 'WWAN_BEARER_DOWN',
            'WWAN_ALERT_INTERFACE': '1',
            'WWAN_ALERT_SEVERITY': 'warning',
        }
        engine.process_message(entry)
        entry['WWAN_ALERT_INTERFACE'] = '0'
        engine.process_message(entry)
        self.assertEqual(read_history(self.root)[0]['object'], 'wwan0')
        self.assertEqual(read_history(self.root)[0]['severity'], 'warning')

    def test_sequence_survives_daemon_restart_and_history_is_bounded(self):
        self.link(self.engine())
        history = History(self.root, size=1)
        self.assertEqual(history.sequence, 1)
        engine = Engine(self.config, history, self.delivery, self.catalog)
        self.link(engine)
        self.assertEqual(len(read_history(self.root)), 1)
        self.assertEqual(read_history(self.root)[0]['sequence'], 2)
        self.assertEqual((self.root / 'history.jsonl').stat().st_mode & 0o777, 0o600)

    def test_reboot_and_torn_tail_preserve_history_cursor(self):
        self.link(self.engine())
        identity = self.history.history_id
        with (self.root / 'history.jsonl').open('a') as stream:
            stream.write('{"sequence":')
        with patch('vyos.alerts.record.BOOT_ID', 'new-boot'):
            history = History(self.root)
        self.assertEqual(history.sequence, 1)
        self.assertEqual(history.history_id, identity)
        engine = Engine(self.config, history, self.delivery, self.catalog)
        self.link(engine)
        self.assertEqual([r['sequence'] for r in read_history(self.root)], [1, 2])

    def test_delivery_audit_records_retry_success_and_retention(self):
        self.delivery.history = self.history
        self.link(self.engine())
        self.delivery.handlers['email'] = lambda r, t: (_ for _ in ()).throw(OSError())
        self.delivery.step('email')
        self.now += 3
        self.delivery.handlers['email'] = lambda r, t: None
        self.delivery.step('email')
        records = read_history(self.root)
        self.assertEqual([r.get('result') for r in records[1:]], ['retrying', 'sent'])
        self.assertEqual([r['sequence'] for r in records], [1, 2, 3])
        self.history.size = 1
        self.now += 61
        self.link(self.engine())
        self.assertEqual(len(read_history(self.root)), 1)

    def test_parameters_cannot_be_regex(self):
        with self.assertRaises(ValueError):
            expand('x', {'type': 'interface-down', 'interface': 'eth.*'}, self.catalog)
        rule = expand(
            'x', {'type': 'interface-down', 'interface': 'eth0.1'}, self.catalog
        )
        self.assertIn('eth0\\.1', rule['match']['MESSAGE'])
        with self.assertRaises(ValueError):
            expand('x', {'type': 'login-success', 'interface': 'eth0'}, self.catalog)


    def test_script_only_event_records_and_queues_without_running_script(self):
        config = {'event': {'old': {
            'filter': {'pattern': 'failure', 'syslog_identifier': 'test'},
            'script': {'path': '/config/scripts/old.sh'},
        }}}
        engine = self.engine(config)
        for _ in range(3):
            engine.process_message({'SYSLOG_IDENTIFIER': 'test', 'MESSAGE': 'failure'})
        records = read_history(self.root)
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]['suppressed'], 2)
        self.assertEqual(self.delivered, [])
        self.assertEqual(len(self.delivery.queues['script']), 1)
        self.delivery.step('script')
        self.assertEqual(len(self.delivered), 1)
        self.assertEqual(self.delivered[0][1]['path'], '/config/scripts/old.sh')

    def test_rate_limited_sms_and_summary_have_distinct_audit_records(self):
        self.delivery.history = self.history
        self.config['rate_limit'] = {'sms': '1'}
        engine = self.engine()
        self.link(engine)
        self.delivery.step('sms')
        self.now += 61
        self.link(engine, 'UP')
        self.link(engine)
        self.delivery.step('sms')
        audits = [r for r in read_history(self.root) if r.get('kind') == 'delivery']
        self.assertEqual(audits[-1]['error'], 'RateLimited')
        self.assertEqual(audits[-1]['result'], 'dropped')
        self.now += 3600
        self.delivery.step('sms')
        audits = [r for r in read_history(self.root) if r.get('kind') == 'delivery']
        self.assertTrue(audits[-1]['summary'])
        self.assertEqual(audits[-1]['result'], 'sent')

    def test_idle_window_reset_is_persisted(self):
        self.delivery.status['sms']['sent'] = 20
        self.now += 3600
        self.assertFalse(self.delivery.step('sms'))
        restored = Delivery(
            self.config,
            self.root,
            clock=lambda: self.now,
            handlers=self.delivery.handlers,
        )
        self.assertEqual(restored.status['sms']['sent'], 0)
        self.assertEqual(restored.status['sms']['window'], self.now)

    def test_muted_sms_is_not_sent_or_retried(self):
        self.delivery.history = self.history
        self.config['sms_recipient'] = {
            'oncall': {'number': '+15551234567', 'enabled': False}
        }
        self.delivery.handlers['sms'] = self.delivery.sms
        self.link(self.engine())
        # No system modem is needed to mute an already queued notification.
        self.delivery.step('sms')
        self.assertEqual(self.delivery.queues['sms'], [])
        self.assertEqual(self.delivery.status['sms']['sent'], 0)
        self.assertEqual(self.delivery.status['sms']['last_result']['result'], 'muted')
        outcomes = [r for r in read_history(self.root) if r.get('kind') == 'delivery']
        self.assertEqual(outcomes[-1]['result'], 'muted')
        self.assertEqual(outcomes[-1]['recipient'], {
            'name': 'oncall', 'number': '+15551234567',
        })

    def test_sms_uses_only_system_interface(self):
        module = types.ModuleType('vyos.utils.wwan.wwan_client')
        client = MagicMock()
        client.send_sms = AsyncMock(return_value={'status': 'sent'})
        client.is_connected = AsyncMock(return_value=True)
        context = MagicMock()
        context.__aenter__ = AsyncMock(return_value=client)
        context.__aexit__ = AsyncMock(return_value=False)
        module.WWANClient = MagicMock(return_value=context)
        self.config['sms_recipient'] = {
            'ops': {'number': '+15551234567', 'enabled': True}
        }
        self.config['_wwan'] = ['wwan0']
        record = {'hostname': 'router', 'severity': 'info', 'message': 'test'}
        with patch.dict(sys.modules, {'vyos.utils.wwan.wwan_client': module}):
            self.config['sms_interface'] = 'wwan1'
            self.config['sms_recipient']['ops']['interface'] = 'wwan2'
            self.delivery.sms(record, 'ops')
            client.send_sms.assert_awaited_once_with(1, '+15551234567', '[router] INFO test')
            for message in ('x' * 500, '[]' * 200, 'é😀^{}\\~|`' * 100):
                with self.subTest(message=message[:12]):
                    self.delivery.sms(dict(record, message=message), 'ops')
                    text = client.send_sms.call_args.args[2]
                    self.assertTrue(text.startswith('[router] INFO '))
                    self.assertLessEqual(sum(2 if c in '[]' else 1 for c in text), 160)
                    self.assertTrue(all(32 <= ord(c) < 127 for c in text))
                    self.assertFalse(set(text) & set('^{}\\~|`'))
            client.is_connected.assert_not_called()
            del self.config['sms_interface']
            with self.assertRaisesRegex(RuntimeError, 'No system SMS interface'):
                self.delivery.sms(record, 'ops')
            client.is_connected.assert_not_called()

    def test_sms_cap_and_summary_survive_restart(self):
        self.config['rate_limit'] = {'sms': '1'}
        engine = self.engine()
        for _ in range(3):
            self.link(engine, 'UP')
            self.link(engine)
            self.now += 61
        for _ in range(3):
            self.delivery.step('sms')
        self.assertEqual(len(self.delivered), 1)
        self.assertEqual(self.delivery.status['sms']['summary']['count'], 2)
        restored = Delivery(
            self.config,
            self.root,
            clock=lambda: self.now,
            handlers=self.delivery.handlers,
        )
        self.now += 3600
        restored.step('sms')
        self.assertEqual(
            self.delivered[-1][0]['message'], '2 alerts suppressed, see history'
        )
        self.assertEqual(restored.status['sms']['sent'], 1)

    def test_expiry_and_overflow_keep_critical_longest(self):
        self.link(self.engine())
        item = self.delivery.queues['email'][0]
        # Fill the bounded queue without doing 1000 disk commits.
        self.delivery.queues['email'] = [dict(item, id=str(i)) for i in range(1000)]
        self.delivery.queues['email'][0]['record'] = dict(
            item['record'], severity='info'
        )
        self.delivery.enqueue(item['record'], {'notify': {'email': ['ops']}})
        self.assertEqual(len(self.delivery.queues['email']), 1000)
        self.assertTrue(
            all(
                q['record']['severity'] == 'critical'
                for q in self.delivery.queues['email']
            )
        )
        self.assertEqual(self.delivery.status['email']['dropped'], 1)
        self.now += 86401
        self.delivery.step('email')
        self.assertEqual(self.delivery.queues['email'], [])
        self.assertEqual(self.delivery.status['email']['expired'], 1000)

    def test_script_gets_fresh_environment_and_original_message(self):
        record = {
            'id': 'id',
            'type': 'custom',
            'severity': 'warning',
            'object': 'x',
            'state': '',
            'message': 'summary',
            'log': {'MESSAGE': 'source'},
        }
        target = {
            'path': '/config/scripts/test.sh',
            'environment': {'TEST': {'value': 'value'}},
        }
        script_root = self.root / 'scripts'
        script_root.mkdir()
        script = script_root / 'test.sh'
        script.write_text('#!/bin/sh\nexit 0\n')
        script.chmod(0o700)
        target['path'] = str(script)
        with (
            patch('vyos.alerts.delivery.subprocess.Popen') as popen,
        ):
            popen.return_value.wait.return_value = 0
            self.delivery.script(record, target)
            first = popen.call_args.kwargs['env']
            self.delivery.script(dict(record, log={'MESSAGE': 'another'}), target)
            second = popen.call_args.kwargs['env']
            self.assertEqual(first['message'], 'source')
            self.assertEqual(second['message'], 'another')
            self.assertEqual(first['ALERT_MESSAGE'], 'summary')
            self.assertIsNot(first, second)
            self.assertNotIn('message', target['environment'])


    def test_email_audit_snapshots_destination_for_failed_and_successful_attempts(self):
        self.delivery.history = self.history
        self.delivery.handlers['email'] = self.delivery.email
        self.link(self.engine())
        recipient = {'email': 'old@example.com', 'subject': '', 'enabled': True}
        module = types.ModuleType('vyos.utils.email')
        module.email_settings = MagicMock(return_value=('active', {'ops': recipient}))
        module.send_mail = MagicMock(side_effect=RuntimeError('synthetic failure'))
        with patch.dict(sys.modules, {'vyos.utils.email': module}):
            self.delivery.step('email')
            recipient['email'] = 'new@example.com'
            self.now += 3
            module.send_mail.side_effect = None
            self.delivery.step('email')
        outcomes = [r for r in read_history(self.root) if r.get('kind') == 'delivery']
        self.assertEqual([r['result'] for r in outcomes], ['retrying', 'sent'])
        self.assertEqual([r['recipient']['email'] for r in outcomes],
                         ['old@example.com', 'new@example.com'])
        self.assertTrue(all(r['recipient']['name'] == 'ops' for r in outcomes))
        self.assertNotIn('_delivery_recipient', read_history(self.root)[0])

    def test_alert_email_body_is_readable_text(self):
        record = {
            'message': 'Interface eth0 is UP',
            'timestamp': '2026-11-30T19:00:00+00:00',
            'hostname': 'router',
            'severity': 'info',
            'type': 'interface-up',
            'object': 'eth0',
            'state': 'up',
            'log': {'MESSAGE': 'RTM_NEWLINK -> eth0, state=UP, mac=aa'},
        }
        recipient = {
            'email': 'ops@example.com',
            'subject': 'Router Alert',
            'enabled': True,
        }
        module = types.ModuleType('vyos.utils.email')
        module.email_settings = MagicMock(return_value=('active', {'ops': recipient}))
        module.send_mail = MagicMock()
        with patch.dict(sys.modules, {'vyos.utils.email': module}):
            self.delivery.email(record, 'ops')
            args = module.send_mail.call_args.args
            self.assertEqual(args[0], ['ops@example.com'])
            self.assertEqual(
                args[1], 'Router Alert [router] INFO: Interface eth0 is UP'
            )
            self.assertEqual(
                args[2],
                (
                    'Interface eth0 is UP\n\nTime: 2026-11-30T19:00:00+00:00\n'
                    'Severity: INFO\nType: interface-up\nObject: eth0\nState: up\n'
                    'Source: RTM_NEWLINK -> eth0, state=UP, mac=aa'
                ),
            )
            self.assertEqual(args[3], 'active')
            self.delivery.email(dict(record, state=''), 'ops')
            self.assertIn('State: N/A', module.send_mail.call_args.args[2])

    def test_mail_headers_and_timeout(self):
        with patch.object(alert_email.subprocess, 'run') as run:
            run.return_value.returncode = 0
            send_mail(['ops@example.com'], 'Subject\r\nBcc: attacker', 'body', 'active')
            self.assertNotIn('\nBcc:', run.call_args.kwargs['input'])
            self.assertEqual(run.call_args.kwargs['timeout'], 30)
            self.assertEqual(run.call_args.args[0][-2:], ['--', 'ops@example.com'][-2:])


# Alert Config


REPO = Path(__file__).resolve().parents[2]


def load(path, name):
    spec = importlib.util.spec_from_file_location(name, REPO / path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def stub(name, **attributes):
    module = types.ModuleType(name)
    module.__dict__.update(attributes)
    return module


class ConfigTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        modules = {
            'vyos.config': stub('vyos.config', Config=Mock()),
            'vyos.airbag': stub('vyos.airbag', enable=lambda: None),
            'vyos.utils.dict': load('python/vyos/utils/dict.py', 'alert_dict'),
            'vyos.utils.process': stub('vyos.utils.process', call=Mock()),
            'vyos.utils.email': load('python/vyos/utils/email.py', 'alert_email'),
        }
        with (
            patch.dict(sys.modules, modules),
            patch.object(vyos, 'airbag', modules['vyos.airbag'], create=True),
        ):
            self.module = load('src/conf_mode/service_event-handler.py', 'alert_conf')
        self.module.service_conf = Path(self.temp.name) / 'runtime.json'
        self.module.load_catalog = lambda: load_catalog(
            REPO / 'data/alerts/catalog.json'
        )
        self.config = {
            'alert': {
                'x': {
                    'type': 'interface-down',
                    'interface': 'eth0',
                    'notify': {'email': ['ops']},
                }
            },
            '_email': {'profile': 'active', 'recipients': {'ops': {'enabled': True}}},
            '_wwan': ['wwan0'],
        }

    def test_get_config_uses_mangled_keys_and_preserves_tag_names(self):
        conf = Mock()
        conf.get_config_dict.return_value = {}
        conf.list_nodes.return_value = []
        conf.return_value.return_value = None
        self.module.get_config(conf)
        self.assertEqual(
            conf.get_config_dict.call_args.kwargs['key_mangling'], ('-', '_')
        )
        self.assertTrue(
            conf.get_config_dict.call_args.kwargs['no_tag_node_value_mangle']
        )

    def test_legacy_configuration_does_not_read_email_settings(self):
        conf = Mock()
        conf.get_config_dict.return_value = {
            'event': {
                'old': {
                    'filter': {'pattern': 'failure'},
                    'script': {'path': '/config/scripts/old.sh'},
                }
            }
        }
        conf.list_nodes.return_value = []
        conf.return_value.return_value = None
        with patch.object(self.module, 'email_settings') as settings:
            config = self.module.get_config(conf)
            settings.assert_not_called()
        self.module.verify(config)
        del config['event']['old']['script']
        with self.assertRaisesRegex(
            ConfigError, 'requires script path, notify or monitor-only'
        ):
            self.module.verify(config)

    def test_system_sms_recipients_are_loaded_for_alert_runtime(self):
        conf = Mock()
        conf.get_config_dict.return_value = {'alert': {'x': {'type': 'login-failed'}}}
        conf.exists.return_value = True
        conf.list_nodes.side_effect = lambda path: (
            ['on-call'] if path == ['system', 'sms', 'recipient'] else ['wwan0']
        )
        conf.return_value.side_effect = lambda path: (
            '+15551234567' if path[-1] == 'number' else 'wwan0'
        )
        config = self.module.get_config(conf)
        self.assertEqual(
            config['sms_recipient'],
            {
                'on-call': {
                    'number': '+15551234567',
                    'enabled': True,
                }
            },
        )
        self.assertEqual(config['sms_interface'], 'wwan0')
        self.module.generate(config)
        self.assertEqual(
            json.loads(self.module.service_conf.read_text())['sms_interface'], 'wwan0'
        )
        self.assertEqual(
            json.loads(self.module.service_conf.read_text())['sms_recipient'],
            config['sms_recipient'],
        )

    def test_sms_recipient_is_disabled_without_enable_leaf(self):
        from vyos.alerts.sms import sms_recipients

        conf = Mock()
        conf.list_nodes.return_value = ['muted']
        conf.return_value.side_effect = lambda path: (
            '+15551234567' if path[-1] == 'number' else None
        )
        conf.exists.return_value = False
        self.assertFalse(sms_recipients(conf)['muted']['enabled'])

    def test_system_sms_rejects_referenced_deletion_and_invalid_modem(self):
        modules = {
            'vyos.config': stub('vyos.config', Config=Mock()),
            'vyos.configdep': stub(
                'vyos.configdep', set_dependents=Mock(), call_dependents=Mock()
            ),
        }
        with patch.dict(sys.modules, modules):
            module = load('src/conf_mode/system_sms.py', 'system_sms_test')
        config = {'recipients': {}, 'interfaces': ['wwan0'], 'references': ['ops']}
        with self.assertRaises(ConfigError):
            module.verify(config)
        config['recipients']['ops'] = {'number': '+15551234567'}
        with self.assertRaises(ConfigError):
            module.verify(config)
        config['interface'] = 'wwan0'
        module.verify(config)
        config['interface'] = 'wwan9'
        with self.assertRaises(ConfigError):
            module.verify(config)
        config['interface'] = 'eth0'
        with self.assertRaises(ConfigError):
            module.verify(config)
        config['interface'] = 'wwan0'
        module.verify(config)
        module.apply(config)
        modules['vyos.configdep'].call_dependents.assert_called_once()

    def test_system_sms_refreshes_gateways_and_checks_inbound_references(self):
        dependents = Mock()
        modules = {
            'vyos.config': stub('vyos.config', Config=Mock()),
            'vyos.configdep': stub(
                'vyos.configdep', set_dependents=dependents, call_dependents=Mock()
            ),
        }
        with patch.dict(sys.modules, modules):
            module = load('src/conf_mode/system_sms.py', 'system_sms_contacts_test')
        conf = Mock()
        conf.list_nodes.side_effect = lambda path: {
            ('interfaces', 'wwan'): ['wwan0'],
            ('system', 'sms', 'recipient'): ['alice'],
        }.get(tuple(path), [])
        conf.exists.side_effect = lambda path: path[-1] == 'sms-command'
        conf.return_value.side_effect = lambda path: (
            '+15555551234' if path[-1] == 'number' else None
        )
        conf.get_config_dict.return_value = {'allow_recipient': ['alice']}
        config = module.get_config(conf)
        module.verify(config)  # Inbound-only use needs no outbound modem/enable.
        dependents.assert_any_call('sms_command', conf, 'wwan0')
        config['recipients'].clear()
        with self.assertRaises(ConfigError):
            module.verify(config)

    def test_recipient_deletion_or_missing_active_profile_is_rejected(self):
        self.module.verify(self.config)
        self.config['_email']['recipients'].clear()
        with self.assertRaises(ConfigError):
            self.module.verify(self.config)
        self.config['_email']['recipients']['ops'] = {}
        self.config['_email']['profile'] = None
        with self.assertRaises(ConfigError):
            self.module.verify(self.config)

    def test_sms_modem_deletion_and_reserved_environment_are_rejected(self):
        self.config['sms_recipient'] = {'oncall': {'number': '+15555551234'}}
        self.config['sms_interface'] = 'wwan1'
        with self.assertRaises(ConfigError):
            self.module.verify(self.config)
        self.config['sms_interface'] = 'wwan0'
        self.module.verify(self.config)
        self.config['event'] = {
            'custom': {
                'filter': {'pattern': '.*'},
                'script': {
                    'path': '/config/scripts/x.sh',
                    'environment': {'message': {'value': 'x'}},
                },
            }
        }
        with self.assertRaises(ConfigError):
            self.module.verify(self.config)

    def test_all_script_target_forms_accept_legacy_absolute_paths(self):
        for path in ('/tmp/alert.sh', '/usr/libexec/vyos/alert.sh',
                     '/config/scripts/alert.sh'):
            with self.subTest(path=path):
                self.config['alert']['x']['notify']['script'] = [path]
                self.module.verify(self.config)
                del self.config['alert']['x']['notify']['script']
                for form in ({'script': {'path': path}}, {'notify': {'script': [path]}}):
                    self.config['event'] = {'custom': {'filter': {'pattern': '.*'}, **form}}
                    self.module.verify(self.config)
                self.config.pop('event')
        self.config['alert']['x']['notify']['script'] = ['relative.sh']
        with self.assertRaisesRegex(ConfigError, 'Alert script'):
            self.module.verify(self.config)

    def test_runtime_excludes_email_configuration_and_is_private(self):
        self.module.generate(self.config)
        runtime = json.loads(self.module.service_conf.read_text())
        self.assertNotIn('_email', runtime)
        self.assertEqual(self.module.service_conf.stat().st_mode & 0o777, 0o600)
        self.module.apply(self.config)
        self.module.call.assert_called_with(
            'systemctl restart vyos-event-handler.service'
        )
        self.module.generate({})
        self.assertFalse(self.module.service_conf.exists())
        self.module.apply({})
        self.module.call.assert_called_with('systemctl stop vyos-event-handler.service')

    def test_disabled_rule_parameters_are_still_verified(self):
        self.config['alert']['x']['disable'] = ''
        del self.config['alert']['x']['interface']
        with self.assertRaises(ConfigError):
            self.module.verify(self.config)


class RecipientUniquenessTests(unittest.TestCase):
    def test_duplicate_sms_numbers_are_rejected_even_when_muted(self):
        from vyos.alerts.sms import validate_recipients

        recipients = {
            'first': {'number': '+15199917438', 'enabled': True},
            'second': {'number': '15199917438', 'enabled': False},
        }
        with self.assertRaisesRegex(ValueError, 'same number'):
            validate_recipients(recipients, ['wwan0'], 'wwan0')
        recipients['second']['number'] = '+15199917439'
        validate_recipients(recipients, ['wwan0'], 'wwan0')

    def test_duplicate_email_addresses_are_rejected_even_when_muted(self):
        modules = {
            'vyos.config': stub('vyos.config', Config=Mock()),
            'vyos.fips': stub('vyos.fips', reject_feature=Mock()),
            'vyos.configdep': stub('vyos.configdep', set_dependents=Mock(), call_dependents=Mock()),
        }
        with (
            patch.dict(sys.modules, modules),
            patch.object(vyos, 'fips', modules['vyos.fips'], create=True),
        ):
            module = load('src/conf_mode/system_email.py', 'unique_email_test')
        config = {
            'active_profile': None,
            'profiles': {},
            'recipients': {
                'first': {'email': 'Ops@example.com', 'enabled': True},
                'second': {'email': 'ops@EXAMPLE.com', 'enabled': False},
            },
        }
        with self.assertRaisesRegex(ConfigError, 'same address'):
            module.verify(config)
        config['recipients']['second']['email'] = 'other@example.com'
        module.verify(config)


class LegacyRuntimeTests(unittest.TestCase):
    def test_schema_migration_leaves_existing_gui_events_untouched(self):
        from importlib.machinery import SourceFileLoader

        loader = SourceFileLoader(
            'noop_migration', str(REPO / 'src/migration-scripts/igos/1-to-2')
        )
        spec = importlib.util.spec_from_loader(loader.name, loader)
        migration = importlib.util.module_from_spec(spec)
        loader.exec_module(migration)
        config = Mock()
        config.exists.return_value = False
        migration.migrate(config)
        config.exists.assert_called_once_with(
            ['service', 'https', 'api', 'keys', 'id', 'myid', 'key']
        )
        config.set.assert_not_called()
        config.delete.assert_not_called()


class OpModeTests(unittest.TestCase):
    def setUp(self):
        with patch.dict(sys.modules, {'vyos.opmode': stub('vyos.opmode')}):
            self.module = load('src/op_mode/event_handler.py', 'alert_op')
        self.module.load_catalog = lambda: load_catalog(
            REPO / 'data/alerts/catalog.json'
        )


    def test_raw_catalog_exposes_gui_fields_only(self):
        catalog = load_catalog(REPO / 'data/alerts/catalog.json')
        result = self.module.show(True, types=True)
        self.assertEqual(result['version'], catalog['version'])
        allowed = {
            'id', 'description', 'category', 'severity', 'parameters',
            'deprecated', 'high_volume',
        }
        for definition in result['types']:
            with self.subTest(type=definition['id']):
                self.assertFalse(set(definition) - allowed)
                source = catalog['types'][definition['id']]
                self.assertEqual(definition['description'], source['description'])
                self.assertEqual(definition['category'], source['category'])
                self.assertEqual(definition['severity'], source['severity'])
                self.assertEqual(set(definition['parameters']), set(source.get('parameters', {})))
                for name, parameter in definition['parameters'].items():
                    self.assertEqual(parameter, {
                        'required': bool(source['parameters'][name].get('required', False))
                    })
                for flag in ('deprecated', 'high_volume'):
                    if flag in source:
                        self.assertEqual(definition[flag], source[flag])
        # The matching engine keeps its complete definitions.
        self.assertIn('match', catalog['types']['interface-up'])
        self.assertIn('edge', catalog['types']['interface-up'])


    def test_raw_alerts_show_latest_result_and_keep_diagnostic_retry_history(self):
        with tempfile.TemporaryDirectory() as root:
            self.module.ROOT = Path(root)
            history = History(root)
            history.append({
                'id': 'alert', 'kind': 'alert', 'severity': 'warning',
                'rule': 'wan-down', 'type': 'interface-down', 'category': 'interface',
                'message': 'WAN lost', 'timestamp': 'event-time',
                'object': 'wwan0', 'log': {'MESSAGE': 'internal log'},
            })
            for identifier, result, at in (
                ('retry', 'retrying', 'first-attempt'), ('sent', 'sent', 'sent-time')
            ):
                history.append({
                    'id': identifier, 'kind': 'delivery', 'alert_id': 'alert',
                    'channel': 'email:kota', 'recipient': {
                        'name': 'kota', 'address': 'kota@example.com',
                    }, 'result': result, 'at': at,
                    'error': 'ValueError' if result == 'retrying' else None,
                })
            # A page containing only a late delivery still includes its parent alert.
            page = self.module.show(True, since=2, count=1)
            self.assertNotIn('records', page)
            self.assertEqual(page['next_since'], 3)
            self.assertEqual(len(page['alerts']), 1)
            alert = page['alerts'][0]
            self.assertEqual(alert['alert_name'], 'wan-down')
            self.assertEqual(alert['alert_type'], 'interface-down')
            self.assertEqual(alert['alert_category'], 'interface')
            self.assertEqual(alert['timestamp'], 'event-time')
            self.assertNotIn('log', alert)
            self.assertEqual(set(alert), {'id', 'alert_name', 'alert_type', 'alert_category', 'timestamp', 'severity', 'message', 'deliveries'})
            self.assertEqual(alert['deliveries'], [
                {'channel': 'email', 'recipient': 'kota', 'result': 'sent', 'error': None},
            ])
            diagnostics = self.module.show(True, deliveries=True)
            self.assertEqual([r['result'] for r in diagnostics['records']], ['sent', 'retrying'])

    def test_latest_results_are_separate_by_channel_recipient_and_sequence(self):
        records = [
            {'id': 'a', 'sequence': 1, 'rule': 'test', 'timestamp': 'now',
             'severity': 'info', 'message': 'test', 'suppressed': 0},
        ]
        for sequence, channel, result in (
            (2, 'email:kota', 'retrying'), (3, 'sms:kota', 'sent'),
            (4, 'email:alice', 'muted'), (5, 'email:kota', 'sent'),
        ):
            records.append({
                'id': str(sequence), 'sequence': sequence, 'kind': 'delivery',
                'alert_id': 'a', 'channel': channel, 'result': result,
                'error': 'RuntimeError' if result == 'retrying' else None,
            })
        grouped = self.module._group_alerts(records, list(reversed(records)))
        self.assertEqual(grouped[0]['deliveries'], [
            {'channel': 'email', 'recipient': 'kota', 'result': 'sent', 'error': None},
            {'channel': 'sms', 'recipient': 'kota', 'result': 'sent', 'error': None},
            {'channel': 'email', 'recipient': 'alice', 'result': 'muted', 'error': None},
        ])
        with tempfile.TemporaryDirectory() as root:
            self.module.ROOT = Path(root)
            history = History(root)
            for record in records:
                history.append(record)
            text = self.module.show(False)
            self.assertEqual(text.count('email:kota:'), 1)
            self.assertIn('email:kota: sent', text)
            self.assertNotIn('retrying', text)

    def test_raw_alerts_include_empty_deliveries_and_hide_internal_fields(self):
        records = [{
            'id': 'a', 'kind': 'alert', 'sequence': 1, 'boot_id': 'boot',
            'hostname': 'router', 'object': 'eth0', 'state': 'up',
            'type': 'interface-up', 'category': 'interface', 'log': {'MESSAGE': 'source'},
            'timestamp': 'now', 'severity': 'info', 'rule': 'eth0-up',
            'message': 'Interface eth0 is up', 'suppressed': 0,
        }]
        self.assertEqual(self.module._group_alerts(records, records), [{
            'id': 'a', 'timestamp': 'now', 'severity': 'info',
            'alert_name': 'eth0-up', 'alert_type': 'interface-up', 'alert_category': 'interface',
            'message': 'Interface eth0 is up', 'suppressed': 0, 'deliveries': [],
        }])


    def test_paging_uses_persistent_sequence_and_includes_delivery_outcomes(self):
        with tempfile.TemporaryDirectory() as root:
            self.module.ROOT = Path(root)
            history = History(root)
            history.append({'id': 'a', 'kind': 'alert', 'severity': 'info'})
            history.append(
                {'id': 'd', 'kind': 'delivery', 'alert_id': 'a', 'result': 'sent'}
            )
            result = self.module.show(True, since=1, deliveries=True)
            self.assertEqual(result['records'][0]['sequence'], 2)
            self.assertEqual(result['history_id'], history.history_id)
            self.assertEqual(result['first_sequence'], 1)

    def test_raw_alert_order_uses_event_sequence_not_delivery_sequence(self):
        with tempfile.TemporaryDirectory() as root:
            self.module.ROOT = Path(root)
            history = History(root)
            # Deliberately use non-monotonic timestamps: ordering follows sequence.
            history.append({'id': 'old', 'kind': 'alert', 'severity': 'info', 'timestamp': 'later-clock'})
            history.append({'id': 'new', 'kind': 'alert', 'severity': 'info', 'timestamp': 'earlier-clock'})
            history.append({
                'id': 'late', 'kind': 'delivery', 'alert_id': 'old',
                'channel': 'email:ops', 'result': 'sent',
            })
            newest = self.module.show(True, count=3)
            self.assertEqual([a['id'] for a in newest['alerts']], ['new', 'old'])
            self.assertEqual(newest['next_since'], 3)
            self.assertEqual(newest['alerts'][1]['deliveries'][0]['result'], 'sent')
            incremental = self.module.show(True, since=0, count=3)
            self.assertEqual([a['id'] for a in incremental['alerts']], ['old', 'new'])
            self.assertEqual(incremental['next_since'], 3)
            late = self.module.show(True, since=2, count=1)
            self.assertEqual([a['id'] for a in late['alerts']], ['old'])
            self.assertEqual(late['next_since'], 3)
            self.assertFalse(late['has_more'])

    def test_cursor_pages_do_not_skip_bursts_or_late_outcomes(self):
        with tempfile.TemporaryDirectory() as root:
            self.module.ROOT = Path(root)
            history = History(root)
            for index in range(5):
                history.append({'id': str(index), 'kind': 'alert', 'severity': 'info'})
            history.append(
                {
                    'id': 'late',
                    'kind': 'delivery',
                    'alert_id': '0',
                    'channel': 'email:ops',
                    'result': 'sent',
                }
            )
            cursor, seen = 0, []
            while True:
                page = self.module.show(True, since=cursor, count=2)
                seen.extend(r['id'] for r in page['alerts'])
                cursor = page['next_since']
                if not page['has_more']:
                    break
            self.assertEqual(seen, ['0', '1', '2', '3', '0', '4'])
            self.assertEqual(self.module.show(True, since=cursor)['next_since'], 6)
            filtered = self.module.show(True, since=5, severity='info')
            self.assertEqual(filtered['alerts'][0]['id'], '0')
            self.assertEqual(filtered['alerts'][0]['deliveries'][0]['result'], 'sent')

    def test_text_history_displays_delivery_results_and_overflow_gap(self):
        with tempfile.TemporaryDirectory() as root:
            self.module.ROOT = Path(root)
            history = History(root, size=1)
            for identifier in ['old', 'new']:
                history.append(
                    {
                        'id': identifier,
                        'kind': 'alert',
                        'severity': 'info',
                        'timestamp': 'now',
                        'rule': 'test',
                        'message': 'link',
                        'suppressed': 0,
                    }
                )
            history.append(
                {
                    'id': 'delivery',
                    'kind': 'delivery',
                    'alert_id': 'new',
                    'channel': 'email:ops',
                    'result': 'retrying',
                    'error': 'OSError',
                }
            )
            self.assertIn('email:ops: retrying (OSError)', self.module.show(False))
            self.assertTrue(self.module.show(True, since=0)['gap'])

    def test_status_has_readable_names_and_window_timestamp(self):
        with tempfile.TemporaryDirectory() as root:
            self.module.ROOT = Path(root)
            (Path(root) / 'status.json').write_text(json.dumps({
                'sms': {'window': 0, 'sent': 2, 'limited': 3, 'depth': 19,
                        'dropped': 1, 'expired': 0, 'last_result': None},
            }))
            result = self.module.show(True, status=True)['sms']
            self.assertEqual(result['rate_limit_window_started_at'], '1970-01-01T00:00:00+00:00')
            self.assertEqual(result['sent_in_current_window'], 2)
            self.assertEqual(result['rate_limited_attempts_total'], 3)
            self.assertEqual(result['pending_deliveries'], 19)
            self.assertNotIn('window', result)
            self.assertIn('pending_deliveries', self.module.show(False, status=True))

    def test_clear_resets_cursor_for_restarts_and_running_daemon(self):
        with tempfile.TemporaryDirectory() as root:
            history = History(root)
            history.sequence = 7
            from vyos.alerts.record import atomic_json

            atomic_json(
                Path(root) / 'state.json',
                {'history_id': history.history_id, 'last_sequence': 7},
            )
            self.module.ROOT = Path(root)
            self.module.clear()
            self.assertEqual(read_history(root), [])
            restarted = History(root)
            self.assertEqual(restarted.sequence, 0)
            self.assertNotEqual(restarted.history_id, history.history_id)
            # The already-running daemon must adopt the new epoch on append.
            history.append({'id': 'new', 'kind': 'alert'})
            self.assertEqual(read_history(root)[0]['sequence'], 1)
            self.assertEqual(history.history_id, restarted.history_id)
            self.assertEqual(History(root).sequence, 1)


# Alert References


class ReferenceTests(unittest.TestCase):
    def setUp(self):
        self.nodes = {
            ('system', 'email', 'recipient', 'ops'),
            ('system', 'email', 'profile', 'smtp'),
            ('system', 'sms', 'recipient', 'ops'),
            ('interfaces', 'wwan', 'wwan0'),
        }
        self.values = {
            ('system', 'email', 'active-profile'): 'smtp',
            ('system', 'sms', 'interface'): 'wwan0',
            ('service', 'event-handler', 'alert', 'test', 'type'): 'wwan-bearer-down',
            ('service', 'event-handler', 'alert', 'test', 'interface'): 'wwan0',
        }
        self.notify = {'email': ['ops'], 'sms': ['ops']}
        self.config = Mock()
        self.config.list_nodes.side_effect = lambda p: ['test'] if p[-1] == 'alert' else []
        self.config.return_values.side_effect = lambda p: self.notify.get(p[-1], [])
        self.config.return_value.side_effect = lambda p: self.values.get(tuple(p))
        self.config.exists.side_effect = lambda p: tuple(p) in self.nodes

    def test_references_resolve_against_proposed_configuration(self):
        verify_references(self.config)

    def test_deleting_email_recipient_is_rejected(self):
        self.nodes.remove(('system', 'email', 'recipient', 'ops'))
        with self.assertRaisesRegex(ConfigError, 'Email recipient ops'):
            verify_references(self.config)

    def test_removing_active_profile_is_rejected(self):
        self.values[('system', 'email', 'active-profile')] = None
        with self.assertRaisesRegex(ConfigError, 'Active email profile'):
            verify_references(self.config)

    def test_deleting_sms_modem_is_rejected(self):
        self.nodes.remove(('interfaces', 'wwan', 'wwan0'))
        with self.assertRaisesRegex(ConfigError, 'System SMS modem'):
            verify_references(self.config)

    def test_deleting_selected_wwan_alert_interface_is_rejected(self):
        self.notify = {}
        self.values.pop(('system', 'sms', 'interface'))
        self.nodes.remove(('interfaces', 'wwan', 'wwan0'))
        with self.assertRaisesRegex(ConfigError, 'WWAN interface wwan0'):
            verify_references(self.config)

    def test_removing_references_in_same_commit_allows_deletion(self):
        self.notify = {}
        self.values = {}
        self.nodes = set()
        verify_references(self.config)


# Alert Scripts


class ScriptPathTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.base = Path(self.temporary.name)
        self.script = self.base / 'legacy.sh'
        self.script.write_text('#!/bin/sh\nexit 0\n')
        self.script.chmod(0o700)

    def test_existing_path_outside_config_scripts_and_symlink_are_allowed(self):
        link = self.base / 'link.sh'
        link.symlink_to(self.script)
        for path in (self.script, link):
            self.assertEqual(validate_script_path(str(path), executable=True), self.script.resolve())

    def test_empty_and_relative_paths_are_rejected(self):
        for path in ('', 'alert.sh', None):
            with self.subTest(path=path), self.assertRaises(ValueError):
                validate_script_path(path)

    def test_execution_requires_existing_executable_file(self):
        self.script.chmod(0o600)
        for path in (self.script, self.base / 'missing.sh', self.base):
            with self.subTest(path=path), self.assertRaises(ValueError):
                validate_script_path(str(path), executable=True)

    def test_delivery_rechecks_target_before_execution(self):
        validate_script_path(str(self.script))
        self.script.unlink()
        delivery = Delivery({}, self.base / 'state')
        with patch('vyos.alerts.delivery.subprocess.Popen') as popen:
            for target in (str(self.script), {'path': str(self.script)}):
                with self.subTest(target=target), self.assertRaises(ValueError):
                    delivery.script({'log': {}}, target)
            popen.assert_not_called()


# Alert Upgrade


class AlertUpgradeTests(unittest.TestCase):
    def test_installer_snapshot_preserves_cursor_and_pending_delivery(self):
        script = Path(__file__).resolve().parents[1] / 'op_mode/image_installer.py'
        tree = ast.parse(script.read_text())
        function = next(n for n in tree.body if isinstance(n, ast.FunctionDef)
                        and n.name == 'migrate_alerts')
        namespace = dict(Path=Path, copytree=shutil.copytree,
                         copy_preserve_owner=shutil.copy2)
        exec(compile(ast.Module(body=[function], type_ignores=[]), str(script), 'exec'),
             namespace)
        with tempfile.TemporaryDirectory() as temporary:
            source = Path(temporary) / 'source'
            target = Path(temporary) / 'image'
            history = History(source)
            record = {'kind': 'alert', 'id': 'pending', 'severity': 'critical',
                      'message': 'Link down', 'suppressed': 0}
            history.append(record)
            delivery = Delivery({}, root=source, history=history)
            delivery.enqueue(record, {'notify': {'email': ['ops']}})
            with patch('vyos.alerts.record.ROOT', source):
                namespace['migrate_alerts'](str(target))
            copied = target / source.relative_to('/')
            self.assertEqual(read_history(copied), read_history(source))
            self.assertEqual((copied / 'state.json').read_bytes(),
                             (source / 'state.json').read_bytes())
            self.assertEqual(copied.stat().st_mode & 0o777, 0o700)
            restored = Delivery({}, root=copied)
            self.assertEqual(restored.queues['email'], delivery.queues['email'])
            resumed = History(copied)
            resumed.append(dict(record, id='next'))
            self.assertGreater(read_history(copied)[-1]['sequence'], record['sequence'])


# Sms Contacts


class ContactTests(unittest.TestCase):
    def test_resolution_preserves_settings_and_ignores_outbound_enable(self):
        cfg = {'allow_recipient': ['alice', 'bob'], 'password_hash': 'secret',
               'privileged': {'allow_recipient': ['alice'], 'verb': ['reset']}}
        original = copy.deepcopy(cfg)
        contacts = {'alice': {'number': '+15555551234', 'enabled': False},
                    'bob': {'number': '+15555555678', 'enabled': True}}
        resolved = resolve_command_recipients(cfg, contacts)
        self.assertEqual(resolved['allow_from'], ['+15555551234', '+15555555678'])
        self.assertEqual(resolved['privileged']['allow_from'], ['+15555551234'])
        self.assertEqual(resolved['privileged']['verb'], ['reset'])
        self.assertEqual(cfg, original)
        contacts['alice']['number'] = '+15555559999'
        self.assertNotEqual(resolve_command_recipients(cfg, contacts), resolved)

    def test_invalid_references_and_permissions_rejected(self):
        for cfg, contacts in [
            ({'allow_recipient': ['missing']}, {}),
            ({'allow_recipient': ['alice']}, {'alice': {'number': '5551234'}}),
            ({'allow_recipient': []}, {}),
            ({'allow_recipient': ['alice'], 'privileged': {'allow_recipient': ['bob']}}, {}),
            ({'allow_recipient': ['alice'], 'allow_from': ['+15555551234']}, {}),
        ]:
            with self.subTest(cfg=cfg), self.assertRaises(ValueError):
                resolve_command_recipients(cfg, contacts)


class MigrationChainTests(unittest.TestCase):
    def test_declared_version_has_a_complete_migration_chain(self):
        self.root = Path(__file__).resolve().parents[2]
        version_file = self.root / 'interface-definitions/include/version/igos-version.xml.i'
        version = int(re.search(r"version='(\d+)'", version_file.read_text())[1])
        steps = {
            tuple(map(int, match.groups()))
            for path in (self.root / 'src/migration-scripts/igos').iterdir()
            if (match := re.fullmatch(r'(\d+)-to-(\d+)', path.name))
        }
        self.assertEqual(steps, {(number, number + 1) for number in range(version)})


# Generate Test Email


class TestEmailCommandTests(unittest.TestCase):
    def setUp(self):
        self.config = {
            'active_profile': 'alerts',
            'profiles': {'alerts': {}},
            'recipients': {
                'ops': {'email': 'ops@example.com', 'subject': 'Router', 'enabled': True},
                'backup@example.com': {'enabled': True},
                'muted': {'email': 'muted@example.com', 'enabled': False},
            },
        }
        owner = types.ModuleType('system_email')
        owner.get_config = Mock(return_value=self.config)
        defaults = types.ModuleType('vyos.defaults')
        defaults.directories = {'conf_mode': '/unused/conf_mode'}
        sender = types.ModuleType('vyos.utils.email')
        self.send = sender.send_mail = Mock()
        path = Path(__file__).resolve().parents[1] / 'op_mode/generate_test_email.py'
        spec = importlib.util.spec_from_file_location('test_email_command', path)
        self.command = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, {
            'system_email': owner, 'vyos.defaults': defaults, 'vyos.utils.email': sender,
        }), patch.object(sys, 'path', list(sys.path)):
            spec.loader.exec_module(self.command)

    def run_command(self, message=''):
        output = io.StringIO()
        with contextlib.redirect_stdout(output), self.assertRaises(SystemExit) as exit_result:
            self.command.send_test_email(message)
        return exit_result.exception.code, output.getvalue()

    def test_only_enabled_recipients_use_selected_profile_and_plain_body(self):
        code, output = self.run_command('Test event')
        self.assertEqual(code, 0)
        self.assertEqual(self.send.call_count, 2)
        first, second = self.send.call_args_list
        self.assertEqual(first.args[0], ['ops@example.com'])
        self.assertEqual(first.args[1], 'Router: Operational Test Message')
        self.assertIn('Custom Message:\nTest event', first.args[2])
        self.assertNotIn('Subject:', first.args[2])
        self.assertNotIn('To:', first.args[2])
        self.assertEqual(first.args[3], 'alerts')
        self.assertEqual(second.args[0], ['backup@example.com'])
        self.assertEqual(second.args[1], 'VyOS Notification: Operational Test Message')
        self.assertIn('Successfully delivered 2 of 2 emails.', output)


    def test_failed_send_does_not_prevent_other_recipients(self):
        self.send.side_effect = [RuntimeError('synthetic failure'), None]
        code, output = self.run_command()
        self.assertEqual(code, 0)
        self.assertEqual(self.send.call_count, 2)
        self.assertIn('Successfully delivered 1 of 2 emails.', output)


    def test_invalid_destination_is_skipped(self):
        self.config['recipients']['ops']['email'] = 'invalid'
        code, output = self.run_command()
        self.assertEqual(code, 0)
        self.send.assert_called_once()
        self.assertIn('Skipping recipient [ops]', output)

    def test_missing_profile_or_enabled_recipients_does_not_send(self):
        for overrides in ({'active_profile': None}, {'profiles': {}}, {'recipients': {}}):
            with self.subTest(overrides=overrides):
                original = self.config.copy()
                self.config.update(overrides)
                code, _ = self.run_command()
                self.assertEqual(code, 1)
                self.send.assert_not_called()
                self.config.clear()
                self.config.update(original)


class SmtpConfigurationTests(unittest.TestCase):
    def test_generated_profiles_inherit_thirty_second_network_timeout(self):
        source = Path(__file__).resolve().parents[1] / 'conf_mode/system_email.py'
        function = next(node for node in ast.parse(source.read_text()).body
                        if isinstance(node, ast.FunctionDef) and node.name == 'generate')
        with tempfile.TemporaryDirectory() as directory:
            config_file = Path(directory) / 'msmtprc'
            namespace = {
                'os': os, 'CONFIG_DIR': directory,
                'OAUTH_DIR': str(Path(directory) / 'oauth'),
                'CONFIG_FILE': str(config_file),
                'cleanup_oauth': Mock(), 'generate_oauth_profile': Mock(),
                'SYSTEM_CA_DIR': directory, 'DEFAULT_CA_BUNDLE': '/etc/ssl/certs/ca-certificates.crt',
                'OAUTH_HELPER': '/unused/oauth-helper',
            }
            module = ast.fix_missing_locations(ast.Module(body=[function], type_ignores=[]))
            exec(compile(module, str(source), 'exec'), namespace)
            for authentication in ('password', 'oauth2'):
                with self.subTest(authentication=authentication):
                    profile = {
                        'smtp_host': 'smtp.example.com', 'port': 587,
                        'from_email': 'router@example.com', 'security': 'starttls',
                        'validate_cert': True, 'ca_file': None,
                        'authentication': authentication, 'username': 'router@example.com',
                        'password': 'synthetic', 'oauth2': {},
                    }
                    namespace['generate']({'active_profile': 'alerts', 'profiles': {'alerts': profile}})
                    lines = config_file.read_text().splitlines()
                    self.assertEqual(lines.count('timeout 30'), 1)
                    self.assertLess(lines.index('defaults'), lines.index('timeout 30'))
                    self.assertLess(lines.index('timeout 30'), lines.index('account alerts'))
                    self.assertIn('account default : alerts', lines)
                    self.assertEqual(config_file.stat().st_mode & 0o777, 0o600)


# Wwan Usage Alerts
# Copyright VyOS maintainers and contributors <maintainers@vyos.io>
# SPDX-License-Identifier: GPL-2.0-or-later


class TestUsageAlertMapping(TestCase):
    def test_usage_events_match_catalog_codes(self):
        path = ROOT / 'python/vyos/utils/wwan/interfaces_wwan_service_manager.py'
        tree = ast.parse(path.read_text())
        source = next(n for n in tree.body if isinstance(n, ast.ClassDef)
                      and n.name == 'ConfigServiceManager')
        names = {'_utc_now_iso', '_normalize_severity', '_normalize_alert'}
        body = [n for n in source.body if isinstance(n, ast.Assign)
                or (isinstance(n, ast.FunctionDef) and n.name in names)]
        cls = ast.ClassDef(name='ConfigServiceManager', bases=[], keywords=[],
                           body=body, decorator_list=[])
        import uuid
        namespace = {'datetime': datetime, 'uuid': uuid}
        exec(compile(ast.fix_missing_locations(ast.Module(body=[cls], type_ignores=[])),
                     str(path), 'exec'), namespace)
        manager = namespace['ConfigServiceManager']()
        manager._alert_sequence = 0
        events = {
            'data_usage_warning': 'WWAN_USAGE_WARNING',
            'data_usage_limit_reached': 'WWAN_USAGE_LIMIT_EXCEEDED',
        }
        for event_type, expected_code in events.items():
            with self.subTest(event_type=event_type):
                alert = manager._normalize_alert({
                    'type': event_type,
                    'interface_number': 0,
                })
                self.assertEqual(alert['code'], expected_code)
                self.assertEqual(alert['category'], 'usage')


if __name__ == '__main__':
    unittest.main()
