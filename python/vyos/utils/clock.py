# Copyright 2026 Perle Systems Limited
#
# This library is free software; you can redistribute it and/or
# modify it under the terms of the GNU Lesser General Public
# License as published by the Free Software Foundation; either
# version 2.1 of the License, or (at your option) any later version.
#
# This library is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the GNU
# Lesser General Public License for more details.
#
# You should have received a copy of the GNU Lesser General Public License
# along with this library.  If not, see <http://www.gnu.org/licenses/>.

"""Where the system clock came from, and whether it can be trusted.

A unit can lose its RTC (supercap drained) and have no NTP. Then:

- at boot the clock never starts before the last saved time or the image
  build time (the "floor"); that time is an estimate, not trusted
- while NTP is not synchronised, the clock is taken from GNSS, the cellular
  network (NITZ) or the Date of an HTTPS server, in that order
- an administrator can set it (CLI "set date", or the GUI from the browser)

The source of the last setting is kept in SOURCE_FILE (tmpfs: gone at
reboot); NTP is read live from chrony.
"""

import json
import os
import re
import socket
import ssl
import subprocess
import time
from datetime import datetime
from datetime import timezone
from email.utils import parsedate_to_datetime
from urllib.parse import urlsplit

SOURCE_FILE = '/run/vyos-clock/source.json'
# Saved every hour and at shutdown (root overlay: survives reboots of an image)
SAVED_FILE = '/var/lib/vyos/clock-saved'
SAVE_INTERVAL = 3600
# Written by vyos-build: its mtime is the image build time
BUILD_FILE = '/usr/share/vyos/version.json'
CLOUD_CONFIG = '/etc/igos-cloud-proxy/igos-cloud-proxy.conf'
DEFAULT_CLOUD_URL = 'https://devices.perleapps.com/'
# Automatic sources re-checked this often while NTP is unavailable
REFRESH_INTERVAL = 3600
# Smaller differences are left alone
STEP_THRESHOLD = 2

TRUSTED_SOURCES = frozenset(
    ('ntp', 'rtc', 'gnss', 'cellular', 'https', 'browser', 'manual')
)
DESCRIPTIONS = {
    'ntp': 'NTP',
    'rtc': 'battery-backed hardware clock',
    'gnss': 'GNSS (GPS) receiver',
    'cellular': 'cellular network time',
    'https': 'HTTPS server time',
    'browser': 'set from a web browser',
    'manual': 'set by an administrator',
    'saved': 'estimated from the last saved time; the hardware clock was lost',
    'build': 'estimated from the image build time; the hardware clock was lost',
    'unknown': 'unknown',
}

# OpenSSL X509_V_FLAG_NO_CHECK_TIME: certificates are checked (chain and
# host name) but not their dates, which cannot be judged without a clock
_NO_CHECK_TIME = 0x200000


def _mtime(path):
    try:
        return int(os.stat(path).st_mtime)
    except OSError:
        return 0


def floor_time() -> int:
    """The earliest the clock can be: last saved time or image build time"""
    return max(_mtime(SAVED_FILE), _mtime(BUILD_FILE))


def floor_source() -> str:
    return 'saved' if _mtime(SAVED_FILE) >= _mtime(BUILD_FILE) and _mtime(SAVED_FILE) else 'build'


def plausible(epoch) -> bool:
    """A time from a source is not before the image was built (a modem that
    never received network time reports its power-on default, 1980 or 2000).
    Not the saved time: a clock once set too far ahead must still be
    correctable."""
    return epoch is not None and epoch >= _mtime(BUILD_FILE)


def record(source: str, detail: str = '', now=None):
    os.makedirs(os.path.dirname(SOURCE_FILE), exist_ok=True)
    data = {'source': source, 'detail': detail, 'set_at': int(now or time.time())}
    tmp = SOURCE_FILE + '.tmp'
    with open(tmp, 'w') as f:
        json.dump(data, f)
    os.replace(tmp, SOURCE_FILE)


def recorded() -> dict:
    try:
        with open(SOURCE_FILE) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def save(now=None):
    """Keep the current time as the floor for the next boot"""
    now = int(now or time.time())
    os.makedirs(os.path.dirname(SAVED_FILE), exist_ok=True)
    with open(SAVED_FILE, 'a'):
        pass
    os.utime(SAVED_FILE, (now, now))


def save_due(now=None) -> bool:
    now = now or time.time()
    saved = _mtime(SAVED_FILE)
    return not saved or now - saved >= SAVE_INTERVAL or now < saved


