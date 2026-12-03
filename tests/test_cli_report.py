# SPDX-License-Identifier: AGPL-3.0-or-later

"""The CLI's report input checks."""

import argparse
import contextlib
import io
import json
import os
from pathlib import Path
import tempfile
import unittest

from blablalink_union_raid import cli

FIXTURES = Path(__file__).parent / "fixtures"


class ReportTest(unittest.TestCase):
    def run_cli(self, *args):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            cli.main(list(args))
        return out.getvalue()

    def test_compare_help_names_the_default_by_name(self):
        parser = cli.build_parser()
        sub = next(action for action in parser._actions
                   if isinstance(action, argparse._SubParsersAction))
        help_text = next(choice.help for choice in sub._choices_actions
                         if choice.dest == "compare")
        self.assertIn("the last two by name", help_text)
        self.assertNotIn("last two added", help_text)

    def test_a_day_below_one_is_an_error(self):
        for day in ("0", "-1"):
            with self.assertRaises(SystemExit) as raised:
                self.run_cli("report", str(FIXTURES / "season.json"),
                             "--day", day)
            self.assertIn("--day", str(raised.exception))

    def test_a_member_id_matches_ignoring_case(self):
        data = json.loads((FIXTURES / "season.json").read_text())
        text = json.dumps(data).replace('"o1"', '"Ab-1"')
        with tempfile.TemporaryDirectory() as home:
            path = os.path.join(home, "raid.json")
            with open(path, "w", encoding="utf-8") as stream:
                stream.write(text)
            out = self.run_cli("report", path, "--member", "aB-1",
                               "--format", "json")
        self.assertEqual([m["member"] for m in json.loads(out)], ["Alice"])

    def test_invalid_json_is_a_clean_error(self):
        with tempfile.TemporaryDirectory() as home:
            path = os.path.join(home, "raid.json")
            with open(path, "w", encoding="utf-8") as stream:
                stream.write("{not json")
            with self.assertRaises(SystemExit) as raised:
                self.run_cli("report", path)
        self.assertTrue(str(raised.exception).startswith("error:"))
        self.assertIn("can't read", str(raised.exception))

    def test_a_missing_file_is_a_clean_error(self):
        with self.assertRaises(SystemExit) as raised:
            self.run_cli("report", "/no/such/raid.json")
        self.assertTrue(str(raised.exception).startswith("error:"))


if __name__ == "__main__":
    unittest.main()
