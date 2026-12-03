# SPDX-License-Identifier: AGPL-3.0-or-later

import http.client
import io
import json
import os
import tempfile
import unittest
import urllib.error
import urllib.request
from unittest import mock

from blablalink_union_raid import cli, openbao

ADDRESS = "https://bao.example:8200"
SECRET_PATH = "apps/union-raid/production"


class Opener:
    def __init__(self, body=None, error=None):
        self.body, self.error, self.requests = body, error, []

    def open(self, request, timeout=None):
        self.requests.append(request)
        if self.error:
            raise self.error
        return io.BytesIO(json.dumps(self.body).encode())


def secret(**data):
    return {"data": {"data": data}}


def http_error(code):
    return urllib.error.HTTPError(ADDRESS, code, "x", {},
                                   io.BytesIO(b'{"errors":["secret body"]}'))


class SelectedTest(unittest.TestCase):
    def test_off_unless_asked(self):
        self.assertFalse(openbao.selected({}))
        self.assertFalse(openbao.selected({"BLABLALINK_UNION_RAID": ""}))
        self.assertFalse(openbao.selected({"BLABLALINK_UNION_RAID": "env"}))

    def test_on_for_either_spelling(self):
        self.assertTrue(openbao.selected({"BLABLALINK_UNION_RAID": "openbao"}))
        self.assertTrue(openbao.selected({"BLABLALINK-UNION-RAID": "openbao"}))

    def test_other_values_are_an_error(self):
        with self.assertRaises(openbao.OpenBaoError):
            openbao.selected({"BLABLALINK_UNION_RAID": "vault"})


class ReadSecretTest(unittest.TestCase):
    def test_reads_the_key_with_the_session_token(self):
        opener = Opener(secret(RAID_WRITE_TOKEN="w-token"))
        self.assertEqual(
            openbao.read_secret(ADDRESS, "s.session", opener, SECRET_PATH),
            "w-token")
        request = opener.requests[0]
        self.assertEqual(
            request.full_url, f"{ADDRESS}/v1/kv/data/apps/union-raid/production")
        self.assertEqual(request.get_header("X-vault-token"), "s.session")

    def test_http_is_refused_before_any_request(self):
        opener = Opener(secret(RAID_WRITE_TOKEN="x"))
        for address in ("http://bao.example:8200", "https://u:p@bao.example",
                        "https://bao.example/path", "bao.example",
                        "https://bao.example?", "https://bao.example#",
                        "https://@bao.example", "https://bao.example:99999",
                        "https://bao.example\n", "https://bao.example ",
                        "https://[bad"):
            with self.assertRaises(openbao.OpenBaoError):
                openbao.read_secret(address, "t", opener, SECRET_PATH)
        self.assertEqual(opener.requests, [])

    def test_path_is_checked(self):
        with self.assertRaises(openbao.OpenBaoError):
            openbao.read_secret(ADDRESS, "t", Opener(), "../sys/x")

    def test_errors_say_what_to_do_and_never_show_the_body(self):
        for code, words in ((403, "session"), (404, "no secret"),
                            (500, "HTTP 500")):
            with self.assertRaises(openbao.OpenBaoError) as raised:
                openbao.read_secret(ADDRESS, "t",
                                    Opener(error=http_error(code)), SECRET_PATH)
            self.assertIn(words, str(raised.exception))
            self.assertNotIn("secret body", str(raised.exception))

    def test_missing_or_empty_key(self):
        for body in (secret(), secret(RAID_WRITE_TOKEN=""),
                     secret(RAID_WRITE_TOKEN=5), {"unexpected": 1}):
            with self.assertRaises(openbao.OpenBaoError):
                openbao.read_secret(ADDRESS, "t", Opener(body), SECRET_PATH)

    def test_the_error_lists_key_names_but_never_values(self):
        cases = ((secret(RAID_READ_TOKEN="topsecret"), "missing"),
                 (secret(RAID_WRITE_TOKEN="", OTHER="topsecret"), "empty"),
                 (secret(RAID_WRITE_TOKEN="   "), "empty"),
                 (secret(RAID_WRITE_TOKEN=5), "int"),
                 (secret(**{"RAID_WRITE_TOKEN ": "topsecret"}), "missing"))
        for body, kind in cases:
            with self.assertRaises(openbao.OpenBaoError) as raised:
                openbao.read_secret(ADDRESS, "t", Opener(body), SECRET_PATH)
            message = str(raised.exception)
            self.assertIn(f"({kind})", message)
            self.assertIn("keys found:", message)
            self.assertNotIn("topsecret", message)
        # a key with a stray space is visible in the quoted name
        self.assertIn("'RAID_WRITE_TOKEN '", message)

    def test_connection_failure(self):
        with self.assertRaises(openbao.OpenBaoError):
            openbao.read_secret(ADDRESS, "t", Opener(error=OSError("down")),
                                SECRET_PATH)

    def test_a_deleted_secret_is_an_error(self):
        for body in ({"data": {"data": None}}, {"data": {"data": []}},
                     {"data": None}, []):
            with self.assertRaises(openbao.OpenBaoError):
                openbao.read_secret(ADDRESS, "t", Opener(body), SECRET_PATH)

    def test_a_malformed_http_answer_never_shows_its_line(self):
        for error in (http.client.BadStatusLine("SECRET"),
                      http.client.IncompleteRead(b"SECRET")):
            with self.assertRaises(openbao.OpenBaoError) as raised:
                openbao.read_secret(ADDRESS, "t", Opener(error=error),
                                    SECRET_PATH)
            self.assertNotIn("SECRET", str(raised.exception))


