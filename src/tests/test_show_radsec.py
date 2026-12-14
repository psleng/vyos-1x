#!/usr/bin/env python3
# Copyright (C) 2026 Perle Systems Limited
# SPDX-License-Identifier: GPL-2.0-or-later
#
# This program is free software; you can redistribute it and/or modify
# it under the terms of the GNU General Public License version 2 or later as
# published by the Free Software Foundation.

# "show system radsec": log parsing, raw data and text output

import importlib.util
import json
import pathlib
import subprocess
import sys
import tempfile
import types
import unittest
from datetime import datetime
from datetime import timedelta
from datetime import timezone
from unittest import mock

try:
    __import__('cracklib')
except ModuleNotFoundError:
    _cracklib = types.ModuleType('cracklib')
    _cracklib.VeryFascistCheck = lambda value: value
    sys.modules['cracklib'] = _cracklib

_SCRIPT = pathlib.Path(__file__).resolve().parents[1] / 'op_mode' / 'radsec.py'
_spec = importlib.util.spec_from_file_location('op_radsec', _SCRIPT)
op = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(op)

opmode = op.vyos.opmode

UP = ('tlsconnect: TLS connection to lab (192.0.2.5 port 2083), subject /CN=radius.lab, '
      'TLSv1.3 with cipher TLS_AES_256_GCM_SHA384 up')


def _pem_body(pem):
    return ''.join(line for line in pem.splitlines() if not line.startswith('-----'))


def _certificate(days):
    """pki-style certificate body valid for the given number of days."""
    with tempfile.TemporaryDirectory() as tmp:
        subprocess.run(
            ['openssl', 'req', '-x509', '-newkey', 'ec', '-pkeyopt',
             'ec_paramgen_curve:P-256', '-nodes', '-keyout', f'{tmp}/k', '-out',
             f'{tmp}/c', '-subj', '/CN=t', '-days', str(days)],
            check=True, capture_output=True)
        return _pem_body(pathlib.Path(f'{tmp}/c').read_text())


class FakeConf:
    def __init__(self, tree, values=None, pki=None):
        self.tree = tree
        self._values = values if values is not None else {'login': ['lab']}
        self.pki = pki or {}

    def exists(self, path):
        path = tuple(path)
        if path == ('system', 'radsec'):
            return self.tree is not None
        if path == ('system', 'login', 'radius', 'radsec-server'):
            return bool(self._values.get('login'))
        return path in self.pki

    def values(self, path):
        return self._values.get(path[1] if path[0] == 'system' else None, [])

    def value(self, path):
        return self.pki[tuple(path)]

    def get_config_dict(self, *args, **kwargs):
        return self.tree


SERVER = {'address': '192.0.2.5', 'port': '2083', 'ca_certificate': 'lab-ca',
          'certificate': 'router', 'status_server': 'auto'}


