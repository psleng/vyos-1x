"""Same-version reinstall policy without modem or target-only imports."""
import ast
import json
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock
from tabulate import tabulate
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[2]


class _IncorrectValue(Exception):
    """Stand-in for vyos.opmode.IncorrectValue (not a ValueError)."""


class TestForceReinstall(unittest.TestCase):
    def handler(self, name):
        tree = ast.parse((ROOT/'src/op_mode/wwan_firmware.py').read_text())
        method = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == name)
        compatible = {'versions': ['1.0'], 'releases': {'1.0': {'telit_version': 'M0V.060001'}}, 'manufacturer': 'Telit',
                      'vendor': 'telit', 'modem': {}, 'installer': 'uxfp', 'hardware_revision': '1.0'}
        ns = dict(json=json, _firmware_update_lock=nullcontext, _firmware_log=lambda *args: nullcontext(),
                  _log_firmware=Mock(),
                  _get_compatible_firmware=Mock(return_value=compatible),
                  _running_version=Mock(return_value='1.0'), version_key=lambda v: tuple(map(int, v.split('.'))),
                  _get_archive_cache=Mock(return_value=None), FIRMWARE_ROOT='/tmp/unused',
                  prepare_release=Mock(side_effect=lambda *a, **kw: nullcontext({'manifest': {}})),
                  prepare_standalone=Mock(side_effect=lambda *a, **kw: nullcontext({'manifest': {'telit_version': 'native', 'igos_version': '1.0'}})),
                  _get_modem_identity=Mock(return_value={}), get_version_data=lambda: {},
                  _install_firmware_payload=Mock(), print=Mock(), ask_yes_no=Mock(return_value=False), Path=Path,
                  tabulate=tabulate,
                  urlsplit=lambda source: SimpleNamespace(scheme=""),
                  tarfile=SimpleNamespace(TarError=RuntimeError), zipfile=SimpleNamespace(BadZipFile=RuntimeError),
                  vyos=SimpleNamespace(opmode=SimpleNamespace(Error=RuntimeError, DataUnavailable=RuntimeError,
                                                              IncorrectValue=_IncorrectValue)))
        helper_names = {'_resolve_igos_version', '_get_firmware_data', '_raw_firmware', '_format_firmware'}
        helpers = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in helper_names]
        exec(compile(ast.Module(body=[*helpers, method], type_ignores=[]), '<handler>', 'exec'), ns)
        # The terminal check is covered by TestNoTerminalPrompts; route to the mock.
        ns['_confirm'] = lambda question, default=False: ns['ask_yes_no'](question, default=default)
        return ns

    def test_telit_revision_is_not_a_cli_selector(self):
        ns = self.handler('set_firmware')
        with self.assertRaises(_IncorrectValue):
            ns['set_firmware']('M0V.060001', 'wwan0')
        ns['prepare_release'].assert_not_called()

    def test_show_exposes_both_versions_and_completion_uses_igos(self):
        for quiet, raw in ((False, False), (True, False), (False, True)):
            with self.subTest(quiet=quiet, raw=raw):
                ns = self.handler('show_firmware')
                compatible = ns['_get_compatible_firmware'].return_value
                compatible['modem'] = {'manufacturer': 'Telit', 'model': 'FN920C04-WW', 'hardware_revision': '1.10',
                                       'firmware_revision': 'M0V.060001'}
                compatible['releases']['1.0'].update(archive_sha256='digest', release_date='2026-11-01')
                cache = Mock()
                cache.contains.return_value = False
                ns['_get_archive_cache'].return_value = cache
                ns['archive_cache_name'] = lambda release: 'archive.tar'
                result = ns['show_firmware'](raw, 'wwan0', quiet=quiet)
                if raw:
                    self.assertNotIn('firmware_revision', result)
                    self.assertNotIn('running_version', result)
                    self.assertTrue(result['versions'][0]['running'])
                    self.assertEqual(result['versions'][0]['version'], '1.0')
                    self.assertEqual(result['versions'][0]['telit_version'], 'M0V.060001')
                else:
                    if quiet:
                        output = '\n'.join(str(call.args[0]) for call in ns['print'].call_args_list)
                        self.assertEqual(output, '1.0')
                        self.assertIsNone(result)
                    else:
                        ns['print'].assert_not_called()
                        self.assertIn('M0V.060001', result)
                        self.assertIn('1.0', result)
                        self.assertIn('Telit Version', result)
                        self.assertIn('2026-11-01', result)

    def test_delete_uses_igos_version_and_prints_telit_revision(self):
        ns = self.handler('delete_firmware')
        compatible = ns['_get_compatible_firmware'].return_value
        compatible['releases']['1.0']['archive_sha256'] = 'digest'
        cache = Mock()
        cache.contains.return_value = True
        ns['_get_archive_cache'].return_value = cache
        ns['archive_cache_name'] = lambda release: 'archive.tar'
        ns['ask_yes_no'].return_value = True
        ns['delete_firmware']('wwan0', '1.0')
        cache.delete.assert_called_once_with('digest', 'archive.tar')
        ns['print'].assert_any_call('Deleted cached firmware M0V.060001.')

    def test_catalog_same_version_requires_force_including_latest(self):
        for version in ('1.0', 'latest'):
            for force in (False, True):
                with self.subTest(version=version, no_prompt=True):
                    ns = self.handler('set_firmware')
                    ns['ask_yes_no'].return_value = force
                    ns['set_firmware'](version, 'wwan0', no_prompt=True)
                    ns['print'].assert_any_call('Firmware M0V.060001 is already installed.')
                    self.assertEqual(ns['prepare_release'].call_count, int(force))
                    self.assertEqual(ns['_install_firmware_payload'].call_count, int(force))
                    if force:
                        self.assertTrue(ns['_install_firmware_payload'].call_args.kwargs['no_prompt'])

    def downgrade_handler(self, answer):
        ns = self.handler('set_firmware')
        ns['_running_version'] = Mock(return_value='2.0')
        ns['_get_compatible_firmware'].return_value['releases'] = {'1.0': {'telit_version': 'M0V.060001'}, '2.0': {'telit_version': 'M0V.060002'}}
        ns['ask_yes_no'] = Mock(return_value=answer)
        ns['vyos'].opmode.IncorrectValue = _IncorrectValue
        return ns

    def test_downgrade_asks_before_downloading(self):
        for answer in (False, True):
            with self.subTest(answer=answer):
                ns = self.downgrade_handler(answer)
                ns['set_firmware']('1.0', 'wwan0')
                ns['ask_yes_no'].assert_called_once_with('Download and install older firmware M0V.060001?', default=False)
                self.assertEqual(ns['prepare_release'].call_count, int(answer))

    def test_downgrade_without_prompt_is_refused(self):
        ns = self.downgrade_handler(True)
        with self.assertRaisesRegex(_IncorrectValue, 'retry without now'):
            ns['set_firmware']('1.0', 'wwan0', no_prompt=True)
        ns['prepare_release'].assert_not_called()
        ns['ask_yes_no'].assert_not_called()

    def unmapped_handler(self, answer):
        ns = self.handler('set_firmware')
        ns['_running_version'] = Mock(return_value=None)
        ns['_get_compatible_firmware'].return_value['modem'] = {'firmware_revision': 'M0V.060000'}
        ns['ask_yes_no'] = Mock(return_value=answer)
        return ns

    def test_unmapped_running_firmware_with_now_is_refused(self):
        # A replayed old catalog that omits the running release must not downgrade silently.
        ns = self.unmapped_handler(True)
        with self.assertRaisesRegex(_IncorrectValue, 'unmapped firmware M0V.060000.*retry without now'):
            ns['set_firmware']('latest', 'wwan0', no_prompt=True)
        ns['prepare_release'].assert_not_called()
        ns['ask_yes_no'].assert_not_called()

    def test_unmapped_running_firmware_asks_on_terminal(self):
        for answer in (False, True):
            with self.subTest(answer=answer):
                ns = self.unmapped_handler(answer)
                ns['set_firmware']('1.0', 'wwan0')
                ns['ask_yes_no'].assert_called_once_with('Download and install firmware M0V.060001?', default=False)
                self.assertEqual(ns['prepare_release'].call_count, int(answer))

    def test_archive_force_keeps_authentication_and_confirmation(self):
        for force in (False, True):
            ns = self.handler('update_archive')
            ns['ask_yes_no'].return_value = force
            ns['update_archive']('wwan0', '/archive.tar', no_prompt=True)
            ns['prepare_standalone'].assert_called_once_with('/tmp/unused', {}, '/archive.tar', force_unsigned=False)
            ns['print'].assert_any_call('Firmware native is already installed.')
            ns['ask_yes_no'].assert_called_once_with('Would you like to force install the same version?', default=False)
            self.assertEqual(ns['_install_firmware_payload'].call_count, int(force))
            if force:
                self.assertTrue(ns['_install_firmware_payload'].call_args.kwargs['no_prompt'])

    def test_cli_uses_prompts_instead_of_force_options(self):
        root = ET.parse(ROOT/'op-mode-definitions/wwan-firmware.xml.in').getroot()
        self.assertEqual(root.findall('.//node[@name="force"]'), [])
        self.assertEqual(root.findall('.//node[@name="force-unsigned"]'), [])
        self.assertEqual(len(root.findall('.//leafNode[@name="now"]')), 3)

    def test_unsigned_archive_requires_explicit_answer_even_with_now(self):
        from tempfile import NamedTemporaryFile
        for answer in (False, True):
            with self.subTest(answer=answer), NamedTemporaryFile() as archive:
                ns = self.handler('update_archive')
                ns['get_version_data'] = lambda: {'build_type': 'development', 'wwan_firmware_allow_unsigned': True}
                ns['ask_yes_no'].return_value = answer
                ns['update_archive']('wwan0', archive.name, no_prompt=True)
                self.assertEqual(ns['prepare_standalone'].call_count, int(answer))
                if answer:
                    self.assertTrue(ns['prepare_standalone'].call_args.kwargs['force_unsigned'])
                else:
                    ns['_install_firmware_payload'].assert_not_called()


