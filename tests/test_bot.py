# SPDX-License-Identifier: AGPL-3.0-or-later

"""The Discord bot's embeds; needs discord.py, skipped without it."""

import asyncio
import contextlib
import io
import json
import os
from pathlib import Path
import re
import sys
import urllib.parse
import unittest
from unittest import mock

from blablalink_union_raid import compare, report, sheet
from blablalink_union_raid.cli import load
from blablalink_union_raid.model import parse
from blablalink_union_raid import server
from blablalink_union_raid.server import brief

sys.path.insert(0, str(Path(__file__).parent.parent / "bot"))
try:
    import aiohttp
    import embeds
    import bot
except ImportError:
    embeds = None
    bot = None

FIXTURES = Path(__file__).parent / "fixtures"


def wrapped(members, previous=None):
    return {"season": "2026-10", "ingested_at": "2026-11-09 20:17:35",
            "compared_with": "2026-09" if previous else None,
            "members": json.loads(report.as_json(
                members, None, previous, "2026-09" if previous else "")),
            "previous_members": brief(previous or [])}


def raiders(count):
    """Report JSON with `count` members, one run on day 1 each."""
    def one(i):
        run = {"run": 1, "damage": 100 * i, "final_hit": False, "boss": "B",
               "elements": [], "boss_icon": "", "squad": []}
        return {"openid": str(i), "member": f"m{i}",
                "days": {"1": {"total": 100 * i, "runs": [run]}}}
    return {"season": "S1", "ingested_at": "t", "compared_with": None,
            "members": [one(i) for i in range(1, count + 1)],
            "previous_members": []}


