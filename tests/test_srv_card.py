# SPDX-License-Identifier: AGPL-3.0-or-later

"""Card rendering shared between the server's request threads."""

import threading
import time
import unittest
from unittest import mock

from blablalink_union_raid import card, sheet

try:
    from PIL import Image
except ImportError:
    Image = None


def table():
    return sheet.Sheet("Union Raid · S1 · day 1", "intro", sheet.SHEET,
                       sheet.SHEET_LEFT,
                       [([1, "A", "3/3", 100, "-", ""], [None] * 6)], "foot")


class LockTest(unittest.TestCase):
    @unittest.skipUnless(Image, "Pillow is not installed")
    def test_pillow_work_is_serialised_between_threads(self):
        active = peak = 0
        guard = threading.Lock()
        original = card._layout

        def slow_layout(value):
            nonlocal active, peak
            with guard:
                active += 1
                peak = max(peak, active)
            time.sleep(0.03)
            try:
                return original(value)
            finally:
                with guard:
                    active -= 1

        with mock.patch.object(card, "_layout", slow_layout):
            threads = [threading.Thread(target=card.png, args=(table(),))
                       for _ in range(4)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
        self.assertEqual(peak, 1)


if __name__ == "__main__":
    unittest.main()
