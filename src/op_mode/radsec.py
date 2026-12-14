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

# "show system radsec": state of the RadSec (RADIUS over TLS) servers. The
# radsecproxy of each consumer has no status interface, so the connection
# state comes from its log (current service run only); certificate expiry
# comes from the pki configuration.

import json
import re
import sys
import typing
from datetime import datetime
from datetime import timezone

from tabulate import tabulate

import vyos.opmode
from vyos import radsec as radsec_util
from vyos.configquery import ConfigTreeQuery
from vyos.utils.process import rc_cmd

# Lines of the proxy log that follow a connection
LOG_LINES = 5000
# Errors of one failed attempt are logged in several lines; keep the first
ATTEMPT_WINDOW = 5
CERT_WARNING_DAYS = 30

TLS_VERSION = r'(?:D?TLS|SSL)v[0-9.]+'
UP_RE = re.compile(
    r'tlsconnect: TLS connection to (?P<name>\S+) \((?P<host>.+?) port (?P<port>\d+)\), '
    rf'subject (?P<subject>.*), (?P<tls>{TLS_VERSION}) with cipher (?P<cipher>\S+) up')
LOST_RE = re.compile(r'closeh: connection to server (?P<name>\S+) lost')
VERIFY_ERROR_RE = re.compile(r'verify error: num=\d+:(?P<reason>[^:]+):depth=')
NAME_CHECK_RE = re.compile(
    r'verifyconfcert: certificate name check failed for host (?P<name>\S+) \((?P<host>.+)\)')
# (pattern, reason template); the first group is always the server name
ERROR_RES = (
    (re.compile(r'tlsconnect: TLS connection to (?P<name>\S+) \(.+?\) failed: (?P<reason>.+)'),
     '{reason}'),
    (re.compile(r'tlsconnect: SSL connect to (?P<name>\S+) failed: (?P<reason>.+)'),
     '{reason}'),
    (re.compile(r'tlsconnect: certificate verification failed for (?P<name>\S+) \('),
     'certificate verification failed'),
    (re.compile(r'tlsconnect: SSL connect to (?P<name>\S+) \(.+?\) failed$'),
     'TLS handshake failed'),
)


def _iso(timestamp):
    if timestamp is None:
        return None
    return datetime.fromtimestamp(timestamp, tz=timezone.utc).isoformat(timespec='seconds')


def _local(iso):
    if not iso:
        return ''
    return datetime.fromisoformat(iso).astimezone().strftime('%Y-%m-%d %H:%M:%S')


def parse_log(entries: list, names: list) -> dict:
    """Last connection event per server from radsecproxy log lines.

    entries: [(epoch seconds, message)], oldest first.
    Returns {name: {'state', 'since', 'tls_version', 'cipher', 'peer_subject',
    'last_error': {'time', 'reason'} or None}} for the servers seen.
    """
    result = {}
    verify_error = None

    def server(name):
        return result.setdefault(name, {
            'state': None, 'since': None, 'tls_version': None, 'cipher': None,
            'peer_subject': None, 'last_error': None,
        })

    def fail(name, when, reason):
        entry = server(name)
        error = entry['last_error']
        # Later lines of the same attempt add no information
        if (entry['state'] == 'failed' and error
                and when - error['time'] < ATTEMPT_WINDOW):
            return
        entry.update(state='failed', since=when, tls_version=None, cipher=None,
                     peer_subject=None)
        entry['last_error'] = {'time': when, 'reason': reason}

    for when, message in entries:
        if match := VERIFY_ERROR_RE.search(message):
            verify_error = match['reason']
            continue
        if match := UP_RE.search(message):
            verify_error = None
            entry = server(match['name'])
            entry.update(state='connected', since=when,
                         tls_version=match['tls'], cipher=match['cipher'],
                         peer_subject=match['subject'])
            continue
        if match := LOST_RE.search(message):
            entry = server(match['name'])
            entry.update(state='disconnected', since=when, tls_version=None,
                         cipher=None, peer_subject=None)
            entry['last_error'] = {'time': when, 'reason': 'connection lost'}
            continue
        if match := NAME_CHECK_RE.search(message):
            fail(match['name'], when,
                 f'certificate name check failed: the server certificate does not '
                 f'match "{match["host"]}"')
            continue
        for pattern, template in ERROR_RES:
            if match := pattern.search(message):
                reason = template.format(reason=match.groupdict().get('reason', ''))
                if verify_error:
                    reason = f'{reason} ({verify_error})'
                    verify_error = None
                fail(match['name'], when, reason)
                break
    return {name: result[name] for name in names if name in result}


