# Copyright (C) 2026 Perle Systems Limited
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

"""Temporary accounts: system login user <name> valid-until <time>.

At that time the account expires (/etc/shadow expiry date in the past), so
PAM refuses every login (password, SSH key, console, GUI), and the user's
sessions are ended. A transient systemd timer does it on time; the commit at
boot and every system login commit re-check it, so a missed timer is caught.
"""

import syslog
from datetime import datetime
from datetime import timedelta
from time import sleep

from vyos.utils.process import run

VALID_UNTIL_FORMAT = '%Y-%m-%dT%H:%M'
# Default for system login temporary-account max-lifetime (days): the longest
# a temporary account may be given at a time; extend it with a new valid-until
DEFAULT_MAX_LIFETIME_DAYS = 30
EXPIRE_HELPER = '/usr/libexec/vyos/vyos-login-expire.py'


def parse_valid_until(value: str) -> datetime:
    """The local time of a valid-until value; ValueError if not a real date"""
    return datetime.strptime(value, VALID_UNTIL_FORMAT)


def has_expired(value: str, now: datetime = None) -> bool:
    return parse_valid_until(value) <= (now or datetime.now())


def exceeds_max_lifetime(value: str, max_days: int = DEFAULT_MAX_LIFETIME_DAYS,
                         now: datetime = None) -> bool:
    return parse_valid_until(value) > (now or datetime.now()) + timedelta(days=int(max_days))


def timer_unit(user: str) -> str:
    return f'vyos-login-expire-{user}'


def end_sessions(user: str) -> None:
    """Hang up the user's processes; kill those still left after 5 seconds"""
    for _ in range(20):
        if run(f'pkill -HUP -u {user}') != 0:
            return
        sleep(0.25)
    run(f'pkill -KILL -u {user}')


def expire_account(user: str) -> None:
    run(f'usermod --expiredate 1 {user}')
    end_sessions(user)
    syslog.syslog(syslog.LOG_NOTICE, f'Account {user} expired (system login valid-until)')


def disarm(user: str) -> None:
    unit = timer_unit(user)
    run(f'systemctl stop {unit}.timer {unit}.service')
    run(f'systemctl reset-failed {unit}.timer {unit}.service')


def apply(user: str, valid_until: str = None, now: datetime = None) -> None:
    """Make the account's expiry match its valid-until (None: no expiry)"""
    disarm(user)
    if valid_until and has_expired(valid_until, now):
        expire_account(user)
        return
    run(f"usermod --expiredate '' {user}")
    if valid_until:
        when = parse_valid_until(valid_until)
        run(f"systemd-run --quiet --unit {timer_unit(user)} "
            f"--on-calendar '{when:%Y-%m-%d %H:%M:00}' "
            f"--timer-property=AccuracySec=1s {EXPIRE_HELPER} --user {user}")