@unittest.skipUnless(embeds, "discord.py is not installed")
class EmbedTest(unittest.TestCase):
    def setUp(self):
        self.old = parse(load(FIXTURES / "season.json"))
        self.new = parse(load(FIXTURES / "season2.json"))

    def text(self, built):
        return "\n".join(e.description or "" for e in built)

    def test_short(self):
        self.assertEqual(embeds.short(5_500_000_000), "5.50B")
        self.assertEqual(embeds.short(950_000_000), "950.0M")
        self.assertEqual(embeds.short(1234), "1K")

    def plain(self, built):
        return re.sub("\x1b\\[[0-9;]*m", "", self.text(built))

    def test_season_is_the_last_day_against_last_seasons_same_day(self):
        built = embeds.season(wrapped(self.new, self.old))
        text = self.plain(built)
        self.assertIn("day 2", built[0].title)
        # Alice never played day 2
        self.assertRegex(text, r"-\s+Alice\s+0/1\s+0\s+-\s+No runs")
        self.assertIn("2 members · 1 without runs", text)
        # day 2: Bob 2500, Dave 500. Last season's day 2: Alice 1000,
        # Bob 2100 -> Bob was 1st and stays, Dave is new.
        self.assertRegex(text, r"1\s+Bob\s+1/1\s+2500\s+-")
        self.assertRegex(text, r"2\s+Dave\s+1/1\s+500\s+New!")
        self.assertIn("2026-09 day 2", built[-1].footer.text)

    def test_season_moves_against_last_seasons_day(self):
        def day2(openid, name, damage):
            run = {"run": 1, "damage": damage, "final_hit": False,
                   "boss": "B", "elements": [], "boss_icon": "", "squad": []}
            return {"openid": openid, "member": name,
                    "days": {"2": {"total": damage, "runs": [run]}}}
        data = {"season": "S2", "ingested_at": "t", "compared_with": "S1",
                "members": [day2("b", "Bea", 900), day2("a", "Abe", 800),
                            day2("c", "Cy", 700)],
                "previous_members": [day2("a", "Abe", 900),
                                     day2("b", "Bea", 800)]}
        text = self.plain(embeds.season(data))
        self.assertRegex(text, r"1\s+Bea\s.*↑1")
        self.assertRegex(text, r"2\s+Abe\s.*↓1")
        self.assertRegex(text, r"3\s+Cy\s.*New!")

    def test_season_without_a_last_season_has_no_changes(self):
        text = self.plain(embeds.season(wrapped(self.old)))
        self.assertNotIn("↑", text)
        self.assertNotIn("↓", text)
        self.assertNotIn("New!", text)

    def test_the_intro_is_on_its_own_line_before_the_table(self):
        compared = json.loads(compare.as_json(
            compare.compare(self.old, self.new), "2026-09", "2026-10"))
        for built in (embeds.season(wrapped(self.new, self.old)),
                      embeds.day(wrapped(self.new, self.old), 2),
                      embeds.compare(compared)):
            lines = built[0].description.splitlines()
            self.assertTrue(lines[0])
            self.assertEqual(lines[1], "```ansi")

    def test_day_ranks_like_the_leaders_sheet(self):
        def entry(total, runs, kills=0):
            return {"total": total, "runs": [
                {"run": i, "boss": "B", "damage": total // runs,
                 "final_hit": i <= kills, "elements": [], "boss_icon": "",
                 "squad": []} for i in range(1, runs + 1)]}
        members = [
            # a is first on day 1, second on day 2; d has missed an attempt
            {"openid": "a", "member": "Ann", "days": {
                "1": entry(300_000_000, 3), "2": entry(200_000_000, 3, 2)}},
            {"openid": "b", "member": "Bo", "days": {
                "1": entry(200_000_000, 3), "2": entry(250_000_000, 3)}},
            {"openid": "d", "member": "Di", "days": {
                "1": entry(100_000_000, 3), "2": entry(900_000_000, 2)}},
            {"openid": "n", "member": "Neo", "days": {
                "2": entry(50_000_000, 3)}},
        ]
        data = {"season": "S", "ingested_at": "t", "compared_with": None,
                "members": members}
        rows = self.plain(embeds.day(data, 2)).splitlines()
        body = [r.split() for r in rows if r.split()[:1] and
                r.split()[0].isdigit()]
        # Di made 2 of 3 attempts: last despite the most damage
        self.assertEqual([r[1] for r in body], ["Bo", "Ann", "Neo", "Di"])
        self.assertEqual(body[0][4], "↑1")      # Bo was 2nd on day 1
        self.assertEqual(body[1][4], "↓1")
        self.assertEqual(body[2][4], "New!")
        self.assertIn("Finisher x2", " ".join(body[1]))
        self.assertEqual(body[3][2], "2/3")  # Di made 2 of 3 attempts
        self.assertEqual(body[0][2], "3/3")
        self.assertIn("\x1b[0;31m2/3", self.text(embeds.day(data, 2)))
        first = self.plain(embeds.day(data, 1))
        self.assertNotIn("↑", first)  # nothing to compare with

    def test_day_not_found(self):
        with self.assertRaises(embeds.Empty):
            embeds.day(wrapped(self.new, self.old), 99)

    def test_member_card(self):
        built = embeds.member(wrapped(
            [m for m in self.new if m.nickname == "Bob"], self.old))
        text = self.plain(built)
        self.assertEqual(built[0].title, "Bob · 2026\\-10")
        self.assertRegex(text, r"1\s+Bob\s+2\s+5500\s+↑2")
        self.assertIn("Boss 1", text)
        self.assertIn("Lv 522", text)
        self.assertEqual(text.count("```") % 2, 0)
        self.assertNotIn("``````", text)

    def test_member_shows_each_run_s_team(self):
        names = {301001: "Liter", 302001: "Crown", 303001: "Naga",
                 304001: "Red Hood"}
        built = embeds.member(wrapped(
            [m for m in self.new if m.nickname == "Bob"], self.old),
            names=names)
        lines = self.plain(built).splitlines()
        first = next(i for i, line in enumerate(lines) if "Boss 1" in line)
        self.assertEqual(lines[first + 1:first + 3],
                         ["  Liter, Crown, Naga, Red Hood,", "  #305001"])
        self.assertTrue(lines[first].startswith("  1    1  Boss 1"))

    def test_teams_break_between_names_and_fit_a_phone(self):
        names = {1: "Brid: Silent Track", 2: "Liter", 3: "Marian: Queen",
                 4: "Scarlet: Goddeath", 5: "Mihara: Bonding Chain"}
        squad = [{"slot": i, "tid": i} for i in range(1, 6)]
        self.assertEqual(embeds.team_lines(squad, names), [
            "  Brid: Silent Track, Liter,",
            "  Marian: Queen, Scarlet: Goddeath,",
            "  Mihara: Bonding Chain"])
        self.assertEqual(embeds.team_lines([], names), [])
        long = embeds.team_lines([{"slot": 1, "tid": 1}], {1: "x" * 80})
        self.assertEqual(len(long), 1)
        self.assertLessEqual(len(long[0]), embeds.TEAM_WIDTH)

    def test_runs_are_bold_and_a_finishing_run_says_so(self):
        block = embeds.runs_block(
            [[2, 1, "Boss", 10, ""], [2, 2, "Boss", 5, embeds.FINISHER]],
            [["  A, B"], []])
        lines = block.splitlines()
        self.assertEqual(lines[1], "Day  Run  Boss  Dmg (M)")
        self.assertEqual(lines[2], "\x1b[1m  2    1  Boss       10\x1b[0m")
        self.assertEqual(lines[3], "  A, B")
        self.assertEqual(lines[4], "\x1b[1m  2    2  Boss        5  "
                                   "\x1b[1;34mFin\x1b[0m")

    def test_member_shows_the_history_like_me(self):
        past = {"seasons": [
            {"name": "2026-09", "ingested_at": "t", "members": brief(self.old)},
            {"name": "2026-10", "ingested_at": "t",
             "members": brief(self.new)}]}
        bob = [m for m in self.new if m.nickname == "Bob"]
        text = self.plain(embeds.member(wrapped(bob, self.old), past))
        mine = self.plain(embeds.history(past, "Bob"))
        self.assertIn("**History** (each season's final day) · **2 seasons** · best rank 1", text)
        for line in mine.split("```ansi\n", 1)[1].splitlines()[:3]:
            self.assertIn(line, text)

    def test_history_follows_a_renamed_member_by_openid(self):
        old = {"seasons": [{"name": "S1", "ingested_at": "t", "members": [
            {"openid": "o2", "member": "OldBob", "days": {"1": {
                "total": 5, "runs": [{"run": 1, "damage": 5,
                                      "final_hit": False}]}}}]}]}
        bob = [m for m in self.new if m.nickname == "Bob"]
        text = self.plain(embeds.member(wrapped(bob), old))
        self.assertIn("**1 seasons**", text)
        self.assertRegex(text, r"S1\s+1\s+1/1")

    def history_of(self, me, *seasons):
        """The history rows /raid member shows for `me`; each season is a
        list of (openid, nickname, damage on the season's last day 1)."""
        past = {"seasons": [{"name": f"S{n}", "ingested_at": "t",
                             "members": [
                                 {"openid": o, "member": name, "days": {"1": {
                                     "total": d, "runs": [{
                                         "run": 1, "damage": d,
                                         "final_hit": False}]}}}
                                 for o, name, d in season]}
                            for n, season in enumerate(seasons, 1)]}
        return embeds.season_results(past, embeds.owner(me))

    def test_history_prefers_the_member_s_own_openid(self):
        # two members called Alice: each keeps their own results
        me = {"openid": "29080-2", "member": "Alice"}
        got = self.history_of(me, [("29080-1", "Alice", 9),
                                   ("29080-2", "Alice", 5)])
        self.assertEqual([(r["rank"], r["damage"]) for r in got], [(2, 5)])

    def test_history_does_not_take_a_renamed_member_s_old_name(self):
        # Bob was called Alice; the Alice now is someone else
        me = {"openid": "29080-1", "member": "Alice"}
        got = self.history_of(me, [("29080-2", "Alice", 9),
                                   ("29080-1", "Bob", 5)])
        self.assertEqual([r["damage"] for r in got], [5])

    def test_history_joins_member_list_and_played_seasons(self):
        me = {"openid": "29080-90001", "member": "Zed"}
        past = {"seasons": [
            {"name": "S1", "ingested_at": "t", "members": [
                {"openid": "o1", "member": "Amy", "days": {"1": {
                    "total": 1, "runs": [{"run": 1, "damage": 1,
                                          "final_hit": False}]}}},
                {"openid": "90001", "member": "Zedd", "days": {}}]}]}
        got = embeds.season_results(past, embeds.owner(me))
        self.assertEqual([r["remark"] for r in got], [("No runs", "red")])

    def test_history_falls_back_to_a_unique_nickname(self):
        me = {"openid": "~zed", "member": "Zed"}
        got = self.history_of(me, [("29080-3", "Zed", 4)])
        self.assertEqual([r["damage"] for r in got], [4])
        got = self.history_of(me, [("29080-3", "Zed", 4),
                                   ("29080-4", "zed", 3)])
        self.assertEqual(got, [])

    def test_a_long_history_and_many_runs_stay_within_limits(self):
        # three members whose six runs, teams and 40 seasons don't all fit
        runs = [{"run": j % 3 + 1, "boss": "Gravedigger", "damage": 10**10,
                 "final_hit": False,
                 "squad": [{"slot": k, "tid": k} for k in range(1, 6)]}
                for j in range(6)]
        members = [{"openid": str(i), "member": f"Member{i}", "rank": i + 1,
                    "total": 6 * 10**10, "level": 500, "previous": {},
                    "days": {"1": {"total": 3 * 10**10, "runs": runs[:3]},
                             "2": {"total": 3 * 10**10, "runs": runs[3:]}}}
                   for i in range(3)]
        data = {"season": "S47", "ingested_at": "2026-12-05 12:00:00",
                "compared_with": None, "members": members}
        past = {"seasons": [{"name": f"S{n}", "ingested_at": "t",
                             "members": [{**m, "days": {"1": {
                                 "total": 10**10, "runs": runs[:1]}}}
                                 for m in members]}
                            for n in range(40)]}
        names = {k: "Snow White: Innocent" for k in range(1, 6)}
        built = embeds.member(data, past, names)
        self.assertEqual(len(built), 3)
        self.assertLessEqual(sum(len(e) for e in built), 6000)
        self.assertTrue(all(len(e.description) <= 4096 for e in built))
        text = self.plain(built)
        self.assertEqual(text.count("```") % 2, 0)
        self.assertIn("more seasons", text)

    def test_member_card_without_runs(self):
        data = wrapped([], self.old)
        data["members"] = [{"openid": "~carol", "member": "Carol", "total": 0,
                            "level": 0, "days": {}, "rank": None,
                            "remark": "On holiday"}]
        data["last_day"] = 2
        text = self.plain(embeds.member(data))
        self.assertRegex(text, r"-\s+Carol\s+0\s+0\s+-\s+On holiday")
        self.assertNotIn("New!", text)
        # the leader's own remark is for day 2, as on the sheet
        data["last_day"] = 1
        text = self.plain(embeds.member(data))
        self.assertRegex(text, r"-\s+Carol\s+0\s+0\s+-\s+No runs")
        del data["members"][0]["remark"]
        data["last_day"] = 2
        text = self.plain(embeds.member(data))
        self.assertRegex(text, r"-\s+Carol\s+0\s+0\s+-\s+No runs")

    def test_member_shows_at_most_three(self):
        data = wrapped(self.new)
        data["members"] = data["members"] * 2
        built = embeds.member(data)
        self.assertEqual(len(built), 3)
        self.assertIn("6 match", built[-1].footer.text)

    def test_the_member_footer_counts_the_embeds_actually_shown(self):
        members = []
        for i in range(4):
            runs = [{"run": j + 1, "boss": "b" * 200, "damage": 10**6,
                     "final_hit": True} for j in range(30)]
            members.append({
                "openid": str(i), "member": "n" * 300, "rank": i + 1,
                "total": 30 * 10**6, "level": 500, "previous": {},
                "days": {"1": {"total": 30 * 10**6, "runs": runs}}})
        data = {"season": "S" * 300, "ingested_at": "t",
                "compared_with": None, "members": members}
        with mock.patch.object(embeds, "TOTAL_LIMIT", 3000):
            built = embeds.member(data)
        self.assertEqual(len(built), 2)
        self.assertIn("showing 2", built[-1].footer.text)

    def test_compare_lists_leavers(self):
        data = json.loads(compare.as_json(
            compare.compare(self.old, self.new), "2026-09", "2026-10"))
        built = embeds.compare(data)
        text = self.plain(built)
        self.assertIn("Carol \\(was \\#2\\)", built[-1].fields[0].value)
        self.assertRegex(text, r"1\s+Bob\s+5500\s+↑2\s+\+2900")
        self.assertRegex(text, r"Dave\s.*New!")
        self.assertRegex(text, r"Alice\s.*↓2\s+-2900")

    def hostile(self, data):
        bad = "\x1b[1;41mRed\x9b31m\n\u202eFake```"
        for member in data["members"]:
            member["member"] = bad
            for entry in member["days"].values():
                for run in entry["runs"]:
                    run["boss"] = bad
        data["season"] = bad
        return data, bad

    def test_hostile_names_cannot_escape_the_tables(self):
        data, bad = self.hostile(wrapped(self.new, self.old))
        built = []
        for result in (embeds.day(data, 2), embeds.season(data),
                       embeds.member(data)):
            built.extend(result)
        history = {"seasons": [{"name": bad, "ingested_at": "t",
                                "members": brief(self.new)}]}
        built.extend(embeds.history(history, "Bob"))
        text = "\n".join(
            (e.title or "") + "\n" + (e.description or "") + "\n"
            + ((e.footer.text or "") if e.footer else "")
            for e in built)
        self.assertNotIn("\x1b[1;41m", text)
        self.assertNotIn("\x9b", text)
        self.assertNotIn("\u202e", text)
        self.assertNotIn("Red\n", text)
        self.assertIsNone(re.search(
            r"[\x00-\x09\x0b-\x1a\x1c-\x1f\x7f-\x9f"
            r"\u202a-\u202e\u2066-\u2069]", text))
        self.assertTrue(all((e.description or "").count("```") % 2 == 0
                            for e in built))

    def test_footers_use_cleaned_text_without_markdown_escapes(self):
        data = wrapped(self.new, self.old)
        data["compared_with"] = "S_45(wide)"
        data["ingested_at"] = "a_b(c)"
        season = embeds.season(data)
        self.assertIn("S_45(wide)", season[-1].footer.text)
        self.assertNotIn("\\", season[-1].footer.text)
        picture = bot.picture(sheet.season(data))
        self.assertNotIn("\\", picture.footer.text)
        member = embeds.member({
            "season": "S1", "ingested_at": "a_b(c)", "compared_with": None,
            "members": data["members"][:1]})
        self.assertIn("Updated a_b(c)", member[-1].footer.text)
        self.assertNotIn("\\", member[-1].footer.text)

    def test_embed_text_escapes_every_markdown_character(self):
        source = "\\*_~`|[]()<>#-"
        self.assertEqual(embeds.embed_text(source),
                         "".join("\\" + ch for ch in source))
        self.assertEqual(
            embeds.embed_text("[**FAKE** ||sp|| ```code```](https://x)"),
            "\\[\\*\\*FAKE\\*\\* \\|\\|sp\\|\\| \\`\\`\\`code\\`\\`\\`\\]"
            "\\(https://x\\)")

    def test_cutting_an_escape_does_not_leave_a_lone_backslash(self):
        self.assertEqual(embeds.embed_text("aaaaa\\", 6), "aaaaa")

    def test_leaver_names_cannot_post_links(self):
        data = json.loads(compare.as_json(
            compare.compare(self.old, self.new), "2026-09", "2026-10"))
        gone = "[Click](https://example.invalid)\n# Big"
        for member in data["members"]:
            if member["rank"] is None:
                member["member"] = gone
        built = embeds.compare(data)
        value = built[-1].fields[0].value
        self.assertNotIn("[Click](", value)
        self.assertNotIn("\n", value)
        self.assertIn("\\[Click\\]", value)
        picture = bot.picture(sheet.compare(data))
        self.assertNotIn("[Click](", picture.fields[0].value)

    def test_embed_titles_are_escaped_and_bounded(self):
        data = wrapped(self.new, self.old)
        data["members"] = [dict(data["members"][0],
                                member="[Click](x)\n# " + "n" * 300)]
        built = embeds.member(data)
        self.assertLessEqual(len(built[0].title), 256)
        self.assertNotIn("[Click](", built[0].title)
        self.assertNotIn("\n", built[0].title)

    def test_compare_stays_within_the_message_budget(self):
        data = {"from": "a" * 64, "to": "b" * 64, "members": []}
        for i in range(129):
            data["members"].append({
                "openid": str(i), "member": "m" * 64, "rank": i + 1,
                "prev_rank": i + 1, "move": 0, "status": "same",
                "total": 10**9, "prev_total": 10**9, "delta": 0,
                "level": 500, "prev_level": 500, "level_change": 0})
        for i in range(59):
            data["members"].append({
                "openid": f"g{i}", "member": "g" * 64, "rank": None,
                "prev_rank": i + 1, "move": None, "status": "absent",
                "total": 0, "prev_total": 10**9, "delta": -10**9,
                "level": None, "prev_level": 500, "level_change": None})
        built = embeds.compare(data)
        self.assertLessEqual(sum(len(e) for e in built), 6000)
        self.assertTrue(all(len(e.description) <= 4096 for e in built))
        self.assertLessEqual(len(built[-1].fields[0].value), 1024)

    def test_member_stays_within_the_message_budget(self):
        members = []
        for i in range(3):
            runs = [{"run": j + 1, "boss": "b" * 200, "damage": 10**6,
                     "final_hit": True} for j in range(30)]
            members.append({
                "openid": str(i), "member": "n" * 300, "rank": i + 1,
                "total": 30 * 10**6, "level": 500, "previous": {},
                "days": {"1": {"total": 30 * 10**6, "runs": runs}}})
        data = {"season": "S" * 300, "ingested_at": "t",
                "compared_with": None, "members": members}
        built = embeds.member(data)
        self.assertLessEqual(sum(len(e) for e in built), 6000)
        self.assertTrue(all(len(e.title) <= 256 for e in built))
        self.assertTrue(all(len(e.description) <= 4096 for e in built))

    def test_a_tight_budget_still_counts_every_dropped_row(self):
        rows = [([f"row{i:03d}" + "x" * 75], [None]) for i in range(52)]
        built = embeds.grid("t" * 300, "Intro\n", ["A"], {0}, rows,
                            "f" * 650, reserve=1043)
        text = "\n".join(e.description or "" for e in built)
        shown = len(re.findall(r"row\d{3}", text))
        hidden = sum(int(n) for n in re.findall(r"…and (\d+) more", text))
        self.assertEqual(shown + hidden, 52)
        self.assertTrue(all(len(e.description) <= 4096 for e in built))
        self.assertLessEqual(sum(len(e) for e in built), 6000)

    def test_a_header_is_cleaned_like_its_cells(self):
        head, _ = embeds.table_lines(["a`b"], {0}, [])
        self.assertEqual(head, "a'b")

    def test_long_rankings_stay_within_discord_limits(self):
        data = wrapped(self.new)
        data["members"] = [dict(data["members"][0], member=f"m{i}" * 6,
                                openid=str(i)) for i in range(400)]
        built = embeds.season(data)
        self.assertTrue(all(len(e.description) <= 4096 for e in built))
        self.assertLessEqual(sum(len(e) for e in built), 6000)
        self.assertIn("more", built[-1].description)
        # every embed holds a complete code block
        self.assertTrue(all(e.description.count("```") % 2 == 0
                            for e in built))


