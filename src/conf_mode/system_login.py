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

import re
import os
import json

from passlib.hosts import linux_context
from passlib.hash import sha512_crypt
from psutil import users
from sys import exit
from time import sleep

from vyos.base import Warning
from vyos.config import Config
from vyos.configdep import set_dependents
from vyos.configdep import call_dependents
from vyos.configverify import verify_pki_certificate, verify_vrf
from vyos.pki import wrap_certificate, wrap_private_key
from vyos.template import render
from vyos.template import is_ipv4
from vyos.utils.auth import DEFAULT_PASSWORD
from vyos.utils.auth import EPasswdStrength
from vyos.utils.auth import evaluate_strength
from vyos.utils.auth import get_current_user
from vyos.utils.auth import get_local_passwd_entries
from vyos.utils.auth import get_local_users
from vyos.utils.auth import get_user_home_dir
from vyos.utils.auth import MIN_USER_UID
from vyos.utils.auth import SYSTEM_USER_SKIP_LIST
from vyos.utils.configfs import delete_cli_node
from vyos.utils.configfs import add_cli_node
from vyos.utils.dict import dict_search
from vyos.utils.file import move_recursive, write_file
from vyos.utils.network import is_addr_assigned
from vyos.utils.permission import chown
from vyos.utils import account_expiry
from vyos.utils.process import cmd, is_systemd_service_running
from vyos.utils.process import call
from vyos.utils.process import run
from vyos.utils.process import DEVNULL
from vyos.utils.boot import boot_configuration_complete
from vyos.configdiff import get_config_diff
from vyos.system.hardware import get_nvmem_password
from vyos import ConfigError
from vyos import fips
from vyos import radsec
from vyos import userlevel
from vyos import airbag

airbag.enable()

autologout_file = "/etc/profile.d/autologout.sh"
limits_file = "/etc/security/limits.d/10-vyos.conf"
radius_config_file = "/etc/pam_radius_auth.conf"
tacacs_pam_config_file = "/etc/tacplus_servers"
tacacs_nss_config_file = "/etc/tacplus_nss.conf"
nss_config_file = "/etc/nsswitch.conf"
saml_sp_dir = '/etc/saml-sp'
saml_config_file = f'{saml_sp_dir}/saml.conf'
saml_user_map_file = f'{saml_sp_dir}/saml-user.map'
saml_cert_dir = f'{saml_sp_dir}/certs'


# Default value of the encrypted-password leafNode (no password set).
SAML_ALLOWED_ENCRYPTED_PASSWORD = '!'

# LOGIN_TIMEOUT from /etc/loign.defs minus 10 sec
MAX_RADIUS_TIMEOUT: int = 50
# MAX_RADIUS_TIMEOUT divided by 2 sec (minimum recommended timeout)
MAX_RADIUS_COUNT: int = 8
# Maximum number of supported TACACS servers
MAX_TACACS_COUNT: int = 8
# Minimum USER id for TACACS users
MIN_TACACS_UID = 900

# PERLE: Default minimum requirements for the enhanced password policy.
PASSWORD_POLICY_DEFAULT_MINIMUM_LENGTH = 9
PASSWORD_POLICY_DEFAULT_MINIMUM_DIGIT = 1
PASSWORD_POLICY_DEFAULT_MINIMUM_UPPERCASE = 1
PASSWORD_POLICY_DEFAULT_MINIMUM_SPECIAL = 1

# PERLE: Default admin account and the "password unchanged" sentinel.
# While the account's encrypted-password is still this sentinel, the per-device
# NVMEM "sticker" password (or the normal default password when no valid
# sticker is present) is applied to /etc/shadow WITHOUT being written into the
# CLI config.  Keeping the config at the sentinel means a reset to the default
# config re-derives the sticker from hardware and the stored config never
# carries a per-device secret.  Once an admin sets a real password the sentinel
# no longer matches and neither default is applied.
DEFAULT_LOGIN_USER = 'igos'
PASSWORD_SENTINEL = '!'


def password_policy_check(
    password: str,
    minlen: int = PASSWORD_POLICY_DEFAULT_MINIMUM_LENGTH,
    ucredit: int = -PASSWORD_POLICY_DEFAULT_MINIMUM_UPPERCASE,
    dcredit: int = -PASSWORD_POLICY_DEFAULT_MINIMUM_DIGIT,
    ocredit: int = -PASSWORD_POLICY_DEFAULT_MINIMUM_SPECIAL,
) -> str | None:
    """
        PERLE: Validate a password against enhanced policy requirements.
    """

    errors = []
    uppercase_count = sum(1 for character in password if character.isupper())
    digit_count = sum(1 for character in password if character.isdigit())
    other_count = sum(1 for character in password if not character.isalnum())

    if ucredit < 0 and uppercase_count < abs(ucredit):
        errors.append(
            f'Password must contain at least {abs(ucredit)} uppercase letter(s).'
        )

    if dcredit < 0 and digit_count < abs(dcredit):
        errors.append(
            f'Password must contain at least {abs(dcredit)} digit(s).'
        )

    if ocredit < 0 and other_count < abs(ocredit):
        errors.append(
            f'Password must contain at least {abs(ocredit)} special character(s).'
        )

    credited_length = len(password)
    if ucredit > 0:
        credited_length += min(uppercase_count, ucredit)
    if dcredit > 0:
        credited_length += min(digit_count, dcredit)
    if ocredit > 0:
        credited_length += min(other_count, ocredit)

    if credited_length < minlen:
        errors.append(
            f'Password length score is {credited_length}; '
            f'it must be at least {minlen}.'
        )

    return '\n'.join(errors) if errors else None