def certificate_info(pem, name):
    """Expiry of a pki certificate, for the table and the raw output."""
    from vyos.pki import load_certificate

    info = {'name': name, 'expires': None, 'days_left': None}
    cert = load_certificate(pem) if pem else None
    if not cert:
        return info
    expires = getattr(cert, 'not_valid_after_utc', None)
    if expires is None:
        expires = cert.not_valid_after.replace(tzinfo=timezone.utc)
    info['expires'] = expires.isoformat(timespec='seconds')
    info['days_left'] = (expires - datetime.now(timezone.utc)).days
    return info


def _service_state(instance):
    """Proxy state of one consumer: active flag, start time, invocation id."""
    unit = radsec_util.unit_name(instance)
    rc, out = rc_cmd(
        f'systemctl show {unit} --timestamp=unix -p ActiveState '
        '-p ActiveEnterTimestamp -p InvocationID')
    props = dict(line.split('=', 1) for line in out.splitlines() if '=' in line) if rc == 0 else {}
    started = props.get('ActiveEnterTimestamp', '')
    return {
        'active': props.get('ActiveState') == 'active',
        'state': props.get('ActiveState', 'unknown'),
        'since': _iso(int(started[1:])) if re.fullmatch(r'@\d+', started) else None,
        'invocation': props.get('InvocationID') or None,
    }


def _proxy_log(instance, invocation):
    """[(epoch seconds, message)] of the current proxy run, oldest first."""
    unit = radsec_util.unit_name(instance)
    match = f'_SYSTEMD_INVOCATION_ID={invocation}' if invocation else f'-u {unit}'
    rc, out = rc_cmd(f'journalctl {match} --no-pager -o json -n {LOG_LINES}')
    entries = []
    if rc != 0:
        return entries
    for line in out.splitlines():
        try:
            record = json.loads(line)
            message = record['MESSAGE']
            when = int(record['__REALTIME_TIMESTAMP']) // 1000000
        except (ValueError, KeyError, TypeError):
            continue
        if isinstance(message, str):
            entries.append((when, message))
    return entries


def _get_config(conf):
    base = ['system', 'radsec']
    if not conf.exists(base):
        raise vyos.opmode.UnconfiguredSubsystem('RadSec is not configured')
    radsec = conf.get_config_dict(
        base, key_mangling=('-', '_'), get_first_key=True,
        no_tag_node_value_mangle=True, with_recursive_defaults=True)
    consumers = {}
    for instance, path in radsec_util.CONSUMER_PATHS.items():
        if conf.exists(path):
            consumers[instance] = conf.values(path)
    return radsec, consumers


def _pki_certificate(conf, kind, name):
    base = ['pki', kind, name]
    if not conf.exists(base + ['certificate']):
        return None
    return conf.value(base + ['certificate'])


