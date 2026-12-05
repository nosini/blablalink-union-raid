# SPDX-License-Identifier: AGPL-3.0-or-later

import contextlib
from http.server import ThreadingHTTPServer
import html
import http.client
import io
import json
import os
from pathlib import Path
import socket
import tempfile
import threading
import time
import unittest
from unittest import mock
import urllib.error
import urllib.parse
import urllib.request

from blablalink_union_raid import card, server, sheet
from blablalink_union_raid.history import Store
from blablalink_union_raid.server import make_handler

try:
    from PIL import Image
except ImportError:
    Image = None

FIXTURES = Path(__file__).parent / "fixtures"


class ServerTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        store = self.store = Store(Path(self.dir.name) / "h.sqlite3",
                                   threads=True)
        server._PNG_CACHE.clear()
        handler = make_handler(store, threading.Lock(), "w-token", "r-token")
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.httpd.server_port}"

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.dir.cleanup()

    def call(self, method, path, token=None, data=None):
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        request = urllib.request.Request(
            self.base + path, method=method, data=data, headers=headers)
        try:
            with urllib.request.urlopen(request) as response:
                return response.status, response.read().decode()
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read().decode()

    def put(self, name, fixture, token="w-token"):
        return self.call("PUT", f"/seasons/{name}", token,
                         (FIXTURES / fixture).read_bytes())

    def fetch(self, path, token=None):
        """(status, body, headers) for the card routes, which take a token."""
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        request = urllib.request.Request(self.base + path, headers=headers)
        try:
            with urllib.request.urlopen(request) as response:
                return response.status, response.read(), response.headers
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read(), exc.headers

    def public(self):
        return mock.patch.dict(os.environ, {"RAID_PUBLIC_CARD": "1"})

    def two_seasons(self):
        self.put("2026-09", "season.json")
        self.put("2026-10", "season2.json")

    def test_tokens_are_separate(self):
        self.assertEqual(self.put("s1", "season.json", None)[0], 401)
        self.assertEqual(self.put("s1", "season.json", "r-token")[0], 401)
        self.assertEqual(self.call("GET", "/seasons", "w-token")[0], 401)
        self.assertEqual(self.call("GET", "/seasons")[0], 401)

    def test_push_then_read(self):
        self.assertEqual(self.put("2026-09", "season.json")[0], 200)
        self.assertEqual(self.put("2026-10", "season2.json")[0], 200)
        status, text = self.call("GET", "/seasons", "r-token")
        self.assertEqual(status, 200)
        self.assertIn("2026-10", text)
        self.assertEqual(self.call("GET", "/report?day=1", "r-token")[0], 200)
        status, text = self.call("GET", "/compare", "r-token")
        self.assertEqual(status, 200)
        self.assertIn("2026-09 -> 2026-10", text)
        self.assertEqual(
            self.call("GET", "/report?season=nope", "r-token")[0], 404)

    def test_json_for_the_bot(self):
        self.put("2026-09", "season.json")
        self.put("2026-10", "season2.json")
        status, text = self.call("GET", "/seasons?format=json", "r-token")
        self.assertEqual([s["name"] for s in json.loads(text)],
                         ["2026-09", "2026-10"])
        report = json.loads(self.call(
            "GET", "/report?format=json&member=bob", "r-token")[1])
        self.assertEqual(report["season"], "2026-10")
        self.assertEqual(report["compared_with"], "2026-09")
        self.assertEqual([m["member"] for m in report["members"]], ["Bob"])
        self.assertEqual(report["members"][0]["previous"]["status"], "up 2")
        before = {m["member"]: m for m in report["previous_members"]}
        self.assertEqual(before["Alice"]["days"]["1"]["total"], 2_900_000_000)
        self.assertNotIn("squad", json.dumps(report["previous_members"]))
        changes = json.loads(self.call(
            "GET", "/compare?format=json", "r-token")[1])
        self.assertEqual((changes["from"], changes["to"]),
                         ("2026-09", "2026-10"))
        self.assertEqual(self.call(
            "GET", "/report?format=json&season=nope", "r-token")[0], 404)
        self.assertEqual(self.call(
            "GET", "/report?format=json", None)[0], 401)

    def test_history_for_the_bot(self):
        self.put("S45", "season.json")
        self.put("S46", "season2.json")
        status, text = self.call("GET", "/history", "r-token")
        self.assertEqual(status, 200)
        seasons = json.loads(text)["seasons"]
        self.assertEqual([s["name"] for s in seasons], ["S45", "S46"])
        alice = {m["member"]: m for m in seasons[0]["members"]}["Alice"]
        self.assertEqual(alice["days"]["1"]["total"], 2_900_000_000)
        self.assertNotIn("squad", text)
        self.assertIs(json.loads(text)["remarks"], False)
        self.assertEqual(self.call("GET", "/history", "w-token")[0], 401)
        self.assertEqual(self.call("GET", "/history", None)[0], 401)

    def test_raid_remarks_turns_the_remarks_on(self):
        self.put("S46", "season2.json")
        for value, on in (("", False), ("0", False), ("1", True)):
            with mock.patch.dict(os.environ, {"RAID_REMARKS": value}):
                for path in ("/report?format=json", "/history"):
                    text = self.call("GET", path, "r-token")[1]
                    self.assertIs(json.loads(text)["remarks"], on, path)

    def remark(self, season, who, text=None, token="w-token", method=None,
               no_runs=False):
        body = {"text": text, **({"no_runs": True} if no_runs else {})}
        data = None if text is None else json.dumps(body).encode()
        path = (f"/seasons/{season}/remarks/"
                f"{urllib.parse.quote(who, safe='')}")
        return self.call(method or ("PUT" if data else "DELETE"), path,
                         token, data)

    def test_a_remark_of_the_leader_s_own(self):
        self.put("S45", "season.json")
        self.put("S46", "season2.json")
        self.assertEqual(self.remark("S46", "bob", "Disconnected")[0], 200)
        report = json.loads(self.call(
            "GET", "/report?format=json&season=S46", "r-token")[1])
        own = {m["member"]: m.get("remark") for m in report["members"]}
        self.assertEqual(own, {"Bob": "Disconnected", "Dave": None,
                               "Alice": None})
        # shown without RAID_REMARKS, in place of 'Did not finish attempt'
        cells = {c[1]: c[5] for c, _ in sheet.season(report).rows}
        self.assertEqual(cells["Bob"], "Disconnected")
        history = json.loads(self.call("GET", "/history", "r-token")[1])
        bob = [{m["member"]: m for m in s["members"]}["Bob"]
               for s in history["seasons"]]
        self.assertEqual([b.get("remark") for b in bob],
                         [None, "Disconnected"])
        # a new push of the season keeps it
        self.put("S46", "season2.json")
        self.assertIn("Disconnected", self.call(
            "GET", "/report?format=json", "r-token")[1])
        # by openid, replacing it, then removing it
        self.assertEqual(self.remark("S46", "o2", "Fine")[0], 200)
        self.assertEqual(self.store.remarks("S46"), {"o2": "Fine"})
        self.assertEqual(self.remark("S46", "Bob")[0], 200)
        self.assertEqual(self.store.remarks("S46"), {})
        self.assertEqual(self.remark("S46", "Bob")[0], 404)
        # removing the season removes its remarks
        self.remark("S46", "Bob", "Again")
        self.call("DELETE", "/seasons/S46", "w-token")
        self.put("S46", "season2.json")
        self.assertEqual(self.store.remarks("S46"), {})

    def test_a_remark_needs_the_write_token_and_one_member(self):
        self.put("S46", "season2.json")
        self.assertEqual(self.remark("S46", "Bob", "x", "r-token")[0], 401)
        self.assertEqual(self.remark("S46", "Bob", "x", None)[0], 401)
        self.assertEqual(self.remark("S47", "Bob", "x")[0], 404)
        self.assertEqual(self.remark("S46", "Nobody", "x")[0], 404)
        status, text = self.remark("S46", "e", "x")   # Dave and Alice
        self.assertEqual(status, 409)
        self.assertIn("give the openid", text)
        self.assertEqual(self.remark("S46", "av", "x")[0], 200)  # Dave only
        self.assertEqual(self.store.remarks("S46"), {"o4": "x"})

    def test_a_remark_is_one_short_line(self):
        self.put("S46", "season2.json")
        for body in (b"", b"[]", b'{"text": 1}', b'{"text": " \\n "}',
                     json.dumps({"text": "x" * 65}).encode(), b"nope",
                     b'{"text": NaN}'):
            status, _ = self.call("PUT", "/seasons/S46/remarks/Bob",
                                  "w-token", body or None)
            self.assertIn(status, (400, 413), body)
        self.assertEqual(self.store.remarks("S46"), {})
        self.remark("S46", "Bob", "  Two\nlines\x1b[31m\u202e  ")
        self.assertEqual(self.store.remarks("S46"), {"o2": "Two lines[31m"})

    def report(self, season, query=""):
        return json.loads(self.call(
            "GET", f"/report?format=json&season={season}{query}",
            "r-token")[1])

    def test_a_remark_for_a_member_without_runs(self):
        self.put("S45", "season.json")
        self.put("S46", "season2.json")
        # Carol has no runs in S46: refused without no_runs, so a typo
        # adds nobody
        status, text = self.remark("S46", "Carol", "On holiday")
        self.assertEqual(status, 404)
        self.assertIn("--no-runs", text)
        status, text = self.remark("S46", " Carol\n", "On holiday",
                                   no_runs=True)
        self.assertEqual(status, 200, text)
        self.assertIn("Carol (no runs)", text)
        self.assertEqual(self.store.remarks("S46"), {"~carol": "On holiday"})
        carol = {m["member"]: m for m in self.report("S46")["members"]}["Carol"]
        self.assertEqual(
            (carol["days"], carol["total"], carol["rank"], carol["remark"]),
            ({}, 0, None, "On holiday"))
        rows = {cells[1]: cells for cells, _ in
                sheet.season(self.report("S46")).rows}
        self.assertEqual(rows["Carol"], ["-", "Carol", "0/1", 0, "-",
                                         "On holiday"])
        self.assertEqual(rows["Alice"][5], "No runs")   # missed day 2
        self.assertEqual([m["member"] for m in
                          self.report("S46", "&member=car")["members"]],
                         ["Carol"])
        history = json.loads(self.call("GET", "/history", "r-token")[1])
        self.assertEqual({m["member"]: m.get("remark") for m in
                          history["seasons"][1]["members"]}["Carol"],
                         "On holiday")
        # once there, a part of the nickname finds her as usual
        self.assertEqual(self.remark("S46", "caro", "Back soon")[0], 200)
        self.assertEqual(self.store.remarks("S46"), {"~carol": "Back soon"})
        # with no_runs, a name is only ever matched in full
        self.assertEqual(self.remark("S46", "bob", "Fine", no_runs=True)[0],
                         200)
        self.assertEqual(self.remark("S46", "Al", "Who?", no_runs=True)[0],
                         200)
        self.assertEqual(self.store.remarks("S46"), {
            "~carol": "Back soon", "o2": "Fine", "~al": "Who?"})
        self.assertEqual(self.remark("S46", "Al")[0], 200)
        self.assertEqual(self.remark("S46", "Bob")[0], 200)
        # her runs pushed later: the remark goes with them
        status, _ = self.call("PUT", "/seasons/S46?force=1", "w-token",
                              (FIXTURES / "season.json").read_bytes())
        self.assertEqual(status, 200)
        carol = {m["member"]: m for m in self.report("S46")["members"]}["Carol"]
        self.assertEqual((carol["openid"], carol["remark"]),
                         ("o3", "Back soon"))
        self.assertEqual(self.remark("S46", "Carol", "Excused")[0], 200)
        self.assertEqual(self.store.remarks("S46"), {"o3": "Excused"})
        self.remark("S46", "Carol", "Both", no_runs=True)
        self.store.set_remark("S46", "~carol", "Stale", "Carol")
        self.assertEqual(self.remark("S46", "Carol")[0], 200)  # removes both
        self.assertEqual(self.store.remarks("S46"), {})
        self.assertEqual(self.remark("S46", "Carol")[0], 404)

    def test_a_member_with_day_1_runs_only_shows_on_day_2(self):
        self.put("S45", "season.json")       # Carol played day 1 only
        self.assertEqual(self.remark("S45", "Carol", "Overslept")[0], 200)
        rows = {cells[1]: (cells, colours) for cells, colours in
                sheet.season(self.report("S45")).rows}
        self.assertEqual(rows["Carol"],
                         (["-", "Carol", "0/2", 0, "-", "Overslept"],
                          [None, None, "red", None, "grey", "yellow"]))
        day1 = [cells[1] for cells, _ in sheet.day(self.report("S45"), 1).rows]
        self.assertEqual(day1.count("Carol"), 1)

    def put_listed(self, name, fixture, *listed):
        """Push a season with the union's member list, as `fetch` writes it."""
        body = {"GetUnionRaidData": json.loads(
                    (FIXTURES / fixture).read_text()),
                "GetGuildMembers": {"code": 0, "data": {"items": [
                    {"member_id": i, "nickname": n, "synchro_level": 500}
                    for i, n in listed]}}}
        return self.call("PUT", f"/seasons/{name}", "w-token",
                         json.dumps(body).encode())

    def test_the_union_s_members_without_runs_are_listed(self):
        # Bob by id, Alice by nickname (another id form), Erin has no runs
        status, _ = self.put_listed("S46", "season2.json", ("o2", "Bob"),
                                    ("29080-1", "Alice"), ("o4", "Dave"),
                                    ("e5", "Erin"))
        self.assertEqual(status, 200)
        self.assertEqual(self.store.roster("S46"), [
            ("29080-1", "Alice"), ("e5", "Erin"), ("o2", "Bob"),
            ("o4", "Dave")])
        report = self.report("S46")
        self.assertEqual([m["member"] for m in report["members"]],
                         ["Bob", "Dave", "Alice", "Erin"])
        self.assertEqual(report["members"][3]["days"], {})
        rows = [(c[1], c[2], c[5]) for c, _ in sheet.season(report).rows]
        self.assertEqual(rows, [("Bob", "1/1", ""), ("Dave", "1/1", ""),
                                ("Alice", "0/1", "No runs"),
                                ("Erin", "0/1", "No runs")])
        day1 = [(c[1], c[5]) for c, _ in sheet.day(report, 1).rows]
        self.assertEqual(day1[-1], ("Erin", "No runs"))
        history = json.loads(self.call("GET", "/history", "r-token")[1])
        self.assertIn("Erin", [m["member"] for m in
                               history["seasons"][0]["members"]])
        # a listed member takes a remark without --no-runs, under their id
        self.assertEqual(self.remark("S46", "erin", "Excused")[0], 200)
        self.assertEqual(self.store.remarks("S46"), {"e5": "Excused"})
        # a push without the list keeps it; one with it replaces it
        self.put("S46", "season2.json")
        self.assertIn("Erin", [m["member"] for m in self.report("S46")[
            "members"]])
        self.put_listed("S46", "season2.json", ("o2", "Bob"))
        self.assertEqual(self.store.roster("S46"), [("o2", "Bob")])
        self.assertNotIn("Erin", [m["member"] for m in self.report("S46")[
            "members"]])

    def test_a_remark_without_runs_goes_to_the_listed_member(self):
        self.put("S46", "season2.json")
        self.remark("S46", "Erin", "On holiday", no_runs=True)
        self.put_listed("S46", "season2.json", ("e5", "Erin"))
        erin = [m for m in self.report("S46")["members"]
                if m["member"] == "Erin"]
        self.assertEqual([(m["openid"], m["remark"]) for m in erin],
                         [("e5", "On holiday")])
        self.assertEqual(self.remark("S46", "Erin", "Back")[0], 200)
        self.assertEqual(self.store.remarks("S46"), {"e5": "Back"})

    def put_runs(self, name, players, *listed):
        """Push a season where each (openid, nickname) has one run on
        day 1, with the union's member list."""
        rows = [{"openid": o, "nickname": n, "day": 0, "boss_id": 1,
                 "total_damage": 10**9, "name_localvalues": {"en": "B"}}
                for o, n in players]
        body = {"GetUnionRaidData": {"participate_data": rows},
                "GetGuildMembers": {"code": 0, "data": {"items": [
                    {"member_id": i, "nickname": n} for i, n in listed]}}}
        status, _ = self.call("PUT", f"/seasons/{name}?force=1", "w-token",
                              json.dumps(body).encode())
        self.assertEqual(status, 200)

    def remarks_shown(self, name):
        return {m["member"]: m.get("remark")
                for m in self.report(name)["members"]}

    def test_a_remark_set_before_a_member_played_can_be_changed(self):
        listed = (("2", "Amy"), ("90001", "Zed"))
        self.put_runs("S1", [("29080-2", "Amy")], *listed)
        self.assertEqual(self.remark("S1", "Zed", "Excused")[0], 200)
        self.assertEqual(self.store.remarks("S1"), {"90001": "Excused"})
        # Zed plays: the remark under the member list id still reaches them
        self.put_runs("S1", [("29080-2", "Amy"), ("29080-90001", "Zed")],
                      *listed)
        self.assertEqual(self.remarks_shown("S1")["Zed"], "Excused")
        self.assertEqual(self.remark("S1", "Zed", "Late")[0], 200)
        self.assertEqual(self.store.remarks("S1"), {"29080-90001": "Late"})
        self.assertEqual(self.remarks_shown("S1")["Zed"], "Late")
        self.assertEqual(self.remark("S1", "Zed")[0], 200)
        self.assertEqual(self.store.remarks("S1"), {})

    def test_a_stuck_remark_can_be_cleared(self):
        listed = (("2", "Amy"), ("90001", "Zed"))
        self.put_runs("S1", [("29080-2", "Amy")], *listed)
        self.remark("S1", "Zed", "Excused")
        self.put_runs("S1", [("29080-2", "Amy"), ("29080-90001", "Zed")],
                      *listed)
        self.assertEqual(self.remark("S1", "Zed")[0], 200)
        self.assertEqual(self.store.remarks("S1"), {})
        self.assertIsNone(self.remarks_shown("S1")["Zed"])

    def test_the_remark_under_the_openid_wins_over_an_older_one(self):
        listed = (("2", "Amy"), ("90001", "Zed"))
        self.put_runs("S1", [("29080-2", "Amy"), ("29080-90001", "Zed")],
                      *listed)
        self.store.set_remark("S1", "90001", "Old")
        self.store.set_remark("S1", "29080-90001", "New")
        self.assertEqual(self.remarks_shown("S1")["Zed"], "New")

    def test_a_remark_follows_a_member_matched_by_nickname(self):
        # the member list id doesn't match the openid: matched by nickname
        self.put_runs("S1", [("29080-2", "Amy")], ("2", "Amy"), ("b7", "Bob"))
        self.remark("S1", "Bob", "Excused")
        self.assertEqual(self.store.remarks("S1"), {"b7": "Excused"})
        self.put_runs("S1", [("29080-2", "Amy"), ("29080-7", "Bob")],
                      ("2", "Amy"), ("b7", "Bob"))
        self.assertEqual(self.remarks_shown("S1")["Bob"], "Excused")
        self.assertEqual(self.remark("S1", "Bob", "Late")[0], 200)
        self.assertEqual(self.store.remarks("S1"), {"29080-7": "Late"})

    def test_two_listed_members_with_one_nickname_both_show(self):
        self.put_runs("S1", [("29080-1", "Alice")], ("1", "Alice"),
                      ("2", "Alice"))
        members = self.report("S1")["members"]
        self.assertEqual(sorted(m["openid"] for m in members),
                         ["2", "29080-1"])

    def test_unstorable_member_list_entries_are_left_out(self):
        self.put_runs("S1", [("29080-2", "Amy")], ("2", "Amy"),
                      ("3", "\ud800"), ("\ud800", "Bad"), ("~x", "Tilde"))
        self.assertEqual(self.store.roster("S1"), [("2", "Amy"), ("3", "")])

    def test_the_report_names_the_season_s_last_day(self):
        self.put("S46", "season2.json")
        self.assertEqual(self.report("S46", "&member=bob")["last_day"], 2)

    def test_an_openid_cannot_look_like_a_member_without_runs(self):
        body = {"GetUnionRaidData": {"participate_data": [
            {"openid": "~zed", "nickname": "Zed", "total_damage": 1}]}}
        status, _ = self.call("PUT", "/seasons/S1", "w-token",
                              json.dumps(body).encode())
        self.assertEqual(status, 400)

    def test_a_broken_member_list_is_left_out(self):
        for listed in (None, [], "x", {"data": {"items": "x"}},
                       {"data": {"items": [{"member_id": True},
                                           {"nickname": "No id"}, 5]}}):
            body = {"GetUnionRaidData": json.loads(
                        (FIXTURES / "season2.json").read_text()),
                    "GetGuildMembers": listed}
            status, _ = self.call("PUT", "/seasons/S46", "w-token",
                                  json.dumps(body).encode())
            self.assertEqual(status, 200, listed)
            self.assertEqual(self.store.roster("S46"), [], listed)

    def test_a_member_without_runs_needs_a_short_nickname(self):
        self.put("S46", "season2.json")
        for who in ("x" * 65, "\x1b\u202e"):
            status, _ = self.remark("S46", who, "x", no_runs=True)
            self.assertEqual(status, 400, who)
        status, _ = self.call("PUT", "/seasons/S46/remarks/Zed", "w-token",
                              b'{"text": "x", "no_runs": 1}')
        self.assertEqual(status, 400)
        self.assertEqual(self.store.remarks("S46"), {})

    def test_empty_data_is_never_stored(self):
        empty = json.dumps({"GetUnionRaidData": {
            "code": 0, "data": {"participate_data": []}}}).encode()
        self.put("S1", "season.json")
        status, text = self.call("PUT", "/seasons/S1", "w-token", empty)
        self.assertEqual(status, 422)
        self.assertEqual(self.call("PUT", "/seasons/S2", "w-token", empty)[0],
                         422)
        listing = self.call("GET", "/seasons", "r-token")[1]
        self.assertIn("S1  ", listing)
        self.assertIn("3 members", listing)  # S1 is intact
        self.assertNotIn("S2", listing)

    def test_a_much_smaller_push_needs_force(self):
        self.put("S1", "season.json")           # 9 runs
        few = json.loads((FIXTURES / "season.json").read_text())
        rows = None
        for key in ("GetUnionRaidData", "GetUnionRaidDataOfGuildSeason"):
            if key in few:
                rows = few[key]["data"]["participate_data"]
        if rows is None:
            rows = few["data"]["participate_data"]
        del rows[2:]                             # keep 2 of the runs
        body = json.dumps(few).encode()
        self.assertEqual(self.call("PUT", "/seasons/S1", "w-token", body)[0],
                         409)
        self.assertEqual(self.call(
            "PUT", "/seasons/S1?force=1", "w-token", body)[0], 200)

    def test_growing_or_equal_pushes_are_fine(self):
        self.assertEqual(self.put("S1", "season.json")[0], 200)
        self.assertEqual(self.put("S1", "season.json")[0], 200)

    def test_delete_needs_the_write_token(self):
        self.put("old", "season.json")
        self.assertEqual(self.call("DELETE", "/seasons/old", "r-token")[0], 401)
        self.assertEqual(self.call("DELETE", "/seasons/old", None)[0], 401)
        self.assertEqual(self.call("DELETE", "/seasons/old", "w-token")[0], 200)
        self.assertEqual(self.call("DELETE", "/seasons/old", "w-token")[0], 404)
        self.assertEqual(self.call("GET", "/seasons", "r-token")[1].strip(),
                         "no seasons")
        self.assertEqual(self.store.db.execute(
            "SELECT COUNT(*) FROM runs").fetchone()[0], 0)

    def test_rejects_junk(self):
        self.assertEqual(self.call("PUT", "/seasons/x", "w-token", b"{}")[0], 400)
        self.assertEqual(self.call("PUT", "/seasons/x", "w-token", b"no")[0], 400)
        self.assertEqual(
            self.call("PUT", "/seasons/a%2Fb", "w-token", b"{}")[0], 400)

    def test_the_card_routes_need_the_read_token_by_default(self):
        """Only the bot reads them; a link preview needs RAID_PUBLIC_CARD."""
        self.two_seasons()
        self.assertEqual(self.call("GET", "/card")[0], 401)
        self.assertEqual(self.call("GET", "/card.png")[0], 401)
        self.assertEqual(self.call("GET", "/card", "r-token")[0], 200)
        self.assertEqual(self.call("GET", "/card", "w-token")[0], 401)
        status, body, headers = self.fetch("/card.png?season=2026-10",
                                           "r-token")
        if Image:
            self.assertEqual(status, 200)
            self.assertEqual(body[:8], b"\x89PNG\r\n\x1a\n")

    def test_the_card_page_can_be_public(self):
        """With RAID_PUBLIC_CARD Discord's crawler, too, can read it."""
        self.two_seasons()
        with self.public(), mock.patch.object(
                card, "_layout", return_value=(800, 300, [], [])):
            status, body, headers = self.fetch("/card")
            self.assertEqual(status, 200)
            self.assertEqual(headers["Content-Type"],
                             "text/html; charset=utf-8")
        page = body.decode()
        self.assertIn('<meta property="og:title"'
                      ' content="Union Raid · 2026-10 · day 2">', page)
        self.assertIn('<meta name="twitter:card"'
                      ' content="summary_large_image">', page)
        self.assertRegex(
            page, r'<meta property="og:image" '
                  r'content="https://[^"]+/card\.png">')
        self.assertIn("discord:component-embed", page)
        page = self.call("GET", "/card?day=1", "r-token")[1]
        self.assertIn('<meta property="og:title"'
                      ' content="Union Raid · 2026-10 · day 1">', page)
        self.assertEqual(
            self.call("GET", "/card?season=2026-09", "r-token")[0], 200)
        self.assertEqual(
            self.call("GET", "/card?season=nope", "r-token")[0], 404)

    def test_card_cache_headers_follow_public_mode(self):
        self.two_seasons()
        with mock.patch.dict(os.environ, {"RAID_PUBLIC_CARD": ""}):
            _, _, headers = self.fetch("/card", "r-token")
            self.assertEqual(headers["Cache-Control"], "private, no-store")
            if Image:
                _, _, headers = self.fetch("/card.png", "r-token")
                self.assertEqual(headers["Cache-Control"], "private, no-store")
        with mock.patch.dict(os.environ, {
                "RAID_PUBLIC_CARD": "1", "RAID_PUBLIC_URL": ""}):
            _, _, headers = self.fetch("/card")
            self.assertEqual(headers["Cache-Control"], "public, max-age=1800")
            self.assertEqual(headers["Vary"], "Host")
            if Image:
                _, _, headers = self.fetch("/card.png")
                self.assertEqual(headers["Cache-Control"],
                                 "public, max-age=1800")
        with mock.patch.dict(os.environ, {
                "RAID_PUBLIC_CARD": "1",
                "RAID_PUBLIC_URL": "https://raid.example"}):
            _, _, headers = self.fetch("/card")
            self.assertNotIn("Vary", headers)

    def test_public_card_errors_do_not_list_the_seasons(self):
        self.put("S45", "season.json")
        self.put("S46", "season2.json")
        with self.public():
            for path in ("/card?season=nope", "/card.png?season=nope"):
                status, body, _ = self.fetch(path)
                self.assertEqual(status, 404)
                self.assertEqual(body, b"not found\n")
                self.assertNotIn(b"S45", body)
                self.assertNotIn(b"S46", body)

    def test_the_card_compares_seasons(self):
        self.two_seasons()
        page = self.call("GET", "/card?from=2026-09&to=2026-10",
                         "r-token")[1]
        self.assertIn('content="Union Raid · 2026-09 → 2026-10', page)
        self.assertIn("Carol (was #2)", page)

    def test_card_errors(self):
        self.assertEqual(self.call("GET", "/card", "r-token")[0], 404)
        self.two_seasons()
        self.assertEqual(self.call("GET", "/card?day=x", "r-token")[0], 404)

    def test_the_card_images(self):
        self.two_seasons()
        status, body, headers = self.fetch("/card.png", "r-token")
        if Image:      # with Pillow the sheet is drawn
            self.assertEqual(status, 200)
            self.assertEqual(headers["Content-Type"], "image/png")
            self.assertEqual(body[:8], b"\x89PNG\r\n\x1a\n")
            self.assertLess(len(body), 200 * 1024)
        else:          # without it the server says so, plainly
            self.assertEqual(status, 500)
        status, _, _ = self.fetch("/card.png?season=2026-09", "r-token")
        if Image:
            self.assertEqual(status, 200)

    def test_the_boss_card(self):
        self.two_seasons()
        page = self.call("GET", "/card?season=2026-09&boss=boss%201",
                         "r-token")[1]
        self.assertIn('content="Union Raid · 2026-09 · day 2 · Boss 1"',
                      page)
        page = self.call("GET", "/card?season=2026-09&boss=Boss%204&day=1",
                         "r-token")[1]
        self.assertIn('content="Union Raid · 2026-09 · day 1 · Boss 4"',
                      page)
        for path in ("/card?boss=nobody", "/card?boss=Boss%201&day=9",
                     "/card?boss=Boss%201&day=x", "/card.png?boss=nobody"):
            self.assertEqual(self.call("GET", path, "r-token")[0], 404, path)

    def test_the_day_card_compares_with_the_day_before(self):
        """`day` goes to sheet.day only, or the report loses the other
        days and the change column has nothing to compare with."""
        self.two_seasons()
        data = json.loads(self.call(
            "GET", "/report?format=json&season=2026-10", "r-token")[1])
        footer = sheet.day(data, 2).footer
        self.assertIn("changes against day 1", footer)
        page = self.call("GET", "/card?season=2026-10&day=2", "r-token")[1]
        self.assertIn(html.escape(footer), page)

    @unittest.skipUnless(Image, "Pillow is not installed")
    def test_the_day_card_draws_the_full_report_sheet(self):
        self.two_seasons()
        data = json.loads(self.call(
            "GET", "/report?format=json&season=2026-10", "r-token")[1])
        drawn = card.png(sheet.day(data, 2))
        status, body, _ = self.fetch("/card.png?season=2026-10&day=2",
                                     "r-token")
        self.assertEqual(status, 200)
        self.assertEqual(body, drawn)

    def test_card_png_is_cached_by_content_not_cache_buster(self):
        self.put("S1", "season.json")
        calls = []

        def draw(table):
            calls.append(table)
            return b"\x89PNG" + str(len(calls)).encode()

        with mock.patch.object(card, "png", side_effect=draw):
            first = self.fetch("/card.png?v=1", "r-token")
            second = self.fetch("/card.png?v=2", "r-token")
            self.assertEqual(first[0], 200)
            self.assertEqual(first[1], second[1])
            self.assertEqual(len(calls), 1)
            self.assertEqual(self.put("S2", "season2.json")[0], 200)
            third = self.fetch("/card.png?v=3", "r-token")
            self.assertEqual(third[0], 200)
            self.assertEqual(len(calls), 2)

    def test_a_long_cache_buster_is_ignored(self):
        self.put("S1", "season.json")
        long = "x" * (server.MAX_VERSION + 1)
        page = self.call("GET", f"/card?season=S1&v={long}", "r-token")[1]
        self.assertNotIn(long, page)
        short = "x" * server.MAX_VERSION
        page = self.call("GET", f"/card?season=S1&v={short}", "r-token")[1]
        self.assertIn(short, page)

    def raw_put(self, path, headers, body=b""):
        connection = http.client.HTTPConnection(
            "127.0.0.1", self.httpd.server_port, timeout=5)
        connection.putrequest("PUT", path)
        connection.putheader("Authorization", "Bearer w-token")
        for name, value in headers:
            connection.putheader(name, value)
        connection.endheaders()
        if body:
            connection.send(body)
        response = connection.getresponse()
        data = response.read()
        connection.close()
        return response.status, data

    def test_bad_content_length_and_transfer_encoding(self):
        status, _ = self.raw_put("/seasons/S1",
                                 [("Content-Length", "abc")])
        self.assertEqual(status, 400)
        status, _ = self.raw_put("/seasons/S1",
                                 [("Transfer-Encoding", "chunked")])
        self.assertEqual(status, 411)

    def test_day_zero_is_a_bad_request(self):
        self.put("S1", "season.json")
        for path in ("/report?day=0", "/card?day=0"):
            self.assertEqual(
                self.call("GET", path, "r-token")[0], 400)

    def test_half_a_comparison_range_is_a_bad_request(self):
        self.two_seasons()
        for path in ("/compare?from=2026-09", "/compare?to=2026-10",
                     "/card?from=2026-09", "/card?to=2026-10"):
            with self.subTest(path=path):
                self.assertEqual(
                    self.call("GET", path, "r-token")[0], 400)

    def test_bad_json_numbers_are_refused(self):
        for value in ("NaN", "Infinity", "-Infinity"):
            body = ('{"participate_data":[{"openid":"x",'
                    '"total_damage":%s}]}' % value).encode()
            with self.subTest(value=value):
                self.assertEqual(
                    self.call("PUT", "/seasons/S1", "w-token", body)[0], 400)

    def test_too_deep_json_is_refused(self):
        body = (b'{"participate_data":' + b"[" * 2000 + b"]" * 2000 + b"}")
        self.assertEqual(
            self.call("PUT", "/seasons/S1", "w-token", body)[0], 400)

    def test_a_bad_boss_name_is_replaced_instead_of_crashing(self):
        body = json.dumps({"participate_data": [{
            "openid": "x", "nickname": "X", "day": 0, "total_damage": 5,
            "name_localvalues": {"en": ["bad"]}}]}).encode()
        self.assertEqual(
            self.call("PUT", "/seasons/S1", "w-token", body)[0], 200)
        report = json.loads(self.call(
            "GET", "/report?season=S1&format=json", "r-token")[1])
        run = report["members"][0]["days"]["1"]["runs"][0]
        self.assertEqual(run["boss"], "Unknown Boss")

    def test_bad_days_and_text_fields_are_refused_cleanly(self):
        bad = [
            {"openid": "x", "day": -1, "total_damage": 1},
            {"openid": "x", "day": 2**31, "total_damage": 1},
            {"openid": "\ud800", "day": 0, "total_damage": 1},
            {"openid": "x", "nickname": "\ud800", "day": 0,
             "total_damage": 1},
            {"openid": "x", "day": 0, "total_damage": 1,
             "icon_id": "\ud800"},
            {"openid": "x", "day": 0, "total_damage": 1,
             "name_localvalues": {"en": "\ud800"}},
        ]
        for row in bad:
            body = json.dumps({"participate_data": [row]}).encode()
            with self.subTest(row=row):
                self.assertEqual(
                    self.call("PUT", "/seasons/S1", "w-token", body)[0], 400)
        self.assertEqual(self.call("GET", "/seasons", "r-token")[0], 200)

    def test_totals_that_would_overflow_are_refused(self):
        sums = (
            [{"openid": "x", "day": 0, "total_damage": 2**62},
             {"openid": "x", "day": 0, "total_damage": 2**62}],
            [{"openid": "a", "day": 0, "total_damage": 2**62},
             {"openid": "b", "day": 0, "total_damage": 2**62}],
        )
        for rows in sums:
            body = json.dumps({"participate_data": rows}).encode()
            with self.subTest(rows=rows):
                self.assertEqual(
                    self.call("PUT", "/seasons/S1", "w-token", body)[0], 400)
        self.assertEqual(self.call("GET", "/seasons", "r-token")[0], 200)

    def test_bad_squad_shapes_are_stored_empty(self):
        for name, squad in (("S1", '"corrupt"'), ("S2", "[null]"),
                            ("S3", "42")):
            body = ('{"participate_data":[{"openid":"x","nickname":"X",'
                    '"day":0,"total_damage":5,"squad":%s}]}'
                    % squad).encode()
            self.assertEqual(
                self.call("PUT", f"/seasons/{name}", "w-token", body)[0], 200)
            report = json.loads(self.call(
                "GET", f"/report?season={name}&format=json", "r-token")[1])
            self.assertEqual(
                report["members"][0]["days"]["1"]["runs"][0]["squad"], [])

    def test_the_compare_json_carries_the_cache_buster(self):
        """The card link needs `v`; a compare has no single season time."""
        self.two_seasons()
        self.store.db.execute(
            "UPDATE seasons SET ingested_at = '2026-11-09 20:00:00' "
            "WHERE name = '2026-09'")
        self.store.db.execute(
            "UPDATE seasons SET ingested_at = '2026-11-10 20:00:00' "
            "WHERE name = '2026-10'")
        self.store.db.commit()
        changes = json.loads(self.call(
            "GET", "/compare?format=json", "r-token")[1])
        self.assertEqual(changes["ingested_at"], "2026-11-10 20:00:00")

    @unittest.skipUnless(Image, "Pillow is not installed")
    def test_a_broken_font_answers_500_for_the_image_only(self):
        """The page still renders (without dimensions); the image says why."""
        self.two_seasons()
        with tempfile.NamedTemporaryFile() as bad:
            bad.write(b"not a font")
            bad.flush()
            with mock.patch.dict(os.environ, {"RAID_CARD_FONT": bad.name}):
                card._FONTS = None
                try:
                    errors = io.StringIO()
                    with contextlib.redirect_stderr(errors):
                        status, body, _ = self.fetch("/card.png", "r-token")
                    self.assertEqual(status, 500)
                    self.assertEqual(body, b"card rendering unavailable\n")
                    self.assertNotIn(bad.name, body.decode())
                    self.assertIn(bad.name, errors.getvalue())
                    status, page, _ = self.fetch("/card", "r-token")
                    self.assertEqual(status, 200)
                    page = page.decode()
                    self.assertIn("og:title", page)
                    self.assertNotIn("og:image:width", page)
                finally:
                    card._FONTS = None


