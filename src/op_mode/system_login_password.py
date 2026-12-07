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
# op-mode: set system login user <user> password
#
# Sets a local user's password from operational mode. Administrators may set
# any configured user's password. Members of an operator group with
# 'password-reset' may set the password of operator-level users only (never
# an administrator's, never creating a user). The password is prompted for
# on the terminal, never taken from the command line.
#
# Operators reach this through vyos-op-run, which runs it as root after the
# command-policy check, so the real caller is taken from the login session's
# audit uid, which the user cannot change.

import argparse
import getpass
import grp
import json
import os
import pwd
import sys

OPERATORS_FILE = '/etc/vyos/operators.json'
ADMIN_GROUP = 'vyattacfg'


def login_user() -> str:
    """The user who logged in to this session (not the effective user)."""
    try:
        with open('/proc/self/loginuid') as f:
            uid = int(f.read().strip())
        if uid != 0xFFFFFFFF:
            return pwd.getpwuid(uid).pw_name
    except (OSError, ValueError, KeyError):
        pass
    return os.getlogin()


def is_admin(user: str) -> bool:
    try:
        entry = pwd.getpwnam(user)
    except KeyError:
        return False
    if entry.pw_uid == 0:
        return True
    admin_gid = grp.getgrnam(ADMIN_GROUP).gr_gid
    return admin_gid in os.getgrouplist(user, entry.pw_gid)


def read_operators(path: str = OPERATORS_FILE) -> dict:
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {'users': {}, 'groups': {}}


def may_reset_passwords(user: str, operators: dict) -> bool:
    groups = operators.get('users', {}).get(user) or []
    return any(
        'password_reset' in (operators.get('groups', {}).get(g) or {}) for g in groups
    )


def check_allowed(caller: str, target: str, caller_is_admin: bool,
                  target_exists: bool, operators: dict) -> None:
    """Raise PermissionError/LookupError if caller may not set target's password."""
    if not target_exists:
        raise LookupError(f'User "{target}" does not exist')
    if caller_is_admin:
        return
    if not may_reset_passwords(caller, operators):
        raise PermissionError(
            'You are not allowed to set passwords (your operator group needs '
            'password-reset)'
        )
    if target not in operators.get('users', {}):
        raise PermissionError(
            f'You may only set the password of operator users; "{target}" is not one'
        )


def read_password() -> str:
    first = getpass.getpass('New password: ')
    if not first:
        raise ValueError('The password must not be empty')
    if getpass.getpass('Retype new password: ') != first:
        raise ValueError('The passwords do not match')
    return first


def set_password(user: str, password: str, caller: str) -> None:
    from vyos.configsession import ConfigSession

    # Attribute the commit to the caller, not to root
    os.environ['COMMIT_USER'] = caller
    # The commit rewrites the active config tree with this umask; the
    # operator's 022 would leave it unwritable for administrators (the
    # configure shell and the HTTP API use 002 too)
    os.umask(0o002)
    session = ConfigSession(os.getpid(), 'set-user-password')
    session.set(['system', 'login', 'user', user, 'authentication',
                 'plaintext-password'], value=password)
    session.commit()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument('--user', required=True)
    args = parser.parse_args()

    from vyos.config import Config

    caller = login_user()
    target = args.user
    target_exists = Config().exists(['system', 'login', 'user', target])
    try:
        check_allowed(caller, target, is_admin(caller), target_exists,
                      read_operators())
        password = read_password()
        set_password(target, password, caller)
    except (PermissionError, LookupError, ValueError) as e:
        print(e, file=sys.stderr)
        return 1
    except Exception as e:
        print(f'Failed to set the password: {e}', file=sys.stderr)
        return 1
    print(f'Password for user "{target}" changed.')
    return 0


if __name__ == '__main__':
    sys.exit(main())