def set_clock(epoch, source, detail=''):
    """Step the system clock and the hardware clock (kept in UTC)"""
    epoch = int(epoch)
    subprocess.run(['date', '-u', '-s', f'@{epoch}'], check=True,
                   stdout=subprocess.DEVNULL)
    try:
        subprocess.run(['hwclock', '--systohc', '--utc'], check=False,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError:
        pass
    record(source, detail)


def apply_floor(now=None, rtc_valid=True) -> str:
    """At boot: never start before the floor. Returns the clock's source."""
    now = int(now or time.time())
    floor = floor_time()
    if floor and now < floor:
        source = floor_source()
        subprocess.run(['date', '-u', '-s', f'@{floor}'], check=False,
                       stdout=subprocess.DEVNULL)
        record(source, time.strftime('%Y-%m-%d %H:%M:%S %Z', time.localtime(floor)), now=floor)
        return source
    source = 'rtc' if rtc_valid else 'unknown'
    record(source, now=now)
    return source


def rtc_valid(sysfs='/sys/class/rtc/rtc0/hctosys') -> bool:
    """The kernel set the clock from the RTC at boot (it refuses a RTC that
    lost power)"""
    try:
        with open(sysfs) as f:
            return f.read().strip() == '1'
    except OSError:
        return False


def parse_chrony_tracking(output: str):
    """chronyc -c tracking -> (synchronised, reference)"""
    fields = output.strip().split(',')
    if len(fields) < 14:
        return False, ''
    ref_id, ref_name, leap = fields[0], fields[1], fields[-1]
    synced = leap != 'Not synchronised' and ref_id not in ('00000000', '7F7F0101')
    return synced, ref_name


def ntp_status():
    try:
        out = subprocess.run(['chronyc', '-c', '-n', 'tracking'], capture_output=True,
                             text=True, timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        return False, ''
    return parse_chrony_tracking(out)


def status() -> dict:
    synced, reference = ntp_status()
    if synced:
        source, detail, set_at = 'ntp', reference, None
    else:
        state = recorded()
        source = state.get('source', 'unknown')
        detail = state.get('detail', '')
        set_at = state.get('set_at')
    return {
        'time': int(time.time()),
        'source': source,
        'description': DESCRIPTIONS.get(source, source),
        'detail': detail,
        'set_at': set_at,
        'trusted': source in TRUSTED_SOURCES,
        'ntp_synchronised': synced,
        'floor': floor_time(),
    }


# --- Fallback sources --------------------------------------------------------

def parse_nmea_rmc(lines: str):
    """The UTC time of a valid NMEA RMC sentence ($GPRMC, $GNRMC, ...)"""
    for line in lines.splitlines():
        match = re.search(r'\$G[A-Z]RMC,(\d{6})(?:\.\d+)?,A,[^*]*', line)
        if not match:
            continue
        fields = match.group(0).split(',')
        if len(fields) < 10 or not re.fullmatch(r'\d{6}', fields[9]):
            continue
        hms, dmy = fields[1][:6], fields[9]
        try:
            moment = datetime.strptime(dmy + hms, '%d%m%y%H%M%S')
        except ValueError:
            continue
        return int(moment.replace(tzinfo=timezone.utc).timestamp())
    return None


def parse_mmcli_time(output: str):
    """mmcli -J --time -> epoch of the modem's network time"""
    try:
        current = json.loads(output)['modem']['time']['current']
    except (ValueError, KeyError, TypeError):
        return None
    if not current or current == '--':
        return None
    # ModemManager prints offsets as "-05" or "+0530"
    current = re.sub(r'([+-]\d{2})$', r'\g<1>:00', current)
    try:
        moment = datetime.fromisoformat(current)
    except ValueError:
        return None
    if moment.tzinfo is None:
        return None
    return int(moment.timestamp())


def _mmcli(*args):
    try:
        result = subprocess.run(['mmcli', '-J', '-m', 'any', *args], capture_output=True,
                                text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return None
    return result.stdout if result.returncode == 0 else None


def modem_registered() -> bool:
    out = _mmcli()
    try:
        state = json.loads(out)['modem']['generic']['state']
    except (TypeError, ValueError, KeyError):
        return False
    return state in ('registered', 'connecting', 'connected', 'disconnecting')


def gnss_time():
    """GNSS time, only when GNSS is already enabled on the modem (it is never
    switched on here)"""
    out = _mmcli('--location-get')
    if not out:
        return None
    try:
        nmea = json.loads(out)['modem']['location']['gps']['nmea']
    except (ValueError, KeyError, TypeError):
        return None
    return parse_nmea_rmc('\n'.join(nmea) if isinstance(nmea, list) else str(nmea))


def cellular_time():
    """The network's time (NITZ) as kept by a registered modem"""
    if not modem_registered():
        return None
    out = _mmcli('--time')
    return parse_mmcli_time(out) if out else None


def https_date(url: str, timeout=10):
    """The Date of an HTTPS server whose certificate is verified (chain and
    host name, not dates). Returns an epoch or None."""
    parts = urlsplit(url if '://' in url else f'https://{url}')
    host, port = parts.hostname, parts.port or 443
    if not host:
        return None
    context = ssl.create_default_context()
    context.verify_flags |= _NO_CHECK_TIME
    request = (f'HEAD / HTTP/1.1\r\nHost: {host}\r\nUser-Agent: vyos-clock\r\n'
               'Connection: close\r\n\r\n').encode()
    try:
        with socket.create_connection((host, port), timeout=timeout) as sock:
            with context.wrap_socket(sock, server_hostname=host) as tls:
                sent = time.monotonic()
                tls.sendall(request)
                response = b''
                while b'\r\n\r\n' not in response and len(response) < 65536:
                    chunk = tls.recv(4096)
                    if not chunk:
                        break
                    response += chunk
                elapsed = time.monotonic() - sent
    except (OSError, ssl.SSLError):
        return None
    match = re.search(rb'^date:\s*(.+?)\r?$', response, re.IGNORECASE | re.MULTILINE)
    if not match:
        return None
    try:
        moment = parsedate_to_datetime(match.group(1).decode('ascii', 'replace'))
    except (TypeError, ValueError):
        return None
    # The Date is whole seconds, taken somewhere during the round trip
    return int(moment.timestamp() + elapsed / 2)


def https_servers(configured=()) -> list:
    """Configured servers, then PerleCLOUD (when service cloud is set) and the
    update-check server"""
    servers = list(configured)
    try:
        with open(CLOUD_CONFIG) as f:
            cloud = json.load(f)
        servers.append(cloud.get('perleCloudURL_OVERRIDE') or DEFAULT_CLOUD_URL)
    except (OSError, ValueError):
        pass
    try:
        with open('/run/vyos-system-update.conf') as f:
            url = json.load(f).get('url')
    except (OSError, ValueError):
        url = None
    if not url:
        try:
            from vyos.version import get_version_data
            url = get_version_data().get('update_url')
        except Exception:
            url = None
    if url:
        servers.append(url)
    hosts = []
    for server in servers:
        host = urlsplit(server if '://' in server else f'https://{server}').hostname
        if host and host not in hosts:
            hosts.append(host)
    return hosts


def fallback_needed(state: dict, now=None) -> bool:
    """NTP is not synchronised and the clock was not set by an automatic
    source in the last REFRESH_INTERVAL"""
    if state.get('ntp_synchronised'):
        return False
    now = now or time.time()
    if state.get('source') in ('gnss', 'cellular', 'https'):
        elapsed = now - (state.get('set_at') or 0)
        # negative: the clock was moved back since
        return elapsed >= REFRESH_INTERVAL or elapsed < 0
    return True


def fallback(https=(), cellular=True, sources=None, now=None):
    """Take the time from the first source that has one. Returns (source,
    detail, epoch) or None."""
    if sources is None:
        sources = [('gnss', 'modem', gnss_time)]
        if cellular:
            sources.append(('cellular', 'modem', cellular_time))
        sources += [('https', host, lambda h=host: https_date(h)) for host in https]
    for source, detail, get_time in sources:
        epoch = get_time()
        if plausible(epoch):
            return source, detail, epoch
    return None


def refresh_ntp():
    """Have chrony resolve its server names again: at boot it can start
    before DNS works (a cellular-only unit) and then backs off for long"""
    subprocess.run(['chronyc', 'refresh'], stdout=subprocess.DEVNULL,
                   stderr=subprocess.DEVNULL, timeout=5, check=False)


def tick(get_config=None, now=None) -> str:
    """Run every few minutes: save the time, and while NTP is unavailable take
    it from a fallback source. get_config() -> (enabled, HTTPS hosts, use
    cellular), read only when needed. Returns a log line or ''."""
    message = ''
    state = status()
    if not state['ntp_synchronised']:
        refresh_ntp()
    enabled, https, cellular = get_config() if fallback_needed(state, now) and get_config \
        else (False, (), False)
    if enabled:
        found = fallback(https, cellular)
        if found:
            source, detail, epoch = found
            current = time.time()
            if abs(epoch - current) >= STEP_THRESHOLD:
                set_clock(epoch, source, detail)
                message = (f'Clock set from {DESCRIPTIONS[source]} ({detail}): '
                           f'moved {epoch - current:+.0f} s')
            else:
                record(source, detail)
    if save_due(now):
        save(now)
    return message