class SlowConnectionTest(unittest.TestCase):
    """The accept loop keeps serving while a client stalls or trickles."""

    def start(self, threads, header_deadline, slot_timeout=1):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        store = Store(Path(directory.name) / "h.sqlite3", threads=True)
        lock = threading.Lock()

        def close():
            # Handler threads outlive shutdown(); closing the connection
            # while one of them queries it crashes SQLite.
            with lock:
                store.close()

        self.addCleanup(close)
        handler = make_handler(store, lock, "w-token", "r-token")
        handler.HEADER_DEADLINE = header_deadline

        class Limited(server.Server):
            max_threads = threads
            SLOT_TIMEOUT = slot_timeout

        self.httpd = Limited(("127.0.0.1", 0), handler)
        thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 2)
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(self.httpd.shutdown)
        self.base = f"http://127.0.0.1:{self.httpd.server_port}"

    def closed(self, sock):
        sock.settimeout(2)
        try:
            return sock.recv(1) == b""
        except ConnectionResetError:
            return True

    def test_a_trickling_request_line_is_closed(self):
        self.start(threads=2, header_deadline=0.5)
        sock = socket.create_connection(("127.0.0.1", self.httpd.server_port), 2)
        self.addCleanup(sock.close)
        started = time.monotonic()
        closed = False
        for _ in range(40):      # a byte every 0.1 s, never a full line
            try:
                sock.sendall(b"G")
            except OSError:
                closed = True
                break
            time.sleep(0.1)
        self.assertTrue(closed or self.closed(sock))
        self.assertLess(time.monotonic() - started, 3)

    def test_a_stalled_header_is_closed(self):
        self.start(threads=2, header_deadline=0.3)
        sock = socket.create_connection(("127.0.0.1", self.httpd.server_port), 2)
        self.addCleanup(sock.close)
        sock.sendall(b"GET /seasons HTTP/1.0\r\nX-Pad: ")
        time.sleep(0.6)
        self.assertTrue(self.closed(sock))

    def test_a_trickling_header_does_not_block_another_request(self):
        self.start(threads=1, header_deadline=0.6, slot_timeout=2)
        slow = socket.create_connection(("127.0.0.1", self.httpd.server_port), 2)
        self.addCleanup(slow.close)
        slow.sendall(b"GET /seasons HTTP/1.0\r\nX-Pad: ")
        stop = threading.Event()

        def trickle():
            for _ in range(30):
                if stop.wait(0.08):
                    return
                try:
                    slow.sendall(b"x")
                except OSError:
                    return

        drip = threading.Thread(target=trickle, daemon=True)
        drip.start()
        self.addCleanup(drip.join, 2)
        self.addCleanup(stop.set)
        time.sleep(0.1)
        request = urllib.request.Request(
            self.base + "/seasons",
            headers={"Authorization": "Bearer r-token"})
        with urllib.request.urlopen(request, timeout=5) as response:
            self.assertEqual(response.status, 200)
            self.assertIn(b"no seasons", response.read())
        stop.set()
        drip.join(2)
        self.assertFalse(drip.is_alive())
        self.assertTrue(self.closed(slow))


if __name__ == "__main__":
    unittest.main()
