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
# Run by the timer that system login user <name> valid-until arms: expires
# the account and ends its sessions if its valid-until (as configured now)
# has passed.

import argparse
import sys

from vyos.configquery import ConfigTreeQuery
from vyos.utils import account_expiry


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument('--user', required=True)
    user = parser.parse_args().user

    valid_until = ConfigTreeQuery().value(['system', 'login', 'user', user, 'valid-until'])
    if valid_until and account_expiry.has_expired(valid_until):
        account_expiry.expire_account(user)
    return 0


if __name__ == '__main__':
    sys.exit(main())