class _InternalError(Exception):
    """Stand-in for vyos.opmode.InternalError."""


class _Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


def _script_functions(names, **namespace):
    """Execute selected wwan_firmware.py functions against a stub namespace."""
    import re
    tree = ast.parse((ROOT/'src/op_mode/wwan_firmware.py').read_text())
    body = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in names]
    ns = dict(re=re, Path=Path, print=Mock(), _log_firmware=Mock(),
              shlex=__import__('shlex'), USB_SETTLE_SECONDS=3.0, USB_WAIT_TIMEOUT=30.0,
              USB_POLL_INTERVAL=0.25, MODEMMANAGER_UNIT='ModemManager.service',
              FLASH_FAILED_RECOVERY='Reboot the router to recover it',
              vyos=SimpleNamespace(opmode=SimpleNamespace(
                  DataUnavailable=RuntimeError, IncorrectValue=_IncorrectValue, InternalError=_InternalError)))
    ns['_say'] = lambda text: ns['print'](text)
    ns['_confirm'] = lambda question, default=False: ns['ask_yes_no'](question, default=default)
    ns.update(namespace)
    ns.setdefault('_firmware_command', lambda command: ns['rc_cmd'](command))
    exec(compile(ast.Module(body=body, type_ignores=[]), '<wwan_firmware>', 'exec'), ns)
    return ns


