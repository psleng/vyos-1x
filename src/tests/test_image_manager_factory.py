# Copyright 2026 Perle Systems Limited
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

"""`set system image factory-default` must never replace a bootable factory
image with one the enforcing GRUB would reject."""

import importlib.util
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / 'src/op_mode/image_manager.py'
SOURCE = '999.1'
ARTIFACTS = ('vmlinuz', 'initrd.img', 'dtb/IOLAN-SDM4.dtb')


def load_image_manager():
    spec = importlib.util.spec_from_file_location('image_manager', SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@unittest.skipUnless(shutil.which('gpg') and shutil.which('gpgv'),
                     'gpg and gpgv are required')
class TestSetFactoryImage(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.gnupg = {**os.environ, 'GNUPGHOME': str(self.tmp / 'gnupg')}
        (self.tmp / 'gnupg').mkdir(mode=0o700)
        self.gpg('--quick-gen-key', 'test', 'ed25519', 'sign', 'never')
        pubkey = self.tmp / 'pubkey.bin'
        pubkey.write_bytes(self.gpg('--export'))

        self.boot = self.tmp / 'persist/boot'
        self.source = self.boot / SOURCE
        for name in ARTIFACTS:
            self.write_signed(self.source / name, f'{name} new'.encode())
        (self.source / f'{SOURCE}.squashfs').write_bytes(b'rootfs new')
        self.factory = self.boot / 'default-firmware'
        self.factory.mkdir()
        (self.factory / 'vmlinuz').write_bytes(b'vmlinuz old')

        self.im = load_image_manager()
        self.im.BOOT_SIGNING_PUBKEY = str(pubkey)
        self.im.sync = Mock()
        self.im.get_image_secure_grub = Mock(return_value=True)
        self.im.get_image_dm_verity = Mock(return_value=False)
        self.im.compat.mode = Mock(return_value=False)
        self.im.disk.find_persistence = Mock(return_value=str(self.boot.parent))
        self.im.image.get_running_image = Mock(return_value=SOURCE)
        self.im.grub = Mock(version_list=Mock(
            return_value=[SOURCE, 'default-firmware']))

    def gpg(self, *args):
        return subprocess.run(
            ['gpg', '--batch', '--passphrase', '', '--pinentry-mode',
             'loopback', *args],
            env=self.gnupg, check=True, capture_output=True).stdout

    def write_signed(self, path, data):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        self.gpg('--detach-sign', '-o', f'{path}.sig', str(path))

    def test_signed_image_replaces_factory(self):
        self.im.set_factory_image(SOURCE, no_prompt=True)

        for name in ARTIFACTS:
            self.assertEqual((self.factory / name).read_bytes(),
                             f'{name} new'.encode())
        self.assertEqual(sorted(p.name for p in self.boot.iterdir()),
                         [SOURCE, 'default-firmware'])
        self.im.grub.set_factory_default.assert_called_once()
        self.im.sync.assert_called()

    def test_unbootable_image_keeps_old_factory(self):
        # What a power cut leaves behind: the file exists but has no data.
        (self.source / 'vmlinuz').write_bytes(b'')

        with self.assertRaises(SystemExit) as raised:
            self.im.set_factory_image(SOURCE, no_prompt=True)

        self.assertIn('bad signature on vmlinuz', str(raised.exception))
        self.assertEqual(list(self.factory.iterdir()), [self.factory / 'vmlinuz'])
        self.assertEqual((self.factory / 'vmlinuz').read_bytes(), b'vmlinuz old')
        self.assertEqual(sorted(p.name for p in self.boot.iterdir()),
                         [SOURCE, 'default-firmware'])
        self.im.grub.version_add.assert_not_called()


if __name__ == '__main__':
    unittest.main()
