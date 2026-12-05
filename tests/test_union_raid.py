# SPDX-License-Identifier: AGPL-3.0-or-later

"""Tests with synthetic data shaped like the website's own union raid data."""

import contextlib
import csv
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from blablalink_union_raid import api, cli, report, sheet
from blablalink_union_raid.model import DataError, Member, Run, days, parse

FIXTURE = Path(__file__).parent / "fixtures/season.json"
DATA = json.loads(FIXTURE.read_text())


class Model(unittest.TestCase):
    def test_groups_runs_per_member_sorted_by_total(self):
        members = parse(DATA)
        self.assertEqual([m.nickname for m in members], ["Alice", "Carol", "Bob"])
        alice = members[0]
        self.assertEqual([r.damage for r in alice.day_runs(1)],
                         [900_000_000, 1_200_000_000, 800_000_000])
        self.assertEqual([r.number for r in alice.day_runs(1)], [1, 2, 3])
        self.assertEqual(alice.day_total(1), 2_900_000_000)
        self.assertEqual(alice.total, 3_900_000_000)
        self.assertTrue(alice.runs[2].final_hit)

    def test_days_are_one_based(self):
        self.assertEqual(days(parse(DATA)), [1, 2])

    def test_accepts_envelope_data_and_fetch_output(self):
        rows = DATA["data"]
        self.assertEqual(len(parse(rows)), 3)
        self.assertEqual(len(parse(DATA)), 3)
        fetched = {"GetUnionRaidData": DATA, "GetUnionRaidLevelInfo": {}}
        self.assertEqual(len(parse(fetched)), 3)

    def test_boss_name_language_and_fallback(self):
        self.assertEqual(parse(DATA, "ja")[0].runs[0].boss_name, "ボス1")
        self.assertEqual(parse(DATA, "de")[0].runs[0].boss_name, "Boss 1")

    def test_bad_input(self):
        with self.assertRaises(DataError):
            parse({"code": 0, "data": {"other": 1}})
        with self.assertRaises(DataError):
            parse([])

    def test_real_field_shapes(self):
        # element_id is a list and icon_id a name, both as strings
        (m,) = parse({"participate_data": [{
            "openid": "x", "day": 0, "boss_id": "1520040154", "level": 9,
            "element_id": ["500001"], "icon_id": "bbg004_dmtr_intercept",
            "monster_model_id": "152044", "total_damage": "1118659860",
            "squad": [{"combat": 244317, "costume_id": 0, "lv": 528, "slot": 1,
                       "tid": 328103}]}]})
        run = m.runs[0]
        self.assertEqual((run.boss_id, run.elements, run.boss_icon,
                          run.monster_model_id, run.level, run.damage),
                         (1520040154, [500001], "bbg004_dmtr_intercept",
                          152044, 9, 1_118_659_860))
        self.assertEqual(m.level, 528)

    def test_level_unknown_without_squad(self):
        (m,) = parse({"participate_data": [{"openid": "x", "day": 0}]})
        self.assertEqual(m.level, 0)

    def test_tolerates_missing_and_odd_fields(self):
        members = parse({"participate_data": [
            {"openid": "x", "day": 0, "total_damage": None},
            {"openid": "x", "day": "0", "total_damage": "12"}]})
        self.assertEqual(members[0].nickname, "Player")
        self.assertEqual([r.damage for r in members[0].runs], [0, 12])

    def test_ties_are_ordered_by_openid_not_input_order(self):
        rows = [{"openid": "o2", "nickname": "Same", "day": 0,
                 "total_damage": 10},
                {"openid": "o1", "nickname": "Same", "day": 0,
                 "total_damage": 10}]
        self.assertEqual(
            [m.openid for m in parse({"participate_data": rows})],
            ["o1", "o2"])
        self.assertEqual(
            [m.openid for m in parse({"participate_data": rows[::-1]})],
            ["o1", "o2"])


