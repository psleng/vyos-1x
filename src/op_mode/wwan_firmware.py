#!/usr/bin/env python3
# Copyright (C) 2024-2026 Perle Systems Limited
# SPDX-License-Identifier: GPL-2.0-or-later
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

import fcntl
import json
import shlex
import os
import re
import shutil
import signal
import subprocess
import sys
import syslog
import tarfile
import tempfile
import threading
import time
import zipfile
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from urllib.parse import urlsplit

from tabulate import tabulate

import vyos.opmode
from vyos.utils.io import ask_yes_no
from vyos.utils.process import rc_cmd
from vyos.utils.wwan.interfaces_wwan_firmware import (
    ArchiveCache,
    archive_cache_name,
    extract_archive,
    parse_catalog,
    prepare_release,
    prepare_standalone,
    revision_rank,
    version_key,
)
from vyos.utils.update_status import CELLULAR_FIRMWARE_MOTD
from vyos.utils.update_status import CELLULAR_FIRMWARE_STATUS
from vyos.utils.update_status import active_config_value
from vyos.utils.update_status import cellular_firmware_checks_disabled
from vyos.utils.update_status import read_status
from vyos.utils.update_status import write_status
from vyos.version import get_version_data

MANAGER_UNIT = 'igos-wwan-manager.service'
MODEMMANAGER_UNIT = 'ModemManager.service'
FIRMWARE_ROOT = Path('/usr/lib/modem')
FIRMWARE_CATALOG_JSON_NAME = 'modem-firmware.json'
FIRMWARE_CATALOG_CACHE = Path('/var/cache/vyos') / FIRMWARE_CATALOG_JSON_NAME
FIRMWARE_ARCHIVE_CACHE = Path('/var/cache/vyos/wwan-firmware')
FIRMWARE_LOCK = Path('/run/lock/igos-wwan-firmware.lock')
FIRMWARE_LOG_DIR = Path('/config')
_FIRMWARE_LOG = ContextVar('wwan_firmware_log', default=None)
FIRMWARE_MOTD = CELLULAR_FIRMWARE_MOTD
FIRMWARE_CONFIG = ['system', 'update-check', 'cellular-firmware']
SYSFS_NET = Path('/sys/class/net')
SYSFS_USB = Path('/sys/bus/usb/devices')
USB_WAIT_TIMEOUT = 30.0
USB_POLL_INTERVAL = 0.25
USB_SETTLE_SECONDS = 3.0
DEFAULT_CACHE_ARCHIVES = 2
DEFAULT_CACHE_SIZE_MIB = 512
FLASH_FAILED_RECOVERY = (
    'Firmware installation failed after the flasher started; cellular service is down.\n'
    'The modem may be in download mode. Reboot the router to recover it, then retry the update.'
)


def _get_archive_cache(retention_only=False):
    """Read committed cache policy independently of image-check enable/disable."""
    from vyos.configquery import ConfigTreeQuery

    config = ConfigTreeQuery()
    base = FIRMWARE_CONFIG + ['cache']
    if retention_only and not config.exists(base + ['enable']):
        return None
    count = int(config.value(base + ['max-archives']) or DEFAULT_CACHE_ARCHIVES)
    size = int(config.value(base + ['max-size']) or DEFAULT_CACHE_SIZE_MIB) * 1024**2
    return ArchiveCache(FIRMWARE_ARCHIVE_CACHE, count, size)


@contextmanager
def _firmware_update_lock():
    with FIRMWARE_LOCK.open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise vyos.opmode.DataUnavailable('Another WWAN firmware operation is running') from error
        yield

def _log_firmware(message):
    """Write immediately; a logging failure must never interrupt a flash."""
    state = _FIRMWARE_LOG.get()
    if state is None or state['failed']:
        return
    try:
        data = message if isinstance(message, bytes) else (str(message) + '\n').encode()
        if state['stream'].write(data) != len(data):
            raise OSError('Incomplete firmware log write')
        state['stream'].flush()
    except OSError as error:
        state['failed'] = True
        syslog.syslog(syslog.LOG_ERR, f'WWAN firmware log write failed: {error}')
        _say(f'WARNING: firmware log write failed: {error}')


@contextmanager
def _firmware_log(interface, target):
    """Keep one complete attempt per file, under the firmware update lock."""
    if not re.fullmatch(r'wwan\d+', interface):
        raise vyos.opmode.IncorrectValue(f'Invalid WWAN interface: {interface}')
    path = FIRMWARE_LOG_DIR / f'igos-wwan-{interface}-firmware.log'
    FIRMWARE_LOG_DIR.mkdir(parents=True, exist_ok=True)
    # Rotate only between attempts; never split a running flasher's transcript.
    for index in range(3, 0, -1):
        previous = path if index == 1 else Path(f'{path}.{index - 1}')
        if previous.exists():
            previous.replace(Path(f'{path}.{index}'))
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, 'wb', buffering=0) as stream:
        token = _FIRMWARE_LOG.set({'stream': stream, 'failed': False})
        started = time.strftime('%Y-%m-%d %H:%M:%S')
        try:
            _log_firmware(f'Update started: {started}; interface={interface}; target={target}')
            _say(f'Firmware log: {path}')
            yield
        except BaseException as error:
            _log_firmware(f'Update failed/cancelled: {type(error).__name__}: {error}')
            raise
        finally:
            try:
                # The journal retains USB disconnect/re-enumeration events even
                # after ModemManager is stopped. Keep these with this attempt.
                result = subprocess.run(
                    ['journalctl', '-k', '-b', '--since', started, '--no-pager'],
                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=10,
                )
                _log_firmware('\nKernel journal for this attempt:')
                _log_firmware(result.stdout)
            except (OSError, subprocess.TimeoutExpired) as error:
                _log_firmware(f'Unable to collect kernel journal: {error}')
            _log_firmware(f'Update attempt ended: {time.strftime("%Y-%m-%d %H:%M:%S")}')
            try:
                stream.flush()
                os.fsync(stream.fileno())
            except OSError as error:
                syslog.syslog(syslog.LOG_ERR, f'WWAN firmware log sync failed: {error}')
            _FIRMWARE_LOG.reset(token)


