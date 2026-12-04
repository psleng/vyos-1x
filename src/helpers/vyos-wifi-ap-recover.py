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

"""Bring wireless access points back after the Wi-Fi driver re-creates them.

When the NXP 88W9098 firmware hangs, its driver resets it and deletes and
re-creates every Wi-Fi interface. hostapd@<if> is bound to its interface, so
systemd stops it, and the new interfaces lack their VyOS settings (MAC,
bridge, addresses). The radios come back as mwiphy<N> rather than phy<N>;
interfaces_wireless.py resolves that (nxpwifiutils.resolve_phy). Nothing
restarted them: the access points stayed down until a commit or reboot.

--stopped IF   ExecStopPost of hostapd@IF: if IF was removed or re-created
               (its interface index changed) outside a commit, start
               vyos-wifi-ap-recover.service (one run for all radios).
--recover      that service: wait for the radios and their interfaces to
               settle, then re-apply each configured
               access point whose hostapd is not running, one at a time so
               their channel scans do not overlap. If the radios never come
               back, reload the driver once (nxp.service) and try again.
"""

import argparse
import fcntl
import os
import subprocess
import sys
import syslog
import time

CONF_SCRIPT = '/usr/libexec/vyos/conf_mode/interfaces_wireless.py'
RECOVER_UNIT = 'vyos-wifi-ap-recover.service'
DRIVER_UNIT = 'nxp.service'
LOCK_FILE = '/run/vyos-wifi-ap-recover.lock'

APPEAR_TIMEOUT = 90
SETTLE_SECONDS = 5
# An access point scans for a channel when it starts; let it finish before
# starting the next one
SCAN_GAP_SECONDS = 20


def log(priority, message):
    syslog.syslog(priority, message)


def systemctl(*args):
    return subprocess.run(['systemctl', *args], stdout=subprocess.DEVNULL,
                          stderr=subprocess.DEVNULL).returncode


def hostapd_active(ifname):
    return systemctl('is-active', '--quiet', f'hostapd@{ifname}.service') == 0


def commit_in_progress():
    from vyos.utils.commit import commit_in_progress2
    return commit_in_progress2()


def boot_complete():
    from vyos.utils.boot import boot_configuration_complete
    return boot_configuration_complete()


def configured_access_points():
    """Wireless access points in the running config, not disabled."""
    from vyos.configquery import op_mode_config_dict
    wireless = op_mode_config_dict(['interfaces', 'wireless'],
                                   key_mangling=('-', '_'),
                                   get_first_key=True) or {}
    return sorted(ifname for ifname, conf in wireless.items()
                  if isinstance(conf, dict)
                  and conf.get('type') == 'access-point'
                  and 'disable' not in conf)


def ifindex(ifname):
    try:
        with open(f'/sys/class/net/{ifname}/ifindex') as f:
            return f.read().strip()
    except OSError:
        return None


def started_ifindex(ifname):
    """The interface index hostapd@ifname started on (its ExecStartPost)."""
    try:
        with open(f'/run/hostapd/{ifname}.ifindex') as f:
            return f.read().strip() or None
    except OSError:
        return None


def stopped(ifname):
    """hostapd@ifname has stopped. A commit or shutdown stops it on the
    interface it started on; recovery is only needed when that interface
    vanished. The driver can re-create it under the same name before hostapd
    has finished stopping, so compare the interface index, not the name."""
    current = ifindex(ifname)
    started = started_ifindex(ifname)
    # No record (started before it was kept): the interface being there will do
    if current is not None and started in (None, current):
        return 0
    if not os.path.exists(f'/run/hostapd/{ifname}.conf'):
        return 0
    if not boot_complete() or commit_in_progress():
        return 0
    log(syslog.LOG_WARNING, f'{ifname} was removed while its access point was '
                            f'running (Wi-Fi driver reset?); starting recovery')
    return systemctl('start', '--no-block', RECOVER_UNIT)


def wifi_snapshot():
    """Each radio with the network interfaces it has."""
    snapshot = []
    try:
        phys = sorted(os.listdir('/sys/class/ieee80211'))
    except OSError:
        return ()
    for phy in phys:
        try:
            netdevs = sorted(os.listdir(f'/sys/class/ieee80211/{phy}/device/net'))
        except OSError:
            netdevs = []
        snapshot.append((phy, tuple(netdevs)))
    return tuple(snapshot)


def wait_for_radios(timeout):
    """True once the radios are back and their interfaces have not changed
    for SETTLE_SECONDS, outside a commit: a driver reset deletes and
    re-creates them (udev then renames them), at times more than once.
    Interfaces VyOS added itself are re-created by the configuration."""
    deadline = time.monotonic() + timeout
    last, stable_since = None, None
    while time.monotonic() < deadline:
        current = wifi_snapshot()
        if current and current == last and not commit_in_progress():
            if time.monotonic() - stable_since >= SETTLE_SECONDS:
                return True
        else:
            last, stable_since = current, time.monotonic()
        time.sleep(1)
    return False


def reapply(ifname):
    env = dict(os.environ, VYOS_TAGNODE_VALUE=ifname)
    result = subprocess.run([CONF_SCRIPT], env=env, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True)
    output = ' '.join(result.stdout.split())
    if result.returncode != 0:
        log(syslog.LOG_ERR, f'{ifname}: re-applying its configuration failed: {output}')
        return False
    log(syslog.LOG_NOTICE, f'{ifname}: configuration re-applied, access point restarting')
    return True


def recover():
    with open(LOCK_FILE, 'w') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)

        access_points = configured_access_points()
        if not access_points:
            return 0

        if not wait_for_radios(APPEAR_TIMEOUT):
            if systemctl('cat', DRIVER_UNIT) == 0:
                log(syslog.LOG_WARNING, f'Wi-Fi radios did not come back; '
                                        f'reloading the Wi-Fi driver ({DRIVER_UNIT})')
                systemctl('restart', DRIVER_UNIT)
            if not wait_for_radios(APPEAR_TIMEOUT):
                log(syslog.LOG_ERR, 'Wi-Fi radios did not come back; recovery gave up')
                return 1

        failed = False
        for ifname in access_points:
            if hostapd_active(ifname):
                continue
            if commit_in_progress():
                # The commit configures the interfaces itself
                log(syslog.LOG_INFO, 'commit in progress; leaving Wi-Fi to it')
                return 0
            failed |= not reapply(ifname)
            time.sleep(SCAN_GAP_SECONDS)
        return 1 if failed else 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split('\n', 1)[0])
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument('--stopped', metavar='IFNAME')
    group.add_argument('--recover', action='store_true')
    args = parser.parse_args(argv)

    syslog.openlog(ident='vyos-wifi-ap-recover', logoption=syslog.LOG_PID,
                   facility=syslog.LOG_DAEMON)
    if args.stopped:
        return stopped(args.stopped)
    return recover()


if __name__ == '__main__':
    sys.exit(main())