class Reports(unittest.TestCase):
    def setUp(self):
        self.members = parse(DATA)

    def test_runs_csv(self):
        lines = report.runs_csv(self.members, day=2).splitlines()
        self.assertEqual(lines[0].split(",")[:4], ["openid", "member", "day", "run"])
        self.assertEqual(len(lines), 1 + 3)  # Alice 1, Bob 2

    def test_summary_csv_has_day_and_member_totals(self):
        rows = [l.split(",") for l in report.summary_csv(self.members).splitlines()]
        self.assertEqual(rows[0], ["openid", "member", "day", "run1", "run2",
                                   "run3", "day_total", "member_total", "level"])
        alice_day1 = next(r for r in rows if r[1] == "Alice" and r[2] == "1")
        self.assertEqual(alice_day1[3:], ["900000000", "1200000000", "800000000",
                                          "2900000000", "3900000000", "528"])

    def test_table_mentions_everyone_and_totals(self):
        text = report.table(self.members)
        for expected in ("Day 1", "Day 2", "Season total", "Alice",
                         "3,900,000,000", "Lv", "528"):
            self.assertIn(expected, text)

    def test_day_table_is_sorted_by_that_days_damage(self):
        day1 = report.table(self.members, day=1)
        self.assertLess(day1.index("Carol"), day1.index("Alice"))
        self.assertLess(day1.index("Alice"), day1.index("Bob"))

    def test_day_ties_are_ordered_by_nickname_then_openid(self):
        members = [
            Member("b", "Same", [Run(1, 1, 1, 1, 1, "B", 1, 5, False),
                                 Run(1, 2, 1, 1, 1, "B", 1, 5, False)]),
            Member("a", "Same", [Run(1, 1, 1, 1, 1, "B", 1, 10, False)]),
        ]
        captured = []
        original = report._grid

        def grid(title, header, rows, left=(0,)):
            captured.extend(rows)
            return original(title, header, rows, left)

        with mock.patch.object(report, "_grid", grid):
            report.table(members, day=1)
        self.assertEqual([row[1] for row in captured], ["10", "5"])

    def test_table_single_day(self):
        text = report.table(self.members, day=2)
        self.assertNotIn("Day 1", text)
        self.assertNotIn("Carol", text)

    def test_runs_csv_has_squad_and_boss_model(self):
        rows = list(__import__("csv").DictReader(
            io.StringIO(report.runs_csv(self.members))))
        first = next(r for r in rows if r["member"] == "Alice")
        self.assertEqual(first["monster_model_id"], "152041")
        self.assertEqual(first["elements"], "500001")
        self.assertEqual(first["boss_icon"], "bbg001_boss_intercept")
        self.assertEqual(json.loads(first["squad"])[0]["lv"], 528)

    def test_json_has_squad_and_icon(self):
        alice = json.loads(report.as_json(self.members))[0]
        self.assertEqual(alice["level"], 528)
        run = alice["days"]["1"]["runs"][0]
        self.assertEqual(run["squad"][0]["tid"], 301001)
        self.assertEqual((run["elements"], run["boss_icon"]),
                         ([500001], "bbg001_boss_intercept"))

    def test_csv_text_columns_cannot_start_a_formula(self):
        values = ["=1+1", "+1", "-2+3", "@SUM(1,2)", "\t=1", "  =1"]
        members = parse({"participate_data": [
            {"openid": name, "nickname": name, "day": 0,
             "total_damage": 1, "name_localvalues": {"en": name},
             "icon_id": name} for name in values]})
        runs = list(csv.reader(io.StringIO(report.runs_csv(members))))
        for row in runs[1:]:
            for column in (0, 1, 4, 10):
                self.assertTrue(row[column].startswith("'"), row)
            self.assertFalse(row[7].startswith("'"))
        summary = list(csv.reader(io.StringIO(
            report.summary_csv(members))))
        for row in summary[1:]:
            for column in (0, 1):
                self.assertTrue(row[column].startswith("'"), row)

    def test_the_text_table_drops_terminal_escapes(self):
        members = parse({"participate_data": [{
            "openid": "x", "nickname": "Bad\x1b[31m\nName", "day": 0,
            "total_damage": 1}]})
        text = report.table(members)
        self.assertNotIn("\x1b", text)
        self.assertIn("Bad", text)

    def test_json(self):
        data = json.loads(report.as_json(self.members))
        self.assertEqual(data[0]["member"], "Alice")
        self.assertEqual(data[0]["days"]["1"]["total"], 2_900_000_000)

    def test_json_always_has_the_union_wide_rank(self):
        bob = json.loads(report.as_json(parse(DATA), only={"o2"}))[0]
        self.assertEqual(bob["member"], "Bob")
        self.assertEqual(bob["rank"], 3)

    def test_day_zero_is_a_day_not_the_whole_season(self):
        text = report.table(self.members, day=0)
        self.assertNotIn("Day 1", text)
        self.assertNotIn("Day 2", text)
        self.assertNotIn("Season total", text)

    def test_a_single_day_has_no_comparison_fields(self):
        previous = parse(DATA)
        csv_text = report.summary_csv(
            self.members, day=2, previous=previous, previous_name="old")
        self.assertEqual(csv_text.splitlines()[0].split(",")[-1], "level")
        data = json.loads(report.as_json(
            self.members, day=2, previous=previous, previous_name="old"))
        self.assertNotIn("rank", data[0])
        self.assertNotIn("compared_with", data[0])
        self.assertNotIn("previous", data[0])


