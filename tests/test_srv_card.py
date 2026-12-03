# SPDX-License-Identifier: AGPL-3.0-or-later

"""Card rendering shared between request threads, and its input limits."""

import json
import os
import re
import threading
import time
import unittest
from unittest import mock

from blablalink_union_raid import card, sheet

try:
    from PIL import Image
except ImportError:
    Image = None


def table(rows=1):
    return sheet.Sheet(
        "Union Raid · S1 · day 1", "intro", sheet.SHEET, sheet.SHEET_LEFT,
        [([i, f"M{i}", "3/3", 100, "-", ""], [None] * 6)
         for i in range(1, rows + 1)], "foot")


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


class ClipTest(unittest.TestCase):
    @unittest.skipUnless(Image, "Pillow is not installed")
    def test_a_long_name_is_capped_before_it_is_measured(self):
        seen = []
        original = card._Fonts.length

        def counting(pen, text, name="body"):
            seen.append(len(text))
            return original(pen, text, name)

        with mock.patch.object(card._Fonts, "length", counting):
            clipped = card.fonts().clip("A" * 5000)
        self.assertLessEqual(len(clipped), card.NAME_CHARS * 4)
        self.assertLess(sum(seen), 10000)

    @unittest.skipUnless(Image, "Pillow is not installed")
    def test_breaks_and_controls_are_removed(self):
        clipped = card.fonts().clip("A\nB\r\x00")
        for char in "\n\r\x00":
            self.assertNotIn(char, clipped)
        self.assertLessEqual(len(card.fonts().clip("A" + "\u0301" * 500)),
                             card.NAME_CHARS * 4)

    @unittest.skipUnless(Image, "Pillow is not installed")
    def test_layout_sanitises_every_row(self):
        value = sheet.Sheet(
            "t", "i", sheet.SHEET, sheet.SHEET_LEFT,
            [([1, "A\nB", "3/3", 1, "-", ""], [None] * 6)], "f")
        _, _, _, cells = card._layout(value)
        self.assertNotIn("\n", cells[0][1])


class FontTest(unittest.TestCase):
    def test_a_missing_overridden_font_is_an_error(self):
        path = "/nonexistent/card-font.ttf"
        with mock.patch.dict(os.environ, {"RAID_CARD_FONT": path}):
            with self.assertRaises(card.CardError) as raised:
                card._font_path(False)
        self.assertIn(path, str(raised.exception))

    @unittest.skipUnless(Image, "Pillow is not installed")
    def test_the_old_unsized_default_font_is_an_error(self):
        with mock.patch.object(card, "_font_path", return_value=None), \
                mock.patch("PIL.ImageFont.load_default",
                           side_effect=TypeError):
            with self.assertRaises(card.CardError):
                card._Fonts()


class LimitTest(unittest.TestCase):
    @unittest.skipUnless(Image, "Pillow is not installed")
    def test_more_than_200_rows_fails_before_allocating(self):
        sizes = []

        def no_image(size, *args, **kwargs):
            sizes.append(size)
            raise AssertionError("an image was allocated")

        with mock.patch("PIL.Image.new", side_effect=no_image):
            with self.assertRaises(card.CardError):
                card.png(table(201))
        self.assertEqual(sizes, [])

    @unittest.skipUnless(Image, "Pillow is not installed")
    def test_too_many_rows_fail_before_any_name_is_measured(self):
        with mock.patch.object(card._Fonts, "clip",
                               side_effect=AssertionError("measured")):
            with self.assertRaises(card.CardError):
                card._layout(table(card.MAX_ROWS + 1))

    @unittest.skipUnless(Image, "Pillow is not installed")
    def test_render_errors_become_card_errors(self):
        with mock.patch("PIL.Image.new", side_effect=MemoryError):
            with self.assertRaises(card.CardError):
                card.png(table())


class ComponentTest(unittest.TestCase):
    def payload(self, page):
        found = re.search(
            r'<script id="discord:component-embed"[^>]*>(.*?)</script>',
            page, re.S)
        return found.group(1), json.loads(found.group(1))

    def test_leavers_are_stripped_and_markdown_is_escaped(self):
        value = sheet.Sheet(
            "Union Raid · S1", "intro", sheet.COMPARE, sheet.COMPARE_LEFT,
            [([1, "Bob", 5, "-", "+2", ""], [None] * 6)], "foot",
            ["[Click](https://example.invalid) (was #1)",
             "Bob\n# Big (was #2)"])
        _, payload = self.payload(card.page(value, "https://raid.example", {}))
        contents = [part["content"] for part in
                    payload["component"]["components"] if part["type"] == 10]
        gone = next(text for text in contents if text.startswith("-# No runs"))
        self.assertNotIn("\n", gone)
        self.assertNotIn("[Click](", gone)
        self.assertIn("\\[", gone)

    def test_a_payload_with_many_angle_brackets_stays_under_3000_bytes(self):
        value = sheet.Sheet(
            "Union Raid · S1", "intro", sheet.COMPARE, sheet.COMPARE_LEFT,
            [([1, "Bob", 5, "-", "+2", ""], [None] * 6)], "foot",
            ["<" * 200] * 12)
        raw, _ = self.payload(card.page(value, "https://raid.example", {}))
        self.assertLessEqual(len(raw.encode("utf-8")), 3000)


if __name__ == "__main__":
    unittest.main()
