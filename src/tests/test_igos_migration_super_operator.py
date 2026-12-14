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
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / 'migration-scripts/igos/2-to-3'
GROUP = ['system', 'login', 'operator-group', 'super-operator']


class FakeConfig:
    """The two calls the migration makes, over a set of config paths."""

    def __init__(self, paths):
        self.paths = {tuple(p) for p in paths}

    def exists(self, path):
        return tuple(path) in self.paths

    def set(self, path):
        self.paths.add(tuple(path))


def _migrate(paths):
    loader = importlib.machinery.SourceFileLoader('igos_2_to_3', str(SCRIPT))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(module)
    config = FakeConfig(paths)
    module.migrate(config)
    return config


class TestSuperOperatorPasswordReset(unittest.TestCase):
    def test_factory_group_gets_password_reset(self):
        default = ['system', 'login', 'operator-group', 'default']
        config = _migrate([default, GROUP])
        self.assertTrue(config.exists(GROUP + ['password-reset']))
        # the other factory group is not touched
        self.assertFalse(config.exists(default + ['password-reset']))

    def test_already_set_and_missing_group_left_alone(self):
        config = _migrate([GROUP, GROUP + ['password-reset']])
        self.assertEqual(config.paths, {tuple(GROUP), tuple(GROUP + ['password-reset'])})
        config = _migrate([['system', 'login', 'operator-group', 'default']])
        self.assertFalse(config.exists(GROUP))


if __name__ == '__main__':
    unittest.main()