# Factory operator groups: what a TACACS+/RADIUS user below the administrator
# level gets when nothing is configured (the groups must still exist)
DEFAULT_OPERATOR_GROUP = 'default'
DEFAULT_OPERATOR_PLUS_GROUP = 'super-operator'
TACACS_OPERATOR_PLUS_LEVEL = 14
TACACS_ADMINISTRATOR_LEVEL = 15


def remote_operator_users(login):
    """Operator groups of the shared accounts that remote operators map to.

    RADIUS users below privilege 15 log in as radius_user, TACACS+ users as
    tacacsN for their privilege level N. They have no entry of their own, so
    the operational command runner (vyos-op-run) and the level resolver
    (vyos.userlevel) find their groups by these account names. Level 15 (and
    radius_priv_user) are administrators and never mapped.

    With "system login tacacs" or "radius" and nothing configured, level 14 is
    operator+ (group super-operator) and every other level, 0 included, is an
    operator (group default). A level or RADIUS group that is configured
    replaces the default for that account only. A default whose group no
    longer exists is skipped: that account gets no permissions.
    """
    defined = login.get('operator_group') or {}

    def default(name):
        return [name] if name in defined else []

    users = {}
    if 'radius' in login:
        groups = (dict_search('radius.operator.group', login)
                  or default(DEFAULT_OPERATOR_GROUP))
        if groups:
            users['radius_user'] = groups
    if 'tacacs' in login:
        configured = dict_search('tacacs.operator.privilege_level', login) or {}
        for level in range(TACACS_ADMINISTRATOR_LEVEL):
            groups = (configured.get(str(level)) or {}).get('group')
            if not groups:
                groups = default(DEFAULT_OPERATOR_PLUS_GROUP
                                 if level == TACACS_OPERATOR_PLUS_LEVEL
                                 else DEFAULT_OPERATOR_GROUP)
            if groups:
                users[f'tacacs{level}'] = groups
    return users


def remote_operator_uids(login, passwd_file=userlevel.PASSWD_FILE):
    """The same groups by uid. A remote session reports the login name for the
    shared account's uid, so vyos-op-run finds the groups by that uid."""
    uids = {}
    for account, groups in remote_operator_users(login).items():
        uid = userlevel.local_uid(account, passwd_file)
        if uid is not None:
            uids[str(uid)] = groups
    return uids


def get_shadow_password(username):
    with open('/etc/shadow') as f:
        for user in f.readlines():
            items = user.split(":")
            if username == items[0]:
                return items[1]
    return None


def cleanup_saml_certs():
    """Remove any SAML service-provider PEM certificate/key material on disk"""
    if not os.path.isdir(saml_cert_dir):
        return
    for filename in os.listdir(saml_cert_dir):
        full_path = os.path.join(saml_cert_dir, filename)
        if os.path.isfile(full_path):
            os.unlink(full_path)


def get_config(config=None):
    if config:
        conf = config
    else:
        conf = Config()
    base = ['system', 'login']
    login = conf.get_config_dict(
        base,
        key_mangling=('-', '_'),
        no_tag_node_value_mangle=True,
        get_first_key=True,
        with_recursive_defaults=True,
        with_pki=True,
    )

    D = get_config_diff(conf)

    # Temporary accounts whose valid-until is set or changed by this commit
    # (the 30-day cap applies to those only, never at boot)
    if 'user' in login and boot_configuration_complete():
        login['valid_until_changed'] = [
            user for user, user_config in login['user'].items()
            if 'valid_until' in user_config and user_config['valid_until']
            != conf.return_effective_value(['system', 'login', 'user', user, 'valid-until'])
        ]

    # users no longer existing in the running configuration need to be deleted
    local_users = get_local_users()
    cli_users = []
    if 'user' in login:
        cli_users = list(login['user'])

        for user, user_config in login['user'].items():
            if 'serial' in user_config:
                if 'access' in user_config['serial']:
                    conf_diff = D.get_child_nodes_diff(
                        ['system', 'login', 'user', user, 'serial', 'access'],
                        recursive=True,
                    )
                    login['user'][user]['serial']['access']['add'] = conf_diff['add']
                    login['user'][user]['serial']['access']['stable'] = conf_diff[
                        'stable'
                    ]

    # prune TACACS global defaults if not set by user
    if login.from_defaults(['tacacs']):
        del login['tacacs']
    # same for RADIUS
    if login.from_defaults(['radius']):
        del login['radius']
    # RADIUS over RadSec: the shared server definitions
    if dict_search('radius.radsec_server', login):
        login['radsec'] = conf.get_config_dict(
            ['system', 'radsec'], key_mangling=('-', '_'), get_first_key=True,
            no_tag_node_value_mangle=True, with_recursive_defaults=True)
    # enhanced policy
    if login.from_defaults(['enhanced_policy']):
        del login['enhanced_policy']

    # create a list of all users, cli and users
    all_users = list(set(local_users + cli_users))
    # We will remove any normal users that dos not exist in the current
    # configuration. This can happen if user is added but configuration was not
    # saved and system is rebooted.
    rm_users = [tmp for tmp in all_users if tmp not in cli_users]
    if rm_users:
        login.update({'rm_users': rm_users})

    # Build TACACS user mapping
    if 'tacacs' in login:
        login['exclude_users'] = (
            get_local_users(min_uid=0, max_uid=MIN_USER_UID)
            + list(SYSTEM_USER_SKIP_LIST)
            + cli_users
        )
        login['tacacs_min_uid'] = MIN_TACACS_UID

    login['saml_restart_required'] = D.is_node_changed(['system', 'login', 'saml'])

    # FIPS 140-3: classic RADIUS (MD5) and TACACS+ (MD5) have no approved form;
    # SAML remains the approved login. Flag so verify() fails closed.
    if fips.fips_enabled(conf):
        login['fips'] = {}

    set_dependents('ssh', conf)
    return login


