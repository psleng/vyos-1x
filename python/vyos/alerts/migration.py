"""Conservative recognition of legacy GUI preset filters."""

import re

GUI_SCRIPT = '/opt/flask/flask/app/callback/scripts/gui_event_notification.py'
SERVICE_UNITS = {
    'Kea DHCPv4 Service': 'isc-kea-dhcp4-server.service',
    'Kea DHCPv6 Service': 'isc-kea-dhcp6-server.service',
    'strongSwan IPsec IKEv1/IKEv2 daemon using swanctl': 'strongswan.service',
    'Router advertisement daemon for IPv6': 'radvd.service',
    'Simple Network Management Protocol (SNMP) Daemon': 'snmpd.service',
    'OpenBSD Secure Shell server': 'ssh.service',
    'Keepalive Daemon (LVS and VRRP)': 'keepalived.service',
}


def preset(identifier, pattern):
    if identifier == 'vyos-netlinkd':
        match = re.fullmatch(r'RTM_NEWLINK\.\*(.+),\.\*state=(UP|DOWN)\.\*', pattern)
        if match and re.fullmatch(r'[a-zA-Z][a-zA-Z0-9_.:-]{0,14}', match[1]):
            return 'interface-' + match[2].lower(), {'interface': match[1]}
    if identifier == 'systemd':
        for verb, typ in [('Started', 'service-start'), ('Stopped', 'service-stop')]:
            for description, unit in SERVICE_UNITS.items():
                if pattern == f'.*{verb} {description}.*':
                    return typ, {'service': unit}
    if (
        pattern
        == r'.*pam_unix\(([^c]|c[^r]|cr[^o]|cro[^n]).*:session\): session opened.*'
    ):
        return 'login-success', {}
    if (
        pattern
        == r'.*pam_unix\(([^c]|c[^r]|cr[^o]|cro[^n]).*:auth\): authentication failure;.*'
    ):
        return 'login-failed', {}
    if identifier == 'keepalived-fifo.py':
        match = re.fullmatch(
            r'\.\*INSTANCE ([a-zA-Z0-9_.:-]+) changed state to \.\*', pattern
        )
        if match:
            return 'vrrp-state', {'group': match[1]}
    if identifier == 'kea-dhcp4':
        for token, typ in [
            ('LEASE_ALLOCATED', 'dhcp-server-lease'),
            ('LEASE_RELEASED', 'dhcp-server-release'),
        ]:
            if pattern == f'.*{token}.*':
                return typ, {}
    if identifier == 'dhclient':
        match = re.fullmatch(
            r'\.\*([a-zA-Z][a-zA-Z0-9_.:-]{0,14}): (bound to|released)\.\*', pattern
        )
        if match:
            return 'dhcp-client-' + (
                'bound' if match[2] == 'bound to' else 'release'
            ), {'interface': match[1]}
    return None


def migrate(config):
    base = ['service', 'event-handler']
    events = base + ['event']
    if not config.exists(events):
        return
    for name in config.list_nodes(events):
        old = events + [name]

        def value(path, old=old):
            return (
                config.return_value(old + path) if config.exists(old + path) else None
            )

        if value(['script', 'path']) != GUI_SCRIPT:
            continue
        env = lambda key: value(['script', 'environment', key, 'value']) or ''
        email = env('email_enabled').lower() in ('true', '1', 'yes', 'on')
        sms_number, severity = env('sms_number'), env('gui_level')
        recognized = preset(
            value(['filter', 'syslog-identifier']), value(['filter', 'pattern']) or ''
        )
        target = old
        if recognized:
            typ, params = recognized
            target = base + ['alert', name]
            config.set(target + ['type'], value=typ)
            for key, val in params.items():
                config.set(target + [key], value=val)
            config.delete(old)
        else:
            config.delete(old + ['script'])
            config.set(target + ['monitor-only'])
        if severity in ('critical', 'warning', 'info'):
            config.set(target + ['severity'], value=severity)
        recipients = ['system', 'email', 'recipient']
        if email and config.exists(recipients):
            for recipient in config.list_nodes(recipients):
                if config.exists(recipients + [recipient, 'enable']):
                    config.set(
                        target + ['notify', 'email'], value=recipient, replace=False
                    )
        if sms_number and re.fullmatch(r'\+?[0-9]{3,15}', sms_number):
            alias = 'migrated-' + name
            while config.exists(base + ['sms-recipient', alias]):
                alias += '-sms'
            config.set(base + ['sms-recipient', alias, 'number'], value=sms_number)
            print(f'Event {name}: preserved SMS recipient {alias}; SMS remains opt-in')


