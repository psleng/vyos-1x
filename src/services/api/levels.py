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

"""User levels enforced on the root-only local API socket.

The GUI sends the level of the user it acts for (``X-Igos-Level``) with the
acting user. The API enforces it here, so a GUI route that forgets its own
check still cannot let an operator change the router:

- operator: reads, diagnostics and operational actions (reset, restart,
  clear, renew, release) - like an operator on the CLI;
- operator+: operator, plus setting the password of a router user that is an
  operator (never of an administrator, never creating a user);
- administrator: everything.

Requests without a level (the GUI's own system jobs, the cloud agent, which
PerleCLOUD restricts itself) and requests through nginx (API keys) are not
limited here.
"""

from typing import Callable, Iterable, Optional

OPERATOR = 'operator'
OPERATOR_PLUS = 'operator+'
ADMINISTRATOR = 'administrator'
LEVELS = (OPERATOR, OPERATOR_PLUS, ADMINISTRATOR)
_RANK = {level: rank for rank, level in enumerate(LEVELS)}

# REST endpoints any level may call
REST_ANY_LEVEL = frozenset({
    '/auth', '/retrieve', '/retrieve/background-operations', '/show',
    '/traceroute', '/reset', '/renew',
})

# GraphQL op-mode mutations any level may call, by name prefix
GRAPHQL_OPERATIONAL_PREFIXES = ('Reset', 'Restart', 'Clear', 'Renew', 'Release')

_PASSWORD_LEAVES = ('plaintext-password', 'encrypted-password')


def allows(level: str, required: str) -> bool:
    return _RANK[level] >= _RANK[required]


def _password_target(command: dict) -> Optional[str]:
    """User whose password `command` sets, if that is all it does."""
    path = command.get('path') or []
    if (command.get('op') == 'set' and len(path) == 6
            and path[:3] == ['system', 'login', 'user']
            and path[4] == 'authentication' and path[5] in _PASSWORD_LEAVES
            and command.get('value')):
        return path[3]
    return None


def configure_denied(level: Optional[str], commands: Iterable[dict],
                     is_operator_user: Callable[[str], bool]) -> Optional[str]:
    """Why `level` may not run these /configure commands, or None."""
    if level is None or allows(level, ADMINISTRATOR):
        return None
    if allows(level, OPERATOR_PLUS):
        targets = [_password_target(c) for c in commands]
        if targets and all(targets) and all(is_operator_user(u) for u in targets):
            return None
        return ('operator+ may only set the password of existing operator '
                'users')
    return f'{level} may not change the configuration'


def rest_denied(level: Optional[str], endpoint: str) -> Optional[str]:
    """Why `level` may not call this REST endpoint, or None.

    /configure is decided by configure_denied (it depends on the commands).
    """
    if level is None or allows(level, ADMINISTRATOR) or endpoint in REST_ANY_LEVEL:
        return None
    if endpoint == '/configure' and allows(level, OPERATOR_PLUS):
        return None
    return f'{level} may not call {endpoint}'


def graphql_denied(level: Optional[str], operation: str, field: str) -> Optional[str]:
    """Why `level` may not run this GraphQL field, or None."""
    if level is None or allows(level, ADMINISTRATOR) or operation != 'mutation':
        return None
    if field.startswith(GRAPHQL_OPERATIONAL_PREFIXES):
        return None
    return f'{level} may not run {field}'
