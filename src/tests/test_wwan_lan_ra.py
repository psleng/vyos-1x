#!/usr/bin/env python3
# Copyright (C) 2024-2026 Perle Systems Limited
# SPDX-License-Identifier: GPL-2.0-or-later
#
# This program is free software; you can redistribute it and/or modify
# it under the terms of the GNU General Public License version 2 or later as
# published by the Free Software Foundation.

"""Tests for LAN-side management reachability without a cellular bearer.

ipv6-bridging: the bridged LAN's ULA prefixes are advertised whether or not
the bearer is up (router lifetime 0 without it), by a radvd unit that
outlives the wwan manager.  ip-passthrough: the management address survives
bearer loss and the downstream device gets a no-carrier lease.
"""

import sys
import tempfile
import types
from pathlib import Path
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

from vyos.utils.wwan import interfaces_wwan_bridging_radvd as lan_ra
from vyos.utils.wwan import interfaces_wwan_passthrough as pt_mod
from vyos.utils.wwan.interfaces_wwan_passthrough import PassthroughManager
from vyos.utils.wwan.interfaces_wwan_state_machine import ModemState
from vyos.utils.wwan.interfaces_wwan_state_machine import ModemStateMachine

IF_INET6 = (
    # fd08::1/64 on eth0
    'fd080000000000000000000000000001 02 40 00 80     eth0\n'
    # carrier global /64 on eth0 (not a ULA)
    '20010db8000000000000000000000001 02 40 00 80     eth0\n'
    # link-local on eth0
    'fe800000000000000000000000000001 02 40 20 80     eth0\n'
    # ULA /128 on eth0 (no prefix to advertise)
    'fd00000000000000000000000000beef 02 80 00 80     eth0\n'
    # ULA /64 on another interface
    'fd090000000000000000000000000001 03 40 00 80     eth1\n'
)


class TestLanUlaPrefixes(TestCase):
    def test_only_ula_64_on_lan(self):
        with tempfile.NamedTemporaryFile('w', suffix='if_inet6') as f:
            f.write(IF_INET6)
            f.flush()
            self.assertEqual(lan_ra.lan_ula_prefixes('eth0', Path(f.name)),
                             ['fd08::/64'])


class TestRender(TestCase):
    def state(self, carrier=None):
        s = dict(lan_ra.DEFAULT_STATE, lan='eth0')
        s['carrier'] = carrier
        return s

    def test_ula_only_is_not_a_default_router(self):
        conf = lan_ra.render('wwan0', self.state(), ['fd08::/64'])
        self.assertIn('AdvDefaultLifetime 0;', conf)
        self.assertIn('prefix fd08::/64', conf)
        self.assertNotIn('RDNSS', conf)

    def test_carrier_and_ula(self):
        carrier = {'prefix': '2001:db8::', 'plen': 64, 'dns': ['2001:db8::53'],
                   'preferred': 1800, 'valid': 3600, 'router_lifetime': None}
        conf = lan_ra.render('wwan0', self.state(carrier), ['fd08::/64'])
        self.assertIn('AdvDefaultLifetime 60;', conf)
        self.assertIn('prefix 2001:db8::/64', conf)
        self.assertIn('prefix fd08::/64', conf)
        self.assertIn('RDNSS 2001:db8::53', conf)

    def test_translate_prefix_not_advertised_twice(self):
        carrier = {'prefix': 'fd08::', 'plen': 64, 'dns': [],
                   'preferred': 1800, 'valid': 3600, 'router_lifetime': None}
        conf = lan_ra.render('wwan0', self.state(carrier), ['fd08::/64'])
        self.assertEqual(conf.count('prefix fd08::/64'), 1)

    def test_nothing_to_advertise(self):
        self.assertIsNone(lan_ra.render('wwan0', self.state(), []))