@unittest.skipUnless(embeds, "discord.py is not installed")
class HistoryTest(unittest.TestCase):
    def setUp(self):
        old = parse(load(FIXTURES / "season.json"))
        new = parse(load(FIXTURES / "season2.json"))
        self.data = {"seasons": [
            {"name": "S45", "ingested_at": "t", "members": brief(old)},
            {"name": "S46", "ingested_at": "t", "members": brief(new)}]}

    def plain(self, built):
        return re.sub("\x1b\\[[0-9;]*m", "", "\n".join(
            e.description or "" for e in built))

    def test_shows_each_season_newest_first(self):
        built = embeds.history(self.data, "Bob")
        text = self.plain(built)
        self.assertIn("Bob · Union Raid history", built[0].title)
        self.assertEqual(built[0].description.splitlines()[1], "```ansi")
        table = text.split("```ansi")[1]
        self.assertLess(table.index("S46"), table.index("S45"))
        # S45 day 2: Bob 2100 was 1st; S46 day 2: Bob 2500 is 1st
        self.assertRegex(text, r"S46\s+1\s+1/1\s+2500\s+-")
        self.assertRegex(text, r"S45\s+1\s+2/2\s+2100")
        self.assertIn("2 seasons", text)

    def test_name_is_matched_ignoring_case_and_spaces(self):
        self.assertIn("S46", self.plain(embeds.history(self.data, "  bOb ")))

    def test_tied_members_share_the_season_sheet_rank(self):
        def member(openid, name, damage):
            run = {"run": 1, "damage": damage, "final_hit": False,
                   "boss": "B", "elements": [], "boss_icon": "", "squad": []}
            return {"openid": openid, "member": name,
                    "days": {"1": {"total": damage, "runs": [run]}}}
        data = {"seasons": [{"name": "S47", "ingested_at": "t", "members": [
            member("a", "Alpha", 10**9), member("b", "Beta", 10**9),
            member("c", "Gamma", 5 * 10**8)]}]}
        text = self.plain(embeds.history(data, "Beta"))
        self.assertRegex(text, r"S47\s+1\s+1/1\s+1000\s+-")
        self.assertIn("best rank 1", text)

    def test_member_new_this_season_has_no_change(self):
        text = self.plain(embeds.history(self.data, "Dave"))
        self.assertNotIn("S45", text)
        self.assertRegex(text, r"S46\s+2\s+1/1\s+500\s+-")

    def test_member_who_missed_the_final_day(self):
        text = self.plain(embeds.history(self.data, "Alice"))
        self.assertRegex(text, r"S46\s+-\s+0/1\s+0\s+-\s+No runs")

    def test_day_2_shows_the_leader_s_remark(self):
        # S46 day 2: Bob made one run, so did not finish his attempts
        self.assertNotIn("Did not finish",
                         self.plain(embeds.history(self.data, "Bob")))
        self.data["remarks"] = True
        self.assertRegex(self.plain(embeds.history(self.data, "Bob")),
                         r"S46\s+1\s+1/1\s+2500\s+-\s+Did not finish attempt")

    def test_history_shows_the_leader_s_own_remark(self):
        bob = {m["member"]: m for m in self.data["seasons"][1]["members"]}
        bob["Bob"]["remark"] = "Disconnected"
        self.assertRegex(self.plain(embeds.history(self.data, "Bob")),
                         r"S46\s+1\s+1/1\s+2500\s+-\s+Disconnected")

    def test_history_shows_an_own_remark_without_runs(self):
        members = self.data["seasons"][1]["members"]
        {m["member"]: m for m in members}["Alice"]["remark"] = "Excused"
        members.append({"openid": "~carol", "member": "Carol", "days": {},
                        "remark": "On holiday"})
        self.assertRegex(self.plain(embeds.history(self.data, "Alice")),
                         r"S46\s+-\s+0/1\s+0\s+-\s+Excused")
        self.assertRegex(self.plain(embeds.history(self.data, "carol")),
                         r"S46\s+-\s+0/1\s+0\s+-\s+On holiday")

    def test_an_own_remark_waits_for_day_2(self):
        # a season still on day 1: no remark of the leader's yet
        self.data["seasons"].append({"name": "S47", "ingested_at": "t",
                                     "members": [
            {"openid": "o1", "member": "Alice", "days": {"1": {
                "total": 1, "runs": [{"run": 1, "damage": 1,
                                      "final_hit": False}]}}},
            {"openid": "~carol", "member": "Carol", "days": {},
             "remark": "On holiday"}]})
        self.assertRegex(self.plain(embeds.history(self.data, "carol")),
                         r"S47\s+-\s+0/1\s+0\s+-\s+No runs")

    def test_unknown_name_explains_what_to_do(self):
        with self.assertRaises(embeds.Empty) as raised:
            embeds.history(self.data, "Nobody")
        self.assertIn("server nickname", str(raised.exception))

    def test_a_long_season_name_cannot_exceed_the_embed_limits(self):
        data = {"seasons": [{"name": "S" * 300, "ingested_at": "t",
                             "members": self.data["seasons"][1]["members"]}]}
        built = embeds.history(data, "Bob")
        text = "\n".join(e.description or "" for e in built)
        self.assertNotIn("S" * 300, text)
        self.assertTrue(all(len(e.description) <= 4096 for e in built))
        self.assertLessEqual(sum(len(e) for e in built), 6000)

    def test_only_the_caller_s_row_is_shown(self):
        text = self.plain(embeds.history(self.data, "Bob"))
        for other in ("Alice", "Carol", "Dave"):
            self.assertNotIn(other, text)


