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

import importlib.machinery
import importlib.util
import unittest
from hashlib import sha256
from pathlib import Path

from vyos.configtree import ConfigTree

SCRIPT = Path(__file__).resolve().parents[1] / 'migration-scripts/igos/1-to-2'
SHIPPED = 'shipped-test-key'


def _load():
    loader = importlib.machinery.SourceFileLoader('igos_1_to_2', str(SCRIPT))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(module)
    module.shipped_key_sha256 = sha256(SHIPPED.encode()).hexdigest()
    return module


def _config(keys):
    ids = ''.join(f'id {i} {{\nkey "{k}"\n}}\n' for i, k in keys.items())
    return ConfigTree(
        f'service {{\nhttps {{\napi {{\nkeys {{\n{ids}}}\nrest {{\n}}\n}}\n}}\n}}\n'
    )


class TestRemoveShippedApiKey(unittest.TestCase):
    def migrate(self, keys):
        config = _config(keys)
        _load().migrate(config)
        base = ['service', 'https', 'api']
        self.assertTrue(config.exists(base + ['rest']))
        if not config.exists(base + ['keys', 'id']):
            return {}
        return {i: config.return_value(base + ['keys', 'id', i, 'key'])
                for i in config.list_nodes(base + ['keys', 'id'])}

    def test_shipped_key_removed_operator_keys_kept(self):
        self.assertEqual(self.migrate({'myid': SHIPPED}), {})
        self.assertEqual(self.migrate({'myid': SHIPPED, 'ops': 'k2'}), {'ops': 'k2'})
        self.assertEqual(self.migrate({'myid': 'changed-by-operator'}),
                         {'myid': 'changed-by-operator'})


if __name__ == '__main__':
    unittest.main()