def _firmware_command(command):
    """Capture diagnostic/validation commands as well as the actual flash."""
    _log_firmware(f'Command: {shlex.join(command)}')
    code, output = rc_cmd(command)
    _log_firmware(output)
    _log_firmware(f'Command exit code: {code}')
    return code, output


def _stop_modem_manager_service(unit=MANAGER_UNIT) -> bool:
    """Stop the manager service and return whether it was active."""
    return_code, _ = rc_cmd(['systemctl', 'is-active', '--quiet', unit])
    if return_code:
        print(f'{unit} is not active; no stop is required.')
        return False

    print(f'Stopping {unit}...')
    try:
        return_code, output = rc_cmd(['systemctl', 'stop', unit])
        if return_code:
            error = output or f'Unable to stop {unit} (exit code {return_code})'
            raise vyos.opmode.InternalError(error)

        return_code, _ = rc_cmd(['systemctl', 'is-active', '--quiet', unit])
        if return_code != 3:
            raise vyos.opmode.InternalError(f'{unit} is not confirmed inactive; operation aborted')
    except (Exception, KeyboardInterrupt):
        # A failed/interrupted stop may already have disconnected bearers.
        _restore_manager_service(True, unit=unit)
        raise

    print(f'{unit} stopped.')
    return True


def _restore_manager_service(was_active: bool, unit=MANAGER_UNIT) -> None:
    """Restart the manager service if it was previously active."""
    if not was_active:
        return

    print(f'Restarting {unit}...')
    return_code, output = rc_cmd(['systemctl', 'start', unit])
    if return_code:
        raise vyos.opmode.InternalError(output or f'Unable to restart {unit} (exit code {return_code})')
    print(f'{unit} restarted.')


def _get_wwan_interfaces() -> list[str]:
    """Return WWAN network interfaces currently exposed by the kernel."""
    return sorted(path.name for path in SYSFS_NET.glob('wwan*') if path.is_dir())


def _select_wwan_interface(interface: str) -> str:
    """Validate and return an explicitly selected WWAN interface."""
    interfaces = _get_wwan_interfaces()
    if not interfaces:
        raise vyos.opmode.DataUnavailable('No WWAN interfaces were detected')

    if interface not in interfaces:
        raise vyos.opmode.IncorrectValue(
            f'WWAN interface {interface} does not exist; available interfaces: {", ".join(interfaces)}'
        )
    print(f'Selected WWAN interface: {interface}')
    return interface


def _get_usb_device_path(interface: str) -> Path:
    """Return the physical USB parent for a WWAN network interface."""
    device_link = SYSFS_NET / interface / 'device'
    try:
        interface_path = device_link.resolve(strict=True)
    except OSError as error:
        raise vyos.opmode.DataUnavailable(f'Unable to resolve the physical device for {interface}: {error}') from error

    usb_device = next(
        (parent for parent in (interface_path, *interface_path.parents) if (parent / 'idVendor').is_file()), None
    )
    if usb_device is None:
        raise vyos.opmode.DataUnavailable(f'Unable to find the physical USB device for {interface}')
    return usb_device


def _capture_usb_identity(usb_device: Path) -> dict[str, str]:
    """Capture identity before teardown; USB serial survives tty renumbering."""
    serial_path = usb_device / 'serial'
    try:
        serial = serial_path.read_text().strip() if serial_path.exists() else ''
    except OSError as error:
        raise vyos.opmode.DataUnavailable(f'Unable to read USB serial for {usb_device}: {error}') from error
    if not serial:
        print('USB serial unavailable; tracking modem by physical USB path.')
    return {'path': str(usb_device.resolve()), 'serial': serial}


def _resolve_usb_device(identity: dict[str, str], timeout: float = USB_WAIT_TIMEOUT) -> Path:
    """Wait for the captured modem and its serial ports after re-enumeration.

    With a captured serial, never fall back to another device at the old path.
    Without one, only the original physical USB location is eligible.
    """
    deadline = time.monotonic() + timeout
    while True:
        matches = []
        if identity['serial']:
            for device in SYSFS_USB.iterdir():
                try:
                    if (device / 'idVendor').is_file() and (device / 'serial').read_text().strip() == identity[
                        'serial'
                    ]:
                        matches.append(device.resolve())
                except OSError:
                    # A device can disappear while sysfs is being read.
                    continue
            matches = sorted(set(matches))
        else:
            device = Path(identity['path'])
            if (device / 'idVendor').is_file():
                matches = [device]
        if len(matches) > 1:
            raise vyos.opmode.DataUnavailable(
                'Multiple USB devices match the captured modem serial; refusing to select a flashing target'
            )
        if matches and _get_modem_serial_ports(matches[0]):
            return matches[0]
        if time.monotonic() >= deadline:
            raise vyos.opmode.DataUnavailable(
                f'Timed out waiting for modem USB device {identity["path"]} and its serial ports after re-enumeration'
            )
        time.sleep(USB_POLL_INTERVAL)


def _get_modem_serial_ports(usb_device: Path) -> list[Path]:
    """Return ttyUSB device nodes belonging to one physical USB modem."""
    names = {path.name for path in usb_device.rglob('ttyUSB*') if path.name.startswith('ttyUSB')}
    ports = [Path('/dev') / name for name in sorted(names)]
    return [port for port in ports if port.exists()]


