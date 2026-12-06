# Copyright VyOS maintainers and contributors <maintainers@vyos.io>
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
# You should have received a copy of the GNU Lesser General Public
# License along with this library.  If not, see <http://www.gnu.org/licenses/>.

# Submodules are imported on first use (PEP 562): importing one of them, e.g.
# vyos.utils.dict for vyos.config, must not load all the others (network ->
# hashlib, auth -> cracklib, ...) in every process. ``vyos.utils.network``
# style attribute access still works.
import importlib as _importlib

_SUBMODULES = frozenset((
    'assertion',
    'auth',
    'boot',
    'commit',
    'configfs',
    'convert',
    'cpu',
    'dict',
    'file',
    'io',
    'kernel',
    'list',
    'locking',
    'misc',
    'network',
    'permission',
    'process',
    'system',
))


def __getattr__(name):
    if name in _SUBMODULES:
        return _importlib.import_module(f'{__name__}.{name}')
    raise AttributeError(f'module {__name__!r} has no attribute {name!r}')


def __dir__():
    return sorted(set(globals()) | _SUBMODULES)
