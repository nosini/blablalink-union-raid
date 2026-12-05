# SPDX-License-Identifier: AGPL-3.0-or-later

"""The CLI's send(): where it refuses to send the write token."""

import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import stat
import tempfile
import threading
import unittest
from unittest import mock
import urllib.request

from blablalink_union_raid import cli, openbao


class Recorder(BaseHTTPRequestHandler):
    requests = []
    body = b"ok\n"

    def do_GET(self):
        self.record()

    def do_PUT(self):
        self.record()

    def do_DELETE(self):
        self.record()

    def record(self):
        length = int(self.headers.get("Content-Length") or 0)
        data = self.rfile.read(length)
        type(self).requests.append((self.command, self.path,
                                    self.headers.get("Authorization"), data))
        body = type(self).body
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


class ProxyRecorder(BaseHTTPRequestHandler):
    requests = []

    def do_PUT(self):
        type(self).requests.append(self.path)
        self.send_response(502)
        self.end_headers()

    def log_message(self, *args):
        pass


class SendTest(unittest.TestCase):
    def setUp(self):
        Recorder.requests = []
        Recorder.body = b"ok\n"
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Recorder)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.httpd.server_port}"

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()

    def test_refuses_unsafe_addresses_before_any_request(self):
        for url in ("http://raid.example", "raid.example",
                    "https://user:pass@raid.example",
                    "https://raid.example?x=1", "https://raid.example#frag",
                    "https://raid.example?", "https://raid.example#",
                    "https://raid.example\n", "https://raid.example ",
                    "https://raid.example\x00", "https://[bad",
                    "https://raid.example:99999"):
            with self.assertRaises(SystemExit):
                cli.send(url, "DELETE", "S1", "token")
        self.assertEqual(Recorder.requests, [])

    def test_refuses_empty_and_dot_names(self):
        for name in ("", ".", ".."):
            with self.assertRaises(SystemExit):
                cli.send(self.base, "PUT", name, "token", b"{}")
        self.assertEqual(Recorder.requests, [])

    def test_the_season_name_is_one_encoded_path_segment(self):
        cli.send(self.base, "PUT", "a/b", "token", b"{}")
        self.assertEqual(Recorder.requests[0][:2], ("PUT", "/seasons/a%2Fb"))
        self.assertEqual(Recorder.requests[0][2], "Bearer token")

    def test_a_remark_goes_under_the_season(self):
        cli.send(self.base, "PUT", "S1", "token", b"{}", member=" a/b ")
        self.assertEqual(Recorder.requests[0][1], "/seasons/S1/remarks/a%2Fb")
        for member in ("", " ", ".", ".."):
            with self.assertRaises(SystemExit):
                cli.send(self.base, "DELETE", "S1", "token", member=member)
        self.assertEqual(len(Recorder.requests), 1)

    def test_the_remark_command(self):
        with mock.patch.dict(os.environ, {"RAID_WRITE_TOKEN": "t"}):
            cli.main(["remark", "--url", self.base, "--season", "s46",
                      "Bob", "Disconnected"])
            cli.main(["remark", "--url", self.base, "--season", "S46",
                      "--clear", "Bob"])
            cli.main(["remark", "--url", self.base, "--season", "S46",
                      "--no-runs", "Carol", "On holiday"])
            for bad in (["Bob"], ["--clear", "Bob", "text"],
                        ["--clear", "--no-runs", "Bob"]):
                with self.assertRaises(SystemExit):
                    cli.main(["remark", "--url", self.base, "--season",
                              "S46"] + bad)
        self.assertEqual([r[:2] for r in Recorder.requests],
                         [("PUT", "/seasons/S46/remarks/Bob"),
                          ("DELETE", "/seasons/S46/remarks/Bob"),
                          ("PUT", "/seasons/S46/remarks/Carol")])
        self.assertEqual(
            [json.loads(r[3]) for r in Recorder.requests if r[3]],
            [{"text": "Disconnected", "no_runs": False},
             {"text": "On holiday", "no_runs": True}])

    def test_http_on_loopback_is_allowed(self):
        cli.send(self.base, "DELETE", "S1", "token")
        self.assertEqual(Recorder.requests[0][1], "/seasons/S1")

    def test_a_loopback_request_never_uses_a_proxy(self):
        ProxyRecorder.requests = []
        proxy = ThreadingHTTPServer(("127.0.0.1", 0), ProxyRecorder)
        threading.Thread(target=proxy.serve_forever, daemon=True).start()
        try:
            url = f"http://127.0.0.1:{proxy.server_port}"
            with mock.patch.dict(os.environ, {
                    "http_proxy": url, "no_proxy": ""}, clear=True):
                cli.send(self.base, "PUT", "S1", "token", b"{}")
        finally:
            proxy.shutdown()
            proxy.server_close()
        self.assertEqual(ProxyRecorder.requests, [])
        self.assertEqual(Recorder.requests[0][1], "/seasons/S1")

    def test_a_dropped_connection_is_a_clean_error(self):
        opener = mock.Mock()
        opener.open.side_effect = http.client.RemoteDisconnected("closed")
        with mock.patch.object(cli.urllib.request, "build_opener",
                               return_value=opener):
            with self.assertRaises(SystemExit) as raised:
                cli.send(self.base, "DELETE", "S1", "token")
        self.assertIn("can't reach", str(raised.exception))

    def test_a_non_utf8_answer_does_not_crash(self):
        Recorder.body = b"\xff\xfe"
        cli.send(self.base, "DELETE", "S1", "token")

    def test_the_opener_disables_redirects_and_proxies(self):
        real = urllib.request.build_opener
        handlers, openers = [], []

        def capture(*args):
            handlers.extend(args)
            opener = real(*args)
            openers.append(opener)
            return opener

        proxy = "http://127.0.0.1:9"
        with mock.patch.object(cli.urllib.request, "build_opener",
                               side_effect=capture), \
                mock.patch.dict(os.environ, {
                    "http_proxy": proxy, "https_proxy": proxy,
                    "no_proxy": ""}, clear=True):
            cli.send(self.base, "DELETE", "S1", "token")
        self.assertTrue(any(isinstance(handler, openbao.NoRedirect)
                            for handler in handlers))
        self.assertFalse(any(
            isinstance(handler, urllib.request.ProxyHandler)
            for handler in openers[0].handlers))


