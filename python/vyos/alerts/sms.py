"""Read and validate reusable system SMS recipients."""

import re


def sms_recipients(config):
    base = ['system', 'sms', 'recipient']
    recipients = {}
    for name in config.list_nodes(base):
        path = base + [name]
        recipients[name] = {
            'number': config.return_value(path + ['number']),
            'enabled': config.exists(path + ['enable']),
        }
    return recipients


def validate_recipients(recipients, interfaces, default_interface=None):
    if default_interface and (
        not re.fullmatch(r'wwan[0-9]+', default_interface)
        or default_interface not in interfaces
    ):
        raise ValueError('System SMS interface must be a configured WWAN interface')
    destinations = {}
    for name, recipient in recipients.items():
        if not re.fullmatch(r'\+?[0-9]{3,15}', recipient.get('number') or ''):
            raise ValueError(f'SMS recipient {name} requires a valid number')
        number = recipient['number'].lstrip('+')
        if number in destinations:
            raise ValueError(
                f'SMS recipients {destinations[number]} and {name} use the same number'
            )
        destinations[number] = name


def resolve_command_recipients(config, recipients):
    """Resolve CLI contact references to the gateway's private number lists.

    Recipient enable controls outbound alerts only. Inbound access is granted
    explicitly by the gateway and still requires its password.
    """
    from copy import deepcopy

    result = deepcopy(config)
    main = result.get('allow_recipient', [])
    privileged = result.get('privileged', {}).get('allow_recipient', [])
    if not isinstance(main, list) or not main:
        raise ValueError('SMS commands require a nonempty allow-recipient list')
    if not isinstance(privileged, list):
        raise ValueError('Privileged allow-recipient must be a list')
    if set(privileged) - set(main):
        raise ValueError('Privileged SMS recipients must also be in allow-recipient')
    for group in (result, result.get('privileged', {})):
        if 'allow_from' in group:
            raise ValueError('Use allow-recipient instead of allow-from')
        names = group.pop('allow_recipient', [])
        numbers = []
        for name in names:
            if name not in recipients:
                raise ValueError(f'SMS command recipient {name} does not exist')
            number = recipients[name].get('number')
            if not isinstance(number, str) or not re.fullmatch(r'\+[1-9][0-9]{1,14}', number):
                raise ValueError(f'SMS command recipient {name} requires an E.164 number')
            numbers.append(number)
        if names:
            group['allow_from'] = numbers
    return result
