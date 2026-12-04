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

"""Journal record of operational actions requested through the API.

Same tag and facility as CLI operational commands (``_vyatta_op_run``), so
``journalctl -t vyos-op-cmd`` lists who ran what from the CLI, the GUI, the
cloud and API keys. Configuration changes are not logged here: the commit log
already records them with the caller. Only operation names, paths and
non-secret identifiers are logged, never request bodies (configuration
files, passphrases).
"""

import syslog
from typing import Optional
from urllib.parse import urlsplit

from .caller import Caller
from .caller import get_caller

TAG = 'vyos-op-cmd'

syslog.openlog(ident=TAG, facility=syslog.LOG_AUTH)


def caller_label(caller: Optional[Caller]) -> str:
    if caller is None:
        return 'unknown caller'
    if caller.local:
        if not caller.user:
            return f"system job via {caller.via or 'local socket'}"
        label = f"user {caller.user} via {caller.via or 'local socket'}"
        return f'{label} (level {caller.level})' if caller.level else label
    if caller.key_id:
        return f'API key {caller.key_id}'
    return 'unknown caller'


def _without_credentials(url: str) -> str:
    try:
        parts = urlsplit(url)
    except ValueError:
        return '<invalid url>'
    if parts.username or parts.password:
        host = parts.hostname or ''
        if parts.port:
            host += f':{parts.port}'
        parts = parts._replace(netloc=host)
    return parts.geturl()


def _field(data, name):
    if isinstance(data, dict):
        return data.get(name)
    return getattr(data, name, None)


def describe(action: str, data=None) -> str:
    """`action` plus the operation's non-secret arguments (op, path, name,
    file, host, url without credentials); never bodies or secrets."""
    words = [action]
    op = _field(data, 'op')
    if op is not None:
        words.append(str(getattr(op, 'value', op)))
    path = _field(data, 'path')
    if isinstance(path, (list, tuple)):
        words.extend(str(p) for p in path)
    for field in ('name', 'file', 'host'):
        value = _field(data, field)
        if value:
            words.append(f'{field}={value}')
    url = _field(data, 'url')
    if url:
        words.append(f'url={_without_credentials(str(url))}')
    return ' '.join(words)


def log_action(action: str, data=None) -> None:
    """Record that the current caller requested `action`."""
    message = f'{caller_label(get_caller())}: {describe(action, data)}'
    message = message.replace('\n', ' ').replace('\r', ' ')
    syslog.syslog(syslog.LOG_NOTICE, message)