class BuildOpenerTest(unittest.TestCase):
    def test_the_opener_has_no_proxies_and_no_redirects(self):
        env = {"http_proxy": "http://127.0.0.1:9",
               "https_proxy": "http://127.0.0.1:9", "no_proxy": ""}
        with mock.patch.dict(os.environ, env, clear=True):
            opener = openbao.build_opener()
        self.assertTrue(any(isinstance(handler, openbao.NoRedirect)
                            for handler in opener.handlers))
        self.assertFalse(any(isinstance(handler, urllib.request.ProxyHandler)
                             for handler in opener.handlers))
        self.assertTrue(any(isinstance(handler, urllib.request.HTTPSHandler)
                            for handler in opener.handlers))

    def test_a_missing_ca_file_is_a_clean_error(self):
        with self.assertRaises(openbao.OpenBaoError):
            openbao.build_opener("/no/such/ca.pem")


class WriteTokenTest(unittest.TestCase):
    def test_with_a_session_it_reads_the_secret(self):
        environ = {"BAO_ADDR": ADDRESS, "BAO_TOKEN": "s.t",
                   openbao.PATH: SECRET_PATH}
        opener = Opener(secret(RAID_WRITE_TOKEN="w-token"))
        self.assertEqual(openbao.write_token(environ, opener), "w-token")

    def test_without_a_session_or_helper_it_explains(self):
        with self.assertRaises(openbao.OpenBaoError) as raised:
            openbao.write_token({openbao.PATH: SECRET_PATH}, Opener())
        self.assertIn("openbao-session", str(raised.exception))

    def test_the_path_is_required_and_checked_before_any_login(self):
        execute = mock.Mock()
        with tempfile.NamedTemporaryFile() as helper:
            with self.assertRaises(openbao.OpenBaoError) as raised:
                openbao.write_token({openbao.HELPER: helper.name},
                                    Opener(), execute)
        self.assertIn(openbao.PATH, str(raised.exception))
        execute.assert_not_called()

    def test_the_path_comes_from_the_environment(self):
        environ = {"BAO_ADDR": ADDRESS, "BAO_TOKEN": "s.t",
                   openbao.PATH: "apps/other/path"}
        opener = Opener(secret(RAID_WRITE_TOKEN="w"))
        openbao.write_token(environ, opener)
        self.assertTrue(opener.requests[0].full_url.endswith(
            "/v1/kv/data/apps/other/path"))

    def test_without_a_session_it_restarts_under_the_helper(self):
        with tempfile.NamedTemporaryFile() as helper:
            execute = mock.Mock()
            environ = {openbao.HELPER: helper.name,
                       openbao.PATH: SECRET_PATH}
            with mock.patch("sys.argv", ["blablalink-union-raid", "push",
                                         "--season", "S47"]):
                with self.assertRaises(openbao.OpenBaoError):
                    openbao.write_token(environ, Opener(), execute)
            python, argv, child = execute.call_args[0]
            self.assertEqual(argv[:3], [python, helper.name, "--"])
            self.assertEqual(argv[3:], [python, "-m", "blablalink_union_raid",
                                        "push", "--season", "S47"])
            self.assertEqual(child[openbao.STARTED], "1")

    def test_a_helper_that_does_not_set_a_session_is_not_rerun(self):
        with tempfile.NamedTemporaryFile() as helper:
            execute = mock.Mock()
            environ = {openbao.HELPER: helper.name,
                       openbao.PATH: SECRET_PATH, openbao.STARTED: "1"}
            with self.assertRaises(openbao.OpenBaoError) as raised:
                openbao.write_token(environ, Opener(), execute)
            execute.assert_not_called()
        self.assertIn("BAO_ADDR", str(raised.exception))

    def test_a_tilde_in_the_helper_path_is_expanded(self):
        with tempfile.TemporaryDirectory() as home:
            helper = os.path.join(home, "openbao-session")
            open(helper, "w").close()
            execute = mock.Mock()
            environ = {openbao.HELPER: "~/openbao-session",
                       openbao.PATH: SECRET_PATH}
            with mock.patch.dict(os.environ, {"HOME": home}), \
                    mock.patch("sys.argv", ["blablalink-union-raid", "push"]):
                with self.assertRaises(openbao.OpenBaoError):
                    openbao.write_token(environ, Opener(), execute)
            self.assertEqual(execute.call_args[0][1][1], helper)

    def test_a_missing_helper_file_is_named_in_the_error(self):
        with self.assertRaises(openbao.OpenBaoError) as raised:
            openbao.write_token({openbao.HELPER: "/no/such/helper",
                                 openbao.PATH: SECRET_PATH}, Opener())
        self.assertIn("/no/such/helper", str(raised.exception))

    def test_a_missing_helper_file_is_not_executed(self):
        execute = mock.Mock()
        with self.assertRaises(openbao.OpenBaoError):
            openbao.write_token({openbao.HELPER: "/no/such/helper",
                                 openbao.PATH: SECRET_PATH}, Opener(), execute)
        execute.assert_not_called()


class CliTokenTest(unittest.TestCase):
    def test_env_token_is_the_default(self):
        with mock.patch.dict(os.environ, {"RAID_WRITE_TOKEN": "from-env"},
                             clear=True):
            self.assertEqual(cli.write_token(), "from-env")

    def test_openbao_wins_when_selected(self):
        env = {"RAID_WRITE_TOKEN": "from-env",
               "BLABLALINK_UNION_RAID": "openbao"}
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(openbao, "write_token",
                                  return_value=" from-bao\n"):
            self.assertEqual(cli.write_token(), "from-bao")

    def test_openbao_problems_become_a_clean_exit(self):
        env = {"BLABLALINK_UNION_RAID": "openbao",
               openbao.PATH: SECRET_PATH}
        with mock.patch.dict(os.environ, env, clear=True):
            with self.assertRaises(SystemExit) as raised:
                cli.write_token()
        self.assertIn("openbao-session", str(raised.exception))
        env = {"BLABLALINK_UNION_RAID": "openbao"}
        with mock.patch.dict(os.environ, env, clear=True):
            with self.assertRaises(SystemExit) as raised:
                cli.write_token()
        self.assertIn(openbao.PATH, str(raised.exception))


if __name__ == "__main__":
    unittest.main()
