# SPDX-License-Identifier: AGPL-3.0-or-later

from http.cookiejar import Cookie
import contextlib
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import threading
import types
import unittest
from unittest import mock
import urllib.error
import warnings

from blablalink_union_raid import api as api_module
from blablalink_union_raid import cli
from blablalink_union_raid.cli import (choose_season, clean_token,
                                       season_id_of, season_name)
from blablalink_union_raid.api import (ApiError, Client, browser_cookies,
                                       is_running)


def cookie(name, domain=".blablalink.com"):
    return Cookie(0, name, "v", None, False, domain, True, True,
                  "/", True, True, None, False, None, None, {})


def cookies_file(path, lines):
    with open(path, "w", encoding="utf-8") as stream:
        stream.write("# Netscape HTTP Cookie File\n")
        stream.writelines(line + "\n" for line in lines)


class CookieFileTest(unittest.TestCase):
    def test_only_blablalink_domains_are_kept(self):
        with tempfile.TemporaryDirectory() as home:
            path = os.path.join(home, "cookies.txt")
            cookies_file(path, [
                "127.0.0.1\tFALSE\t/\tFALSE\t0\tlocal\tv",
                ".other.invalid\tTRUE\t/\tFALSE\t0\tother\tv",
                ".blablalink.com\tTRUE\t/\tTRUE\t0\tsession\tv",
                "api.blablalink.com\tFALSE\t/\tTRUE\t0\tapi\tv",
            ])
            client = Client(cookies_path=path)
        self.assertEqual(sorted(c.domain for c in client.jar),
                         [".blablalink.com", "api.blablalink.com"])

    def test_a_non_utf8_cookie_file_is_a_clean_error(self):
        with tempfile.TemporaryDirectory() as home:
            path = os.path.join(home, "cookies.txt")
            with open(path, "wb") as stream:
                stream.write(b"# Netscape HTTP Cookie File\n\xff\xfe\n")
            with self.assertRaises(ApiError):
                Client(cookies_path=path)

    def test_a_malformed_file_does_not_echo_its_line(self):
        with tempfile.TemporaryDirectory() as home:
            path = os.path.join(home, "cookies.txt")
            cookies_file(path, [
                "blablalink.com\tTRUE\t/\tTRUE\t0\tSECRET_COOKIE_999\tv"])
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                with self.assertRaises(ApiError) as raised:
                    Client(cookies_path=path)
        self.assertNotIn("SECRET_COOKIE_999", str(raised.exception))


class RedirectTest(unittest.TestCase):
    class Handler(BaseHTTPRequestHandler):
        requests = []

        def do_POST(self):
            type(self).requests.append(self.path)
            self.send_response(302)
            self.send_header("Location", "https://elsewhere.invalid/secret")
            self.end_headers()

        def log_message(self, *args):
            pass

    def test_a_redirect_is_an_error_and_is_not_followed(self):
        RedirectTest.Handler.requests = []
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), RedirectTest.Handler)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        try:
            with tempfile.TemporaryDirectory() as home:
                path = os.path.join(home, "cookies.txt")
                cookies_file(path, [])
                client = Client(cookies_path=path)
                with mock.patch.object(
                        api_module, "API",
                        f"http://127.0.0.1:{httpd.server_port}"):
                    with self.assertRaises(ApiError) as raised:
                        client.call("GetMyGuildInfo", {})
        finally:
            httpd.shutdown()
            httpd.server_close()
        self.assertIn("302", str(raised.exception))
        self.assertNotIn("elsewhere", str(raised.exception))
        self.assertEqual(RedirectTest.Handler.requests, ["/GetMyGuildInfo"])


class FakeClient(Client):
    def __init__(self, card):
        self.card = card
        self.sent = []

    def call(self, endpoint, params):
        self.sent.append((endpoint, params))
        if endpoint == "GetMyGuildInfo":
            return {"code": 0, "data": {"card": self.card}}
        return {"code": 0}