class _FakeSystemd:
    def __init__(self):
        self.active = set()
        self.calls = []

    def __call__(self, *args):
        args = [a for a in args if a != '--no-block']
        self.calls.append(args[0])
        unit = args[-1]
        if args[0] == 'is-active':
            return 0 if unit in self.active else 3
        if args[0] in ('start', 'restart'):
            self.active.add(unit)
        elif args[0] == 'stop':
            self.active.discard(unit)
        return 0


class TestUnitControl(TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.systemd = _FakeSystemd()
        self.ulas = ['fd08::/64']
        for target, value in (
                ('RUN_DIR', Path(tmp.name)),
                ('_systemctl', self.systemd),
                ('lan_ula_prefixes', lambda lan: list(self.ulas)),
                ('time', SimpleNamespace(sleep=lambda s: None))):
            p = patch.object(lan_ra, target, value)
            p.start()
            self.addCleanup(p.stop)

    def conf(self):
        return lan_ra.conf_path('wwan0').read_text()

    def job_calls(self):
        return [c for c in self.systemd.calls if c != 'is-active']

    def test_bearer_cycle(self):
        lan_ra.configure('wwan0', 'eth0')
        self.assertEqual(self.job_calls(), ['start'])
        self.assertIn('AdvDefaultLifetime 0;', self.conf())

        lan_ra.set_carrier('wwan0', '2001:db8::', 64)
        self.assertIn('prefix 2001:db8::/64', self.conf())
        self.assertEqual(self.job_calls()[-1], 'reload')

        # periodic refresh with nothing changed reloads nothing
        n = len(self.job_calls())
        lan_ra.configure('wwan0', 'eth0')
        self.assertEqual(len(self.job_calls()), n)
        self.assertIn('prefix 2001:db8::/64', self.conf())

        lan_ra.clear_carrier('wwan0')
        self.assertNotIn('2001:db8::', self.conf())
        self.assertIn('prefix fd08::/64', self.conf())
        self.assertIn('AdvDefaultLifetime 0;', self.conf())

    def test_no_ula_and_no_carrier_stops(self):
        lan_ra.configure('wwan0', 'eth0')
        self.ulas = []
        lan_ra.configure('wwan0', 'eth0')
        self.assertEqual(self.job_calls()[-1], 'stop')
        self.assertFalse(lan_ra.conf_path('wwan0').exists())

    def test_lan_change_drops_carrier_and_restarts(self):
        lan_ra.configure('wwan0', 'eth0')
        lan_ra.set_carrier('wwan0', '2001:db8::', 64)
        lan_ra.configure('wwan0', 'eth1')
        self.assertEqual(self.job_calls()[-1], 'restart')
        self.assertNotIn('2001:db8::', self.conf())
        self.assertIn('interface eth1', self.conf())

    def test_manager_stopped_withdraws_carrier(self):
        lan_ra.configure('wwan0', 'eth0')
        lan_ra.set_carrier('wwan0', '2001:db8::', 64)
        confs = []
        real_sync = lan_ra._sync_locked

        def record(wwan, state, restart=False):
            changed = real_sync(wwan, state, restart)
            confs.append(lan_ra.conf_path(wwan).read_text())
            return changed

        with patch.object(lan_ra, '_sync_locked', record):
            lan_ra.manager_stopped()
        deprecated, final = confs
        self.assertIn('AdvPreferredLifetime 0;', deprecated)
        self.assertIn('AdvDefaultLifetime 0;', deprecated)
        self.assertNotIn('2001:db8::', final)
        self.assertIn('prefix fd08::/64', final)

    def test_remove(self):
        self.assertFalse(lan_ra.remove('wwan0'))
        lan_ra.configure('wwan0', 'eth0')
        self.assertTrue(lan_ra.remove('wwan0'))
        self.assertEqual(self.job_calls()[-1], 'stop')
        self.assertFalse(lan_ra.state_path('wwan0').exists())


class TestNoCarrierHelpers(TestCase):
    def test_pool_next_to_mgmt(self):
        self.assertEqual(pt_mod._no_carrier_pool_v4('192.168.200.1'),
                         ('192.168.200.2', '255.255.255.252', '192.168.200.1/30'))

    def test_pool_widens_when_mgmt_is_not_a_host(self):
        # .3 is the broadcast address of its /30
        self.assertEqual(pt_mod._no_carrier_pool_v4('192.168.200.3'),
                         ('192.168.200.1', '255.255.255.248', '192.168.200.3/29'))

    def test_pool_without_v4_mgmt(self):
        self.assertIsNone(pt_mod._no_carrier_pool_v4(''))

    def test_mgmt_v6_net(self):
        self.assertEqual(pt_mod._mgmt_v6_net('fd00:6c61:6e30::1'),
                         'fd00:6c61:6e30::/64')
        self.assertIsNone(pt_mod._mgmt_v6_net('fe80::1'))
        self.assertIsNone(pt_mod._mgmt_v6_net(''))

    def test_mgmt_v6_shadow(self):
        # dnsmasq only advertises a prefix the port holds a /64 address in
        self.assertEqual(pt_mod._mgmt_v6_shadow('fd00:6c61:6e30::1'),
                         'fd00:6c61:6e30::2/64')

    def test_iface_has_v6_prefix(self):
        with tempfile.NamedTemporaryFile('w', suffix='if_inet6') as f:
            f.write(IF_INET6)
            f.flush()
            path = Path(f.name)
            self.assertTrue(pt_mod._iface_has_v6_prefix('eth0', 'fd08::/64', path))
            # only a /128 of fd00::/64 there
            self.assertFalse(pt_mod._iface_has_v6_prefix('eth0', 'fd00::/64', path))
            self.assertFalse(pt_mod._iface_has_v6_prefix('eth1', 'fd08::/64', path))


def _passthrough(tmpdir):
    with patch.object(pt_mod, 'RUN_DIR', Path(tmpdir)):
        mgr = PassthroughManager(0)
    mgr.update_config({
        'enabled': True, 'interface': 'eth1',
        'management_address': '192.168.200.1/32',
        'management_address_ipv6': 'fd00:6c61:6e30::1/128',
        'mgmt_v4_ip': '192.168.200.1', 'mgmt_v6_ip': 'fd00:6c61:6e30::1',
    })
    return mgr


class TestPassthroughNoCarrier(IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        p = patch.object(pt_mod, 'RUN_DIR', Path(tmp.name))
        p.start()
        self.addCleanup(p.stop)
        self.run_cmd = AsyncMock(return_value=(0, '', ''))
        p = patch.object(pt_mod, '_run', self.run_cmd)
        p.start()
        self.addCleanup(p.stop)
        p = patch.object(pt_mod, '_iface_has_v6_prefix', return_value=False)
        p.start()
        self.addCleanup(p.stop)
        self.mgr = _passthrough(tmp.name)
        self.mgr._start_or_reload_dnsmasq = AsyncMock()
        self.mgr._ensure_reconcile_task = Mock()

    async def test_no_carrier_lease(self):
        await self.mgr.ensure_mgmt_only()
        conf = self.mgr._conf_path().read_text()
        self.assertIn('dhcp-range=set:nocarrier4,192.168.200.2,192.168.200.2,'
                      '255.255.255.252,120', conf)
        self.assertIn('dhcp-option=tag:nocarrier4,3\n', conf)
        self.assertIn('dhcp-option=tag:nocarrier4,51,120\n', conf)
        self.assertIn('dhcp-range=set:mgmt6,fd00:6c61:6e30::,ra-only,64', conf)
        self.assertIn('ra-param=eth1,60,0', conf)
        self.assertTrue(self.mgr._no_carrier_active)
        self.mgr._start_or_reload_dnsmasq.assert_awaited_once_with(force_restart=True)
        self.run_cmd.assert_any_await('ip', 'addr', 'add', '192.168.200.1/30',
                                      'dev', 'eth1')
        self.run_cmd.assert_any_await('ip', '-6', 'addr', 'add',
                                      'fd00:6c61:6e30::2/64', 'dev', 'eth1')

    async def test_short_configured_lease_applies(self):
        # devices that ignore FORCERENEW rely on a short lease-time
        self.mgr.cfg.lease_time = 30
        await self.mgr.ensure_mgmt_only()
        conf = self.mgr._conf_path().read_text()
        self.assertIn('dhcp-option=tag:nocarrier4,51,30\n', conf)
        self.assertIn('dhcp-option=tag:nocarrier4,58,15\n', conf)

    async def test_idempotent_while_dnsmasq_runs(self):
        await self.mgr.ensure_mgmt_only()
        with patch.object(self.mgr, '_read_pid', return_value=1), \
                patch.object(PassthroughManager, '_pid_alive', return_value=True):
            await self.mgr.ensure_mgmt_only()
        self.mgr._start_or_reload_dnsmasq.assert_awaited_once()

    async def test_no_op_while_carrier_installed(self):
        self.mgr._carrier_active = True
        await self.mgr.ensure_mgmt_only()
        self.mgr._start_or_reload_dnsmasq.assert_not_awaited()
        self.assertFalse(self.mgr._no_carrier_active)

    async def test_bearer_loss_keeps_mgmt(self):
        self.mgr._carrier_active = True
        self.mgr._mgmt_v4_added = True
        self.mgr._force_release_v4 = AsyncMock()
        await self.mgr.teardown(keep_mgmt=True)
        self.mgr._force_release_v4.assert_awaited_once()
        self.assertTrue(self.mgr._mgmt_v4_added)
        self.assertFalse(self.mgr._carrier_active)

    async def test_no_carrier_lease_not_force_released(self):
        await self.mgr.ensure_mgmt_only()
        self.mgr._force_release_v4 = AsyncMock()
        await self.mgr.teardown(keep_mgmt=True)
        self.mgr._force_release_v4.assert_not_awaited()
        self.assertFalse(self.mgr._no_carrier_active)

    async def test_bearer_return_moves_device_to_carrier(self):
        await self.mgr.ensure_mgmt_only()
        self.mgr._start_or_reload_dnsmasq.reset_mock()
        def leave():
            self.mgr._no_carrier_active = False
            return True     # the device held a no-carrier lease
        self.mgr._leave_no_carrier = AsyncMock(side_effect=leave)
        self.mgr._bounce_downstream_link = AsyncMock()
        for name in ('_apply_passthrough_sysctls', '_swap_local_table_priority',
                     '_install_inbound_route_v4', '_install_src_whitelist_v4',
                     '_install_mss_clamp'):
            setattr(self.mgr, name, AsyncMock())
        await self.mgr.apply('10.1.2.3', None, carrier_v4_prefix=30)
        self.mgr._leave_no_carrier.assert_awaited_once()
        self.mgr._start_or_reload_dnsmasq.assert_awaited_once_with(force_restart=True)
        self.mgr._bounce_downstream_link.assert_awaited_once()
        self.assertTrue(self.mgr._carrier_active)
        conf = self.mgr._conf_path().read_text()
        self.assertIn('dhcp-range=set:passthru4,10.1.2.3', conf)
        # IPv4-only bearer: management /64 stays on-link only
        self.assertIn('dhcp-range=set:mgmt6,fd00:6c61:6e30::,ra-only,64', conf)
        self.assertIn('ra-param=eth1,60,0', conf)

    async def test_first_connect_without_lease_does_not_bounce(self):
        await self.mgr.ensure_mgmt_only()
        self.mgr._bounce_downstream_link = AsyncMock()
        self.mgr._force_release_v4 = AsyncMock()
        for name in ('_apply_passthrough_sysctls', '_swap_local_table_priority',
                     '_install_inbound_route_v4', '_install_src_whitelist_v4',
                     '_install_mss_clamp'):
            setattr(self.mgr, name, AsyncMock())
        await self.mgr.apply('10.1.2.3', None, carrier_v4_prefix=30)
        self.mgr._bounce_downstream_link.assert_not_awaited()
        self.assertFalse(self.mgr._no_carrier_active)


class TestPassthroughLanBounce(IsolatedAsyncioTestCase):
    """An admin-down of the LAN port deletes the passthru-table routes and the
    link-local; both must come back or replies for the carrier IP leave via
    wwan and the port cannot send RAs."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.run_cmd = AsyncMock(return_value=(0, '', ''))
        for target, value in (('_run', self.run_cmd),
                              ('REACQUIRE_BOUNCE_SETTLE_S', 0)):
            p = patch.object(pt_mod, target, value)
            p.start()
            self.addCleanup(p.stop)
        self.mgr = _passthrough(tmp.name)
        self.mgr._inbound_v4_addr = '10.1.2.3'
        self.mgr._inbound_v6_addr = '2001:db8:1::/64'
        self.mgr._carrier_active = True

    def assert_restored(self, link_local):
        calls = [c.args for c in self.run_cmd.await_args_list]
        self.assertIn(('ip', '-4', 'route', 'replace', '10.1.2.3/32', 'dev',
                       'eth1', 'table', '200'), calls)
        self.assertIn(('ip', '-6', 'route', 'replace', '2001:db8:1::/64',
                       'dev', 'eth1', 'table', '200'), calls)
        self.assertIn(('ip', '-6', 'addr', 'add', link_local, 'dev', 'eth1'),
                      calls)
        return calls

    async def test_bounce_restores_routes_and_link_local(self):
        # present before the bounce, gone after it
        with patch.object(pt_mod, '_iface_link_locals',
                          side_effect=[['fe80::1/64'], []]):
            await self.mgr._bounce_downstream_link()
        calls = self.assert_restored('fe80::1/64')
        self.assertGreater(
            calls.index(('ip', '-4', 'route', 'replace', '10.1.2.3/32', 'dev',
                         'eth1', 'table', '200')),
            calls.index(('ip', 'link', 'set', 'dev', 'eth1', 'up')))

    async def test_reconcile_heals_missing_routes_and_link_local(self):
        with patch.object(pt_mod, '_iface_link_locals', return_value=[]), \
                patch.object(self.mgr, '_default_link_local',
                             return_value='fe80::280:baff:fe00:218/64'):
            await self.mgr._heal_lan_port_state()
        self.assert_restored('fe80::280:baff:fe00:218/64')

    async def test_reconcile_leaves_intact_port_alone(self):
        self.run_cmd.return_value = (0, 'route present\n', '')
        with patch.object(pt_mod, '_iface_link_locals',
                          return_value=['fe80::1/64']):
            await self.mgr._heal_lan_port_state()
        for call in self.run_cmd.await_args_list:
            self.assertNotIn('replace', call.args)
            self.assertNotIn('add', call.args)

    def test_iface_link_locals(self):
        with tempfile.NamedTemporaryFile('w', suffix='if_inet6') as f:
            f.write(IF_INET6)
            f.flush()
            self.assertEqual(pt_mod._iface_link_locals('eth0', Path(f.name)),
                             ['fe80::1/64'])
            self.assertEqual(pt_mod._iface_link_locals('eth1', Path(f.name)), [])


class TestPassthroughShadowScope(IsolatedAsyncioTestCase):
    """The carrier-subnet shadow must not be the ARP source towards the
    device: a /32 downstream has no route to it on the passthrough port, so
    with arp_filter=1 (VyOS default) it ignores the request."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.run_cmd = AsyncMock(return_value=(0, '', ''))
        p = patch.object(pt_mod, '_run', self.run_cmd)
        p.start()
        self.addCleanup(p.stop)
        self.mgr = _passthrough(tmp.name)

    def shadow_adds(self):
        return [c.args for c in self.run_cmd.await_args_list
                if c.args[:3] == ('ip', 'addr', 'replace')]

    async def test_shadow_is_host_scope(self):
        await self.mgr._ensure_shadow_addrs('10.113.90.221', None, 0, 30)
        self.assertEqual(self.shadow_adds(), [
            ('ip', 'addr', 'replace', '10.113.90.222/30', 'dev', 'eth1',
             'noprefixroute', 'scope', 'host')])

    async def test_legacy_mode_keeps_shadow_as_source(self):
        # legacy hands the shadow out as the on-link gateway
        self.mgr.cfg.legacy_dhcpv4_compat = True
        await self.mgr._ensure_shadow_addrs('10.113.90.221', None, 0, 30)
        self.assertEqual(self.shadow_adds(), [
            ('ip', 'addr', 'replace', '10.113.90.222/30', 'dev', 'eth1',
             'noprefixroute')])

    async def test_legacy_toggle_readds_shadow(self):
        await self.mgr._ensure_shadow_addrs('10.113.90.221', None, 0, 30)
        await self.mgr._ensure_shadow_addrs('10.113.90.221', None, 0, 30)
        self.assertEqual(len(self.shadow_adds()), 1)
        self.mgr.cfg.legacy_dhcpv4_compat = True
        await self.mgr._ensure_shadow_addrs('10.113.90.221', None, 0, 30)
        self.run_cmd.assert_any_await('ip', 'addr', 'del', '10.113.90.222/30',
                                      'dev', 'eth1')
        self.assertEqual(self.shadow_adds()[-1][-1], 'noprefixroute')


class TestFsmBearerLoss(IsolatedAsyncioTestCase):
    def fsm(self, state=ModemState.DISCONNECTED.value):
        fsm = ModemStateMachine.__new__(ModemStateMachine)
        fsm.interface_number = 0
        fsm.machine = SimpleNamespace(current_state=state)
        fsm._passthrough = SimpleNamespace(
            cfg=SimpleNamespace(is_active=lambda: True),
            teardown=AsyncMock(), ensure_mgmt_only=AsyncMock())
        fsm._bridging_radvd = SimpleNamespace(
            stop=AsyncMock(), clear_carrier=AsyncMock(), refresh=AsyncMock())
        fsm._bridging_stop_background_tasks = Mock()
        fsm._bridging_remove_nptv6 = AsyncMock()
        fsm._bridging_flush_proxy_entries = AsyncMock()
        fsm._bridging_restore_sysctls = AsyncMock()
        fsm._bridging_applied = {}
        fsm._bridging_pending = set()
        return fsm

    async def test_passthrough_bearer_lost_keeps_mgmt(self):
        fsm = self.fsm()
        await fsm._passthrough_bearer_lost('test')
        fsm._passthrough.teardown.assert_awaited_once_with(keep_mgmt=True)
        fsm._passthrough.ensure_mgmt_only.assert_awaited_once()

    async def test_no_carrier_ensure_skipped_when_connected(self):
        fsm = self.fsm(ModemState.CONNECTED.value)
        await fsm._passthrough_ensure_no_carrier()
        fsm._passthrough.ensure_mgmt_only.assert_not_awaited()

    async def test_bearer_loss_keeps_ula_advertisements(self):
        fsm = self.fsm()
        await fsm._bridging_remove_all()
        fsm._bridging_radvd.clear_carrier.assert_awaited_once()
        fsm._bridging_radvd.stop.assert_not_awaited()

    async def test_permanent_teardown_stops_radvd(self):
        fsm = self.fsm()
        await fsm._bridging_remove_all(permanent=True)
        fsm._bridging_radvd.stop.assert_awaited_once()
        fsm._bridging_radvd.clear_carrier.assert_not_awaited()

    async def _teardown(self, **kwargs):
        fsm = self.fsm()
        fsm._remove_default_routes = AsyncMock()
        fsm._remove_fsm_mss_clamp = AsyncMock()
        fsm._set_interface_down = AsyncMock()
        fsm._clear_signal_led = AsyncMock()
        await fsm._teardown_downstream_features(remove_default_route=True, **kwargs)
        return fsm

    async def test_airplane_mode_keeps_lan_management(self):
        fsm = await self._teardown(keep_lan_management=True)
        fsm._passthrough.teardown.assert_awaited_once_with(keep_mgmt=True)
        fsm._passthrough.ensure_mgmt_only.assert_awaited_once()
        fsm._bridging_radvd.stop.assert_not_awaited()

    async def test_interface_delete_removes_lan_management(self):
        fsm = await self._teardown()
        fsm._passthrough.teardown.assert_awaited_once_with()
        fsm._passthrough.ensure_mgmt_only.assert_not_awaited()
        fsm._bridging_radvd.stop.assert_awaited_once()



class TestPassthroughHelperAddresses(IsolatedAsyncioTestCase):
    """Carrier-subnet shadows / the no-carrier /30 outlive a manager restart;
    the next process must remove them, not leave a previous carrier's
    shadow on the port forever."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.run_dir = Path(tmp.name)
        p = patch.object(pt_mod, 'RUN_DIR', self.run_dir)
        p.start()
        self.addCleanup(p.stop)
        self.run_cmd = AsyncMock(return_value=(0, '', ''))
        p = patch.object(pt_mod, '_run', self.run_cmd)
        p.start()
        self.addCleanup(p.stop)
        self.mgr = _passthrough(tmp.name)

    async def test_added_shadow_is_recorded_and_forgotten(self):
        await self.mgr._ensure_shadow_addrs('10.113.90.221', None, 0, 30)
        self.assertEqual(self.mgr._recorded_addrs(), ['10.113.90.222/30'])
        await self.mgr._remove_shadow_v4()
        self.assertEqual(self.mgr._recorded_addrs(), [])

    async def test_new_process_reaps_leftovers_once(self):
        (self.run_dir / 'passthru-eth1.addrs').write_text(
            '10.247.32.141/30\n192.168.200.1/30\n')
        await self.mgr._reap_stale_addrs()
        self.run_cmd.assert_any_await('ip', 'addr', 'del', '10.247.32.141/30',
                                      'dev', 'eth1')
        self.run_cmd.assert_any_await('ip', 'addr', 'del', '192.168.200.1/30',
                                      'dev', 'eth1')
        self.assertEqual(self.mgr._recorded_addrs(), [])
        self.run_cmd.reset_mock()
        await self.mgr._ensure_shadow_addrs('10.113.90.221', None, 0, 30)
        await self.mgr._reap_stale_addrs()
        # its own shadow is not reaped later in the same process
        self.assertNotIn('del', [c.args[2] for c in self.run_cmd.await_args_list])


class TestDeprecationRaRidesOutBounce(IsolatedAsyncioTestCase):
    async def test_failed_sends_are_retried(self):
        with tempfile.TemporaryDirectory() as tmp:
            mgr = _passthrough(tmp)
        sock = Mock()
        sock.__enter__ = Mock(return_value=sock)
        sock.__exit__ = Mock(return_value=False)
        # no link-local for the first two sends (port bounce)
        sock.sendto.side_effect = [OSError(101, 'Network is unreachable')] * 2 + [None] * 10
        with patch.object(pt_mod.socket, 'if_nametoindex', return_value=3), \
                patch.object(pt_mod.socket, 'socket', return_value=sock):
            await mgr._send_deprecation_ra_v6('2001:db8:1::5', 64,
                                              count=5, interval=0)
        self.assertEqual(sock.sendto.call_count, 7)
