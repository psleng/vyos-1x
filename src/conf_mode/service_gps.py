#!/usr/bin/env python3
#
# Copyright VyOS maintainers and contributors <maintainers@vyos.io>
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

# GPS / GNSS position service (see docs/igos-wwan-gps-design.md).
# Only the CLI surface (get_config/verify) is implemented for now; the gpsd,
# WWAN FSM, exporter and chrony backend are wired in a follow-up.

from sys import exit

from vyos.config import Config
from vyos import ConfigError
from vyos import airbag
airbag.enable()

base = ['service', 'gps']

def get_config(config=None):
    if config:
        conf = config
    else:
        conf = Config()

    if not conf.exists(base):
        return None

    gps = conf.get_config_dict(base, key_mangling=('-', '_'),
                               no_tag_node_value_mangle=True,
                               get_first_key=True,
                               with_recursive_defaults=True)
    return gps

def verify(gps):
    if not gps:
        return None

    source = gps.get('source', {})
    selected = [s for s in ('auto', 'wwan', 'device') if s in source]
    if len(selected) > 1:
        raise ConfigError('Only one of "source auto", "source wwan" or '
                          '"source device" can be configured!')

    if 'wwan' in source and len(source['wwan']) > 1:
        raise ConfigError('Only one WWAN interface can be used as GPS source!')

    if 'device' in source and '..' in source['device'].split('/'):
        raise ConfigError('GPS source device path must not contain ".."!')

    if 'stream' in gps:
        stream = gps['stream']
        for remote, remote_config in stream.get('remote', {}).items():
            if 'port' not in remote_config:
                raise ConfigError(f'Port must be set for GPS stream remote "{remote}"!')

        if ('listen_address' not in stream or
                stream['listen_address'] == gps['listen_address']) and \
                stream['port'] == gps['port']:
            raise ConfigError('GPS stream port conflicts with the gpsd listener port!')

    return None

def generate(gps):
    return None

def apply(gps):
    return None

if __name__ == '__main__':
    try:
        c = get_config()
        verify(c)
        generate(c)
        apply(c)
    except ConfigError as e:
        print(e)
        exit(1)
