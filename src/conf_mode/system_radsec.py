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

# "system radsec": RadSec servers shared by the RADIUS consumers. The
# consumers (system login, ...) own their radsecproxy instances; this script
# checks the server definitions and re-runs the consumers that use them.

from sys import exit

from vyos import ConfigError
from vyos import airbag
from vyos import fips
from vyos import radsec as radsec_util
from vyos.config import Config
from vyos.configdep import call_dependents
from vyos.configdep import set_dependents

airbag.enable()

base = ['system', 'radsec']


def get_config(config=None):
    conf = config if config else Config()
    radsec = conf.get_config_dict(base, key_mangling=('-', '_'),
                                  get_first_key=True,
                                  no_tag_node_value_mangle=True,
                                  with_recursive_defaults=True,
                                  with_pki=True)
    radsec['consumers'] = radsec_util.consumers(conf)
    radsec['consumer_sources'] = {
        instance: radsec_util.consumer_source_addresses(conf, instance)
        for instance in radsec['consumers']}
    if fips.fips_enabled(conf):
        radsec['fips'] = {}
    for instance in radsec['consumers']:
        set_dependents(instance, conf)
    return radsec


def verify(radsec):
    servers = radsec.get('server', {})
    for instance, names in radsec['consumers'].items():
        for name in names:
            if name not in servers:
                path = ' '.join(radsec_util.CONSUMER_PATHS[instance][:-1])
                raise ConfigError(
                    f'RadSec server "{name}" is used by "{path}" and cannot be removed')

    for name, server in servers.items():
        radsec_util.verify_server(name, server, radsec.get('pki', {}),
                                  fips_mode='fips' in radsec)

    # A consumer may use its own source-address instead of the one here
    for instance, names in radsec['consumers'].items():
        sources = radsec_util.source_addresses(
            radsec, radsec['consumer_sources'].get(instance))
        for name in names:
            radsec_util.verify_source_family(name, servers[name], sources)


def generate(radsec):
    pass


def apply(radsec):
    call_dependents()


if __name__ == '__main__':
    try:
        c = get_config()
        verify(c)
        generate(c)
        apply(c)
    except ConfigError as e:
        print(e)
        exit(1)
