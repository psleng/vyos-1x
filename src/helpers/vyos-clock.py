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
#
# The system clock without NTP (see vyos.utils.clock):
#   boot    never start before the last saved time or the image build time
#   save    keep the current time for the next boot (shutdown)
#   tick    timer: save hourly; while NTP is unavailable take the time from
#           GNSS, the cellular network or an HTTPS server
#   set     an administrator sets the time (CLI "set date", GUI)
#   status  where the clock came from and whether it is trusted

import argparse
import json
import os
import subprocess
import sys
import syslog
import time

from vyos.utils import clock

# Callers such as the GUI run with a reduced PATH (no /usr/sbin: hwclock)
os.environ['PATH'] = '/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin'


def fallback_config():
    """system clock fallback: (enabled, extra HTTPS servers, use cellular).
    With a wwan interface configured, cellular time is the wwan manager's
    (interfaces wwan <if> network-time: it follows NITZ updates and records
    the setting itself, or is disabled there)."""
    try:
        from vyos.configquery import ConfigTreeQuery
        config = ConfigTreeQuery()
        base = ['system', 'clock', 'fallback']
        if config.exists(base + ['disable']):
            return False, [], False
        wwan = config.exists(['interfaces', 'wwan'])
        return True, config.values(base + ['https-server']) or [], not wwan
    except Exception:
        return True, [], True


def show(state):
    def when(epoch):
        return time.strftime('%Y-%m-%d %H:%M:%S %Z', time.localtime(epoch)) if epoch else '-'

    detail = f' ({state["detail"]})' if state.get('detail') else ''
    print(f'Time:     {when(state["time"])}')
    print(f'Source:   {state["description"]}{detail}')
    print(f'Trusted:  {"yes" if state["trusted"] else "no"}')
    if state.get('set_at') and state['source'] != 'ntp':
        print(f'Set at:   {when(state["set_at"])}')
    if not state['ntp_synchronised']:
        enabled, servers, cellular = fallback_config()
        if not enabled:
            print('Fallback: disabled (system clock fallback disable)')
        else:
            servers = clock.https_servers(servers)
            print('Fallback: GNSS, cellular network'
                  + ('' if cellular else ' (interfaces wwan network-time)')
                  + (f', HTTPS ({", ".join(servers)})' if servers else ''))


def main():
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest='command', required=True)
    sub.add_parser('boot')
    sub.add_parser('save')
    sub.add_parser('tick')
    set_parser = sub.add_parser('set')
    set_parser.add_argument('--source', choices=('manual', 'browser'), required=True)
    set_parser.add_argument('--user', default='')
    when = set_parser.add_mutually_exclusive_group(required=True)
    when.add_argument('--epoch', type=int)
    when.add_argument('--date', help='as date(1) takes it: MMDDhhmm[[CC]YY][.ss]')
    status_parser = sub.add_parser('status')
    status_parser.add_argument('--json', action='store_true')
    args = parser.parse_args()

    syslog.openlog('vyos-clock', facility=syslog.LOG_DAEMON)

    if args.command == 'boot':
        before = int(time.time())
        source = clock.apply_floor(rtc_valid=clock.rtc_valid())
        if source in ('saved', 'build'):
            syslog.syslog(syslog.LOG_WARNING,
                          f'Hardware clock lost: clock moved forward {clock.floor_time() - before} s '
                          f'to the {"last saved time" if source == "saved" else "image build time"}; '
                          'the time is an estimate until NTP, GNSS, cellular or HTTPS sets it')
    elif args.command == 'save':
        clock.save()
    elif args.command == 'tick':
        def get_config():
            enabled, servers, cellular = fallback_config()
            return enabled, clock.https_servers(servers) if enabled else [], cellular

        message = clock.tick(get_config)
        if message:
            syslog.syslog(syslog.LOG_NOTICE, message)
    elif args.command == 'set':
        by = f' by {args.user}' if args.user else ''
        if args.epoch is not None:
            if not clock.plausible(args.epoch):
                print('The time is before this image was built; not set', file=sys.stderr)
                return 1
            clock.set_clock(args.epoch, args.source, args.user)
        else:
            if subprocess.run(['date', args.date]).returncode != 0:
                return 1
            subprocess.run(['hwclock', '--systohc', '--utc'], check=False)
            clock.record(args.source, args.user)
        syslog.syslog(syslog.LOG_NOTICE,
                      f'Clock set {"from a web browser" if args.source == "browser" else "manually"}{by}: '
                      + time.strftime('%Y-%m-%d %H:%M:%S %Z'))
    elif args.command == 'status':
        state = clock.status()
        if args.json:
            print(json.dumps(state))
        else:
            show(state)
    return 0


if __name__ == '__main__':
    sys.exit(main())