class TestTflFlashSequence(unittest.TestCase):
    """A failed 9008 flash on 2026-12-09: the dry run ran twice, and the second hit the loader."""

    def install(self, run_installer=None):
        def rc_cmd(command):
            self.commands.append(command)
            return (3, '') if command[0] == 'systemctl' else (0, '')

        self.commands = []
        ports = [Path('/dev/ttyUSB0'), Path('/dev/ttyUSB2')]
        ns = _script_functions(
            {'_install_firmware_payload', '_select_diagnostic_port', '_get_tfl_port', '_get_tfl_diagnostic_port'},
            rc_cmd=rc_cmd, ask_yes_no=Mock(return_value=True),
            shutil=SimpleNamespace(which=lambda name: f'/usr/bin/{name}'),
            _select_wwan_interface=Mock(), _get_usb_device_path=Mock(), _capture_usb_identity=Mock(return_value={}),
            _prepare_firmware_payload=lambda payload, installer: nullcontext(payload),
            _stop_modem_manager_service=Mock(return_value=True), _restore_manager_service=Mock(),
            _ensure_qcserial_kernel_module_loaded=Mock(), _resolve_usb_device=Mock(return_value=Path('/usb')),
            _wait_for_settled_usb_device=Mock(return_value=Path('/usb')),
            _get_modem_serial_ports=Mock(return_value=ports),
            _run_firmware_installer=Mock(side_effect=run_installer))
        firmware = {'payload': Path('/payload'), 'installer': 'tfl'}
        return ns, lambda: ns['_install_firmware_payload'](firmware, 'wwan0', no_prompt=True)

    def test_dry_run_once_then_flash_settled_device(self):
        ns, install = self.install()
        install()
        dry_runs = [command for command in self.commands if '--dry-run' in command]
        self.assertEqual(len(dry_runs), 1)
        ns['_wait_for_settled_usb_device'].assert_called_once()
        self.assertEqual(ns['_run_firmware_installer'].call_args.args[2], Path('/dev/ttyUSB2'))

    def test_failed_flash_explains_recovery_and_keeps_manager_stopped(self):
        def run_installer(installer, payload, port, on_started):
            on_started()
            raise _InternalError('error in hello handshake')

        ns, install = self.install(run_installer)
        with self.assertRaisesRegex(_InternalError, '(?s)hello handshake.*Reboot the router'):
            install()
        ns['_restore_manager_service'].assert_not_called()

    def test_failure_before_flash_restores_manager(self):
        def run_installer(installer, payload, port, on_started):
            raise _InternalError('no diagnostic port')

        ns, install = self.install(run_installer)
        with self.assertRaisesRegex(_InternalError, '^no diagnostic port$'):
            install()
        ns['_restore_manager_service'].assert_called_once_with(True)