class FakeResponse:
    """A stand-in for an aiohttp response carrying PNG bytes."""

    def __init__(self, status=200, body=b"", content_type="image/png",
                 text=None, length=True):
        self.status = status
        self.body = body
        self.content_type = content_type
        self.text_body = text if text is not None else \
            body.decode("utf-8", errors="replace")
        # a chunked response has no Content-Length
        self.content_length = len(body) if length else None
        self.content = FakeStream(body)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def read(self):
        return self.body

    async def text(self):
        return self.text_body

    async def json(self):
        return json.loads(self.text_body)


class FakeStream:
    """A stand-in for aiohttp's StreamReader: like the real one, read(n)
    hands back only what has arrived, at most one network chunk."""

    CHUNK = 1000

    def __init__(self, body):
        self.body = body
        self.position = 0
        self.read_sizes = []

    async def read(self, size=-1):
        self.read_sizes.append(size)
        size = self.CHUNK if size < 0 else min(size, self.CHUNK)
        chunk = self.body[self.position:self.position + size]
        self.position += len(chunk)
        return chunk


class FakeSession:
    """A stand-in http_session; every request gets the same answer."""

    def __init__(self, status=200, body=b"png", content_type="image/png",
                 error=None, length=True):
        self.status = status
        self.body = body
        self.content_type = content_type
        self.error = error
        self.length = length
        self.queries = []
        self.options = []
        self.responses = []

    def get(self, path, params=None, **options):
        self.queries.append(params)
        self.options.append(options)
        if self.error:
            raise self.error
        response = FakeResponse(self.status, self.body, self.content_type,
                                length=self.length)
        self.responses.append(response)
        return response