def expand_with_origin(lst):
    mapping = {}
    for item in lst:
        nums = list(map(int, re.findall(r'\d+', item)))
        if '-' in item and len(nums) == 2:
            start, end = nums
            numbers = range(start, end + 1)
        else:
            numbers = nums
        for n in numbers:
            if n not in mapping:
                mapping[n] = set()
            mapping[n].add(item)
    return mapping


def verify(login):
    # PERLE: Begin - get enhanced-policy config.
    enhanced_password_policy = dict_search(
        'enhanced_policy.password', login
    )
    # PERLE: End - get enhanced-policy config.
    if 'fips' in login:
        # Classic RADIUS (MD5 over UDP) has no approved form; RadSec does:
        # TLS from the validated module, MD5 inside it a non-security function
        if 'server' in login.get('radius', {}):
            fips.reject_feature(
                'RADIUS over UDP (system login)',
                'Use "system login radius radsec-server" (RADIUS over TLS), '
                'or disable FIPS.')
        if 'tacacs' in login:
            fips.reject_feature('TACACS+ (system login)')
        # Reject an operator-supplied encrypted-password that uses a
        # non-approved KDF (yescrypt/scrypt/bcrypt/MD5/DES). SHA-2-crypt
        # ($5$/$6$) is the approved family; a plaintext-password is hashed with
        # an approved KDF at generation time.
        for user, user_config in login.get('user', {}).items():
            enc = dict_search('authentication.encrypted_password', user_config)
            if not enc or enc in ('!', '*', '', PASSWORD_SENTINEL):
                continue
            if not enc.startswith(('$5$', '$6$')):
                raise ConfigError(
                    f'FIPS 140-3: user "{user}" encrypted-password uses a '
                    f'non-approved hash algorithm; use SHA-512-crypt ($6$) or '
                    f'set a plaintext-password (hashed with an approved KDF).')
    if 'rm_users' in login:
        # This check is required as the script is also executed from vyos-router
        # init script and there is no SUDO_USER environment variable available
        # during system boot.
        tmp = get_current_user()
        if tmp in login['rm_users']:
            raise ConfigError(f'Attempting to delete current user: {tmp}')

    # Verify root SAML block: if defined, provider/metadata-url/entity-id must
    # all be present together (jit is optional).
    if 'saml' in login:
        saml_required = ('provider', 'metadata_url', 'entity_id')
        missing = [k for k in saml_required if k not in login['saml']]
        if missing:
            pretty = ', '.join(m.replace('_', '-') for m in missing)
            raise ConfigError(
                f'system login saml: provider, metadata-url and entity-id '
                f'must all be defined together (missing: {pretty})'
            )
        if 'certificate' in login['saml']:
            verify_pki_certificate(
                login, login['saml']['certificate'], no_password_protected=True
            )

        # Verify JIT role mappings have at least one attribute with values
        if 'jit' in login['saml']:
            for role in ('admin', 'operator', 'super_operator'):
                if role in login['saml']['jit']:
                    role_config = login['saml']['jit'][role]
                    if 'attribute' not in role_config:
                        raise ConfigError(
                            f'system login saml jit {role.replace("_", "-")}: '
                            f'at least one attribute must be defined'
                        )
                    for attr_name, attr_config in role_config.get(
                        'attribute', {}
                    ).items():
                        if 'value' not in attr_config:
                            raise ConfigError(
                                f'system login saml jit {role.replace("_", "-")} attribute {attr_name}: '
                                f'at least one value must be defined'
                            )

        if 'encrypt' in login['saml'] and 'certificate' not in login['saml']:
            if login['saml'].get('encrypt', {}):
                raise ConfigError(
                    f'system login saml: certificate must be defined if using encryption'
                )

    if 'user' in login:
        system_users = get_local_passwd_entries()
        # Collect users with a SAML email defined for cross-checks.
        saml_users = {
            u: c
            for u, c in login['user'].items()
            if dict_search('authentication.saml', c)
        }
        saml_jit = {
            u: c
            for u, c in login['user'].items()
            if 'saml_jit' in c.get('authentication', {})
        }
        # A SAML email maps a single identity to a single local user. Reject
        # configurations where the same SAML email is assigned to more than one
        # user, as the mapping would be ambiguous. Emails are case-insensitive.
        seen_emails = {}
        for user in sorted(saml_users):
            email = dict_search('authentication.saml', saml_users[user])
            key = email.lower()
            if key in seen_emails:
                raise ConfigError(
                    f'system login: SAML identifier "{email}" is assigned to '
                    f'multiple users ("{seen_emails[key]}" and "{user}"); each '
                    f'SAML identifier must be unique'
                )
            seen_emails[key] = user
        # If users use SAML emails but the global SAML block is not defined,
        # warn the operator that those accounts will not be accessible.
        if saml_users and 'saml' not in login:
            names = ', '.join(sorted(saml_users))
            Warning(
                'system login saml block is not configured; users with a SAML '
                f'identifier will not be accessible: {names}'
            )

        if saml_jit and not dict_search("saml.jit", login):
            names = ', '.join(sorted(saml_jit))
            Warning(
                'system login saml jit block is not configured; users with a SAML jit '
                f'identifier will not be accessible: {names}'
            )

        administrators = [
            user for user, user_config in login['user'].items()
            if 'operator' not in user_config
        ]
        if administrators and all(
            'valid_until' in login['user'][user] for user in administrators
        ):
            raise ConfigError(
                'At least one administrator account must have no valid-until, '
                'or the router becomes unmanageable once they all expire'
            )

        max_days = login.get('temporary_account', {}).get(
            'max_lifetime', account_expiry.DEFAULT_MAX_LIFETIME_DAYS)
        for user, user_config in login['user'].items():
            if 'valid_until' in user_config:
                try:
                    if account_expiry.has_expired(user_config['valid_until']):
                        Warning(f'User "{user}": valid-until is in the past; '
                                'the account is expired')
                    elif user in login.get('valid_until_changed', []) and \
                            account_expiry.exceeds_max_lifetime(user_config['valid_until'], max_days):
                        raise ConfigError(
                            f'User "{user}": valid-until must be at most {max_days} days '
                            'from now (system login temporary-account max-lifetime)'
                        )
                except ValueError:
                    raise ConfigError(
                        f'User "{user}": valid-until '
                        f'"{user_config["valid_until"]}" is not a valid date and time'
                    )

            # Linux system users range up until UID 1000, we can not create a
            # VyOS CLI user which already exists as system user
            for s_user in system_users:
                if s_user.pw_name == user and s_user.pw_uid < MIN_USER_UID:
                    raise ConfigError(
                        f'User "{user}" can not be created, conflict with local system account!'
                    )

            # When a user authenticates via SAML, OTP and principal-based
            # authentication are not supported alongside it.
            if user in saml_users:
                auth = user_config.get('authentication', {})
                if dict_search('otp.key', auth):
                    raise ConfigError(
                        f'User "{user}": otp cannot be set when '
                        'authentication saml is configured'
                    )
                if 'principal' in auth:
                    raise ConfigError(
                        f'User "{user}": principal cannot be set when '
                        'authentication saml is configured'
                    )

            plaintext_password = dict_search(
                'authentication.plaintext_password', user_config
            )
            if plaintext_password == DEFAULT_PASSWORD and not enhanced_password_policy:
                Warning(
                    f'Default password used for user "{user}" - consider changing it'
                )

            # T6353: Check password for complexity using cracklib.
            # A user password should be sufficiently complex
            failed_check_status = [EPasswdStrength.WEAK, EPasswdStrength.ERROR]
            if plaintext_password and len(plaintext_password) > 0:
                # PERLE: Begin - enforce the configured minimum password requirements.
                if enhanced_password_policy:
                    policy_error = password_policy_check(
                        plaintext_password,
                        minlen=int(
                            enhanced_password_policy.get(
                                'minimum_length',
                                PASSWORD_POLICY_DEFAULT_MINIMUM_LENGTH,
                            )
                        ),
                        dcredit=-int(
                            enhanced_password_policy.get(
                                'minimum_digit',
                                PASSWORD_POLICY_DEFAULT_MINIMUM_DIGIT,
                            )
                        ),
                        ucredit=-int(
                            enhanced_password_policy.get(
                                'minimum_uppercase',
                                PASSWORD_POLICY_DEFAULT_MINIMUM_UPPERCASE,
                            )
                        ),
                        ocredit=-int(
                            enhanced_password_policy.get(
                                'minimum_special',
                                PASSWORD_POLICY_DEFAULT_MINIMUM_SPECIAL,
                            )
                        ),
                    )
                    if policy_error:
                        raise ConfigError(
                            f'User "{user}" - Failed to meet the password '
                            f'requirements:\n{policy_error}'
                        )
                # PERLE: End - enforce the configured minimum password requirements.
                result = evaluate_strength(plaintext_password)
                if result['strength'] in failed_check_status:
                    tmp = result['error']
                    # PERLE: Begin - raise error if enhanced-policy is enabled and error happened.
                    if enhanced_password_policy:
                        raise ConfigError(f'User "{user}" - {tmp}')
                    # PERLE: End - raise error if enhanced-policy is enabled and error happened.
                    Warning(f'User "{user}" - {tmp}')

            for pubkey, pubkey_options in dict_search(
                'authentication.public_keys', user_config, default={}
            ).items():
                if 'type' not in pubkey_options:
                    raise ConfigError(f'Missing type for public-key "{pubkey}"!')
                if 'key' not in pubkey_options:
                    raise ConfigError(f'Missing key for public-key "{pubkey}"!')

            if 'operator' in user_config:
                op_groups = dict_search('operator.group', user_config)
                if op_groups:
                    for og in op_groups:
                        if dict_search(f'operator_group.{og}', login) is None:
                            raise ConfigError(f'Operator group {og} does not exist')
                else:
                    raise ConfigError(
                        f'User {user} is configured as an operator but is not assigned to any operator groups'
                    )

    # Operator groups of RADIUS and TACACS+ users below the administrator level
    radius_operator = dict_search('radius.operator', login)
    if radius_operator is not None and 'group' not in radius_operator:
        raise ConfigError('RADIUS operator is configured without an operator group')
    for level, level_config in (
        dict_search('tacacs.operator.privilege_level', login) or {}
    ).items():
        if 'group' not in level_config:
            raise ConfigError(
                f'TACACS+ privilege level {level} is configured without an operator group'
            )
    for op_groups in remote_operator_users(login).values():
        for og in op_groups:
            if dict_search(f'operator_group.{og}', login) is None:
                raise ConfigError(f'Operator group {og} does not exist')

    for group, group_config in (login.get('operator_group') or {}).items():
        if 'password_reset' not in group_config:
            continue
        policy = dict_search('command_policy.allow', group_config) or []
        # Same matching as vyos-op-run: each word equal or '*', and a
        # shorter policy allows every command below it
        command = ['set', 'system', 'login', 'user', 'USER', 'password']
        allows = lambda words: len(words) <= len(command) and all(  # noqa: E731
            w in ('*', c) for w, c in zip(words, command))
        if not any(allows(p.split()) for p in policy):
            Warning(
                f'Operator group "{group}" has password-reset, but its command '
                f'policy does not allow "set system login user": its members '
                f'cannot run the command.'
            )

    if 'user' in login:
        for user, user_config in login['user'].items():
            if 'serial' in user_config:
                if 'access' in user_config['serial']:
                    existing = {}
                    new = {}
                    if 'stable' in user_config['serial']['access']:
                        existing = expand_with_origin(
                            user_config['serial']['access']['stable']
                        )
                    if 'add' in user_config['serial']['access']:
                        new = expand_with_origin(user_config['serial']['access']['add'])

                    common_origins = set()
                    for num, new_sources in new.items():
                        if num in existing:
                            existing_sources = existing[num]
                            if set(new_sources) != set(existing_sources):
                                common_origins.update(new_sources)

                    common_origins_list = sorted(common_origins)

                    if common_origins:
                        raise ConfigError(
                            f"serial-access range {common_origins_list} cannot be set with existing {user_config['serial']['access']['stable']}"
                        )

    # No more than 1 authentication method (RADIUS, TACACS+ and SAML are
    # mutually exclusive - when SAML is configured iGos authenticates solely
    # via the IdP, so a RADIUS/TACACS+ backend alongside it would be silently
    # ignored).
    auth_backends = {'radius', 'tacacs', 'saml'}.intersection(set(login))
    if len(auth_backends) > 1:
        raise ConfigError(
            'Only one of RADIUS, TACACS+ or SAML can be used at the same time!'
        )

    # RADIUS over RadSec: through the local proxy instance only
    radsec_servers = dict_search('radius.radsec_server', login)
    if radsec_servers:
        if 'server' in login['radius']:
            raise ConfigError(
                'RADIUS "server" and "radsec-server" cannot be used together')
        if 'vrf' in login['radius']:
            raise ConfigError(
                'RADIUS vrf is not supported with "radsec-server" yet')
        for address in login['radius'].get('source_address', []):
            if not is_addr_assigned(address):
                Warning(f'Specified RADIUS source-address "{address}" is not assigned!')
        radsec.verify_consumer('system login radius', radsec_servers,
                               login.get('radsec'), login.get('pki'),
                               fips_mode='fips' in login,
                               own_source_addresses=login['radius'].get('source_address'))
    elif 'timeout' in login.get('radius', {}):
        raise ConfigError(
            'RADIUS timeout only applies to "radsec-server"; '
            'use the timeout of each RADIUS "server"')

    # At lease one RADIUS server must not be disabled
    if 'radius' in login and not radsec_servers:
        if 'server' not in login['radius']:
            raise ConfigError('No RADIUS server defined!')
        sum_timeout: int = 0
        radius_servers_count: int = 0
        fail = True
        for server, server_config in dict_search('radius.server', login).items():
            if 'key' not in server_config:
                raise ConfigError(f'RADIUS server "{server}" requires key!')
            if 'disable' not in server_config:
                sum_timeout += int(server_config['timeout'])
                radius_servers_count += 1
                fail = False

        if fail:
            raise ConfigError('All RADIUS servers are disabled')

        if radius_servers_count > MAX_RADIUS_COUNT:
            raise ConfigError(
                f'Number of RADIUS servers exceeded maximum of {MAX_RADIUS_COUNT}!'
            )

        if sum_timeout > MAX_RADIUS_TIMEOUT:
            raise ConfigError(
                'Sum of RADIUS servers timeouts ' 'has to be less or eq 50 sec'
            )

        verify_vrf(login['radius'])

        if addresses := dict_search('radius.source_address', login):
            ipv4_count = 0
            ipv6_count = 0
            radius_vrf = dict_search('radius.vrf', login)
            for address in addresses:
                if is_ipv4(address):
                    ipv4_count += 1
                else:
                    ipv6_count += 1

                if not is_addr_assigned(address, vrf=radius_vrf):
                    Warning(
                        f'Specified RADIUS source-address "{address}" is not assigned!'
                    )

            if ipv4_count > 1:
                raise ConfigError('Only one IPv4 source-address can be set!')
            if ipv6_count > 1:
                raise ConfigError('Only one IPv6 source-address can be set!')

    if 'tacacs' in login:
        tacacs_servers_count: int = 0
        tacacs_ipv6_server = False
        fail = True
        for server, server_config in dict_search('tacacs.server', login).items():
            if 'key' not in server_config:
                raise ConfigError(f'TACACS server "{server}" requires key!')
            if 'disable' not in server_config:
                tacacs_servers_count += 1
                fail = False
                if not is_ipv4(server):
                    tacacs_ipv6_server = True

        if fail:
            raise ConfigError('All TACACS servers are disabled')

        if tacacs_servers_count > MAX_TACACS_COUNT:
            raise ConfigError(
                f'Number of TACACS servers exceeded maximum of {MAX_TACACS_COUNT}!'
            )

        verify_vrf(login['tacacs'])

        if tmp := dict_search('tacacs.source_address', login):
            tacacs_vrf = dict_search('tacacs.vrf', login)
            if not is_addr_assigned(tmp, vrf=tacacs_vrf):
                Warning(f'Specified TACACS source-address "{tmp}" is not assigned!')
            # TACACS source_ip (source-address) is IPv4-only in libpam_tacplus;
            # it cannot bind for connections to an IPv6 server.
            if tacacs_ipv6_server:
                Warning(
                    'TACACS source-address is IPv4-only and will not apply to '
                    'IPv6 TACACS servers!'
                )

    if 'max_login_session' in login and 'timeout' not in login:
        raise ConfigError('"login timeout" must be configured!')

    return None


