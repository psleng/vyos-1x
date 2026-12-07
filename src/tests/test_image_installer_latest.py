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

"""`add system image latest` downgrade prompt and image download files.

The functions are extracted from the op-mode script so the test does not
need the installer's runtime dependencies.
"""

import ast
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import Mock

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / 'src/op_mode/image_installer.py'


def load(*names, **namespace):
    tree = ast.parse(SCRIPT.read_text())
    body = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in names]
    exec(
        compile(ast.Module(body=body, type_ignores=[]), str(SCRIPT), 'exec'), namespace
    )
    return namespace


class TestConfirmLatest(unittest.TestCase):
    def confirm(self, latest, running, no_prompt=False, answer=False):
        from vyos.version import compare_build_versions

        version = types.ModuleType('vyos.version')
        version.compare_build_versions = compare_build_versions
        version.get_version = lambda: running
        ask = Mock(return_value=answer)
        saved = sys.modules.get('vyos.version')
        sys.modules['vyos.version'] = version
        try:
            ns = load('_confirm_latest_version', ask_yes_no=ask, print=Mock())
            return ns['_confirm_latest_version'](latest, no_prompt), ask
        finally:
            sys.modules['vyos.version'] = saved

    def test_newer_release_proceeds_without_asking(self):
        ok, ask = self.confirm('1.5-rolling-202611180000', '999.202611171841')
        self.assertTrue(ok)
        ask.assert_not_called()

    def test_older_release_asks_and_respects_answer(self):
        for answer in (False, True):
            ok, ask = self.confirm(
                '1.5-rolling-202611160734', '999.202611171841', answer=answer
            )
            self.assertEqual(ok, answer)
            ask.assert_called_once()

    def test_same_release_asks(self):
        ok, ask = self.confirm('999.202611171841', '999.202611171841')
        self.assertFalse(ok)
        ask.assert_called_once()

    def test_older_release_without_prompt_declines(self):
        ok, ask = self.confirm(
            '1.5-rolling-202611160734', '999.202611171841', no_prompt=True
        )
        self.assertFalse(ok)
        ask.assert_not_called()

    def test_unorderable_versions_proceed(self):
        ok, ask = self.confirm('', '999.202611171841')
        self.assertTrue(ok)
        ask.assert_not_called()


class TestImageDownloadFiles(unittest.TestCase):
    def test_remove_downloaded_image(self):
        with tempfile.TemporaryDirectory() as tmp:
            iso = Path(tmp) / 'a.iso'
            for suffix in ('', '.minisig', '.resume'):
                Path(f'{iso}{suffix}').write_text('x')
            ns = load('_remove_downloaded_image', Path=Path, ISO_DOWNLOAD_PATH=str(iso))
            ns['_remove_downloaded_image']()
            self.assertEqual(list(Path(tmp).iterdir()), [])

    def test_nothing_downloaded_is_a_no_op(self):
        ns = load('_remove_downloaded_image', Path=Path, ISO_DOWNLOAD_PATH='')
        ns['_remove_downloaded_image']()

    def test_download_path_is_stable_and_keeps_only_this_url(self):
        import os
        import time

        with tempfile.TemporaryDirectory() as tmp:
            ns = load(
                '_image_download_path',
                Path=Path,
                IMAGE_DOWNLOAD_DIR=tmp,
                IMAGE_DOWNLOAD_KEEP_DAYS=7,
            )
            path = ns['_image_download_path']('https://x/a.iso')
            self.assertEqual(path, ns['_image_download_path']('https://x/a.iso'))
            Path(path).write_text('partial')
            Path(f'{path}.resume').write_text('{}')

            # same URL again: the partial survives
            ns['_image_download_path']('https://x/a.iso')
            self.assertTrue(Path(path).exists())

            # a week-old partial is dropped
            old = time.time() - 8 * 86400
            os.utime(path, (old, old))
            ns['_image_download_path']('https://x/a.iso')
            self.assertFalse(Path(path).exists())

            # another URL drops the previous partial and its record
            Path(path).write_text('partial')
            other = ns['_image_download_path']('https://x/b.iso')
            self.assertNotEqual(other, path)
            self.assertEqual(list(Path(tmp).iterdir()), [])


