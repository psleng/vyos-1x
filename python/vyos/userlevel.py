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

"""The level of a user: the one place that decides it.

The level follows the same configuration the CLI uses, so the CLI, the GUI
and the API agree:

- administrator: a member of vyattacfg (the group vyos-op-run exempts from
  command policies);
- operator+: an operator whose operator group has password-reset;
- operator: any other user with operator groups;
- None: no permissions (an operator without a defined operator group, an
  unknown account). The CLI refuses every command of such a user.

Operator groups are in /etc/vyos/operators.json (written by system login):
local users by name, RADIUS users below privilege 15 as radius_user, TACACS+
users at levels 1-14 as tacacsN (also by uid, "uids", for vyos-op-run). The
accounts radius_priv_user and tacacs15 are in vyattacfg.
"""

import json
from typing import Optional

OPERATORS_FILE = '/etc/vyos/operators.json'
PASSWD_FILE = '/etc/passwd'
GROUP_FILE = '/etc/group'
ADMIN_GROUP = 'vyattacfg'

ADMINISTRATOR = 'administrator'
OPERATOR_PLUS = 'operator+'
OPERATOR = 'operator'

RADIUS_ACCOUNT = 'radius_user'
RADIUS_PRIVILEGED_ACCOUNT = 'radius_priv_user'
TACACS_LEVELS = range(0, 16)
# Perle-User-Level (RADIUS vendor attribute 100): 5 is the igOS Super-Operator
PERLE_SUPER_OPERATOR = 5

# The local files are read directly, not through NSS: with TACACS+ or RADIUS
# configured an NSS lookup of these names would reach the server, and inside a
# remote session the uid of a shared account resolves to the login name.


def remote_account(tacacs_level: Optional[int] = None, radius: bool = False,
                   privileged: bool = False) -> str:
    """The shared account a TACACS+ or RADIUS login runs as."""
    if tacacs_level is not None:
        if isinstance(tacacs_level, bool) or tacacs_level not in TACACS_LEVELS:
            raise ValueError('TACACS+ privilege level must be 0-15')
        return f'tacacs{tacacs_level}'
    if radius:
        return RADIUS_PRIVILEGED_ACCOUNT if privileged else RADIUS_ACCOUNT
    raise ValueError('Neither a TACACS+ level nor RADIUS given')


def _fields(path: str, name: str) -> Optional[list]:
    """Colon-separated fields of the first line of `path` for `name`."""
    try:
        with open(path) as f:
            for line in f:
                fields = line.rstrip('\n').split(':')
                if fields[0] == name and len(fields) >= 4:
                    return fields
    except OSError:
        return None
    return None


def local_uid(account: str, passwd_file: str = PASSWD_FILE) -> Optional[int]:
    """uid of a local account (from the passwd file), None if there is none."""
    fields = _fields(passwd_file, account)
    try:
        return int(fields[2]) if fields else None
    except ValueError:
        return None


def is_administrator(account: str, passwd_file: str = PASSWD_FILE,
                     group_file: str = GROUP_FILE) -> bool:
    passwd = _fields(passwd_file, account)
    group = _fields(group_file, ADMIN_GROUP)
    if not passwd or not group:
        return False
    return passwd[3] == group[2] or account in group[3].split(',')


def level_of(account: str, operators_file: str = OPERATORS_FILE,
             passwd_file: str = PASSWD_FILE,
             group_file: str = GROUP_FILE) -> Optional[str]:
    """Level of a local account (a user, radius_user, tacacsN); None: none."""
    if _fields(passwd_file, account) is None:
        return None
    if is_administrator(account, passwd_file, group_file):
        return ADMINISTRATOR
    try:
        with open(operators_file) as f:
            operators = json.load(f)
    except (OSError, ValueError):
        return None
    groups = operators.get('groups') or {}
    # vyos-op-run fails for a group without a command policy: it grants nothing
    granted = [g for g in (operators.get('users') or {}).get(account) or []
               if g in groups]
    if not granted:
        return None
    if any('password_reset' in (groups[g] or {}) for g in granted):
        return OPERATOR_PLUS
    return OPERATOR


def radius_level(privileged: bool = False, perle_level: Optional[int] = None,
                 operators_file: str = OPERATORS_FILE,
                 passwd_file: str = PASSWD_FILE,
                 group_file: str = GROUP_FILE) -> Optional[str]:
    """Level of a RADIUS user. The router's PAM module maps a RADIUS user to
    one of two accounts, so the CLI sees administrator or radius_user. The
    Perle Super-Operator value (5) raises an operator of the router to
    operator+ for the GUI and the API; a user the router gives no permissions
    stays without."""
    account = remote_account(radius=True, privileged=privileged)
    level = level_of(account, operators_file, passwd_file, group_file)
    if (not privileged and perle_level == PERLE_SUPER_OPERATOR
            and level in (OPERATOR, OPERATOR_PLUS)):
        return OPERATOR_PLUS
    return level
