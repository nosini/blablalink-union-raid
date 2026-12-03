# SPDX-License-Identifier: AGPL-3.0-or-later

"""The CLI's send(): where it refuses to send the write token."""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import threading
import unittest

from blablalink_union_raid import cli


class Recorder(BaseHTTPRequestHandler):
    requests = []
    redirect = False

    def do_GET(self):
        self.record()

    def do_PUT(self):
        self.record()

    def do_DELETE(self):
        self.record()

    def record(self):
        length = int(self.headers.get("Content-Length") or 0)
        self.rfile.read(length)
        type(self).requests.append((self.command, self.path,
                                    self.headers.get("Authorization")))
        if type(self).redirect:
            self.send_response(302)
            self.send_header("Location", "/redirected")
            self.end_headers()
            return
        body = b"ok\n"
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


class SendTest(unittest.TestCase):
    def setUp(self):
        Recorder.requests = []
        Recorder.redirect = False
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

    def test_http_on_loopback_is_allowed(self):
        cli.send(self.base, "DELETE", "S1", "token")
        self.assertEqual(Recorder.requests[0][1], "/seasons/S1")

    def test_a_redirect_is_not_followed(self):
        Recorder.redirect = True
        with self.assertRaises(SystemExit) as raised:
            cli.send(self.base, "PUT", "S1", "token", b"{}")
        self.assertIn("302", str(raised.exception))
        self.assertEqual([r[1] for r in Recorder.requests], ["/seasons/S1"])


if __name__ == "__main__":
    unittest.main()