class TestParseLog(unittest.TestCase):
    def parse(self, lines, names=('lab',)):
        return op.parse_log(list(enumerate(lines, start=1000)), list(names))

    def test_connection_up(self):
        lab = self.parse([UP])['lab']
        self.assertEqual(lab['state'], 'connected')
        self.assertEqual(lab['tls_version'], 'TLSv1.3')
        self.assertEqual(lab['cipher'], 'TLS_AES_256_GCM_SHA384')
        self.assertEqual(lab['peer_subject'], '/CN=radius.lab')
        self.assertEqual(lab['since'], 1000)
        self.assertIsNone(lab['last_error'])

    def test_lost_connection_keeps_reason(self):
        lab = self.parse([UP, 'closeh: connection to server lab lost'])['lab']
        self.assertEqual(lab['state'], 'disconnected')
        self.assertIsNone(lab['tls_version'])
        self.assertEqual(lab['last_error']['reason'], 'connection lost')

    def test_reconnect_keeps_last_error(self):
        lab = self.parse([UP, 'closeh: connection to server lab lost', UP])['lab']
        self.assertEqual(lab['state'], 'connected')
        self.assertEqual(lab['last_error'], {'time': 1001, 'reason': 'connection lost'})

    def test_tcp_connect_failed(self):
        lab = self.parse(['tlsconnect: TLS connection to lab (192.0.2.5 port 2083) '
                          'failed: TCP connect failed'])['lab']
        self.assertEqual(lab['state'], 'failed')
        self.assertEqual(lab['last_error']['reason'], 'TCP connect failed')

    def test_name_check_failure_reported_once(self):
        lab = self.parse([
            'verifyconfcert: certificate name check failed for host lab (192.0.2.5)',
            'tlsconnect: certificate verification failed for lab (192.0.2.5 port 2083)',
        ])['lab']
        self.assertEqual(lab['state'], 'failed')
        self.assertIn('name check failed', lab['last_error']['reason'])
        self.assertIn('192.0.2.5', lab['last_error']['reason'])

    def test_verify_error_detail_added_to_handshake_failure(self):
        lab = self.parse([
            'verify error: num=20:unable to get local issuer certificate:depth=0:/CN=x',
            'tlsconnect: SSL connect to lab failed: error:0A000086:SSL routines::'
            'certificate verify failed',
            'tlsconnect: SSL connect to lab (192.0.2.5 port 2083) failed',
        ])['lab']
        self.assertIn('certificate verify failed', lab['last_error']['reason'])
        self.assertIn('unable to get local issuer certificate', lab['last_error']['reason'])

    def test_new_attempt_after_window_updates_error(self):
        entries = [
            (1000, 'tlsconnect: TLS connection to lab (h port 1) failed: TCP connect failed'),
            (1100, 'tlsconnect: certificate verification failed for lab (h port 1)'),
        ]
        lab = op.parse_log(entries, ['lab'])['lab']
        self.assertEqual(lab['last_error'],
                         {'time': 1100, 'reason': 'certificate verification failed'})

    def test_only_requested_servers(self):
        result = self.parse([UP.replace('lab', 'other')])
        self.assertEqual(result, {})

    def test_unrelated_lines_ignored(self):
        self.assertEqual(self.parse(['radsecproxy 1.11.5 starting']), {})


class TestCertificateInfo(unittest.TestCase):
    def test_expiry_and_days_left(self):
        info = op.certificate_info(_certificate(40), 'router')
        self.assertEqual(info['name'], 'router')
        self.assertIn(info['days_left'], (39, 40))
        expires = datetime.fromisoformat(info['expires'])
        self.assertAlmostEqual(
            (expires - datetime.now(timezone.utc)).days, info['days_left'], delta=1)

    def test_missing_certificate(self):
        self.assertEqual(op.certificate_info(None, 'gone'),
                         {'name': 'gone', 'expires': None, 'days_left': None})