class DiscoveryTest(unittest.TestCase):
    def test_finds_union_and_openid(self):
        client = FakeClient({"guild_id": 42, "nikke_area_id": 84,
                             "intl_open_id": "29080-777"})
        client.current_season()
        self.assertEqual(client.sent[1][1], {
            "guild_id": "42", "nikke_area_id": 84, "intl_open_id": "777"})

    def test_openid_is_left_out_when_unknown(self):
        client = FakeClient({"guild_id": 42, "nikke_area_id": 84})
        client.current_season()
        self.assertNotIn("intl_open_id", client.sent[1][1])

    def test_given_values_win(self):
        client = FakeClient({"guild_id": 42, "nikke_area_id": 84})
        client.past_season("7", 9, "S1")
        self.assertEqual([e for e, _ in client.sent],
                         ["GetUnionRaidDataOfGuildSeason",
                          "GetUnionRaidLevelDataOfGuildSeason"])

    def test_no_union(self):
        with self.assertRaises(ApiError):
            FakeClient(None).current_season()

    def test_a_missing_area_is_an_error(self):
        with self.assertRaises(ApiError):
            FakeClient({"guild_id": 42}).current_season()

    def test_bad_api_answers_are_clean_errors(self):
        for body in (b"<html>", b"null", b"[]"):
            client = Client.__new__(Client)
            client.timeout = 1
            client.opener = mock.Mock()
            client.opener.open.return_value = io.BytesIO(body)
            with self.assertRaises(ApiError):
                client.call("GetMyGuildInfo", {})

    def test_a_connection_error_keeps_its_reason(self):
        client = Client.__new__(Client)
        client.timeout = 1
        client.opener = mock.Mock()
        client.opener.open.side_effect = urllib.error.URLError("dns failure")
        with self.assertRaises(ApiError) as raised:
            client.call("GetMyGuildInfo", {})
        self.assertIn("dns failure", str(raised.exception))

    def test_no_union_explains_the_linked_account(self):
        client = Client.__new__(Client)
        client.call = mock.Mock(return_value={"code": 0, "data": {"card": {}}})
        with self.assertRaises(ApiError) as raised:
            client.my_union()
        self.assertIn("game account linked on blablalink.com",
                      str(raised.exception))

    def test_non_dict_data_is_a_clean_error(self):
        for data in ([], "x", 3):
            client = Client.__new__(Client)
            client.call = mock.Mock(return_value={"code": 0, "data": data})
            with self.assertRaises(ApiError):
                client.my_union()

    def test_a_non_numeric_area_is_a_clean_error(self):
        client = Client.__new__(Client)
        client.call = mock.Mock(return_value={"code": 0, "data": {"card": {
            "guild_id": 42, "nikke_area_id": "abc"}}})
        with self.assertRaises(ApiError):
            client.current_season()


class SeasonListTest(unittest.TestCase):
    def test_a_dropped_season_list_is_a_clean_error(self):
        with mock.patch.object(
                api_module.urllib.request, "urlopen",
                side_effect=http.client.BadStatusLine("closed")):
            with self.assertRaises(ApiError):
                api_module.season_list()


class BrowserCookiesTest(unittest.TestCase):
    def load(self, cookies):
        module = types.ModuleType("gallery_dl.cookies")
        module.load_cookies = mock.Mock(return_value=cookies)
        with mock.patch.dict(sys.modules, {
                "gallery_dl": types.ModuleType("gallery_dl"),
                "gallery_dl.cookies": module}):
            return browser_cookies("brave+kwallet:Profile 1"), module

    def test_list_becomes_a_jar(self):
        jar, module = self.load([cookie("a"), cookie("b")])
        self.assertTrue(hasattr(jar, "add_cookie_header"))
        self.assertEqual(len(jar), 2)
        module.load_cookies.assert_called_once_with(
            ("brave", "Profile 1", "kwallet", None, ".blablalink.com"))

    def test_only_blablalink_cookies_are_kept(self):
        jar, _ = self.load([cookie("a"), cookie("b", ".other.invalid")])
        self.assertEqual([c.domain for c in jar], [".blablalink.com"])

    def test_nothing_decrypted(self):
        with self.assertRaises(ApiError):
            self.load([])

    def test_a_locked_browser_database_is_an_error(self):
        module = types.ModuleType("gallery_dl.cookies")
        module.load_cookies = mock.Mock(
            side_effect=sqlite3.OperationalError("locked"))
        with mock.patch.dict(sys.modules, {
                "gallery_dl": types.ModuleType("gallery_dl"),
                "gallery_dl.cookies": module}):
            with self.assertRaises(ApiError):
                browser_cookies("brave")


