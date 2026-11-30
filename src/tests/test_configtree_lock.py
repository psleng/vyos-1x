# Copyright VyOS maintainers and contributors <maintainers@vyos.io>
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

import threading
import time

from ctypes import c_char_p, c_size_t, c_uint
from unittest import TestCase

from vyos.configtree import load_library

# libvyosconfig is not available off-device; libc stands in for it, since
# the lock is applied by the loader, not by the library.
LIBC = 'libc.so.6'


class TestLibraryLock(TestCase):
    def test_calls_from_threads_are_serialized(self):
        # ctypes releases the GIL, so without the lock both sleeps overlap
        sleep_us = 300_000

        def worker():
            usleep = load_library(LIBC).usleep
            usleep.argtypes = [c_uint]
            usleep(sleep_us)

        threads = [threading.Thread(target=worker) for _ in range(2)]
        start = time.monotonic()
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        elapsed = time.monotonic() - start

        self.assertGreaterEqual(elapsed, 2 * sleep_us / 1e6 * 0.95)

    def test_argtypes_and_restype_still_apply(self):
        strlen = load_library(LIBC).strlen
        strlen.argtypes = [c_char_p]
        strlen.restype = c_size_t
        self.assertEqual(strlen(b'vyos'), 4)