def _wait_for_settled_usb_device(
    identity: dict[str, str], settle: float = USB_SETTLE_SECONDS, timeout: float = USB_WAIT_TIMEOUT
) -> Path:
    """Wait until the captured modem has kept the same USB enumeration for ``settle`` seconds.

    A modem switching to download mode can re-enumerate more than once; a
    flasher that connects mid re-enumeration fails its handshake.
    """
    deadline = time.monotonic() + timeout
    previous = None
    stable_since = 0.0
    while True:
        device = _resolve_usb_device(identity, timeout=max(0.0, deadline - time.monotonic()))
        try:
            devnum = (device / 'devnum').read_text().strip()
        except OSError:
            devnum = None
        snapshot = (device, devnum, tuple(_get_modem_serial_ports(device)))
        now = time.monotonic()
        if snapshot != previous:
            previous, stable_since = snapshot, now
        elif now - stable_since >= settle:
            return device
        if now >= deadline:
            raise vyos.opmode.DataUnavailable(
                f'Modem USB device {identity["path"]} kept re-enumerating; firmware was not flashed'
            )
        time.sleep(USB_POLL_INTERVAL)


def _get_uxfp_diagnostic_port(firmware_path: Path, usb_device: Path) -> Path:
    """Return the UXFP reported diagnostic port for one physical modem."""
    modem_ports = set(_get_modem_serial_ports(usb_device))
    if not modem_ports:
        raise vyos.opmode.DataUnavailable(f'No serial ports were found below {usb_device}')

    return_code, output = _firmware_command(['uxfp', '--file', str(firmware_path), '--show-diag-ports'])
    if return_code:
        raise vyos.opmode.DataUnavailable(output or 'Unable to query UXFP diagnostic ports')

    reported_ports = {Path(port) for port in re.findall(r'diag port:\s*(/dev/ttyUSB\d+)', output, flags=re.IGNORECASE)}
    matching_ports = sorted(modem_ports & reported_ports)
    if not matching_ports:
        raise vyos.opmode.DataUnavailable(
            f'UXFP did not report a compatible diagnostic port for the selected modem at {usb_device}'
        )
    if len(matching_ports) > 1:
        raise vyos.opmode.DataUnavailable(
            'UXFP reported multiple diagnostic ports for the selected modem: '
            f'{", ".join(str(port) for port in matching_ports)}'
        )

    return matching_ports[0]


def _get_tfl_port(usb_device: Path) -> Path:
    """Return the TFL port of one physical modem: its highest-numbered tty."""
    modem_ports = _get_modem_serial_ports(usb_device)
    if not modem_ports:
        raise vyos.opmode.DataUnavailable(f'No serial ports were found below {usb_device}')
    return max(modem_ports, key=lambda port: int(re.search(r'\d+$', port.name).group()))


def _get_tfl_diagnostic_port(firmware_path: Path, usb_device: Path) -> Path:
    """Validate the TFL package against an explicitly selected modem port."""
    diagnostic_port = _get_tfl_port(usb_device)

    # TFL requires --force whenever --port is explicit, including dry runs.
    # Publisher trust and modem model/revision were checked before this point.
    return_code, output = _firmware_command([
        'tfl', str(firmware_path), '--port', str(diagnostic_port), '--force', '--dry-run', '--debug'
    ])
    if return_code:
        raise vyos.opmode.IncorrectValue(output or 'TFL firmware compatibility validation failed')

    return diagnostic_port


def _catalog_url(config=None) -> str:
    # Without a config object, use a single-value lookup: loading the whole
    # running config dominated GraphQL show_firmware response time
    url = config.value(FIRMWARE_CONFIG + ['url']) if config else active_config_value(FIRMWARE_CONFIG + ['url'])
    return url or get_version_data().get('wwan_firmware_map_url', '')


def _load_firmware_catalog(refresh: bool | None = True) -> list[dict[str, object]]:
    """Authenticate online or same-source cached catalogs before use.

    refresh=False: cached catalog only. refresh=None: cached catalog while
    the check daemon's last attempt is fresh (vyos.utils.update_status),
    else download. refresh=True: download. Every download is recorded in
    the status file.
    """
    from vyos.utils.wwan.interfaces_wwan_firmware import load_catalog

    url = _catalog_url()
    try:
        if refresh is False:
            return load_catalog(url, FIRMWARE_CATALOG_CACHE, parse_catalog, refresh=False)
        if refresh is None and read_status(CELLULAR_FIRMWARE_STATUS, url) is not None:
            try:
                return load_catalog(url, FIRMWARE_CATALOG_CACHE, parse_catalog, refresh=False)
            except (OSError, ValueError, KeyError, TypeError):
                pass
        cached_before = _mtime(FIRMWARE_CATALOG_CACHE)
        try:
            entries = load_catalog(url, FIRMWARE_CATALOG_CACHE, parse_catalog, refresh=True)
        except (OSError, ValueError, KeyError, TypeError) as error:
            write_status(CELLULAR_FIRMWARE_STATUS, url, error=str(error))
            raise
        # load_catalog() silently falls back to the cached copy on a download
        # failure; only an updated cache counts as a fresh check
        refreshed = _mtime(FIRMWARE_CATALOG_CACHE) != cached_before
        write_status(CELLULAR_FIRMWARE_STATUS, url, error=None if refreshed else 'catalog download failed')
        return entries
    except (OSError, ValueError, KeyError, TypeError) as error:
        from urllib.error import HTTPError, URLError

        if isinstance(error, HTTPError):
            prefix = 'HTTP Error'
        elif isinstance(error, TimeoutError) or isinstance(getattr(error, 'reason', None), TimeoutError):
            prefix = 'Timeout error'
        elif isinstance(error, URLError):
            prefix = 'Connecting error'
        else:
            prefix = 'Unable to load firmware catalog'
        raise vyos.opmode.DataUnavailable(f'{prefix}: {error}') from error

