"""Image upgrades preserve alert history and resume pending deliveries."""

import ast
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from vyos.alerts.delivery import Delivery
from vyos.alerts.record import History, read_history


class AlertUpgradeTests(unittest.TestCase):
    def test_installer_snapshot_preserves_cursor_and_pending_delivery(self):
        script = Path(__file__).resolve().parents[1] / 'op_mode/image_installer.py'
        tree = ast.parse(script.read_text())
        function = next(n for n in tree.body if isinstance(n, ast.FunctionDef)
                        and n.name == 'migrate_alerts')
        namespace = dict(Path=Path, copytree=shutil.copytree,
                         copy_preserve_owner=shutil.copy2)
        exec(compile(ast.Module(body=[function], type_ignores=[]), str(script), 'exec'),
             namespace)
        with tempfile.TemporaryDirectory() as temporary:
            source = Path(temporary) / 'source'
            target = Path(temporary) / 'image'
            history = History(source)
            record = {'kind': 'alert', 'id': 'pending', 'severity': 'critical',
                      'message': 'Link down', 'suppressed': 0}
            history.append(record)
            delivery = Delivery({}, root=source, history=history)
            delivery.enqueue(record, {'notify': {'email': ['ops']}})
            with patch('vyos.alerts.record.ROOT', source):
                namespace['migrate_alerts'](str(target))
            copied = target / source.relative_to('/')
            self.assertEqual(read_history(copied), read_history(source))
            self.assertEqual((copied / 'state.json').read_bytes(),
                             (source / 'state.json').read_bytes())
            self.assertEqual(copied.stat().st_mode & 0o777, 0o700)
            restored = Delivery({}, root=copied)
            self.assertEqual(restored.queues['email'], delivery.queues['email'])
            resumed = History(copied)
            resumed.append(dict(record, id='next'))
            self.assertGreater(read_history(copied)[-1]['sequence'], record['sequence'])


if __name__ == '__main__':
    unittest.main()