class TokenTest(unittest.TestCase):
    def test_paste_framing_is_removed(self):
        self.assertEqual(clean_token("\x1b[200~abc+/=\x1b[201~\n"), "abc+/=")

    def test_bad_tokens(self):
        for bad in (None, "", "  ", "a b", "a\x07b", "a\x1b[Ab"):
            with self.assertRaises(SystemExit):
                clean_token(bad)


class SeasonNameTest(unittest.TestCase):
    def test_name_comes_from_the_season_id(self):
        self.assertEqual(season_name("1000046"), "S46")
        self.assertEqual(season_name("1000009"), "S9")
        for other in ("", "46", "abc", "1000000", "10000²"):
            self.assertIsNone(season_name(other))

    def test_id_comes_from_the_name(self):
        self.assertEqual(season_id_of("S47"), "1000047")
        self.assertEqual(season_id_of("s9"), "1000009")
        for other in (None, "", "S", "S0", "2026-10", "47", "Sx", "S²"):
            self.assertIsNone(season_id_of(other))


DAY = 24 * 60 * 60
# Like the website's list: S46 is over, S47 has started.
SEASONS = [
    {"id": 1000046, "start_ts": 1 * DAY, "end_ts": 7 * DAY,
     "caculate_ts": 10 * DAY},
    {"id": 1000047, "start_ts": 20 * DAY, "end_ts": 26 * DAY,
     "caculate_ts": 29 * DAY},
    {"id": 1000048, "start_ts": 40 * DAY, "end_ts": 46 * DAY,
     "caculate_ts": 49 * DAY},
]


class IsRunningTest(unittest.TestCase):
    def test_uses_other_calculation_names_and_the_end(self):
        now = 100 * DAY
        self.assertTrue(is_running(
            {"start_ts": 90 * DAY, "calculate_ts": 100 * DAY}, now))
        self.assertTrue(is_running(
            {"start_ts": 90 * DAY, "end_ts": 95 * DAY}, 96 * DAY))
        self.assertFalse(is_running(
            {"start_ts": 90 * DAY, "end_ts": 95 * DAY}, 97 * DAY))

    def test_needs_a_positive_start_and_a_finish(self):
        self.assertFalse(is_running({"caculate_ts": 110 * DAY}, 100 * DAY))
        self.assertFalse(is_running({"start_ts": 90 * DAY}, 100 * DAY))
        self.assertFalse(is_running(
            {"start_ts": 0, "caculate_ts": 110 * DAY}, 100 * DAY))

    def test_booleans_and_infinities_are_not_timestamps(self):
        self.assertFalse(is_running(
            {"start_ts": True, "caculate_ts": 110 * DAY}, 100 * DAY))
        self.assertFalse(is_running({"start_ts": float("inf")}, 100 * DAY))
        self.assertFalse(is_running({"start_ts": "x"}, 100 * DAY))

    def test_a_negative_calculation_time_falls_back_to_the_end(self):
        self.assertTrue(is_running(
            {"start_ts": 90 * DAY, "caculate_ts": -1,
             "end_ts": 100 * DAY}, 95 * DAY))

    def test_a_season_that_has_not_started_is_not_running(self):
        self.assertFalse(is_running(
            {"start_ts": 120 * DAY, "caculate_ts": 130 * DAY}, 100 * DAY))

    def test_an_end_before_the_start_is_not_running(self):
        self.assertFalse(is_running(
            {"start_ts": 90 * DAY, "end_ts": 89 * DAY}, 90 * DAY))