class Sheets(unittest.TestCase):
    def test_negative_deltas_truncate_towards_zero(self):
        members = []
        for name, delta in (("Zero", 0), ("Half", 500_000),
                            ("Minus", -1), ("MinusHalf", -500_000),
                            ("Drop", -2_900_500_000),
                            ("Gain", 2_900_500_000)):
            members.append({
                "openid": name, "member": name, "rank": 1, "prev_rank": 1,
                "total": 5_000_000, "prev_total": 5_000_000,
                "delta": delta, "level": 0, "level_change": None})
        data = {"from": "old", "to": "new", "members": members}
        rows = {row[0][1]: (row[0][4], row[1][4])
                for row in sheet.compare(data).rows}
        self.assertEqual(rows["Zero"], ("0", None))
        self.assertEqual(rows["Half"], ("0", None))
        self.assertEqual(rows["Minus"], ("0", None))
        self.assertEqual(rows["MinusHalf"], ("0", None))
        self.assertEqual(rows["Drop"], ("-2900", "red"))
        self.assertEqual(rows["Gain"], ("+2900", "green"))

    def test_four_runs_do_not_beat_a_full_three_run_member(self):
        def entry(total, runs):
            return {"total": total, "runs": [
                {"run": i + 1, "damage": 1, "final_hit": False}
                for i in range(runs)]}
        data = {"season": "S1", "ingested_at": "t", "members": [
            {"openid": "a", "member": "Dup4",
             "days": {"1": entry(40, 4)}},
            {"openid": "b", "member": "Top3",
             "days": {"1": entry(3_000_000_000, 3)}}]}
        rows = sheet.day(data, 1).rows
        self.assertEqual(rows[0][0][0], 1)
        self.assertEqual(rows[0][0][1], "Top3")
        self.assertNotEqual(rows[0][1][2], "red")
        self.assertEqual(rows[1][0][1], "Dup4")

    def test_day_ranks_share_on_equal_damage(self):
        def entry():
            return {"total": 10, "runs": [
                {"run": 1, "damage": 10, "final_hit": False}]}
        members = [{"openid": "a", "member": "A", "days": {"1": entry()}},
                   {"openid": "b", "member": "B", "days": {"1": entry()}},
                   {"openid": "c", "member": "C", "days": {
                       "1": {"total": 5, "runs": [
                           {"run": 1, "damage": 5, "final_hit": False}]}}}]
        self.assertEqual(sheet.ranks(members, 1),
                         {"a": 1, "b": 1, "c": 3})


class Cli(unittest.TestCase):
    def run_cli(self, *argv):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            cli.main(list(argv))
        return out.getvalue()

    def test_report_command(self):
        text = self.run_cli("report", str(FIXTURE), "--format", "runs-csv",
                            "--member", "alice")
        self.assertEqual(len(text.splitlines()), 1 + 4)

    def test_report_reads_fetch_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "raid.json"
            path.write_text(json.dumps({"GetUnionRaidData": DATA,
                                        "GetUnionRaidLevelInfo": {}}))
            self.assertIn("Alice", self.run_cli("report", str(path)))

    def test_error_is_reported_not_raised(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "x.json"
            path.write_text("{}")
            with self.assertRaises(SystemExit) as ctx:
                self.run_cli("report", str(path))
            self.assertIn("participate_data", str(ctx.exception))


class Api(unittest.TestCase):
    COOKIES = "# Netscape HTTP Cookie File\n"

    def client(self, responses):
        with tempfile.NamedTemporaryFile("w", delete=False) as stream:
            stream.write(self.COOKIES)
        self.addCleanup(Path(stream.name).unlink)
        client = api.Client(stream.name)
        calls = []

        def fake_open(request, timeout=None):
            calls.append((request.full_url, json.loads(request.data)))
            return io.BytesIO(json.dumps(responses.pop(0)).encode())

        client.opener = mock.Mock(open=fake_open)
        return client, calls

    def test_short_openid(self):
        self.assertEqual(api.short_openid("29080-18377088987798847343"),
                         "18377088987798847343")

    def test_current_season_requests(self):
        client, calls = self.client([{"code": 0, "data": {}}] * 3)
        result = client.current_season("g1", "84", "29080-123")
        self.assertEqual(calls[0], (f"{api.API}/GetUnionRaidData",
                                    {"guild_id": "g1", "nikke_area_id": 84,
                                     "intl_open_id": "123"}))
        self.assertTrue(calls[1][0].endswith("/GetUnionRaidLevelInfo"))
        # the union's members, asked as the website's union page does
        self.assertEqual(calls[2], (f"{api.API}/GetGuildMembers",
                                    {"guild_id": "g1", "nikke_area_id": "84"}))
        self.assertIn("GetGuildMembers", result)

    def test_the_season_is_read_without_the_member_list(self):
        client, _ = self.client([{"code": 0, "data": {}}] * 2
                                + [{"code": 5, "msg": "nope"}])
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            result = client.current_season("g1", "84")
        self.assertEqual(sorted(result), ["GetUnionRaidData",
                                          "GetUnionRaidLevelInfo"])
        self.assertIn("member list", err.getvalue())

    def test_past_season_requests(self):
        client, calls = self.client([{"code": 0, "data": {}}] * 2)
        client.past_season("g1", "84", 7)
        self.assertEqual(calls[0][1], {"area_id": 84, "guild_id": "g1",
                                       "season_id": "7"})
        self.assertTrue(calls[0][0].endswith("/GetUnionRaidDataOfGuildSeason"))

    def test_login_error_is_explained(self):
        client, _ = self.client([{"code": 300001, "msg": "game not login"}])
        with self.assertRaisesRegex(api.ApiError, "not logged in"):
            client.call("GetUnionRaidData", {})

    def test_other_api_error(self):
        client, _ = self.client([{"code": 5, "msg": "nope"}])
        with self.assertRaisesRegex(api.ApiError, "5: nope"):
            client.call("GetUnionRaidData", {})


if __name__ == "__main__":
    unittest.main()