def _get_vendor_name(value: str) -> str:
    """Return a package vendor slug for a manufacturer name."""
    normalized = ' '.join(value.split()).casefold()
    if normalized in ('telit', 'telit cinterion'):
        return 'telit'
    vendor = re.sub(r'[^a-z0-9]+', '-', normalized).strip('-')
    if not vendor:
        raise vyos.opmode.IncorrectValue(f'Invalid modem manufacturer: {value}')
    return vendor


def _get_modem_identity(interface: str) -> dict[str, str]:
    """Return the selected modem identity from the WWAN manager FSM."""
    if not re.fullmatch(r'wwan\d+', interface):
        raise vyos.opmode.IncorrectValue(f'Invalid WWAN interface: {interface}')

    try:
        from vyos.utils.wwan.wwan_client import WWANClientSync

        client = WWANClientSync()
        try:
            status = client.get_status(int(interface[4:]))
        finally:
            client.close()
    except Exception as error:
        raise vyos.opmode.DataUnavailable(
            f'Unable to read modem identity for {interface} from the WWAN FSM: {error}'
        ) from error

    fields = {
        'manufacturer': 'modem_manufacturer',
        'model': 'modem_model',
        'hardware_revision': 'modem_hardware_revision',
        'firmware_revision': 'modem_firmware',
    }
    if not isinstance(status, dict):
        raise vyos.opmode.DataUnavailable(f'Invalid WWAN FSM status for {interface}')
    identity = {}
    for field, status_field in fields.items():
        value = status.get(status_field)
        if not isinstance(value, str) or not value.strip():
            raise vyos.opmode.DataUnavailable(
                f'WWAN FSM identity for {interface} is incomplete: missing {status_field}'
            )
        identity[field] = value.strip()

    # ModemManager Revision is the native firmware identifier. The FSM does
    # not expose the AT#SWPKGV software-package version used by older code.
    _log_firmware('Modem identity: ' + json.dumps(identity, sort_keys=True))
    identity['firmware_version'] = identity['firmware_revision']
    return identity


def _get_compatible_firmware(
    interface: str, show_progress: bool = False, refresh_map: bool | None = True, catalog_entries=None
) -> dict[str, object]:
    """Return compatible versions from the remote JSON firmware map."""
    if show_progress:
        print('Detecting modem identity...', end='', flush=True)
    modem_identity = _get_modem_identity(interface)
    if show_progress:
        print(' Done', flush=True)

    if show_progress:
        print('Checking firmware compatibility...', end='', flush=True)
    model = modem_identity['model']
    hardware_revision = modem_identity['hardware_revision']
    try:
        if catalog_entries is None:
            catalog_entries = _load_firmware_catalog(refresh=refresh_map)
    except vyos.opmode.Error:
        raise
    except (OSError, ValueError) as error:
        raise vyos.opmode.DataUnavailable('Unable to read the firmware catalog.') from error

    matched_entries = [
        rule
        for rule in catalog_entries
        if _get_vendor_name(str(rule['manufacturer'])) == _get_vendor_name(modem_identity['manufacturer'])
        and rule['model'] == model
        and revision_rank(rule['hardware_revision'], hardware_revision) >= 0
    ]
    if matched_entries:
        rank = max(revision_rank(rule['hardware_revision'], hardware_revision) for rule in matched_entries)
        winners = [
            rule for rule in matched_entries if revision_rank(rule['hardware_revision'], hardware_revision) == rank
        ]
        if len(winners) != 1:
            raise vyos.opmode.IncorrectValue('Ambiguous firmware revision mapping')
        selected = winners[0]
        if show_progress:
            print(' Done', flush=True)
        return {
            'vendor': _get_vendor_name(selected['manufacturer']),
            'versions': sorted(selected['releases'], key=version_key, reverse=True),
            'releases': selected['releases'],
            'installer': selected['installer'],
            'manufacturer': selected['manufacturer'],
            'hardware_revision': selected['hardware_revision'],
            'modem': modem_identity,
        }
    error = vyos.opmode.DataUnavailable(
        f'No available firmware JSON map matches '
        f'{modem_identity["manufacturer"]} {model} '
        f'hardware revision {hardware_revision}'
    )
    # A permanent result, not a failed check. Kept a plain DataUnavailable:
    # the API reports op-mode errors by exact class name.
    error.no_catalog_match = True
    raise error


def _ensure_qcserial_kernel_module_loaded() -> None:
    """Load qcserial when necessary."""
    for attempt in range(2):
        return_code, output = rc_cmd(['lsmod'])
        if return_code:
            raise vyos.opmode.InternalError(output or 'Unable to query loaded kernel modules')

        qcserial_lines = [line for line in output.splitlines() if line.split() and line.split()[0] == 'qcserial']
        if qcserial_lines:
            return

        if attempt == 0:
            return_code, output = rc_cmd(['modprobe', 'qcserial'])
            if return_code:
                raise vyos.opmode.DataUnavailable(output or 'Unable to load qcserial kernel module')

    raise vyos.opmode.DataUnavailable('qcserial kernel module did not load')


def _say(text: str) -> None:
    """Print without failing once the terminal has gone (dropped SSH session)."""
    try:
        print(text, flush=True)
    except OSError:
        pass


def _confirm(question: str, default: bool = False) -> bool:
    """Ask a yes/no question, refusing when nobody can answer it.

    Without a terminal (HTTP API, ``ssh host 'command'``) stdin is at EOF or
    never answers, and ask_yes_no() would loop forever while the firmware lock
    is held.
    """
    _log_firmware(f'Confirmation requested: {question}')
    if not sys.stdin or not sys.stdin.isatty():
        raise vyos.opmode.IncorrectValue(
            f'Cannot ask "{question}" without an interactive terminal; nothing was changed'
        )
    answer = ask_yes_no(question, default=default)
    _log_firmware('Confirmation accepted' if answer else 'Update declined/cancelled')
    return answer