def generate(login):
    # calculate users encrypted password
    fips_mode = 'fips' in login

    def hash_password(password):
        # Under FIPS pin the approved SHA-512-crypt KDF; otherwise defer to the
        # host crypt policy (passlib's linux_context -> yescrypt/sha512_crypt).
        if fips_mode:
            return sha512_crypt.hash(password)
        return linux_context.hash(password)

    if 'user' in login:
        for user, user_config in login['user'].items():
            # PERLE: default-account sticker password.
            # When the default admin account is still at the '!' sentinel
            # (password never changed), apply the per-device NVMEM sticker
            # password to /etc/shadow — or the normal default password when no
            # valid sticker is present — WITHOUT persisting it into the CLI
            # config (the config stays at '!').  This is applied as a normal,
            # non-expired password; forced-change-on-first-login is a separate
            # enforcement stage.
            if (
                user == DEFAULT_LOGIN_USER
                and dict_search('authentication.encrypted_password', user_config)
                == PASSWORD_SENTINEL
                and not dict_search('authentication.plaintext_password', user_config)
            ):
                sticker = get_nvmem_password()
                effective_password = sticker if sticker else DEFAULT_PASSWORD

                # Avoid re-hashing (fresh salt) on every commit: if /etc/shadow
                # already accepts this password, leave it untouched.
                current_shadow = get_shadow_password(user)
                already_applied = False
                if current_shadow and current_shadow not in ('!', '*', ''):
                    try:
                        already_applied = linux_context.verify(
                            effective_password, current_shadow
                        )
                    except Exception:
                        already_applied = False

                if already_applied:
                    del login['user'][user]['authentication']['encrypted_password']
                else:
                    login['user'][user]['authentication'][
                        'encrypted_password'
                    ] = hash_password(effective_password)
                # Do not fall through to the plaintext / config-writeback path:
                # the sentinel must remain '!' in the CLI config.
                continue

            tmp = dict_search('authentication.plaintext_password', user_config)
            if tmp:
                encrypted_password = hash_password(tmp)
                login['user'][user]['authentication'][
                    'encrypted_password'
                ] = encrypted_password
                del login['user'][user]['authentication']['plaintext_password']

                # Set default commands for re-adding user with encrypted password
                del_user_plain = [
                    'system',
                    'login',
                    'user',
                    user,
                    'authentication',
                    'plaintext-password',
                ]
                add_user_encrypt = [
                    'system',
                    'login',
                    'user',
                    user,
                    'authentication',
                    'encrypted-password',
                ]

                delete_cli_node(del_user_plain)
                add_cli_node(add_user_encrypt, value=encrypted_password)

            else:
                try:
                    if get_shadow_password(user) == dict_search(
                        'authentication.encrypted_password', user_config
                    ):
                        # If the current encrypted bassword matches the encrypted password
                        # from the config - do not update it. This will remove the encrypted
                        # value from the system logs.
                        #
                        # The encrypted password will be set only once during the first boot
                        # after an image upgrade.
                        del login['user'][user]['authentication']['encrypted_password']
                except:
                    pass

    ### RADIUS based user authentication
    login['radsec_changed'] = False
    if dict_search('radius.radsec_server', login):
        login['radsec_client'] = radsec.client_settings(
            'login', login['radsec'], login['radius'].get('timeout'))
        login['radsec_changed'] = radsec.write_instance(
            'login', login['radius']['radsec_server'], login['radsec'],
            login.get('pki', {}), login['radius'].get('source_address'))

    if 'radius' in login:
        render(
            radius_config_file,
            'login/pam_radius_auth.conf.j2',
            login,
            permission=0o600,
            user='root',
            group='root',
        )
    else:
        if os.path.isfile(radius_config_file):
            os.unlink(radius_config_file)

    ### TACACS+ based user authentication
    if 'tacacs' in login:
        render(
            tacacs_pam_config_file,
            'login/tacplus_servers.j2',
            login,
            permission=0o644,
            user='root',
            group='root',
        )
        render(
            tacacs_nss_config_file,
            'login/tacplus_nss.conf.j2',
            login,
            permission=0o644,
            user='root',
            group='root',
        )
    else:
        if os.path.isfile(tacacs_pam_config_file):
            os.unlink(tacacs_pam_config_file)
        if os.path.isfile(tacacs_nss_config_file):
            os.unlink(tacacs_nss_config_file)

    # NSS must always be present on the system
    render(
        nss_config_file,
        'login/nsswitch.conf.j2',
        login,
        permission=0o644,
        user='root',
        group='root',
    )

    # /etc/security/limits.d/10-vyos.conf
    if 'max_login_session' in login:
        render(
            limits_file,
            'login/limits.j2',
            login,
            permission=0o644,
            user='root',
            group='root',
        )
    else:
        if os.path.isfile(limits_file):
            os.unlink(limits_file)

    if 'timeout' in login:
        render(
            autologout_file,
            'login/autologout.j2',
            login,
            permission=0o755,
            user='root',
            group='root',
        )
    else:
        if os.path.isfile(autologout_file):
            os.unlink(autologout_file)

    # Operator groups and group membership
    operator_config = {'users': {}, 'groups': {}}
    if 'user' in login:
        for user, user_config in login['user'].items():
            op_groups = dict_search('operator.group', user_config)
            if op_groups:
                operator_config['users'][user] = op_groups

    operator_config['users'].update(remote_operator_users(login))
    operator_config['uids'] = remote_operator_uids(login)

    if 'operator_group' in login:
        operator_config['groups'] = login['operator_group']

        # Convert permissions strings to list
        # so that the operational command runner doesn't have to
        for g in operator_config['groups']:
            policy = dict_search(f'command_policy.allow', operator_config['groups'][g])
            if policy is not None:
                policy = list(map(lambda s: re.split(r'\s+', s), policy))
                operator_config['groups'][g]['command_policy']['allow'] = policy

    with open('/etc/vyos/operators.json', 'w') as of:
        json.dump(operator_config, of)

    # SAML service-provider configuration and user map
    if 'saml' in login:
        os.makedirs(saml_sp_dir, exist_ok=True)

        saml_conf = {
            'provider': login['saml']['provider'],
            'metadata-url': login['saml']['metadata_url'],
            'entity-id': login['saml']['entity_id'],
        }
        if 'certificate' in login['saml']:
            cert_name = login['saml']['certificate']

            pki_cert = login['pki']['certificate'][cert_name]
            cert = wrap_certificate(pki_cert['certificate'])
            key = wrap_private_key(pki_cert['private']['key'])

            # Remove any stale certificate material (e.g. a previously
            # referenced certificate that was renamed or replaced) before
            # writing the currently configured one
            cleanup_saml_certs()

            cert_path = os.path.join(saml_cert_dir, f'{cert_name}_cert.pem')
            key_path = os.path.join(saml_cert_dir, f'{cert_name}_key.pem')
            write_file(cert_path, cert, user="saml-sp", group="saml-sp", mode=0o644)
            write_file(key_path, key, user="saml-sp", group="saml-sp", mode=0o600)

            saml_conf['cert'] = cert_name
        else:
            # No certificate configured - remove any previously written material
            cleanup_saml_certs()

        if 'acs_hostname' in login['saml']:
            saml_conf['acs-hostname'] = login['saml']['acs_hostname']
        if 'serial_address' in login['saml']:
            saml_conf['serial-address'] = login['saml']['serial_address']
        if 'jit' in login['saml']:
            jit_conf = {}
            # VyOS parses hyphenated CLI node names as underscored dict keys
            # (e.g. CLI 'super-operator' -> 'super_operator'); the on-disk JSON
            # keeps the hyphenated form to match the SP authenticator role map.
            role_names = (
                ('admin', 'admin'),
                ('operator', 'operator'),
                ('super_operator', 'super-operator'),
            )
            for src_key, out_key in role_names:
                if src_key in login['saml']['jit']:
                    keys = {}
                    for attr_name, attr_config in (
                        login['saml']['jit'][src_key].get('attribute', {}).items()
                    ):
                        keys[attr_name] = attr_config.get('value', [])
                    jit_conf[out_key] = keys
            saml_conf['jit'] = jit_conf
        if 'encrypt' in login['saml']:
            encrypt_conf = []
            if 'assertions' in login['saml']['encrypt']:
                encrypt_conf.append('assertions')
            if 'name_id' in login['saml']['encrypt']:
                encrypt_conf.append('name-id')
            saml_conf['encrypt'] = encrypt_conf
        if 'sign' in login['saml']:
            sign_conf = []
            if 'messages' in login['saml']['sign']:
                sign_conf.append('messages')
            saml_conf['sign'] = sign_conf

        with open(saml_config_file, 'w') as f:
            json.dump(saml_conf, f)

        saml_user_lines = []
        if 'user' in login:
            for user, user_config in login['user'].items():
                email = dict_search('authentication.saml', user_config)
                if email:
                    saml_user_lines.append(f'{email} {user}')

        with open(saml_user_map_file, 'w') as f:
            if saml_user_lines:
                f.write('\n'.join(sorted(saml_user_lines)) + '\n')
    else:
        cleanup_saml_certs()
        for path in (saml_config_file, saml_user_map_file):
            if os.path.isfile(path):
                os.unlink(path)
        if os.path.isdir(saml_cert_dir) and not os.listdir(saml_cert_dir):
            os.rmdir(saml_cert_dir)
        if os.path.isdir(saml_sp_dir) and not os.listdir(saml_sp_dir):
            os.rmdir(saml_sp_dir)

    return None


