# SPDX-License-Identifier: AGPL-3.0-or-later

"""The server's startup checks: no service with a missing or bad token."""

import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from blablalink_union_raid import server


class MainTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = str(Path(self.tmp.name) / "h.sqlite3")

    def run_main(self, write, read, db=None):
        env = {"RAID_WRITE_TOKEN": write, "RAID_READ_TOKEN": read,
               "RAID_DB": self.db if db is None else db}
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(server, "ThreadingHTTPServer") as httpd:
            server.main()
        return httpd

    def test_rejects_empty_whitespace_and_control_tokens(self):
        for write, read in (("", "r"), ("w", ""), ("  ", "r"), ("w\n", "r"),
                            ("w é", "r"), ("same", "same")):
            with self.subTest(write=write, read=read):
                with self.assertRaises(SystemExit):
                    self.run_main(write, read)

    def test_rejects_an_empty_database_path(self):
        with self.assertRaises(SystemExit):
            self.run_main("w", "r", "")

    def test_starts_with_valid_tokens(self):
        httpd = self.run_main("w", "r")
        httpd.return_value.serve_forever.assert_called_once()


if __name__ == "__main__":
    unittest.main()