@contextmanager
def _flash_signals_deferred():
    """Keep a running flash alive through hangup, stop and Ctrl-C.

    Interrupting here would delete the payload under the flasher and release
    the firmware lock while the modem is mid-flash.  Signal handlers can only
    be changed on the main thread; the HTTP API runs op-mode calls elsewhere
    and has no terminal to lose.
    """
    if threading.current_thread() is not threading.main_thread():
        yield
        return

    def defer(signum, frame):
        # os.write: print() here could re-enter a buffered write in progress.
        try:
            os.write(1, b'\nFirmware flash in progress; it cannot be interrupted. Waiting for it to finish...\n')
        except OSError:
            pass

    signals = (signal.SIGHUP, signal.SIGTERM, signal.SIGINT)
    previous = {signum: signal.signal(signum, defer) for signum in signals}
    try:
        yield
    finally:
        for signum, handler in previous.items():
            signal.signal(signum, handler)


def _run_flasher(command: list[str], on_started=None, show_from: bytes | None = None) -> tuple[int, str]:
    """Run a flasher to completion and relay its output.

    It gets its own session so the terminal's hangup and Ctrl-C never reach
    it, and its output is drained to the end even after our terminal is gone,
    so it never blocks on, or dies writing to, a closed pipe.  Output before
    ``show_from`` is not shown.  Returns the exit code and any output that did
    not reach the terminal.
    """
    _log_firmware(f'Flasher command: {shlex.join(command)}')
    process = subprocess.Popen(
        command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, start_new_session=True
    )
    if on_started is not None:
        on_started()
    syslog.syslog(syslog.LOG_WARNING, f'WWAN firmware flash started: {" ".join(command)}')

    output = bytearray()
    shown = show_from is None
    echo = True
    while chunk := process.stdout.read1(4096):
        start = len(output)
        output.extend(chunk)
        _log_firmware(chunk)
        if not shown:
            position = output.find(show_from)
            if position < 0:
                continue
            shown, start = True, position
        if echo:
            try:
                sys.stdout.write(output[start:].decode(errors='replace'))
                sys.stdout.flush()
            except OSError:
                echo = False

    process.stdout.close()
    return_code = process.wait()
    _log_firmware(f'\nFlasher exit code: {return_code}')
    syslog.syslog(
        syslog.LOG_WARNING if return_code == 0 else syslog.LOG_ERR,
        f'WWAN firmware flash finished with exit code {return_code}: {" ".join(command)}',
    )
    unseen = '' if shown and echo else output.decode(errors='replace')
    return return_code, unseen


def _run_firmware_installer(
    firmware_type: str, firmware_path: Path, diagnostic_port: Path | None, on_started=None
) -> None:
    """Run the selected firmware installer against the selected modem."""

    if diagnostic_port is None:
        raise vyos.opmode.DataUnavailable('No diagnostic port was found for the selected WWAN interface')

    if firmware_type == 'uxfp':
        command = ['uxfp', '--file', str(firmware_path), '--debug']
        command.extend(['--port', str(diagnostic_port)])
    elif firmware_type == 'tfl':
        command = ['tfl', str(firmware_path)]
        command.extend(['--port', str(diagnostic_port), '--force', '--debug'])
    else:
        raise vyos.opmode.IncorrectValue(f'Unsupported WWAN firmware type: {firmware_type}')

    try:
        with _flash_signals_deferred():
            if firmware_type == 'uxfp':
                return_code, output = _run_flasher(
                    command, on_started=on_started, show_from=b'[+] checking connected devices...'
                )
            else:
                return_code, output = _run_flasher(command, on_started=on_started)
    except OSError as error:
        raise vyos.opmode.InternalError(f'Unable to run WWAN firmware installer: {error}') from error

    if return_code:
        raise vyos.opmode.InternalError(output or (f'WWAN firmware installation failed with exit code {return_code}'))

    _log_firmware('WWAN firmware installation completed successfully.')
    _say('WWAN firmware installation completed successfully.')


@contextmanager
def _prepare_firmware_payload(payload: Path, installer: str):
    """Extract a nested vendor TFL ZIP on the same checked work filesystem."""
    if installer != 'tfl' or payload.is_dir():
        yield payload
        return
    with tempfile.TemporaryDirectory(prefix='tfl-', dir=payload.parent) as temporary:
        extracted = Path(temporary) / 'firmware'
        extract_archive(payload, extracted)
        contents = list(extracted.rglob('contents.xml'))
        if len(contents) != 1:
            raise vyos.opmode.IncorrectValue('Expected exactly one TFL contents.xml')
        yield contents[0].parent


def _select_diagnostic_port(installer, payload, identity, validate=True):
    """Resolve the current ports of the captured physical modem.

    The TFL dry run runs only when ``validate`` is set.  It can switch the
    modem into download mode; a second dry run against that device leaves the
    loader mid-session and the real flash then fails its Sahara handshake.
    """
    if installer == 'uxfp':
        return _get_uxfp_diagnostic_port(payload, _resolve_usb_device(identity))
    if validate:
        _ensure_qcserial_kernel_module_loaded()
        return _get_tfl_diagnostic_port(payload, _resolve_usb_device(identity))
    return _get_tfl_port(_wait_for_settled_usb_device(identity))


