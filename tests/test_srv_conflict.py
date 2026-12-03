# SPDX-License-Identifier: AGPL-3.0-or-later

"""A rejected push must not write its answer while holding the DB lock."""

from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import sqlite3
import tempfile
import threading
import unittest
import urllib.error
import urllib.request

from blablalink_union_raid.history import Store
from blablalink_union_raid.model import parse
from blablalink_union_raid.server import make_handler

FIXTURES = Path(__file__).parent / "fixtures"


class ConflictTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        fixture = json.loads((FIXTURES / "season.json").read_text())
        rows = fixture["data"]["participate_data"]
        del rows[2:]
        self.small = json.dumps(fixture).encode()
        self.store = Store(Path(self.tmp.name) / "h.sqlite3")
        self.store.save("S1", parse(json.loads(
            (FIXTURES / "season.json").read_text())))
        self.store.db.close()
        self.store.db = sqlite3.connect(self.store.path,
                                        check_same_thread=False)
        self.lock = threading.Lock()
        handler = make_handler(self.store, self.lock, "w-token", "r-token")
        locked = self.locked = []

        class Checking(handler):
            def reply(self, status, text, *args, **kwargs):
                if status == 409:
                    locked.append(self.server_lock.locked())
                return super().reply(status, text, *args, **kwargs)

        Checking.server_lock = self.lock
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Checking)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.httpd.server_port}"

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.store.close()

    def test_the_conflict_answer_is_written_outside_the_lock(self):
        request = urllib.request.Request(
            self.base + "/seasons/S1", method="PUT", data=self.small,
            headers={"Authorization": "Bearer w-token"})
        with self.assertRaises(urllib.error.HTTPError) as raised:
            urllib.request.urlopen(request)
        self.assertEqual(raised.exception.code, 409)
        self.assertEqual(self.locked, [False])


if __name__ == "__main__":
    unittest.main()
