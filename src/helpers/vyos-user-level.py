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
#
# The level (administrator, operator+, operator, or none) of a user, from the
# router's own configuration (vyos.userlevel). For the GUI, which runs in its
# own Python environment without the vyos package:
#
#   vyos-user-level.py --user <name>
#   vyos-user-level.py --tacacs-level <0-15>
#   vyos-user-level.py --radius [--privileged] [--perle-level <1-5>]
#
# Prints {"account": "<local account>", "level": "<level>" | null} (null: no
# permissions).

import argparse
import json
import sys

from vyos import userlevel


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument('--user', help='local user name')
    group.add_argument('--tacacs-level', type=int,
                       help='privilege level the TACACS+ server returned')
    group.add_argument('--radius', action='store_true',
                       help='RADIUS user (shared account radius_user)')
    parser.add_argument('--privileged', action='store_true',
                        help='with --radius: the server marked the user as an administrator')
    parser.add_argument('--perle-level', type=int,
                        help='with --radius: the Perle-User-Level the server returned')
    args = parser.parse_args(argv)

    if (args.privileged or args.perle_level is not None) and not args.radius:
        parser.error('--privileged and --perle-level only go with --radius')
    try:
        if args.user is not None:
            account = args.user
            level = userlevel.level_of(account)
        else:
            account = userlevel.remote_account(args.tacacs_level, args.radius,
                                               args.privileged)
            if args.radius:
                level = userlevel.radius_level(args.privileged, args.perle_level)
            else:
                level = userlevel.level_of(account)
    except ValueError as error:
        parser.error(str(error))

    print(json.dumps({'account': account, 'level': level}))


if __name__ == '__main__':
    sys.exit(main())