def _install_firmware_payload(firmware: dict[str, object], interface: str, no_prompt: bool = False) -> None:
    """Run the selected package's installer against the selected modem."""
    payload = firmware['payload']
    installer = str(firmware['installer'])

    _select_wwan_interface(interface)
    usb_device = _get_usb_device_path(interface)
    usb_identity = _capture_usb_identity(usb_device)

    if shutil.which(installer) is None:
        raise vyos.opmode.DataUnavailable(f'{installer.upper()} firmware update tool is not installed')

    with _prepare_firmware_payload(payload, installer) as prepared_payload:
        if firmware.get('unsigned'):
            print('WARNING: unsigned firmware; publisher authenticity is not verified.')
        print('Updating firmware disconnects ALL managed cellular interfaces.')
        if not no_prompt and not _confirm('Proceed with firmware installation?', default=False):
            print('Firmware update cancelled.')
            return
        _log_firmware('Stopping WWAN manager before flashing')
        manager_was_active = _stop_modem_manager_service()
        installer_started = False

        def mark_installer_started():
            nonlocal installer_started
            installer_started = True

        try:
            mm_status, _ = rc_cmd(['systemctl', 'is-active', '--quiet', MODEMMANAGER_UNIT])
            if mm_status != 3:
                raise vyos.opmode.DataUnavailable('ModemManager is not confirmed inactive')
            diagnostic_port = _select_diagnostic_port(installer, prepared_payload, usb_identity)
            # Validation may have changed USB composition. Resolve the captured
            # modem again, without validating, immediately before flashing.
            diagnostic_port = _select_diagnostic_port(
                installer, prepared_payload, usb_identity, validate=False
            )
            _run_firmware_installer(
                installer, prepared_payload, diagnostic_port, on_started=mark_installer_started
            )
        except (Exception, KeyboardInterrupt) as error:
            # Once a tool has started, it may have changed the modem even if it
            # fails. Only restore automatically when no flasher was launched.
            if not installer_started:
                _restore_manager_service(manager_was_active)
                raise
            if isinstance(error, Exception):
                raise vyos.opmode.InternalError(f'{error}\n{FLASH_FAILED_RECOVERY}') from error
            _say(f'\n{FLASH_FAILED_RECOVERY}')
            raise
        _log_firmware('Firmware flashed. WWAN manager remains stopped; reboot the router.')
        _say('Firmware flashed. WWAN manager remains stopped; reboot the router.')


def _running_version(compatible):
    """Map the modem's native firmware revision to its catalog label."""
    revision = compatible['modem']['firmware_revision']
    exact = next(
        (label for label, release in compatible['releases'].items() if release['telit_version'] == revision), None
    )
    if exact is not None:
        return exact
    # ModemManager may append a build number/date to the catalog's native
    # version, e.g. "25.21.564  1  [Dec 27 2023 05:00:00]".
    parts = revision.split()
    if not parts or not re.fullmatch(r'[0-9]+(?:\.[0-9]+)+', parts[0]):
        return None
    matches = [
        label for label, release in compatible['releases'].items()
        if release['telit_version'] == parts[0]
    ]
    return matches[0] if len(matches) == 1 else None


def _resolve_igos_version(compatible: dict, version: str) -> str:
    """Validate the iGOS release label supplied by the CLI."""
    if version not in compatible['releases']:
        raise vyos.opmode.IncorrectValue('Unknown iGOS firmware version; use command completion for available releases')
    return version


def _get_firmware_data(interface: str, quiet: bool = False, downloaded_only: bool = False,
                       refresh: bool = False) -> dict:
    """Collect compatible releases and their cached/running status."""
    # Completion uses only the cached catalog; refresh forces a download.
    refresh_map = False if quiet else (True if refresh else None)
    compatible = _get_compatible_firmware(interface, refresh_map=refresh_map)
    running_version = _running_version(compatible)

    cache = _get_archive_cache()
    firmware_versions = [
        {
            'version': version,
            'telit_version': compatible['releases'][version]['telit_version'],
            'release_date': compatible['releases'][version].get('release_date') or '',
            'downloaded': cache.contains(compatible['releases'][version]['archive_sha256'], archive_cache_name(compatible['releases'][version])),
            'running': version == running_version,
        }
        for version in compatible['versions']
    ]
    if downloaded_only:
        firmware_versions = [firmware for firmware in firmware_versions if firmware['downloaded']]

    return {'interface': interface, 'compatible': compatible, 'versions': firmware_versions}


def _raw_firmware(data: dict) -> dict[str, object]:
    """Build the structured firmware response used by the CLI handler and API."""
    compatible = data['compatible']
    modem = compatible['modem']
    firmware_versions = data['versions']
    return {
        'interface': data['interface'],
        'vendor': modem['manufacturer'],
        'model': modem['model'],
        'hardware_revision': modem['hardware_revision'],
        'versions': firmware_versions,
    }


def _format_firmware(data: dict, interface: str) -> str:
    """Format the firmware release table for operational CLI output."""
    compatible = data['compatible']
    firmware_versions = data['versions']
    if not compatible['versions']:
        return 'No compatible firmware versions are listed for this modem.'

    headers = ['Version', 'Telit Version', 'Released', 'Cached', 'Running']
    rows = []
    for firmware in firmware_versions:
        cached = 'Yes' if firmware['downloaded'] else 'No'
        running = 'Yes' if firmware['running'] else 'No'
        released = firmware['release_date'] or '-'
        rows.append([firmware['version'], firmware['telit_version'], released, cached, running])
    return tabulate(rows, headers, disable_numparse=True)


def show_firmware(
    raw: bool, interface: str, quiet: bool = False, downloaded_only: bool = False, refresh: bool = False
) -> dict[str, object] | str | None:
    """Show available releases, native firmware, dates, cache and running status.

    ``raw`` is first because the GraphQL op-mode resolver calls show functions
    as ``func(True, **data)``.
    """
    try:
        data = _get_firmware_data(interface, quiet=quiet, downloaded_only=downloaded_only, refresh=refresh)
    except (OSError, ValueError, vyos.opmode.Error):
        if quiet:
            return
        raise

    if quiet:
        print('\n'.join(firmware['version'] for firmware in data['versions']))
        return
    if raw:
        return _raw_firmware(data)
    return _format_firmware(data, interface)



