# Copyright (C) 2026 Perle Systems Limited
#
# This library is free software; you can redistribute it and/or
# modify it under the terms of the GNU Lesser General Public
# License as published by the Free Software Foundation; either
# version 2.1 of the License, or (at your option) any later version.
#
# This library is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the GNU
# Lesser General Public License for more details.
#
# You should have received a copy of the GNU Lesser General Public License
# along with this library.  If not, see <http://www.gnu.org/licenses/>.

"""`show system image` prints igOS image names unchanged."""

import ast
import types
import unittest
from pathlib import Path
from typing import Union

from tabulate import tabulate

SCRIPT = Path(__file__).resolve().parents[1] / 'op_mode' / 'image_info.py'


def _formatters():
    tree = ast.parse(SCRIPT.read_text())
    body = [n for n in tree.body if isinstance(n, ast.FunctionDef)
            and n.name.startswith('_format_show_images')]
    namespace = {
        'tabulate': tabulate,
        'Union': Union,
        'image': types.SimpleNamespace(BootDetails=dict, ImageDetails=dict),
        'bytes_to_human': lambda value, **kwargs: f'{value} B',
    }
    exec(compile(ast.Module(body=body, type_ignores=[]), str(SCRIPT), 'exec'), namespace)
    return namespace


class TestImageNames(unittest.TestCase):
    NAMES = ['999.202612041834', '999.202612050403']

    def test_summary_keeps_numeric_looking_names(self):
        out = _formatters()['_format_show_images_summary']({
            'images_available': self.NAMES,
            'image_default': self.NAMES[1],
            'image_running': self.NAMES[1],
        })
        for name in self.NAMES:
            self.assertIn(name, out)

    def test_details_keep_numeric_looking_names(self):
        out = _formatters()['_format_show_images_details'](
            [{'name': n, 'version': n, 'disk_ro': 1, 'disk_rw': 2, 'disk_total': 3}
             for n in self.NAMES])
        for name in self.NAMES:
            self.assertEqual(out.count(name), 2)


if __name__ == '__main__':
    unittest.main()
