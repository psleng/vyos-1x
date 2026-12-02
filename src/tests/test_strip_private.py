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

import subprocess
import sys
import unittest
from pathlib import Path

HELPER = Path(__file__).resolve().parents[1] / 'helpers/strip-private.py'

CONFIG = """service {
    snmp {
        community zzsecret1 {
            authorization ro
        }
    }
}
vpn {
    ipsec {
        authentication {
            psk zpsk {
                id 192.0.2.1
                secret zzsecret2
            }
        }
    }
}
interfaces {
    wireguard wg0 {
        address 192.0.2.99/32
        peer zp {
            preshared-key zzsecret3
        }
        private-key zzsecret4
    }
}
pki {
    key-pair kp {
        private {
            key zzsecret5
        }
    }
}
system {
    host-name igos
}
"""


class TestStripPrivate(unittest.TestCase):
    def test_loose_mode_masks_secrets_and_keeps_addresses(self):
        out = subprocess.run(
            [sys.executable, str(HELPER), '--loose', '--keep-address'],
            input=CONFIG, capture_output=True, text=True, check=True,
        ).stdout
        self.assertNotIn('zzsecret', out)
        self.assertIn('community xxxxxx', out)
        self.assertIn('preshared-key xxxxxx', out)
        self.assertIn('192.0.2.99/32', out)
        self.assertIn('host-name igos', out)


if __name__ == '__main__':
    unittest.main()