def _raw_firmware_update(compatible: dict, interface: str) -> dict[str, object]:
    """Compare mapped releases without guessing the order of unknown firmware."""
    current = _running_version(compatible)
    latest = compatible['versions'][0] if compatible['versions'] else None
    available = None if current is None else bool(
        latest is not None and version_key(latest) > version_key(current)
    )
    release = compatible['releases'][latest] if available else {}
    return {
        'error': False,
        'interface': interface,
        'current_version': current,
        'current_telit_version': compatible['modem']['firmware_revision'],
        'update_available': available,
        'available_telit_version': release['telit_version'] if release else None,
        'available_version': latest if release else None,
        'url': release['url'] if release else None,
    }


def _format_firmware_update(data: dict) -> str:
    current = data["current_version"] or "unknown"
    lines = [f'Current firmware: {current} ({data["current_telit_version"]})']
    if data['update_available'] is None:
        lines.append('Update available: unknown (running firmware is not mapped in the catalog)')
    elif data['update_available']:
        lines.append(f'Update available: {data["available_version"]} ({data["available_telit_version"]})')
    else:
        lines.append('Update available: none')
    lines.append(f'Update URL: {data["url"] or "-"}')
    return '\n'.join(lines)


def show_firmware_update(raw: bool, interface: str, refresh: bool = False) -> dict[str, object] | str:
    """Show current firmware, a newer compatible release, and its archive URL."""
    compatible = _get_compatible_firmware(interface, refresh_map=True if refresh else None)
    data = _raw_firmware_update(compatible, interface)
    if raw:
        return data
    return _format_firmware_update(data)


def delete_firmware(interface: str, version: str, no_prompt: bool = False) -> None:
    """Delete a retained archive without changing the modem or installed firmware."""
    try:
        with _firmware_update_lock():
            compatible = _get_compatible_firmware(interface, refresh_map=False)
            label = _resolve_igos_version(compatible, version)
            cache = _get_archive_cache()
            release = compatible['releases'][label]
            version = release['telit_version']
            digest = release['archive_sha256']
            filename = archive_cache_name(release)
            if not cache.contains(digest, filename):
                raise vyos.opmode.DataUnavailable(f'Firmware {version} is not cached')
            if not no_prompt and not _confirm(f'Delete cached firmware {version} for {interface}?', default=False):
                return
            cache.delete(digest, filename)
            print(f'Deleted cached firmware {version}.')
    except (OSError, ValueError) as error:
        raise vyos.opmode.DataUnavailable(f'Unable to delete firmware cache: {error}') from error


def set_firmware(version: str, interface: str, no_prompt: bool = False) -> None:
    """Download one cataloged archive, validate, flash, and remove transient files."""
    try:
        with _firmware_update_lock(), _firmware_log(interface, version):
            compatible = _get_compatible_firmware(interface, show_progress=True)
            label = compatible['versions'][0] if version == 'latest' else _resolve_igos_version(compatible, version)
            release = {**compatible['releases'][label], 'manufacturer': compatible['manufacturer']}
            version = release['telit_version']
            _log_firmware('Selected release: ' + json.dumps(release, sort_keys=True))
            running = _running_version(compatible)
            if running == label:
                print(f'Firmware {version} is already installed.')
                if not _confirm('Would you like to force install the same version?', default=False):
                    return
            if running is None:
                # Without the running release in the catalog the target may be
                # older; a replayed old catalog would otherwise downgrade
                # silently. Same rule as a known downgrade.
                native = compatible['modem']['firmware_revision']
                print(f'WARNING: running firmware {native} is not in the catalog; {version} may be older.')
                if no_prompt:
                    raise vyos.opmode.IncorrectValue(
                        f'Not installing firmware {version} over unmapped firmware {native} without confirmation; '
                        'retry without now'
                    )
                if not _confirm(f'Download and install firmware {version}?', default=False):
                    print('Firmware update cancelled.')
                    return
            elif version_key(label) < version_key(running):
                running = compatible['releases'][running]['telit_version']
                # Require confirmation before downloading an older release.
                print(f'WARNING: firmware {version} is older than the running {running}.')
                if no_prompt:
                    raise vyos.opmode.IncorrectValue(
                        f'Not downgrading firmware from {running} to {version} without confirmation; retry without now'
                    )
                if not no_prompt and not _confirm(f'Download and install older firmware {version}?', default=False):
                    print('Firmware update cancelled.')
                    return
            print('Preparing authenticated firmware archive...')
            cache = _get_archive_cache(retention_only=True)
            with prepare_release(
                FIRMWARE_ROOT,
                compatible['vendor'],
                compatible['modem'],
                release,
                compatible['installer'],
                compatible['hardware_revision'],
                cache=cache,
            ) as firmware:
                _install_firmware_payload(firmware, interface=interface, no_prompt=no_prompt)
    except (OSError, ValueError, KeyError, TypeError, tarfile.TarError, zipfile.BadZipFile) as error:
        raise vyos.opmode.DataUnavailable(f'Unable to update WWAN firmware: {error}') from error


def update_archive(interface: str, archive: str, no_prompt: bool = False) -> None:
    """Authenticate a standalone archive before extraction and compatibility checks."""
    try:
        with _firmware_update_lock(), _firmware_log(interface, archive):
            force_unsigned = False
            local = Path(archive)
            signature = Path(f'{archive}.sig')
            if not urlsplit(archive).scheme and local.is_file() and not signature.exists() and not signature.is_symlink():
                version = get_version_data()
                if version.get('build_type') == 'development' and version.get('wwan_firmware_allow_unsigned') is True:
                    print('WARNING: unsigned firmware; publisher authenticity is not verified.')
                    if not _confirm('Would you like to install this unsigned firmware archive?', default=False):
                        return
                    force_unsigned = True
            modem = _get_modem_identity(interface)
            with prepare_standalone(FIRMWARE_ROOT, modem, archive, force_unsigned=force_unsigned) as firmware:
                manifest = firmware['manifest']
                _log_firmware('Archive manifest: ' + json.dumps(manifest, sort_keys=True))
                if _running_version({'modem': modem, 'releases': {'archive': manifest}}) is not None:
                    print(f"Firmware {manifest['telit_version']} is already installed.")
                    if not _confirm('Would you like to force install the same version?', default=False):
                        return
                print('Standalone archive: release ordering is unknown without a catalog.')
                _install_firmware_payload(firmware, interface, no_prompt=no_prompt)
    except (OSError, ValueError, KeyError, TypeError, tarfile.TarError, zipfile.BadZipFile) as error:
        raise vyos.opmode.DataUnavailable(f'Unable to install firmware archive: {error}') from error


