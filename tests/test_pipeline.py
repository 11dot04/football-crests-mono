import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import audit  # noqa: E402
import matching as M  # noqa: E402
from test_matching import catalog  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]


def t(tid, name, hint=None, national=False):
    return {"id": tid, "name": name, "short": "", "slug": "", "country_hint": hint, "national": national, "leagues": []}


class Pipeline(unittest.TestCase):
    def test_the_old_wrong_crests_do_not_come_back(self):
        index = M.Index(catalog())
        teams = {x["id"]: x for x in [
            t("359", "Arsenal", "england"), t("360", "Manchester United", "england"), t("382", "Manchester City", "england"),
            t("86", "Real Madrid", "spain"), t("1068", "Atlético Madrid", "spain"), t("110", "Inter Milan", "italy"),
            t("103", "AC Milan", "italy"), t("261", "Dundee", "scotland"), t("264", "Dundee United", "scotland"),
            t("190", "New York Red Bulls", "usa"), t("17606", "New York City FC", "usa"), t("225", "Santos Laguna", "mexico"),
            t("2674", "Santos", "brazil"), t("7672", "Lugano"), t("10", "Huracán", "argentina"),
            t("164", "Spain", national=True), t("660", "United States", national=True),
        ]}
        mapping, unmatched, results, problems = M.map_teams(teams, index, {}, set(), {})
        # no two teams on one crest
        self.assertEqual(len(mapping.values()), len(set(mapping.values())))
        self.assertEqual(mapping["360"], "england/manchester-united")
        self.assertEqual(mapping["382"], "england/manchester-city")
        self.assertEqual(mapping["86"], "spain/real-madrid")
        self.assertEqual(mapping["110"], "italy/inter")
        self.assertEqual(mapping["264"], "scotland/dundee-united")
        self.assertEqual(mapping["190"], "usa/new-york-red-bulls")
        self.assertEqual(mapping["225"], "mexico/santos-laguna")
        self.assertEqual(mapping["164"], "spain/spain-national-team")
        self.assertEqual(mapping["660"], "usa/usa-national-team")
        # Lugano has no league country and exists twice: it waits for an alias instead of taking the first one
        self.assertNotIn("7672", mapping)
        self.assertIn("ambiguous", unmatched["7672"]["reason"])
        # Huracan is not in the Argentine folder of this catalogue only if we remove it; here it is
        self.assertEqual(mapping["10"], "argentina/huracan")
        self.assertEqual(problems, [])

    def test_aliases_fix_what_the_matcher_cannot(self):
        index = M.Index(catalog())
        teams = {"7672": t("7672", "Lugano")}
        mapping, unmatched, _, problems = M.map_teams(teams, index, {"7672": "switzerland/lugano"}, set(), {})
        self.assertEqual(mapping["7672"], "switzerland/lugano")
        self.assertEqual(problems, [])

    def test_stale_mappings_survive_only_when_harmless(self):
        index = M.Index(catalog())
        existing = {"1": "england/arsenal", "2": "england/no-longer-there", "3": "england/manchester-united"}
        teams = {"360": t("360", "Manchester United", "england")}
        mapping, *_ = M.map_teams(teams, index, {}, set(), existing)
        self.assertEqual(mapping["1"], "england/arsenal")          # not fetched this time: kept
        self.assertNotIn("2", mapping)                              # crest left the catalogue: dropped
        self.assertNotIn("3", mapping)                              # the real owner of that crest now has it
        self.assertEqual(mapping["360"], "england/manchester-united")

    def test_two_stale_ids_on_one_crest_are_both_dropped(self):
        index = M.Index(catalog())
        existing = {"311": "england/oxford-city", "4489": "england/oxford-city", "1": "england/arsenal"}
        mapping, *_ = M.map_teams({}, index, {}, set(), existing)
        self.assertEqual(mapping, {"1": "england/arsenal"})
        mapping, *_ = M.map_teams({}, index, {}, {"england/oxford-city"}, existing)
        self.assertEqual(set(mapping), {"1", "311", "4489"})

    def test_report(self):
        mapping = {"1": "a/x", "2": "a/x", "3": "b/y"}
        teams = {"1": {"name": "One"}, "2": {"name": "Two"}, "3": {"name": "Three"}}
        rep = audit.build_report(mapping, teams, {}, [{"id": "9", "alias": "q/z", "did_you_mean": []}], set(),
                                 {"sau.1": {"teams": 0, "error": "404"}}, {"3": "c/z"}, ROOT / "no-such-dir")
        self.assertIn("a/x", rep["blocking"]["two_teams_one_crest"])
        self.assertIn("bad_aliases", rep["blocking"])
        self.assertIn("sau.1", rep["blocking"]["leagues_with_no_teams"])
        self.assertEqual(rep["check_these"]["changed_since_last_run"][0]["id"], "3")

    def test_the_shipped_files_are_well_formed(self):
        aliases = json.loads((ROOT / "mappings" / "aliases.json").read_text())
        for k, v in aliases.items():
            if k.startswith("_"):
                continue
            self.assertTrue(k.isdigit(), k)
            self.assertEqual(v.count("/"), 1, v)
            self.assertEqual(v, v.lower(), v)
        self.assertIsInstance(json.loads((ROOT / "mappings" / "shared.json").read_text()), list)


if __name__ == "__main__":
    unittest.main()