class TestCollect(unittest.TestCase):
    def setUp(self):
        self.pki = {('pki', 'ca', 'lab-ca', 'certificate'): _certificate(400),
                    ('pki', 'certificate', 'router', 'certificate'): _certificate(10)}

    def collect(self, tree, lines=(), active=True, values=None, consumer=None):
        proxy = {'active': active, 'state': 'active' if active else 'inactive',
                 'since': '2026-12-14T08:00:00+00:00', 'invocation': 'abc'}
        conf = FakeConf(tree, values, self.pki)
        with mock.patch.object(op, '_service_state', return_value=proxy), \
                mock.patch.object(op, '_proxy_log',
                                  return_value=list(enumerate(lines, start=1000))):
            return op.collect(conf, consumer)

    def server(self, data):
        return data['consumers'][0]['servers'][0]

    def test_connected_server_raw_data(self):
        data = self.collect({'server': {'lab': SERVER}}, [UP])
        item = data['consumers'][0]
        self.assertEqual(item['consumer'], 'login')
        self.assertEqual(item['proxy']['service'], 'vyos-radsecproxy@login.service')
        server = self.server(data)
        self.assertEqual((server['name'], server['address'], server['port']),
                         ('lab', '192.0.2.5', 2083))
        self.assertEqual(server['state'], 'connected')
        self.assertEqual(server['tls_version'], 'TLSv1.3')
        self.assertEqual(server['since'], '1970-01-01T00:16:40+00:00')
        self.assertEqual(server['ca_certificate']['name'], 'lab-ca')
        self.assertTrue(server['ca_certificate']['days_left'] > 300)
        self.assertEqual(server['certificate']['days_left'] in (9, 10), True)
        json.dumps(data)

    def test_no_events_means_connecting(self):
        data = self.collect({'server': {'lab': SERVER}})
        self.assertEqual(self.server(data)['state'], 'connecting')

    def test_stopped_proxy(self):
        data = self.collect({'server': {'lab': SERVER}}, [UP], active=False)
        self.assertEqual(self.server(data)['state'], 'stopped')
        self.assertEqual(data['consumers'][0]['proxy']['state'], 'inactive')

    def test_disabled_server_not_read_from_log(self):
        data = self.collect({'server': {'lab': {**SERVER, 'disable': {}}}}, [UP])
        self.assertEqual(self.server(data)['state'], 'disabled')

    def test_failed_server_has_last_error(self):
        data = self.collect({'server': {'lab': SERVER}},
                            ['closeh: connection to server lab lost'])
        server = self.server(data)
        self.assertEqual(server['state'], 'disconnected')
        self.assertEqual(server['last_error']['reason'], 'connection lost')

    def test_not_configured(self):
        with self.assertRaises(opmode.UnconfiguredSubsystem):
            self.collect(None)

    def test_unknown_consumer(self):
        with self.assertRaises(ValueError):
            self.collect({'server': {'lab': SERVER}}, consumer='wireless')

    def test_consumer_not_using_radsec(self):
        with self.assertRaises(opmode.UnconfiguredSubsystem):
            self.collect({'server': {'lab': SERVER}}, values={'login': []},
                         consumer='login')

    def test_no_consumers(self):
        data = self.collect({'server': {'lab': SERVER}}, values={'login': []})
        self.assertEqual(data, {'consumers': []})
        self.assertEqual(op.format_text(data), 'No RADIUS consumer uses RadSec')


class TestFormat(unittest.TestCase):
    def render(self, state, **extra):
        expires = datetime.now(timezone.utc) + timedelta(days=extra.pop('days', 100))
        cert = {'name': 'router', 'expires': expires.isoformat(),
                'days_left': (expires - datetime.now(timezone.utc)).days}
        server = {'name': 'lab', 'address': '192.0.2.5', 'port': 2083,
                  'state': state, 'tls_version': 'TLSv1.3',
                  'cipher': 'TLS_AES_256_GCM_SHA384', 'since': '2026-12-14T08:00:00+00:00',
                  'last_error': None, 'certificate': cert,
                  'ca_certificate': {**cert, 'name': 'lab-ca'}}
        server.update(extra)
        return op.format_text({'consumers': [{
            'consumer': 'login',
            'proxy': {'service': 'x', 'state': 'active', 'since': '2026-12-14T08:00:00+00:00'},
            'servers': [server]}]})

    def test_table(self):
        text = self.render('connected')
        self.assertIn('Consumer: login   Proxy: active since', text)
        self.assertIn('192.0.2.5:2083', text)
        self.assertIn('connected', text)
        self.assertIn('TLSv1.3', text)
        self.assertNotIn('Last error', text)
        self.assertNotIn('days)', text)

    def test_expiring_and_expired_certificates_flagged(self):
        self.assertIn('(9 days)', self.render('connected', days=10))
        text = self.render('connected', days=-3)
        self.assertIn('EXPIRED', text)

    def test_last_error_listed(self):
        text = self.render('failed', last_error={
            'time': '2026-12-14T08:01:00+00:00', 'reason': 'TCP connect failed'})
        self.assertIn('Last error', text)
        self.assertIn('TCP connect failed', text)


if __name__ == '__main__':
    unittest.main()