class TestUsbSettle(unittest.TestCase):
    def test_waits_until_enumeration_is_stable(self):
        from tempfile import TemporaryDirectory
        clock = _Clock()
        with TemporaryDirectory() as device:
            device = Path(device)
            (device/'devnum').write_text('3\n')

            def sleep(seconds):
                clock.t += seconds
                if clock.t >= 1.0:
                    # the download-mode device re-enumerates once
                    (device/'devnum').write_text('4\n')

            ns = _script_functions(
                {'_wait_for_settled_usb_device'}, time=SimpleNamespace(monotonic=clock, sleep=sleep),
                _resolve_usb_device=Mock(return_value=device), _get_modem_serial_ports=Mock(return_value=[]))
            self.assertEqual(ns['_wait_for_settled_usb_device']({'path': str(device)}), device)
        self.assertGreaterEqual(clock.t, 4.0)

    def test_gives_up_if_device_keeps_re_enumerating(self):
        clock = _Clock()
        devices = iter(Path(f'/usb{n}') for n in range(10**6))

        def sleep(seconds):
            clock.t += seconds

        ns = _script_functions(
            {'_wait_for_settled_usb_device'}, time=SimpleNamespace(monotonic=clock, sleep=sleep),
            _resolve_usb_device=Mock(side_effect=lambda identity, timeout: next(devices)),
            _get_modem_serial_ports=Mock(return_value=[]))
        with self.assertRaisesRegex(RuntimeError, 'kept re-enumerating'):
            ns['_wait_for_settled_usb_device']({'path': '/usb'})


class TestStaleReleaseWork(unittest.TestCase):
    """A dropped session left a work dir that blocked every retry with 'File exists'."""

    def setUp(self):
        import sys
        import types
        from tempfile import TemporaryDirectory
        from unittest.mock import patch
        sys.path.insert(0, str(ROOT/'python'))
        self.addCleanup(sys.path.remove, str(ROOT/'python'))
        try:
            __import__('cracklib')
        except ModuleNotFoundError:
            sys.modules['cracklib'] = types.SimpleNamespace(VeryFascistCheck=lambda value: value)
        from vyos.utils.wwan import interfaces_wwan_firmware as firmware
        self.firmware = firmware
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.modem = {'model': 'FN920C04-WW', 'hardware_revision': '1.10'}
        self.release = {'telit_version': 'M0V.060002', 'archive_sha256': 'digest'}
        self.work = (self.root/firmware.component('telit')/firmware.component('FN920C04-WW')/firmware.component('1.10')
                     / firmware.quote(firmware.native_version('M0V.060002'), safe='.-'))
        self.work.mkdir(parents=True)

        def download(release, work):
            (work/'download.archive').write_bytes(b'archive')
            return work/'download.archive'

        for name, value in (('_download_release_archive', download), ('extract_archive', Mock()),
                            ('validate_manifest', Mock(return_value=(Path('/payload'), {}))),
                            ('print', Mock())):
            patcher = patch.object(firmware, name, value, create=True)
            patcher.start()
            self.addCleanup(patcher.stop)

    def prepare(self):
        return self.firmware.prepare_release(self.root, 'telit', self.modem, self.release, 'tfl', '1.*')

    def test_interrupted_run_is_cleaned_up(self):
        (self.work/'download.archive').write_bytes(b'partial')
        (self.work/'payload').mkdir()
        (self.work/'payload'/'contents.xml').write_text('old')
        with self.prepare():
            self.assertEqual(sorted(p.name for p in self.work.iterdir()), ['download.archive'])
        self.assertFalse(self.work.exists())

    def test_foreign_directory_is_refused_and_kept(self):
        (self.work/'notes.txt').write_text('keep')
        with self.assertRaisesRegex(ValueError, 'not created by a firmware update'):
            with self.prepare():
                pass
        self.assertEqual((self.work/'notes.txt').read_text(), 'keep')


