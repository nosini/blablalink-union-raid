# SPDX-License-Identifier: AGPL-3.0-or-later

"""Character names for the squads: the CDN paths and the name tables."""

import unittest

from blablalink_union_raid import api, characters


class ResourceUrlTest(unittest.TestCase):
    def test_the_season_list_path_matches_the_site(self):
        # the one address taken from the site as it ran
        self.assertEqual(characters.resource_url("/raid/raid_list.json"),
                         api.SEASON_LIST)

    def test_the_character_files(self):
        self.assertEqual(characters.ID_MAP,
                         "https://sg-tools-cdn.blablalink.com/kx-19/"
                         "bc64a706accd3c7ec1f9a9f2afd8f1bc.json")
        self.assertEqual(characters.NAME_LIST,
                         "https://sg-tools-cdn.blablalink.com/yl-57/hd-03/"
                         "1bf030193826e243c2e195f951a4be00.json")


ID_MAP = [{"id": 110201, "resource_id": 102, "name_code": 5001},
          {"id": 110202, "resource_id": 102, "name_code": 5001},
          {"id": 220101, "resource_id": 201, "name_code": 5002},
          {"id": 330101, "resource_id": 999},         # not in the list
          "junk", {"id": True, "resource_id": 102}]
NAME_LIST = [{"resource_id": 102, "name_localkey": {"name": "Maxwell"}},
             {"resource_id": "201", "name_localkey": {"name": " Liter "}},
             {"resource_id": 300, "name_localkey": {"name": ""}},
             {"resource_id": 301, "name_localkey": "x"}, None]


class NamesTest(unittest.TestCase):
    def test_a_tid_maps_through_its_resource_id(self):
        self.assertEqual(characters.names(ID_MAP, NAME_LIST),
                         {110201: "Maxwell", 110202: "Maxwell",
                          220101: "Liter"})

    def test_other_shapes_give_no_names(self):
        self.assertEqual(characters.names({}, None), {})
        self.assertEqual(characters.names([1, 2], ["x"]), {})

    def test_long_names_are_cut(self):
        found = characters.names(
            [{"id": 1, "resource_id": 1}],
            [{"resource_id": 1, "name_localkey": {"name": "x" * 500}}])
        self.assertEqual(len(found[1]), characters.NAME_CHARS)

    def test_names_are_plain_text(self):
        found = characters.names(
            [{"id": 1, "resource_id": 1}, {"id": 2, "resource_id": 2}],
            [{"resource_id": 1, "name_localkey": {"name": "Ra\u202epi\n x"}},
             {"resource_id": 2, "name_localkey": {"name": "\u200b\x1b"}}])
        self.assertEqual(found, {1: "Rapi x"})

    def test_a_team_is_in_slot_order(self):
        known = characters.names(ID_MAP, NAME_LIST)
        squad = [{"slot": 2, "tid": 220101}, {"slot": 1, "tid": 110201},
                 {"slot": 3, "tid": 42}, {"slot": 4}, "junk"]
        self.assertEqual(characters.team(squad, known),
                         ["Maxwell", "Liter", "#42"])


if __name__ == "__main__":
    unittest.main()