def collect(conf, consumer: typing.Optional[str] = None) -> dict:
    radsec, consumers = _get_config(conf)
    if consumer:
        if consumer not in radsec_util.CONSUMER_PATHS:
            raise ValueError(
                f'Unknown RadSec consumer "{consumer}", use one of: '
                + ', '.join(radsec_util.CONSUMER_PATHS))
        if consumer not in consumers:
            raise vyos.opmode.UnconfiguredSubsystem(
                f'"{consumer}" does not use RadSec')
        consumers = {consumer: consumers[consumer]}

    servers = radsec.get('server', {})
    result = []
    for instance, names in consumers.items():
        proxy = _service_state(instance)
        enabled = [n for n in names if n in servers and 'disable' not in servers[n]]
        events = {}
        if proxy['active'] and enabled:
            events = parse_log(_proxy_log(instance, proxy['invocation']), enabled)

        entries = []
        for name in names:
            server = servers.get(name, {})
            entry = {
                'name': name,
                'address': server.get('address'),
                'port': int(server.get('port', 2083)),
                'server_name': server.get('server_name'),
                'status_server': server.get('status_server'),
                'idle_timeout': (int(server['idle_timeout'])
                                 if 'idle_timeout' in server else None),
                'tls_version': None, 'cipher': None, 'peer_subject': None,
                'since': None, 'last_error': None,
            }
            if name not in servers:
                entry['state'] = 'undefined'
            elif 'disable' in server:
                entry['state'] = 'disabled'
            elif not proxy['active']:
                entry['state'] = 'stopped'
            else:
                event = events.get(name)
                if event:
                    entry.update(event)
                    entry['since'] = _iso(event['since'])
                    if event['last_error']:
                        entry['last_error'] = {
                            'time': _iso(event['last_error']['time']),
                            'reason': event['last_error']['reason']}
                else:
                    entry['state'] = 'connecting'
            for key, kind in (('ca_certificate', 'ca'), ('certificate', 'certificate')):
                pki_name = server.get(key)
                entry[key] = certificate_info(
                    _pki_certificate(conf, kind, pki_name) if pki_name else None,
                    pki_name)
            entries.append(entry)

        result.append({
            'consumer': instance,
            'proxy': {'service': radsec_util.unit_name(instance),
                      'state': proxy['state'], 'since': proxy['since']},
            'servers': entries,
        })
    return {'consumers': result}


def _expiry(cert):
    if not cert['expires']:
        return cert['name'] and f'{cert["name"]} (not found)' or ''
    text = f'{cert["name"]}  {_local(cert["expires"])[:10]}'
    days = cert['days_left']
    if days < 0:
        return f'{text}  EXPIRED'
    if days < CERT_WARNING_DAYS:
        return f'{text}  ({days} days)'
    return text


def format_text(data: dict) -> str:
    if not data['consumers']:
        return 'No RADIUS consumer uses RadSec'
    blocks = []
    for item in data['consumers']:
        proxy = item['proxy']
        title = f'Consumer: {item["consumer"]}   Proxy: {proxy["state"]}'
        if proxy['since']:
            title += f' since {_local(proxy["since"])}'
        rows, cert_rows, errors = [], [], []
        for server in item['servers']:
            address = f'{server["address"]}:{server["port"]}' if server['address'] else ''
            rows.append([server['name'], address, server['state'],
                         server['tls_version'] or '', server['cipher'] or '',
                         _local(server['since'])])
            cert_rows.append([server['name'], _expiry(server['ca_certificate']),
                              _expiry(server['certificate'])])
            if server['last_error']:
                errors.append(f'  {server["name"]}  {_local(server["last_error"]["time"])}  '
                              f'{server["last_error"]["reason"]}')
        parts = [title, '',
                 tabulate(rows, ['Server', 'Address', 'State', 'TLS', 'Cipher', 'Since'],
                          disable_numparse=True),
                 '', 'Certificates (expiry)',
                 tabulate(cert_rows, ['Server', 'CA certificate', 'Client certificate'],
                          disable_numparse=True)]
        if errors:
            parts += ['', 'Last error'] + errors
        blocks.append('\n'.join(parts))
    return '\n\n'.join(blocks)


def show_servers(raw: bool, consumer: typing.Optional[str] = None):
    data = collect(ConfigTreeQuery(), consumer)
    if raw:
        return data
    return format_text(data)


if __name__ == '__main__':
    try:
        res = vyos.opmode.run(sys.modules[__name__])
        if res:
            print(res)
    except (ValueError, vyos.opmode.Error) as e:
        print(e)
        sys.exit(1)