class Unreachable:
    """A session whose every request fails: the raid server is down."""

    def get(self, path, params=None, **options):
        return self

    async def __aenter__(self):
        raise aiohttp.ClientConnectionError("unreachable")

    async def __aexit__(self, *exc):
        return False


@unittest.skipUnless(embeds, "discord.py is not installed")
class BotTest(unittest.TestCase):
    """bot.py's helpers: the link, the small embed, and show() itself."""

    def setUp(self):
        self.old = parse(load(FIXTURES / "season.json"))
        self.new = parse(load(FIXTURES / "season2.json"))

    def show(self, data, style="card", build=None, session=None, **kwargs):
        interaction = mock.Mock(
            response=mock.Mock(defer=mock.AsyncMock()),
            followup=mock.Mock(send=mock.AsyncMock()))
        with mock.patch.object(bot, "fetch",
                               mock.AsyncMock(return_value=data)), \
                mock.patch.object(bot, "STYLE", style), \
                mock.patch.object(bot, "PUBLIC",
                                  "https://raid.example.org"), \
                mock.patch.object(bot.bot, "http_session", session):
            asyncio.run(bot.show(interaction, build or embeds.season,
                                 "/report", **kwargs))
        interaction.followup.send.assert_awaited_once()
        return interaction

    def test_card_style_sends_the_link(self):
        interaction = self.show(wrapped(self.new, self.old),
                                table=sheet.season,
                                card=lambda d: {"season": d["season"]})
        self.assertEqual(interaction.followup.send.await_args.args[0],
                         "https://raid.example.org/card?season=2026-10"
                         "&v=2026-11-09+20%3A17%3A35")

    def test_a_card_without_parameters_has_no_question_mark(self):
        with mock.patch.object(bot, "PUBLIC", "https://raid.example.org"):
            self.assertEqual(
                bot.card_url({}, {"ingested_at": None}),
                "https://raid.example.org/card")

    def test_compare_needs_both_seasons_or_neither(self):
        interaction = mock.Mock(
            response=mock.Mock(defer=mock.AsyncMock(),
                               send_message=mock.AsyncMock()),
            followup=mock.Mock(send=mock.AsyncMock()))
        asyncio.run(bot.compare.callback(interaction, old="S45", new=None))
        args, kwargs = interaction.response.send_message.await_args
        self.assertIn("both", args[0])
        self.assertTrue(kwargs["ephemeral"])
        self.assertTrue(kwargs["suppress_embeds"])
        interaction.response.defer.assert_not_awaited()

    def test_a_compare_link_gets_the_cache_buster_too(self):
        data = {"from": "2026-09", "to": "2026-10",
                "ingested_at": "2026-11-09 20:17:35"}
        with mock.patch.object(bot, "PUBLIC", "https://raid.example.org"):
            link = bot.card_url({"from": "2026-09", "to": "2026-10"}, data)
        self.assertEqual(link, "https://raid.example.org/card?from=2026-09"
                                "&to=2026-10&v=2026-11-09+20%3A17%3A35")

    def test_a_remark_set_by_hand_changes_the_cache_buster(self):
        data = {"ingested_at": "2026-11-09 20:17:35 UTC", "members": [
            {"openid": "o1"}, {"openid": "o2", "remark": "x"}]}
        with mock.patch.object(bot, "PUBLIC", "https://raid.example.org"):
            first = bot.card_url({"season": "S1"}, data)
            data["members"][1]["remark"] = "y"
            second = bot.card_url({"season": "S1"}, data)
        self.assertNotEqual(first, second)
        version = urllib.parse.parse_qs(urllib.parse.urlsplit(
            first).query)["v"][0]
        # the server drops a longer one
        self.assertLessEqual(len(version), server.MAX_VERSION)

    def test_card_style_posts_no_link_for_an_empty_day(self):
        """An empty selection posts the message the text style shows."""
        interaction = self.show(
            wrapped(self.new, self.old),
            build=lambda d: embeds.day(d, 99),
            table=lambda d: sheet.day(d, 99),
            card=lambda d: {"season": d["season"], "day": 99})
        self.assertEqual(interaction.followup.send.await_args.args[0],
                         "No runs on day 99 of 2026-10.")

    def test_a_boss_link_names_the_boss_and_its_day(self):
        data = wrapped(self.new, self.old)
        interaction = self.show(
            data, build=lambda d: embeds.boss(d, "boss 1", None),
            table=lambda d: sheet.boss(d, "boss 1", None),
            card=lambda d: bot.boss_card(d, "boss 1", None))
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(
            interaction.followup.send.await_args.args[0]).query)
        self.assertEqual(query["boss"], ["Boss 1"])
        self.assertEqual(query["day"], ["2"])
        self.assertEqual(query["season"], ["2026-10"])

    def test_an_unknown_boss_posts_no_link(self):
        interaction = self.show(
            wrapped(self.new, self.old),
            build=lambda d: embeds.boss(d, "nobody", None),
            table=lambda d: sheet.boss(d, "nobody", None),
            card=lambda d: bot.boss_card(d, "nobody", None))
        self.assertTrue(interaction.followup.send.await_args.args[0]
                        .startswith("No boss named 'nobody' in 2026-10."))

    def test_boss_names_come_from_the_chosen_season(self):
        interaction = mock.Mock(namespace=mock.Mock(season="2026-09"))
        fetch = mock.AsyncMock(return_value=wrapped(self.old))
        with mock.patch.object(bot, "fetch", fetch):
            choices = asyncio.run(bot.boss_names(interaction, "boss"))
        self.assertEqual([c.value for c in choices],
                         ["Boss 1", "Boss 2", "Boss 3", "Boss 4"])
        self.assertEqual(fetch.await_args.kwargs["season"], "2026-09")
        with mock.patch.object(bot, "fetch",
                               mock.AsyncMock(side_effect=embeds.Empty("x"))):
            self.assertEqual(asyncio.run(bot.boss_names(interaction, "")), [])

    def member(self, report, past, names=None):
        interaction = mock.Mock(
            response=mock.Mock(defer=mock.AsyncMock()),
            followup=mock.Mock(send=mock.AsyncMock()))

        async def fetch(path, **params):
            answer = report if path == "/report" else past
            if isinstance(answer, Exception):
                raise answer
            return answer
        with mock.patch.object(bot, "fetch", fetch), \
                mock.patch.object(bot, "character_names",
                                  mock.AsyncMock(return_value=names or {})):
            asyncio.run(bot.member.callback(interaction, name="bob"))
        interaction.followup.send.assert_awaited_once()
        return interaction.followup.send.await_args

    def test_member_sends_runs_teams_and_history(self):
        past = {"seasons": [{"name": "2026-10", "ingested_at": "t",
                             "members": brief(self.new)}]}
        bob = [m for m in self.new if m.nickname == "Bob"]
        sent = self.member(wrapped(bob, self.old), past, {301001: "Liter"})
        text = sent.kwargs["embeds"][0].description
        self.assertIn("Liter, #302001", text)
        self.assertIn("**History**", text)

    def test_member_without_the_history_still_shows_the_runs(self):
        bob = [m for m in self.new if m.nickname == "Bob"]
        sent = self.member(wrapped(bob, self.old), embeds.Empty("down"))
        text = sent.kwargs["embeds"][0].description
        self.assertIn("Boss 1", text)
        self.assertNotIn("History", text)

    def test_member_without_a_match_fetches_nothing_more(self):
        fetched = []

        async def fetch(path, **params):
            fetched.append(path)
            return {**wrapped([]), "members": []}
        interaction = mock.Mock(
            response=mock.Mock(defer=mock.AsyncMock()),
            followup=mock.Mock(send=mock.AsyncMock()))
        names = mock.AsyncMock(return_value={})
        with mock.patch.object(bot, "fetch", fetch), \
                mock.patch.object(bot, "character_names", names):
            asyncio.run(bot.member.callback(interaction, name="nobody"))
        self.assertEqual(fetched, ["/report"])
        names.assert_not_awaited()
        self.assertEqual(interaction.followup.send.await_args.args[0],
                         "No member matches that name.")

    def test_member_reports_an_unknown_name(self):
        sent = self.member(embeds.Empty("no seasons stored yet"), {})
        self.assertEqual(sent.args[0], "no seasons stored yet")

    def test_character_names_are_fetched_without_the_read_token(self):
        files = {bot.characters.ID_MAP: [{"id": 1, "resource_id": 7}],
                 bot.characters.NAME_LIST: [
                     {"resource_id": 7, "name_localkey": {"name": "Rapi"}}]}
        calls = []

        class Session:
            def __init__(self, **options):
                calls.append(options)

            async def __aenter__(self):
                return self

            async def __aexit__(self, *exc):
                return False

            def get(self, url, **options):
                self.url = url
                return FakeResponse(
                    body=json.dumps(files[url]).encode(),
                    content_type="application/json")

        bot._names.update(names={}, until=0.0)
        with mock.patch.object(bot.aiohttp, "ClientSession", Session), \
                mock.patch.object(bot.bot, "http_session", None):
            found = asyncio.run(bot.character_names())
            again = asyncio.run(bot.character_names())   # cached
        self.assertEqual(found, {1: "Rapi"})
        self.assertEqual(again, found)
        self.assertEqual(len(calls), 1)      # one session for both files
        self.assertTrue(all("headers" not in c for c in calls))
        bot._names.update(names={}, until=0.0)

    def test_character_names_keep_working_when_the_cdn_is_down(self):
        bot._names.update(names={1: "Rapi"}, until=0.0)
        with mock.patch.object(bot, "public_json", mock.AsyncMock(
                side_effect=aiohttp.ClientConnectionError("down"))), \
                contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(asyncio.run(bot.character_names()),
                             {1: "Rapi"})
        self.assertGreater(bot._names["until"], 0)
        bot._names.update(names={}, until=0.0)

    def test_image_style_falls_back_to_text_when_unreachable(self):
        interaction = self.show(
            wrapped(self.new, self.old), style="image", table=sheet.season,
            card=lambda d: {"season": d["season"]}, session=Unreachable())
        sent = interaction.followup.send.await_args.kwargs
        self.assertTrue(sent["embeds"])       # the coloured text tables
        self.assertNotIn("file", sent)

    def test_image_style_sends_the_whole_sheet_as_one_image(self):
        session = FakeSession()
        interaction = self.show(
            raiders(32), style="image", table=sheet.season,
            card=lambda d: {"season": d["season"]}, session=session)
        self.assertEqual(len(session.queries), 1)
        self.assertNotIn("chunk", session.queries[0])
        sent = interaction.followup.send.await_args.kwargs
        self.assertEqual(sent["file"].filename, "sheet.png")
        self.assertTrue(sent["embed"].title)

    def test_both_style_sends_the_tables_and_the_image(self):
        session = FakeSession()
        interaction = self.show(
            raiders(32), style="both", table=sheet.season,
            card=lambda d: {"season": d["season"]}, session=session)
        sent = interaction.followup.send.await_args.kwargs
        self.assertTrue(sent["embeds"])
        self.assertEqual(sent["file"].filename, "sheet.png")

    def test_image_style_falls_back_when_the_response_is_not_png(self):
        interaction = self.show(
            wrapped(self.new, self.old), style="image", table=sheet.season,
            card=lambda d: {"season": d["season"]},
            session=FakeSession(content_type="text/html"))
        sent = interaction.followup.send.await_args.kwargs
        self.assertTrue(sent["embeds"])
        self.assertNotIn("file", sent)

    def test_image_style_falls_back_when_the_image_is_too_large(self):
        interaction = self.show(
            wrapped(self.new, self.old), style="image", table=sheet.season,
            card=lambda d: {"season": d["season"]},
            session=FakeSession(body=b"x" * (8 * 1024 * 1024 + 1)))
        sent = interaction.followup.send.await_args.kwargs
        self.assertTrue(sent["embeds"])
        self.assertNotIn("file", sent)

    def test_an_image_in_many_chunks_arrives_whole(self):
        # a real stream returns one chunk per read: a single read() cut
        # the sheet off at the bottom
        body = bytes(range(256)) * 40
        session = FakeSession(body=body)
        interaction = self.show(
            raiders(32), style="image", table=sheet.season,
            card=lambda d: {"season": d["season"]}, session=session)
        sent = interaction.followup.send.await_args.kwargs
        self.assertEqual(sent["file"].fp.read(), body)
        self.assertGreater(len(session.responses[0].content.read_sizes), 2)

    def test_the_image_read_is_capped(self):
        limit = 8 * 1024 * 1024
        session = FakeSession(body=b"x" * (limit + 1), length=False)
        with mock.patch.object(FakeStream, "CHUNK", 1024 * 1024):
            interaction = self.show(
                raiders(32), style="image", table=sheet.season,
                card=lambda d: {"season": d["season"]}, session=session)
        sent = interaction.followup.send.await_args.kwargs
        self.assertNotIn("file", sent)
        sizes = session.responses[0].content.read_sizes
        self.assertTrue(all(0 < size <= limit + 1 for size in sizes))
        self.assertEqual(sum(min(size, 1024 * 1024) for size in sizes),
                         limit + 1)

    def fetch_error(self, session):
        with mock.patch.object(bot.bot, "http_session", session):
            with self.assertRaises(embeds.Empty) as raised:
                asyncio.run(bot.fetch("/report"))
        return str(raised.exception)

    def test_mentions_are_disabled_on_every_message(self):
        allowed = bot.bot.allowed_mentions
        self.assertFalse(allowed.everyone or allowed.users or allowed.roles
                         or allowed.replied_user)

    def test_an_error_message_disables_mentions_and_links(self):
        allowed = bot.bot.allowed_mentions
        self.assertFalse(allowed.everyone or allowed.users or allowed.roles
                         or allowed.replied_user)
        interaction = mock.Mock(
            response=mock.Mock(defer=mock.AsyncMock()),
            followup=mock.Mock(send=mock.AsyncMock()))
        with mock.patch.object(bot.bot, "http_session", FakeSession(
                status=404,
                body=b"[Click](https://evil.invalid) @everyone")):
            asyncio.run(bot.show(interaction, embeds.season, "/report"))
        args, kwargs = interaction.followup.send.await_args
        self.assertIn("@everyone", args[0])
        self.assertNotIn("[Click](", args[0])
        self.assertIn("\\[Click\\]\\(https://evil.invalid\\)", args[0])
        self.assertTrue(kwargs["suppress_embeds"])

    def test_a_4xx_message_is_cleaned_and_cut(self):
        message = self.fetch_error(FakeSession(
            status=404, body=("@everyone\n\x1b[31m" + "x" * 400).encode()))
        self.assertNotIn("\x1b", message)
        self.assertNotIn("\n", message)
        self.assertLessEqual(len(message), 300)

    def test_reflected_4xx_text_cannot_inject_markdown_links(self):
        message = self.fetch_error(FakeSession(
            status=404,
            body=b"[Click](https://example.invalid) **bold** ||sp||"))
        self.assertNotIn("[Click](", message)
        self.assertNotIn("**bold**", message)
        self.assertNotIn("||sp||", message)
        self.assertIn("\\[Click\\]\\(https://example.invalid\\)", message)

    def test_a_5xx_body_is_not_reflected(self):
        message = self.fetch_error(
            FakeSession(status=500, body=b"secret @everyone"))
        self.assertEqual(message, bot.GENERIC)

    def test_an_empty_error_body_names_the_status(self):
        message = self.fetch_error(FakeSession(status=404, body=b""))
        self.assertEqual(message, "the raid server returned HTTP 404")

    def test_a_control_only_error_body_names_the_status(self):
        message = self.fetch_error(FakeSession(
            status=400, body="\x1b\u202e\x00".encode()))
        self.assertEqual(message, "the raid server returned HTTP 400")

    def test_a_timeout_and_bad_json_are_generic(self):
        self.assertEqual(self.fetch_error(
            FakeSession(error=asyncio.TimeoutError())), bot.GENERIC)
        self.assertEqual(self.fetch_error(
            FakeSession(status=200, body=b"<html>")), bot.GENERIC)

    def test_autocomplete_has_a_short_timeout_and_fails_empty(self):
        session = FakeSession(
            body=json.dumps([{"name": "S46"}]).encode(),
            content_type="application/json")
        with mock.patch.object(bot.bot, "http_session", session):
            choices = asyncio.run(bot.season_names(mock.Mock(), "S"))
        self.assertEqual(session.options[0]["timeout"].total, 2)
        self.assertEqual([c.value for c in choices], ["S46"])
        with mock.patch.object(
                bot.bot, "http_session",
                FakeSession(error=asyncio.TimeoutError())):
            self.assertEqual(
                asyncio.run(bot.season_names(mock.Mock(), "S")), [])
        with mock.patch.object(bot, "fetch",
                               mock.AsyncMock(side_effect=RuntimeError("boom"))):
            self.assertEqual(
                asyncio.run(bot.season_names(mock.Mock(), "S")), [])

    def test_the_tree_error_handler_answers_the_user(self):
        interaction = mock.Mock(
            response=mock.Mock(is_done=mock.Mock(return_value=True),
                               send_message=mock.AsyncMock()),
            followup=mock.Mock(send=mock.AsyncMock()))
        errors = io.StringIO()
        try:
            raise ValueError("secret")
        except ValueError as error:
            with contextlib.redirect_stderr(errors):
                asyncio.run(bot.on_error(interaction, error))
        args, kwargs = interaction.followup.send.await_args
        self.assertNotIn("secret", args[0])
        self.assertTrue(kwargs["ephemeral"])
        self.assertTrue(kwargs["suppress_embeds"])
        self.assertIn("Traceback", errors.getvalue())
        self.assertIn("ValueError: secret", errors.getvalue())

    def test_the_tree_error_handler_answers_before_defer(self):
        interaction = mock.Mock(
            response=mock.Mock(is_done=mock.Mock(return_value=False),
                               send_message=mock.AsyncMock()),
            followup=mock.Mock(send=mock.AsyncMock()))
        asyncio.run(bot.on_error(interaction, ValueError("secret")))
        interaction.response.send_message.assert_awaited_once()
        interaction.followup.send.assert_not_awaited()

    def test_the_seasons_list_fits_one_description(self):
        found = [{"name": f"S{i}" + "x" * 60, "total": 10**9, "members": 30}
                 for i in range(200)]
        interaction = mock.Mock(
            response=mock.Mock(defer=mock.AsyncMock()),
            followup=mock.Mock(send=mock.AsyncMock()))
        with mock.patch.object(bot, "fetch",
                               mock.AsyncMock(return_value=found)):
            asyncio.run(bot.seasons.callback(interaction))
        embed = interaction.followup.send.await_args.kwargs["embed"]
        self.assertLessEqual(len(embed.description), 4096)
        self.assertLessEqual(len(embed), 6000)

    def test_picture_keeps_the_list_of_leavers(self):
        data = json.loads(compare.as_json(
            compare.compare(self.old, self.new), "2026-09", "2026-10"))
        built = bot.picture(sheet.compare(data))
        self.assertEqual(built.fields[0].name, "No runs this season")
        self.assertIn("Carol \\(was \\#2\\)", built.fields[0].value)