class TestSignaturePolicy(unittest.TestCase):
    """Unattended callers (API, cloud) and builds that require signatures
    never install an image without a valid signature; otherwise the user is
    asked, default No. Local images are checked against their own .minisig."""

    def namespace(self, tmp, required, answer=True, signature_available=False,
                  valid=False):
        marker = Path(tmp) / 'signature-required'
        if required:
            marker.write_text('')

        def download_file(local, remote, vrf, **kwargs):
            if remote.endswith('.minisig'):
                if not signature_available:
                    raise OSError('404')
                Path(local).write_text('sig')

        self.ask = Mock(return_value=answer)
        self.remove = Mock()
        return load(
            'image_fetch', 'validate_signature', '_unsigned_image_allowed',
            'signature_required',
            urlparse=__import__('urllib.parse').parse.urlparse,
            Path=Path,
            glob=lambda pattern: ['key.pub'],
            run=lambda command: 0 if valid else 1,
            IMAGE_SIGNATURE_REQUIRED_FILE=str(marker),
            ISO_DOWNLOAD_PATH='',
            ISO_DOWNLOAD_COMPLETE=False,
            _image_download_path=lambda url: str(Path(tmp) / 'dl.iso'),
            download_file=download_file,
            _print_resume_hint=Mock(),
            ask_yes_no=self.ask,
            cleanup=Mock(),
            _remove_downloaded_image=self.remove,
            exit=Mock(side_effect=SystemExit),
            print=Mock(),
            MSG_WARN_ISO_SIGN_UNAVAL='unavailable?',
            MSG_WARN_ISO_SIGN_INVALID='invalid?',
            MSG_ERR_ISO_SIGN_NO_PROMPT='refused: no prompt',
            MSG_ERR_ISO_SIGN_REQUIRED='refused: signatures required',
            MSG_ERR_UNSUPPORTED_SIGNATURE_TYPE='unsupported',
            MSG_INFO_INSTALL_EXIT='bye',
        )

    def fetch(self, path=None, no_prompt=False, **kwargs):
        with tempfile.TemporaryDirectory() as tmp:
            ns = self.namespace(tmp, **kwargs)
            if path is not None:
                path = Path(tmp) / path
                path.write_text('iso')
            self.printed = ns['print']
            try:
                result = ns['image_fetch'](str(path) if path else 'https://x/a.iso',
                                           no_prompt=no_prompt)
            except SystemExit:
                result = None
            self.kept = sorted(p.name for p in Path(tmp).iterdir())
            return result

    def refused_with(self, message):
        printed = ' '.join(str(c.args[0]) for c in self.printed.call_args_list)
        self.assertIn(message, printed)
        self.ask.assert_not_called()

    def test_missing_signature_asks_on_developer_builds(self):
        self.assertIsNotNone(self.fetch(required=False))
        self.ask.assert_called_once_with('unavailable?', default=False)

    def test_missing_signature_refused_without_prompt(self):
        self.assertIsNone(self.fetch(required=False, no_prompt=True))
        self.refused_with('refused: no prompt')
        self.remove.assert_called_once()

    def test_missing_signature_refused_unasked_when_required(self):
        self.assertIsNone(self.fetch(required=True))
        self.refused_with('refused: signatures required')
        self.remove.assert_called_once()

    def test_invalid_signature_refused_unasked_when_required(self):
        self.assertIsNone(self.fetch(required=True, signature_available=True))
        self.refused_with('refused: signatures required')

    def test_invalid_signature_asks_on_developer_builds(self):
        self.assertIsNotNone(self.fetch(required=False, signature_available=True))
        self.ask.assert_called_once_with('invalid?', default=False)

    def test_valid_signature_installs_when_required(self):
        self.assertIsNotNone(
            self.fetch(required=True, signature_available=True, valid=True))
        self.ask.assert_not_called()

    def test_unsigned_local_image_is_checked_like_a_download(self):
        self.assertIsNotNone(self.fetch('a.iso', required=False))
        self.ask.assert_called_once_with('unavailable?', default=False)
        self.assertIsNone(self.fetch('a.iso', required=False, no_prompt=True))
        self.refused_with('refused: no prompt')
        self.assertIsNone(self.fetch('a.iso', required=True))
        self.refused_with('refused: signatures required')
        self.assertEqual(self.kept, ['a.iso', 'signature-required'])

    def test_local_image_signature_is_verified_and_kept(self):
        with tempfile.TemporaryDirectory() as tmp:
            ns = self.namespace(tmp, required=True, valid=True)
            iso = Path(tmp) / 'a.iso'
            iso.write_text('iso')
            Path(f'{iso}.minisig').write_text('sig')
            self.assertEqual(ns['image_fetch'](str(iso)), iso)
            self.assertTrue(Path(f'{iso}.minisig').exists())


class TestSingleInstallation(unittest.TestCase):
    def test_only_one_image_is_added_at_a_time(self):
        import fcntl
        from contextlib import contextmanager

        with tempfile.TemporaryDirectory() as tmp:
            ns = load('single_installation', 'add_image', contextmanager=contextmanager,
                      flock=fcntl.flock, LOCK_EX=fcntl.LOCK_EX, LOCK_NB=fcntl.LOCK_NB,
                      exit=sys.exit, IMAGE_INSTALL_LOCK=f'{tmp}/lock',
                      MSG_ERR_INSTALL_IN_PROGRESS='busy')
            added = []

            def first(url, *args):
                added.append(url)
                # e.g. a cloud retry or a GUI update, here from the same
                # process as the GUI's in-process GraphQL call
                with self.assertRaises(SystemExit) as refused:
                    ns['add_image']('http://unit/second.iso')
                self.assertEqual(refused.exception.code, 'busy')

            ns['_add_image'] = first
            ns['add_image']('http://unit/first.iso')

            # released after a failed installation too
            ns['_add_image'] = lambda url, *args: sys.exit('download failed')
            with self.assertRaises(SystemExit) as failed:
                ns['add_image']('http://unit/broken.iso')
            self.assertEqual(failed.exception.code, 'download failed')

            ns['_add_image'] = lambda url, *args: added.append(url)
            ns['add_image']('http://unit/third.iso')
            self.assertEqual(added, ['http://unit/first.iso', 'http://unit/third.iso'])


if __name__ == '__main__':
    unittest.main()