class TestFlashSurvivesInterruption(unittest.TestCase):
    """A dropped SSH session during a flash used to delete the payload and could kill the flasher."""

    def flasher(self, stdout):
        import os
        import signal
        import subprocess
        import threading
        from contextlib import contextmanager
        return _script_functions(
            {'_run_flasher', '_flash_signals_deferred'}, os=os, signal=signal, subprocess=subprocess,
            threading=threading, contextmanager=contextmanager, sys=SimpleNamespace(stdout=stdout),
            syslog=SimpleNamespace(syslog=Mock(), LOG_WARNING=4, LOG_ERR=3))

    def test_hangup_waits_for_flasher_and_its_own_session(self):
        import os
        import signal
        import sys
        import threading
        from tempfile import TemporaryDirectory
        stdout = Mock()
        ns = self.flasher(stdout)
        with TemporaryDirectory() as tmp:
            done = Path(tmp)/'done'
            child = ('import os, time; print(os.getsid(0), flush=True); time.sleep(1); '
                     f'open({str(done)!r}, "w").close()')
            timer = threading.Timer(0.3, os.kill, (os.getpid(), signal.SIGHUP))
            with ns['_flash_signals_deferred']():
                timer.start()
                return_code, unseen = ns['_run_flasher']([sys.executable, '-c', child])
            timer.join()
            self.assertTrue(done.exists())
        self.assertEqual(return_code, 0)
        shown = ''.join(call.args[0] for call in stdout.write.call_args_list)
        self.assertNotEqual(int(shown.split()[0]), os.getsid(0))
        self.assertEqual(unseen, '')

    def test_flasher_output_is_drained_after_terminal_is_gone(self):
        import sys
        stdout = Mock()
        stdout.write.side_effect = OSError(5, 'Input/output error')
        ns = self.flasher(stdout)
        # Far more than a pipe holds: an undrained pipe would block the flasher.
        child = 'import sys; [sys.stdout.write("x" * 1023 + "\\n") for _ in range(1024)]; sys.exit(3)'
        return_code, unseen = ns['_run_flasher']([sys.executable, '-c', child])
        self.assertEqual(return_code, 3)
        self.assertEqual(len(unseen), 1024 * 1024)
        stdout.write.assert_called_once()


class TestNoTerminalPrompts(unittest.TestCase):
    """The HTTP API has no terminal: ask_yes_no() looped forever on EOF while holding the lock."""

    def confirm(self, tty):
        ns = _script_functions(
            {'_confirm'}, sys=SimpleNamespace(stdin=SimpleNamespace(isatty=lambda: tty)),
            ask_yes_no=Mock(return_value=True))
        return ns

    def test_refuses_without_terminal(self):
        ns = self.confirm(tty=False)
        with self.assertRaisesRegex(_IncorrectValue, 'without an interactive terminal'):
            ns['_confirm']('Would you like to force install the same version?')
        ns['ask_yes_no'].assert_not_called()

    def test_asks_on_terminal(self):
        ns = self.confirm(tty=True)
        self.assertTrue(ns['_confirm']('Proceed with firmware installation?'))
        ns['ask_yes_no'].assert_called_once_with('Proceed with firmware installation?', default=False)

    def test_same_version_now_without_terminal_fails_fast(self):
        ns = TestForceReinstall().handler('set_firmware')
        ns['_confirm'] = self.confirm(tty=False)['_confirm']
        with self.assertRaises(_IncorrectValue):
            ns['set_firmware']('latest', 'wwan0', no_prompt=True)
        ns['prepare_release'].assert_not_called()