@unittest.skipUnless(embeds, "discord.py is not installed")
class SettingsTest(unittest.TestCase):
    ENV = {"DISCORD_TOKEN": "d-token", "RAID_READ_TOKEN": "r-token",
           "RAID_URL": "http://api:8080"}

    def check(self, env=None, style="ansi", public=""):
        with mock.patch.dict(os.environ, env or self.ENV, clear=True), \
                mock.patch.object(bot, "STYLE", style), \
                mock.patch.object(bot, "PUBLIC", public):
            return bot.check_settings()

    def test_refuses_blank_tokens_and_address(self):
        self.check()
        for name in self.ENV:
            env = dict(self.ENV, **{name: "  "})
            with self.assertRaises(SystemExit):
                self.check(env)

    def test_the_public_address_is_stripped(self):
        with mock.patch.dict(os.environ, {
                "RAID_PUBLIC_URL": "  https://raid.example/  "}, clear=True):
            self.assertEqual(bot.settings(), ("ansi", "https://raid.example"))

    def test_a_blank_style_is_the_default(self):
        with mock.patch.dict(os.environ, {"RAID_STYLE": "   "}, clear=True):
            self.assertEqual(bot.settings()[0], "ansi")

    def test_bad_public_addresses_are_refused(self):
        for public in ("https://", "https://raid.example?x=1",
                       "https://raid.example#frag",
                       "https://user:pass@raid.example",
                       "https://raid.example/a b",
                       "https://raid.example\n"):
            with self.assertRaises(SystemExit):
                self.check(style="card", public=public)

    def test_the_raid_address_is_checked_too(self):
        for url in ("raid.example", "ftp://raid.example", "https://",
                    "https://user:pass@raid.example",
                    "https://raid.example?x=1", "https://[bad"):
            with self.assertRaises(SystemExit):
                self.check(dict(self.ENV, RAID_URL=url))

    def test_card_style_needs_an_absolute_public_address(self):
        for public in ("", "raid.example.org", "ftp://raid.example"):
            with self.assertRaises(SystemExit):
                self.check(style="card", public=public)
        self.check(style="card", public="https://raid.example")


if __name__ == "__main__":
    unittest.main()
