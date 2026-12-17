#!/usr/bin/env python3
"""System SMS recipient configuration; delivery is owned by event-handler."""

import sys

from vyos import ConfigError
from vyos.alerts.delivery import as_list
from vyos.alerts.sms import sms_recipients, validate_recipients, resolve_command_recipients
from vyos.config import Config
from vyos.configdep import call_dependents, set_dependents


def get_config(config=None):
    conf = config if config is not None else Config()
    set_dependents('event_handler', conf)
    references = []
    for kind in ('alert', 'event'):
        base = ['service', 'event-handler', kind]
        for name in conf.list_nodes(base):
            references.extend(
                as_list(conf.return_values(base + [name, 'notify', 'sms']))
            )
    gateways = {}
    for interface in conf.list_nodes(['interfaces', 'wwan']):
        base = ['interfaces', 'wwan', interface, 'sms-command']
        if conf.exists(base):
            gateways[interface] = conf.get_config_dict(
                base, key_mangling=('-', '_'), get_first_key=True
            )
            set_dependents('sms_command', conf, interface)
    return {
        'gateways': gateways,
        'recipients': sms_recipients(conf),
        'interface': conf.return_value(['system', 'sms', 'interface']),
        'interfaces': conf.list_nodes(['interfaces', 'wwan']),
        'references': references,
    }


def verify(config):
    try:
        validate_recipients(
            config['recipients'], config['interfaces'], config.get('interface')
        )
        for gateway in config.get('gateways', {}).values():
            resolve_command_recipients(gateway, config['recipients'])
        if config['references'] and not config.get('interface'):
            raise ValueError('System SMS interface must be set when alerts use SMS')
        for name in config['references']:
            if name not in config['recipients']:
                raise ValueError(f'SMS recipient {name} is referenced by event-handler')
    except ValueError as exc:
        raise ConfigError(str(exc)) from exc


def generate(config):
    pass


def apply(config):
    call_dependents()


if __name__ == '__main__':
    try:
        config = get_config()
        verify(config)
        generate(config)
        apply(config)
    except ConfigError as exc:
        print(exc)
        sys.exit(1)
