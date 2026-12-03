# SPDX-License-Identifier: AGPL-3.0-or-later

"""Reject malformed Union Raid rows instead of storing unusable data."""

import unittest

from blablalink_union_raid.model import DataError, parse


def rows(*values):
    return {"participate_data": list(values)}


class ShapesTest(unittest.TestCase):
    def test_rejects_a_row_that_is_not_an_object(self):
        with self.assertRaises(DataError):
            parse(rows(None))

    def test_rejects_a_missing_empty_or_null_openid(self):
        for row in ({}, {"openid": ""}, {"openid": "  "},
                    {"openid": None}, {"openid": True}):
            with self.subTest(row=row):
                with self.assertRaises(DataError):
                    parse(rows(row))

    def test_a_numeric_openid_is_kept_as_text(self):
        (member,) = parse(rows({"openid": 29080123}))
        self.assertEqual(member.openid, "29080123")

    def test_rejects_booleans_and_non_finite_numbers(self):
        for value in (True, False, float("inf"), float("-inf"), float("nan")):
            with self.subTest(value=value):
                with self.assertRaises(DataError):
                    parse(rows({"openid": "x", "total_damage": value}))

    def test_rejects_numbers_outside_the_int64_range(self):
        for value in (2**63, -(2**63) - 1, 10**30):
            with self.subTest(value=value):
                with self.assertRaises(DataError):
                    parse(rows({"openid": "x", "total_damage": value}))

    def test_keeps_only_object_entries_of_a_list_squad(self):
        (member,) = parse(rows({"openid": "x", "squad": [
            None, {"lv": 500}, "nope", 4]}))
        self.assertEqual(member.runs[0].squad, [{"lv": 500}])
        for squad in ("corrupt", 42, {}, None):
            with self.subTest(squad=squad):
                (member,) = parse(rows({"openid": "x", "squad": squad}))
                self.assertEqual(member.runs[0].squad, [])

    def test_final_hit_strings(self):
        for value, expected in (("0", False), ("false", False),
                                ("", False), ("1", True), ("true", True)):
            with self.subTest(value=value):
                (member,) = parse(rows(
                    {"openid": "x", "is_final_hit": value}))
                self.assertEqual(member.runs[0].final_hit, expected)

    def test_the_newest_non_empty_nickname_wins(self):
        (member,) = parse(rows(
            {"openid": "x", "nickname": "Old"},
            {"openid": "x", "nickname": ""},
            {"openid": "x", "nickname": "New"}))
        self.assertEqual(member.nickname, "New")

    def test_rejects_days_outside_the_supported_range(self):
        for day in (-1, 2**31, 2**63 - 1):
            with self.subTest(day=day):
                with self.assertRaises(DataError):
                    parse(rows({"openid": "x", "day": day}))
        (member,) = parse(rows({"openid": "x", "day": 2**31 - 1}))
        self.assertEqual(member.runs[0].day, 2**31)

    def test_boss_name_only_uses_non_empty_strings(self):
        for name in (["bad"], {"nested": "bad"}, "", None, 42):
            with self.subTest(name=name):
                (member,) = parse(rows({
                    "openid": "x", "name_localvalues": {"en": name}}))
                self.assertEqual(member.runs[0].boss_name, "Unknown Boss")
        (member,) = parse(rows({
            "openid": "x", "name_localvalues": {"en": "Boss 1"}}))
        self.assertEqual(member.runs[0].boss_name, "Boss 1")

    def test_rejects_unencodable_text_fields(self):
        for field in ("openid", "nickname", "icon_id"):
            with self.subTest(field=field):
                row = {"openid": "x", field: "\ud800"}
                with self.assertRaises(DataError):
                    parse(rows(row))
        with self.assertRaises(DataError):
            parse(rows({"openid": "x",
                        "name_localvalues": {"en": "\ud800"}}))

    def test_rejects_totals_that_would_overflow_sqlite(self):
        with self.assertRaises(DataError):
            parse(rows({"openid": "x", "total_damage": 2**62},
                       {"openid": "x", "total_damage": 2**62}))
        with self.assertRaises(DataError):
            parse(rows({"openid": "a", "total_damage": 2**62},
                       {"openid": "b", "total_damage": 2**62}))
        (member,) = parse(rows({"openid": "x", "total_damage": 2**63 - 1}))
        self.assertEqual(member.total, 2**63 - 1)

    def test_level_ignores_non_positive_and_invalid_values(self):
        (member,) = parse(rows({"openid": "x", "squad": [
            {"lv": -9999}, {"lv": 0}, {"lv": True}, {"lv": 530}]}))
        self.assertEqual(member.level, 530)
        (member,) = parse(rows({"openid": "x", "squad": [{"lv": -1}]}))
        self.assertEqual(member.level, 0)


if __name__ == "__main__":
    unittest.main()
