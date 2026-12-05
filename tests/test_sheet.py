# SPDX-License-Identifier: AGPL-3.0-or-later

"""The union leader's remarks on the season sheet's day 2."""

import unittest

from blablalink_union_raid import sheet

B = 10**9


def member(openid, name, days):
    """Report JSON for one member; `days` maps a day to [(damage, kill)]."""
    entries = {}
    for number, runs in days.items():
        entries[str(number)] = {
            "total": sum(d for d, _ in runs),
            "runs": [{"run": i, "damage": d, "final_hit": kill, "boss": "B",
                      "elements": [], "boss_icon": "", "squad": []}
                     for i, (d, kill) in enumerate(runs, 1)]}
    return {"openid": openid, "member": name, "days": entries}


def season(*members):
    return {"season": "S1", "ingested_at": "t", "compared_with": None,
            "remarks": True, "members": list(members),
            "previous_members": []}


def remarks(data):
    """member name -> (Remark cell, its colour)."""
    built = sheet.season(data)
    return {cells[1]: (cells[5], colours[5])
            for cells, colours in built.rows}


class RemarkTest(unittest.TestCase):
    def test_a_quit_run_is_a_blunder_but_a_boss_kill_is_not(self):
        # 16.622B, a 7.1B run that finished a boss, then a 1.9B quit
        got = remarks(season(member("a", "Quitter", {
            1: [(B, False)] * 3,
            2: [(16_622_000_000, False), (7_100_000_000, True),
                (1_900_000_000, False)]})))
        self.assertEqual(got["Quitter"],
                         ("Blundered, Finisher x1", "red"))

    def test_a_short_boss_kill_alone_is_naisu_gemmu(self):
        got = remarks(season(member("a", "Killer", {
            2: [(16 * B, False), (B, True), (15 * B, False)]})))
        self.assertEqual(got["Killer"],
                         ("Naisu Gemmu, Finisher x1", "green"))

    def test_three_good_runs_are_naisu_gemmu(self):
        got = remarks(season(member("a", "Steady", {
            2: [(10 * B, False), (9 * B, False), (8 * B, False)]})))
        self.assertEqual(got["Steady"], ("Naisu Gemmu", "green"))

    def test_missing_runs_did_not_finish(self):
        got = remarks(season(
            member("a", "Full", {2: [(B, False)] * 3}),
            member("b", "Two", {2: [(B, False)] * 2})))
        self.assertEqual(got["Two"], ("Did not finish attempt", "red"))

    def test_a_blunder_and_missed_runs_show_both(self):
        got = remarks(season(member("a", "Both", {
            2: [(10 * B, False), (B, False)]})))
        self.assertEqual(got["Both"],
                         ("Blundered, Did not finish attempt", "red"))

    def test_a_run_at_half_of_the_best_is_not_a_blunder(self):
        got = remarks(season(member("a", "Edge", {
            2: [(8 * B, False), (4 * B, False), (8 * B, False)]})))
        self.assertEqual(got["Edge"], ("Naisu Gemmu", "green"))
        got = remarks(season(member("a", "Below", {
            2: [(8 * B, False), (4 * B - 1, False), (8 * B, False)]})))
        self.assertEqual(got["Below"][0], "Blundered")

    def test_day_1_has_no_remarks(self):
        # a season still on day 1: the sheet shows day 1 without remarks
        got = remarks(season(
            member("a", "Early", {1: [(B, False)] * 2}),
            member("b", "Killer", {1: [(B, True)]})))
        self.assertEqual(got["Early"], ("", None))
        self.assertEqual(got["Killer"], ("Finisher x1", "blue"))

    def test_remarks_are_off_unless_the_server_turns_them_on(self):
        for setting in ({}, {"remarks": False}):
            data = season(member("a", "Killer", {
                2: [(10 * B, False), (B, True)]}))
            del data["remarks"]
            data.update(setting)
            self.assertEqual(remarks(data)["Killer"],
                             ("Finisher x1", "blue"))

    def test_the_leader_s_own_remark_takes_the_place_of_the_others(self):
        quitter = member("a", "Quitter", {
            2: [(16 * B, False), (7 * B, True), (1 * B, False)]})
        quitter["remark"] = "Disconnected"
        for judged in (True, False):
            data = season(quitter)
            data["remarks"] = judged
            self.assertEqual(remarks(data)["Quitter"],
                             ("Disconnected, Finisher x1", "yellow"))

    def test_the_leader_s_own_remark_is_for_day_2_only(self):
        early = member("a", "Early", {1: [(B, False)] * 3})
        early["remark"] = "Disconnected"
        self.assertEqual(remarks(season(early))["Early"], ("", None))

    def test_the_day_2_sheet_has_remarks_too(self):
        data = season(member("a", "Steady", {
            1: [(B, False)] * 3, 2: [(B, False)] * 3}))
        self.assertEqual(sheet.day(data, 2).rows[0][0][5], "Naisu Gemmu")
        self.assertEqual(sheet.day(data, 1).rows[0][0][5], "")

    def test_members_without_runs_that_day_get_a_row(self):
        late = member("b", "Late", {1: [(B, False)] * 3})
        late["remark"] = "Overslept"
        away = {"openid": "~away", "member": "Away", "total": 0, "days": {},
                "remark": "On holiday"}
        quiet = member("c", "Quiet", {1: [(B, False)]})   # no remark
        data = season(member("a", "Full", {2: [(B, False)] * 3}),
                      away, late, quiet)
        rows = [(cells, colours) for cells, colours in sheet.season(data).rows]
        self.assertEqual([cells[1] for cells, _ in rows],
                         ["Full", "Away", "Late", "Quiet"])
        self.assertEqual(rows[1], (["-", "Away", "0/3", 0, "-", "On holiday"],
                                   [None, None, "red", None, "grey",
                                    "yellow"]))
        self.assertEqual(rows[3], (["-", "Quiet", "0/3", 0, "-", "No runs"],
                                   [None, None, "red", None, "grey", "red"]))
        self.assertIn("1 members · 3 without runs", sheet.season(data).intro)
        # the leader's own remarks are for day 2 only
        self.assertEqual([(c[1], c[5]) for c, _ in sheet.day(data, 1).rows],
                         [("Late", ""), ("Quiet", ""), ("Away", "No runs"),
                          ("Full", "No runs")])



if __name__ == "__main__":
    unittest.main()