class TestFirmwareCheckUnmatchedModem(unittest.TestCase):
    """A modem missing from the catalog failed every check: no notices, hourly retries forever."""

    def check(self, results, disabled=()):
        import sys
        import tempfile
        from tempfile import TemporaryDirectory
        from unittest.mock import patch
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        motd = Path(tmp.name)/'motd'
        config = Mock()
        config.exists.side_effect = lambda path: (
            path[:2] == ['interfaces', 'wwan'] and (len(path) == 3 or (path[3:] == ['disable'] and path[2] in disabled)))

        def compatible(interface, catalog_entries):
            result = results[interface]
            if isinstance(result, Exception):
                raise result
            return {'versions': ['1.1', '1.0'], 'releases': {
                '1.0': {'telit_version': 'M0V.060001', 'url': 'http://x/1.0.tar'},
                '1.1': {'telit_version': 'M0V.060002', 'url': 'http://x/1.1.tar'}}}

        ns = _script_functions(
            {'execute_check_firmware'}, tempfile=tempfile, subprocess=Mock(), FIRMWARE_CONFIG=['system'],
            FIRMWARE_MOTD=motd, FIRMWARE_CATALOG_CACHE=Path('/cache'), CELLULAR_FIRMWARE_STATUS='/status',
            cellular_firmware_checks_disabled=lambda config: False, _catalog_url=lambda config: 'http://x/c.json',
            _get_wwan_interfaces=lambda: sorted(results) + list(disabled), _mtime=Mock(side_effect=[1, 2]),
            _load_firmware_catalog=Mock(return_value=[]), _get_compatible_firmware=Mock(side_effect=compatible),
            _running_version=lambda compatible: '1.0', version_key=lambda v: tuple(map(int, v.split('.'))),
            write_status=Mock())
        ns['vyos'].opmode.Error = RuntimeError
        with patch.dict(sys.modules, {'vyos.configquery': SimpleNamespace(ConfigTreeQuery=lambda: config)}):
            ns['execute_check_firmware'](notify=True)
        status = ns['write_status'].call_args
        return status.kwargs, motd.read_text() if motd.exists() else None, ns

    def no_match(self):
        error = RuntimeError('No available firmware JSON map matches Telit LE910C1 hardware revision 1.00')
        error.no_catalog_match = True
        return error

    def test_unmatched_modem_is_not_a_failed_check(self):
        status, motd, _ = self.check({'wwan0': None, 'wwan1': self.no_match()})
        self.assertIsNone(status['error'])
        self.assertEqual(len(status['unmatched']), 1)
        self.assertIn('wwan1', status['unmatched'][0])
        self.assertIn('wwan0', motd)
        self.assertNotIn('wwan1', motd)

    def test_retryable_error_still_writes_other_notices(self):
        status, motd, _ = self.check({'wwan0': None, 'wwan1': RuntimeError('WWAN FSM identity is incomplete')})
        self.assertIn('wwan1', status['error'])
        self.assertIn('wwan0', motd)

    def test_disabled_interface_is_skipped(self):
        status, motd, ns = self.check({'wwan0': None}, disabled=('wwan1',))
        self.assertIsNone(status['error'])
        self.assertEqual([call.args[0] for call in ns['_get_compatible_firmware'].call_args_list], ['wwan0'])


class TestArchiveRootEntry(unittest.TestCase):
    """`tar -C dir .` writes a './' entry first; it rejected every such archive."""

    def setUp(self):
        import sys
        import types
        from tempfile import TemporaryDirectory
        sys.path.insert(0, str(ROOT/'python'))
        self.addCleanup(sys.path.remove, str(ROOT/'python'))
        try:
            __import__('cracklib')
        except ModuleNotFoundError:
            sys.modules['cracklib'] = types.SimpleNamespace(VeryFascistCheck=lambda value: value)
        from vyos.utils.wwan import interfaces_wwan_firmware as firmware
        self.firmware = firmware
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)

    def test_root_directory_entry_is_accepted(self):
        import tarfile
        release = self.tmp/'release'
        release.mkdir()
        (release/'firmware.json').write_text('{}')
        with tarfile.open(self.tmp/'a.tar', 'w') as tar:
            tar.add(release, arcname='.')
        self.assertEqual(tarfile.open(self.tmp/'a.tar').getnames()[0], '.')
        self.firmware.extract_archive(self.tmp/'a.tar', self.tmp/'out')
        self.assertEqual((self.tmp/'out'/'firmware.json').read_text(), '{}')

    def test_file_entry_without_a_name_is_still_rejected(self):
        import io
        import tarfile
        with tarfile.open(self.tmp/'b.tar', 'w') as tar:
            member = tarfile.TarInfo('./')
            member.size = 4
            tar.addfile(member, io.BytesIO(b'evil'))
        with self.assertRaisesRegex(ValueError, 'Unsafe archive path'):
            self.firmware.extract_archive(self.tmp/'b.tar', self.tmp/'out')