class ChooseSeasonTest(unittest.TestCase):
    def choose(self, season_id, now, seasons=SEASONS):
        with mock.patch.object(cli, "season_list", return_value=seasons):
            return choose_season(season_id, now)

    def test_a_running_season_is_read_as_the_current_one(self):
        self.assertEqual(self.choose("1000047", 21 * DAY), ("1000047", True))
        # The website keeps it current until a day after the calculation.
        self.assertEqual(self.choose("1000047", 30 * DAY),
                         ("1000047", True))

    def test_a_finished_season_is_read_as_a_past_one(self):
        self.assertEqual(self.choose("1000046", 21 * DAY), ("1000046", False))
        self.assertEqual(self.choose("1000047", 30 * DAY + 1),
                         ("1000047", False))

    def test_without_an_id_the_newest_started_season(self):
        self.assertEqual(self.choose(None, 21 * DAY), ("1000047", True))
        self.assertEqual(self.choose(None, 35 * DAY), ("1000047", False))
        self.assertEqual(self.choose(None, 0), (None, True))

    def test_an_unlisted_id_is_read_as_a_past_season(self):
        self.assertEqual(self.choose("7", 21 * DAY), ("7", False))

    def test_without_the_list_the_old_behaviour(self):
        err = io.StringIO()
        with mock.patch.object(cli, "season_list",
                               side_effect=ApiError("no list")), \
                contextlib.redirect_stderr(err):
            self.assertEqual(choose_season("1000047", 21 * DAY),
                             ("1000047", False))
            self.assertEqual(choose_season(None, 21 * DAY), (None, True))
        self.assertIn("no list", err.getvalue())


class PushTest(unittest.TestCase):
    def run_push(self, response, *options, now=21 * DAY):
        calls = []

        class Fetching(Client):
            def __init__(self, *args, **kwargs):
                pass

            def current_season(self, *args):
                calls.append(("current",))
                return response

            def past_season(self, guild_id, area_id, season_id):
                calls.append(("past", season_id))
                return response

        args = cli.build_parser().parse_args([
            "push", "--url", "https://raid.example",
            *(options or ("--season", "S47")),
            "--cookies-from-browser", "brave"])
        out = io.StringIO()
        with mock.patch.object(cli, "Client", Fetching), \
                mock.patch.object(cli, "season_list", return_value=SEASONS), \
                mock.patch.object(cli.time, "time", return_value=now), \
                mock.patch.object(cli, "send") as send, \
                mock.patch.dict(os.environ, {"RAID_WRITE_TOKEN": "t"}), \
                contextlib.redirect_stdout(out):
            cli.cmd_push(args)
        self.calls = calls
        return send, out.getvalue()

    def season(self):
        return {"GetUnionRaidData": cli.load(
            Path(__file__).parent / "fixtures" / "season.json")}

    def test_the_running_season_by_id_uses_the_current_request(self):
        send, _ = self.run_push(self.season(), "--season-id", "1000047")
        self.assertEqual(self.calls, [("current",)])
        self.assertEqual(send.call_args[0][2], "S47")

    def test_a_name_picks_its_season(self):
        self.run_push(self.season(), "--season", "S47")
        self.assertEqual(self.calls, [("current",)])
        # Once S48 has started, S47 is a past season.
        self.run_push(self.season(), "--season", "S47", now=41 * DAY)
        self.assertEqual(self.calls, [("past", "1000047")])

    def test_without_a_name_the_newest_season(self):
        send, _ = self.run_push(self.season(), "--force", now=41 * DAY)
        self.assertEqual(self.calls, [("current",)])
        self.assertEqual(send.call_args[0][2], "S48")

    def test_a_lowercase_name_is_stored_in_upper_case(self):
        send, _ = self.run_push(self.season(), "--season", "s47")
        self.assertEqual(send.call_args[0][2], "S47")

    def test_empty_season_is_not_sent_and_does_not_fail(self):
        send, text = self.run_push({"GetUnionRaidData": {
            "code": 0, "data": {"participate_data": []}}})
        send.assert_not_called()
        self.assertIn("nothing pushed", text)

    def test_a_season_with_runs_is_sent(self):
        data = cli.load(Path(__file__).parent / "fixtures" / "season.json")
        send, _ = self.run_push({"GetUnionRaidData": data})
        send.assert_called_once()


if __name__ == "__main__":
    unittest.main()