def force_logout(user):
    """Hang up the user's processes until none are left (pkill returns 1 when
    nothing matched). A login record without processes (stale utmp) must not
    loop forever; processes that ignore SIGHUP are killed after 5 seconds."""
    for _ in range(20):
        if run(f'pkill -HUP -u {user}') != 0:
            return
        sleep(0.250)
    run(f'pkill -KILL -u {user}')


def apply(login):
    enable_otp = False
    if 'user' in login:
        for user, user_config in login['user'].items():
            # make new user using vyatta shell and make home directory (-m),
            # default group of 100 (users)
            command = 'useradd --create-home --no-user-group '
            # check if user already exists:
            if user in get_local_users():
                # update existing account
                command = 'usermod'

            # all accounts use /bin/vbash
            command += ' --shell /bin/vbash'
            # we need to use '' quotes when passing formatted data to the shell
            # else it will not work as some data parts are lost in translation
            tmp = dict_search('authentication.encrypted_password', user_config)
            if tmp:
                command += f" --password '{tmp}'"

            tmp = dict_search('full_name', user_config)
            if tmp:
                command += f" --comment '{tmp}'"

            home_directory = dict_search('home_directory', user_config)
            if not home_directory:
                home_directory = f'/home/{user}'
            command += f" --home '{home_directory}'"

            if 'operator' not in user_config:
                command += f' --groups frr,frrvty,vyattacfg,sudo,adm,dip,disk,_kea,vpp'
                command += ',tss'  # PERLE - support for TPM - add tss group

            command += f' {user}'

            try:
                cmd(command)
                # we should not rely on the value stored in user_config['home_directory'], as a
                # crazy user will choose username root or any other system user which will fail.
                #
                # XXX: Should we deny using root at all?
                home_dir = get_user_home_dir(user)
                # always re-render SSH keys with appropriate permissions
                render(
                    f'{home_dir}/.ssh/authorized_keys',
                    'login/authorized_keys.j2',
                    user_config,
                    permission=0o600,
                    formater=lambda _: _.replace("&quot;", '"'),
                    user=user,
                    group='users',
                )

                principals_file = f'{home_dir}/.ssh/authorized_principals'
                if dict_search('authentication.principal', user_config):
                    render(
                        principals_file,
                        'login/authorized_principals.j2',
                        user_config,
                        permission=0o600,
                        formater=lambda _: _.replace("&quot;", '"'),
                        user=user,
                        group='users',
                    )
                else:
                    if os.path.exists(principals_file):
                        os.unlink(principals_file)

            except Exception as e:
                raise ConfigError(f'Adding user "{user}" raised exception: "{e}"')

            # After invoking 'useradd' for each user, if /var/.users_backups/{user} exists, restore the
            # backed up files to the newly created home directory. This reinstates the user's
            # SSH environment and avoids loss of access or trust relationships due to the user
            # creation process, which does not copy such custom files by default.
            #
            # More details: https://github.com/vyos/vyos-1x/pull/4678#pullrequestreview-3169648265
            backup_directory = f"/var/.users_backups/{user}"
            if command.startswith('useradd') and os.path.exists(backup_directory):
                move_recursive(backup_directory, home_dir)
                chown(home_dir, user=user, group='users', recursive=True)

            # T5875: ensure UID is properly set on home directory if user is re-added
            # the home directory will always exist, as it's created above by --create-home,
            # retrieve current owner of home directory and adjust on demand
            dir_owner = None
            try:
                dir_owner = get_local_passwd_entries(os.stat(home_dir).st_uid).pw_name
            except:
                pass

            if dir_owner != user:
                chown(home_dir, user=user, recursive=True)

            # Generate 2FA/MFA One-Time-Pad configuration
            google_auth_file = f'{home_dir}/.google_authenticator'
            if dict_search('authentication.otp.key', user_config):
                enable_otp = True
                render(
                    google_auth_file,
                    'login/pam_otp_ga.conf.j2',
                    user_config,
                    permission=0o400,
                    user=user,
                    group='users',
                )
            else:
                # delete configuration as it's not enabled for the user
                if os.path.exists(google_auth_file):
                    os.unlink(google_auth_file)

            # Lock/Unlock local user account
            lock_unlock = '--unlock'
            if 'disable' in user_config:
                lock_unlock = '--lock'
            cmd(f'usermod {lock_unlock} {user}')

            # Temporary account: expire it at valid-until (or now, if passed)
            account_expiry.apply(user, user_config.get('valid_until'))

    if 'rm_users' in login:
        for user in login['rm_users']:
            account_expiry.disarm(user)
            try:
                # Disable user to prevent re-login
                call(f'usermod -s /sbin/nologin {user}')

                home_dir = get_user_home_dir(user)
                # Remove SSH authorized keys file
                authorized_keys_file = f'{home_dir}/.ssh/authorized_keys'
                if os.path.exists(authorized_keys_file):
                    os.unlink(authorized_keys_file)

                # Remove SSH authorized principals file
                principals_file = f'{home_dir}/.ssh/authorized_principals'
                if os.path.exists(principals_file):
                    os.unlink(principals_file)

                # Remove Google Authenticator file
                google_auth_file = f'{home_dir}/.google_authenticator'
                if os.path.exists(google_auth_file):
                    os.unlink(google_auth_file)

                # Logout user if he is still logged in
                if user in list(set([tmp[0] for tmp in users()])):
                    print(f'{user} is logged in, forcing logout!')
                    force_logout(user)

                # Remove user account but leave home directory in place. Re-run
                # command until user is removed - userdel might return 8 as
                # SSH sessions are not all yet properly cleaned away, thus we
                # simply re-run the command until the account wen't away
                while run(f'userdel {user}', stderr=DEVNULL):
                    sleep(0.250)

            except Exception as e:
                raise ConfigError(f'Deleting user "{user}" raised exception: {e}')

    # RadSec proxy for RADIUS login: up before PAM starts using it
    if dict_search('radius.radsec_server', login):
        radsec.start_instance('login', login['radsec_changed'])
    else:
        radsec.remove_instance('login')

    # Enable/disable RADIUS in PAM configuration
    cmd('pam-auth-update --disable radius-mandatory radius-optional')
    if 'radius' in login:
        if login['radius'].get('security_mode', '') == 'mandatory':
            pam_profile = 'radius-mandatory'
        else:
            pam_profile = 'radius-optional'
        cmd(f'pam-auth-update --enable {pam_profile}')

    # Enable/disable TACACS+ in PAM configuration
    cmd('pam-auth-update --disable tacplus-mandatory tacplus-optional')
    if 'tacacs' in login:
        if login['tacacs'].get('security_mode', '') == 'mandatory':
            pam_profile = 'tacplus-mandatory'
        else:
            pam_profile = 'tacplus-optional'
        cmd(f'pam-auth-update --enable {pam_profile}')

    if login['saml_restart_required']:
        cmd('pam-auth-update --disable saml_auth')
        if 'saml' in login:
            cmd('pam-auth-update --enable saml_auth')

    if 'saml' in login:
        call('systemctl enable saml-sp.service')
        if boot_configuration_complete() and (
            not is_systemd_service_running('saml-sp.service')
            or login['saml_restart_required']
        ):
            call('systemctl reload-or-restart saml-sp.service')
    else:
        call('systemctl disable saml-sp.service')
        if is_systemd_service_running('saml-sp.service'):
            call('systemctl stop saml-sp.service')

    # Enable/disable Google authenticator
    cmd('pam-auth-update --disable mfa-google-authenticator')
    if enable_otp:
        cmd('pam-auth-update --enable mfa-google-authenticator')

    call_dependents()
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