def _mtime(path: Path) -> float | None:
    try:
        return path.stat().st_mtime
    except OSError:
        return None


def execute_check_firmware(notify: bool = False):
    """Check present configured modems; notify only, never flash or stop services."""
    from vyos.configquery import ConfigTreeQuery

    config = ConfigTreeQuery()
    base = FIRMWARE_CONFIG
    motd = FIRMWARE_MOTD
    # Checks run by default on units with a modem (`auto-check` is accepted
    # but no longer needed); `system update-check disable` or
    # `... cellular-firmware disable` turns them off
    if notify and cellular_firmware_checks_disabled(config):
        motd.unlink(missing_ok=True)
        return
    interfaces = [
        name for name in _get_wwan_interfaces()
        if config.exists(['interfaces', 'wwan', name]) and not config.exists(['interfaces', 'wwan', name, 'disable'])
    ]
    url = _catalog_url(config)
    notices = []
    # Every attempt is recorded so show commands can answer from the cache and
    # the check daemon can retry soon after a failure (e.g. modem not up yet)
    errors = []
    # Modems the catalog has no entry for; retrying cannot change that
    unmatched = []
    if interfaces:
        cached_before = _mtime(FIRMWARE_CATALOG_CACHE)
        try:
            entries = _load_firmware_catalog()
        except vyos.opmode.Error as error:
            print(f'Cellular firmware check unavailable: {error}')
            write_status(CELLULAR_FIRMWARE_STATUS, url, error=str(error))
            # Like the image update check, a failed check leaves any existing
            # notice in place
            return
        if _mtime(FIRMWARE_CATALOG_CACHE) == cached_before:
            # load_catalog() silently falls back to the cached copy
            errors.append('catalog download failed; used the cached catalog')
        for interface in interfaces:
            try:
                compatible = _get_compatible_firmware(interface, catalog_entries=entries)
                latest = compatible['versions'][0]
                current = _running_version(compatible)
                # Unknown native firmware cannot be ordered safely.
                if current is not None and version_key(latest) > version_key(current):
                    notices.append((interface, current, latest, latest,
                                    compatible['releases'][latest]['url']))
            except (OSError, ValueError, vyos.opmode.Error) as error:
                print(f'Skipping {interface}: {error}')
                if getattr(error, 'no_catalog_match', False):
                    unmatched.append(f'{interface}: {error}')
                else:
                    errors.append(f'{interface}: {error}')
    elif config.exists(['interfaces', 'wwan']):
        errors.append('no configured WWAN interface is present yet')
    write_status(CELLULAR_FIRMWARE_STATUS, url, error='; '.join(errors) or None, unmatched=unmatched)
    plain = '\n'.join(
        f'{interface}: firmware {latest} available (running {current}). '
        f'Run: update firmware wwan {interface} {label}'
        for interface, current, latest, label, update_url in notices
    )
    if not notify:
        print(plain or 'No newer mapped cellular firmware found.')
        return
    if errors and not notices:
        # Like the image update check, an incomplete check leaves any existing
        # notice in place; the daemon retries shortly. Notices found for the
        # other modems are still written below.
        return
    if not notices:
        # Unlike an image upgrade, a modem flash does not reboot the unit, so
        # a check that finds nothing newer must clear an earlier notice
        motd.unlink(missing_ok=True)
        return
    # Same layout as the image update notice (/run/motd.d/10-vyos-update)
    content = ''.join(
        f'---\n'
        f'Current cellular firmware ({interface}): {current}\n'
        f'Cellular firmware update available: \033[1;34m{latest}\033[0m\n'
        f'Cellular firmware update URL: {update_url}\n'
        for interface, current, latest, label, update_url in notices
    ) + '---\n'
    previous = motd.read_text() if motd.exists() else ''
    motd.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=motd.parent, mode='w', delete=False) as stream:
        temporary = Path(stream.name)
        try:
            stream.write(content)
            stream.flush()
            temporary.chmod(0o644)
            temporary.replace(motd)
        finally:
            temporary.unlink(missing_ok=True)
    if content != previous and config.exists(base + ['wall']):
        # plain text, like the image update broadcast
        broadcast = ''.join(
            f'Current cellular firmware ({interface}): {current}\n'
            f'Cellular firmware update available: {latest}\n'
            f'Cellular firmware update URL: {update_url}\n'
            for interface, current, latest, label, update_url in notices
        )
        subprocess.run(['wall', '-n'], input=broadcast, text=True, check=False)

def _interrupt_on_signal(signum, frame):
    # A dropped SSH session (SIGHUP) or a stop (SIGTERM) would otherwise kill
    # the handler without running cleanup: the transient release directory
    # would be left behind and block a retry of that version
    raise KeyboardInterrupt


if __name__ == '__main__':
    signal.signal(signal.SIGHUP, _interrupt_on_signal)
    signal.signal(signal.SIGTERM, _interrupt_on_signal)
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(line_buffering=True)
    try:
        res = vyos.opmode.run(sys.modules[__name__])
        if res:
            print(res)
    except KeyboardInterrupt:
        print('\nFirmware update cancelled.')
        sys.exit(0)
    except (ValueError, vyos.opmode.Error) as e:
        print(e)
        sys.exit(1)
