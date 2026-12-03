# SPDX-License-Identifier: AGPL-3.0-or-later

"""Cleaning text that other players control."""

import unittest

from blablalink_union_raid.text import MARKS, csv_cell, plain


class Plain(unittest.TestCase):
    def test_keeps_ordinary_names(self):
        for name in ("Alice", "Ünïcød\u00e9", "닉네임", "名前", "Bob 🐱", "a`b"):
            self.assertEqual(plain(name), name)

    def test_line_breaks_and_tabs_become_one_space(self):
        self.assertEqual(plain("A\nB\r\n\tC D"), "A B C D")

    def test_drops_escapes_bidi_and_zero_width(self):
        self.assertEqual(plain("\x1b[1;41mRed\x9b31m"), "[1;41mRed31m")
        self.assertEqual(plain("\u202eBob\u2066\u200b\ufeff"), "Bob")
        self.assertEqual(plain("x\x00\x7fy"), "xy")

    def test_drops_lone_surrogates(self):
        self.assertEqual(plain("a\ud800b"), "ab")
        plain("a\ud800b").encode()

    def test_caps_stacked_combining_marks(self):
        self.assertEqual(plain("A" + "\u0301" * 10_000 + "B"),
                         "\u00c1" + "\u0301" * MARKS + "B")
        # A decomposed accent is composed with its letter.
        self.assertEqual(plain("e\u0301"), "\u00e9")

    def test_non_strings_become_text(self):
        self.assertEqual(plain(42), "42")


class CsvCell(unittest.TestCase):
    def test_formulas_become_text(self):
        for value in ("=1+1", "+1", "-2+3", "@SUM(1,2)", "  =1", "\t=1",
                      "\r=1"):
            self.assertTrue(csv_cell(value).startswith("'"), value)

    def test_other_text_is_unchanged(self):
        for value in ("Alice", "1-2", "a=b", "", "29080-123"):
            self.assertEqual(csv_cell(value), value)

    def test_cleans_like_plain(self):
        self.assertEqual(csv_cell("A\nB"), "A B")


if __name__ == "__main__":
    unittest.main()
