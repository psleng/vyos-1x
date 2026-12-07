"""Validate alert references against the proposed configuration before applying changes."""

from vyos import ConfigError


def verify_references(config):
    """Used by email and WWAN owners, including deletion of their whole tree."""
    for kind in ('alert', 'event'):
        base = ['service', 'event-handler', kind]
        for name in config.list_nodes(base):
            path = base + [name]
            for recipient in config.return_values(path + ['notify', 'email']):
                if not config.exists(['system', 'email', 'recipient', recipient]):
                    raise ConfigError(f'Email recipient {recipient} is referenced by {kind} {name}')
                profile = config.return_value(['system', 'email', 'active-profile'])
                if not profile or not config.exists(['system', 'email', 'profile', profile]):
                    raise ConfigError(f'Active email profile is required by {kind} {name}')
            for recipient in config.return_values(path + ['notify', 'sms']):
                if not config.exists(['system', 'sms', 'recipient', recipient]):
                    raise ConfigError(f'SMS recipient {recipient} is referenced by {kind} {name}')
                modem = config.return_value(['system', 'sms', 'interface'])
                if not modem or not config.exists(['interfaces', 'wwan', modem]):
                    raise ConfigError(f'System SMS modem is required by {kind} {name}')
            alert_type = config.return_value(path + ['type']) or ''
            interface = config.return_value(path + ['interface'])
            if alert_type.startswith('wwan-') and interface:
                if not config.exists(['interfaces', 'wwan', interface]):
                    raise ConfigError(f'WWAN interface {interface} is referenced by alert {name}')
    modem = config.return_value(['system', 'sms', 'interface'])
    if modem and not config.exists(['interfaces', 'wwan', modem]):
        raise ConfigError(f'WWAN interface {modem} is the system SMS modem')