class FetchOutputTest(unittest.TestCase):
    def run_fetch(self, path):
        args = cli.build_parser().parse_args([
            "fetch", "--cookies-from-browser", "brave", "-o", path])

        class Fetching(cli.Client):
            def __init__(self, *args, **kwargs):
                pass

            def current_season(self, *args):
                return {"GetUnionRaidData": {"code": 0, "data": {}}}

        with mock.patch.object(cli, "Client", Fetching), \
                mock.patch.object(cli, "season_list", return_value=[]):
            cli.cmd_fetch(args)

    def test_output_is_private_for_a_new_file(self):
        with tempfile.TemporaryDirectory() as home:
            path = os.path.join(home, "raid.json")
            self.run_fetch(path)
            self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)

    def test_output_tightens_an_existing_file(self):
        with tempfile.TemporaryDirectory() as home:
            path = os.path.join(home, "raid.json")
            open(path, "w").close()
            os.chmod(path, 0o644)
            self.run_fetch(path)
            self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)

    def test_output_to_a_non_regular_file_works(self):
        self.run_fetch("/dev/null")


class PushTest(unittest.TestCase):
    def test_a_bad_url_is_refused_before_the_token_or_a_fetch(self):
        args = cli.build_parser().parse_args([
            "push", "--url", "http://raid.example", "--season", "S46",
            "--cookies-from-browser", "brave"])
        with mock.patch.object(cli, "Client") as client, \
                mock.patch.object(cli, "write_token") as token, \
                mock.patch.object(cli, "send") as send:
            with self.assertRaises(SystemExit) as raised:
                cli.cmd_push(args)
        self.assertIn("--url", str(raised.exception))
        client.assert_not_called()
        token.assert_not_called()
        send.assert_not_called()

    def test_a_name_and_a_different_id_are_refused_before_any_call(self):
        args = cli.build_parser().parse_args([
            "push", "--url", "https://raid.example", "--season", "S46",
            "--season-id", "1000047", "--cookies-from-browser", "brave"])
        with mock.patch.object(cli, "Client") as client, \
                mock.patch.object(cli, "write_token") as token, \
                mock.patch.object(cli, "send") as send:
            with self.assertRaises(SystemExit) as raised:
                cli.cmd_push(args)
        self.assertIn("S46", str(raised.exception))
        self.assertIn("1000047", str(raised.exception))
        client.assert_not_called()
        token.assert_not_called()
        send.assert_not_called()


if __name__ == "__main__":
    unittest.main()