def migrate_sms_recipients(config):
    old = ['service', 'event-handler', 'sms-recipient']
    new = ['system', 'sms', 'recipient']
    if not config.exists(old):
        return
    for name in config.list_nodes(old):
        values = {
            key: config.return_value(old + [name, key])
            for key in ('number', 'interface')
            if config.exists(old + [name, key])
        }
        alias = name
        while config.exists(new + [alias]):
            existing = {
                key: config.return_value(new + [alias, key])
                for key in ('number', 'interface')
                if config.exists(new + [alias, key])
            }
            if existing == values:
                break
            alias += '-migrated'
        for key, value in values.items():
            config.set(new + [alias, key], value=value)
        if alias != name:
            for kind in ('alert', 'event'):
                base = ['service', 'event-handler', kind]
                if not config.exists(base):
                    continue
                for rule in config.list_nodes(base):
                    path = base + [rule, 'notify', 'sms']
                    if not config.exists(path):
                        continue
                    targets = config.return_values(path)
                    if name in targets:
                        config.delete(path)
                        for target in dict.fromkeys(
                            alias if t == name else t for t in targets
                        ):
                            config.set(path, value=target, replace=False)
    config.delete(old)


def enable_existing_sms_recipients(config):
    """Preserve pre-enable-schema SMS behavior on upgrade."""
    base = ['system', 'sms', 'recipient']
    if config.exists(base):
        for name in config.list_nodes(base):
            config.set(base + [name, 'enable'])


def remove_sms_recipient_interfaces(config):
    """Use only the global SMS modem; preserve a unanimous explicit selector."""
    base = ['system', 'sms', 'recipient']
    default = ['system', 'sms', 'interface']
    if not config.exists(base):
        return
    names = config.list_nodes(base)
    selectors = {
        config.return_value(base + [name, 'interface'])
        for name in names
        if config.exists(base + [name, 'interface'])
    }
    if not config.exists(default) and len(selectors) == 1:
        config.set(default, value=next(iter(selectors)))
    global_interface = config.return_value(default) if config.exists(default) else None
    for name in names:
        path = base + [name, 'interface']
        if not config.exists(path):
            continue
        previous = config.return_value(path)
        if previous != global_interface:
            if config.exists(base + [name, 'enable']):
                config.delete(base + [name, 'enable'])
            print(
                f'SMS recipient {name}: modem override removed; recipient muted. '
                'Review system sms interface and explicitly enable the recipient.'
            )
        config.delete(path)


def migrate_sms_command_recipients(config):
    """Replace command number lists with shared contacts, leaving alerts muted."""
    contacts = ['system', 'sms', 'recipient']
    by_number = {}
    for name in config.list_nodes(contacts):
        number = config.return_value(contacts + [name, 'number'])
        if number:
            by_number[number.lstrip('+')] = name
    for interface in config.list_nodes(['interfaces', 'wwan']):
        base = ['interfaces', 'wwan', interface, 'sms-command']
        if not config.exists(base):
            continue
        main = config.return_values(base + ['allow-from']) or []
        privileged = config.return_values(base + ['privileged', 'allow-from']) or []
        main_numbers = {number.lstrip('+') for number in main}
        for suffix, numbers in (([], main), (['privileged'], privileged)):
            path = base + suffix
            for number in numbers:
                key = number.lstrip('+')
                if suffix and key not in main_numbers:
                    continue
                name = by_number.get(key)
                if name is None:
                    name = 'sms-' + key
                    while config.exists(contacts + [name]):
                        name += '-command'
                    config.set(contacts + [name, 'number'], value=number)
                    by_number[key] = name
                config.set(path + ['allow-recipient'], value=name, replace=False)
            config.delete(path + ['allow-from'])
        if privileged and not any(n.lstrip('+') in main_numbers for n in privileged):
            # The old secondary list denied every action. Keep actions disabled.
            config.delete(base + ['privileged', 'verb'])
            print(f'{interface}: disabled SMS action verbs; privileged sender lists did not overlap')
