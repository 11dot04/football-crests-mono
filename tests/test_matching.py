import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import matching as M  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]

# A small stand-in for the catalogue: the slugs that really are in mappings/espn.json, plus the ones the old matcher got wrong.
EXTRA = [
    "england/manchester-united", "spain/real-madrid", "italy/inter", "usa/new-york-red-bulls", "usa/new-york-city-fc",
    "mexico/santos-laguna", "brazil/santos", "scotland/dundee", "scotland/dundee-united", "argentina/huracan",
    "uruguay/huracan-fc", "argentina/lugano", "switzerland/lugano", "czech-republic/sparta-praha",
    "czech-republic/slavia-praha", "germany/fc-koln", "spain/deportivo-alaves", "italy/como", "usa/los-angeles-fc",
    "brazil/atletico-mineiro", "belgium/gent", "austria/lask", "turkey/istanbul-basaksehir", "turkey/istanbulspor",
    "netherlands/excelsior-rotterdam", "denmark/fc-helsingor", "mexico/pumas-unam", "england/arsenal-women",
    "spain/spain-national-team", "usa/usa-national-team", "turkey/turkey-national-team",
    "czech-republic/czech-republic-national-team", "dr-congo/dr-congo-national-team", "ivory-coast/ivory-coast-national-team",
    "england/england-national-team", "england/england-women-national-team", "england/newcastle", "england/west-ham",
    "germany/mainz-05", "spain/celta", "argentina/san-lorenzo-de-almagro", "england/oxford-united", "england/oxford-city",
]


def catalog():
    mapped = set(json.loads((ROOT / "mappings" / "espn.json").read_text()).values())
    return sorted(mapped | set(EXTRA))


def team(name, hint=None, short=None, national=False):
    return {"name": name, "short": short, "slug": None, "country_hint": hint, "national": national}


class Matching(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.index = M.Index(catalog())

    def key(self, *a, **k):
        return M.match_team(team(*a, **k), self.index)["key"]

    def test_the_old_collisions(self):
        self.assertEqual(self.key("Manchester United", "england"), "england/manchester-united")
        self.assertEqual(self.key("Manchester City", "england"), "england/manchester-city")
        self.assertEqual(self.key("Real Madrid", "spain"), "spain/real-madrid")
        self.assertEqual(self.key("Atlético Madrid", "spain"), "spain/atletico-madrid")
        self.assertEqual(self.key("Inter Milan", "italy"), "italy/inter")
        self.assertEqual(self.key("AC Milan", "italy"), "italy/milan")
        self.assertEqual(self.key("Dundee United", "scotland"), "scotland/dundee-united")
        self.assertEqual(self.key("Dundee", "scotland"), "scotland/dundee")
        self.assertEqual(self.key("New York Red Bulls", "usa"), "usa/new-york-red-bulls")
        self.assertEqual(self.key("New York City FC", "usa"), "usa/new-york-city-fc")
        self.assertEqual(self.key("Santos Laguna", "mexico"), "mexico/santos-laguna")
        self.assertEqual(self.key("Santos", "brazil"), "brazil/santos")

    def test_a_missing_crest_is_unmatched_not_a_neighbour(self):
        idx = M.Index([k for k in catalog() if k != "england/manchester-united"])
        r = M.match_club(team("Manchester United", "england"), idx)
        self.assertIsNone(r["key"])
        idx = M.Index([k for k in catalog() if k != "spain/real-madrid"])
        self.assertIsNone(M.match_club(team("Real Madrid", "spain"), idx)["key"])
        # "X United" falling back to plain "x" is allowed (Newcastle United is 'newcastle' on the site), but it is
        # flagged for review, and it loses the crest to the real X as soon as X is in the same fetch (see the collision tests)
        idx = M.Index([k for k in catalog() if k != "scotland/dundee-united"])
        r = M.match_club(team("Dundee United", "scotland"), idx)
        self.assertEqual((r["key"], r["how"]), ("scotland/dundee", "subset-soft"))

    def test_same_name_in_two_countries(self):
        r = M.match_club(team("Lugano"), self.index)
        self.assertIsNone(r["key"])
        self.assertIn("ambiguous", r["reason"])
        self.assertEqual(self.key("Lugano", "switzerland"), "switzerland/lugano")

    def test_a_league_country_never_looks_elsewhere(self):
        idx = M.Index([k for k in catalog() if k != "argentina/huracan"])
        r = M.match_club(team("Huracán", "argentina"), idx)
        self.assertIsNone(r["key"])  # uruguay/huracan-fc exists but is another club

    def test_short_names_in_the_catalogue(self):
        self.assertEqual(self.key("Newcastle United", "england"), "england/newcastle")
        self.assertEqual(self.key("West Ham United", "england"), "england/west-ham")
        self.assertEqual(self.key("Mainz", "germany"), "germany/mainz-05")
        self.assertEqual(self.key("Celta Vigo", "spain"), "spain/celta")
        self.assertEqual(self.key("San Lorenzo", "argentina"), "argentina/san-lorenzo-de-almagro")

    def test_spellings(self):
        self.assertEqual(self.key("Sparta Prague", "czech-republic"), "czech-republic/sparta-praha")
        self.assertEqual(self.key("FC Cologne", "germany"), "germany/fc-koln")
        self.assertEqual(self.key("Alavés", "spain"), "spain/deportivo-alaves")
        self.assertEqual(self.key("KAA Gent", "belgium"), "belgium/gent")

    def test_womens_and_youth_sides_are_skipped(self):
        self.assertEqual(self.key("Arsenal", "england"), "england/arsenal")
        idx = M.Index(["england/arsenal-women"])
        self.assertIsNone(M.match_club(team("Arsenal", "england"), idx)["key"])
        self.assertEqual(M.match_club(team("Arsenal Women", "england"), idx)["key"], "england/arsenal-women")

    def test_national_teams(self):
        for name, key in [("Spain", "spain/spain-national-team"), ("United States", "usa/usa-national-team"),
                          ("Türkiye", "turkey/turkey-national-team"), ("Czechia", "czech-republic/czech-republic-national-team"),
                          ("Congo DR", "dr-congo/dr-congo-national-team"), ("Ivory Coast", "ivory-coast/ivory-coast-national-team"),
                          ("England", "england/england-national-team")]:
            self.assertEqual(self.key(name, national=True), key, name)
        self.assertIsNone(self.key("Atlantis", national=True))

    def test_collisions_are_resolved_to_the_better_match(self):
        teams = {"1": {"name": "Dundee"}, "2": {"name": "Dundee United"}}
        res = {"1": {"key": "scotland/dundee", "score": 1.0, "how": "exact", "reason": "", "best_guess": ""},
               "2": {"key": "scotland/dundee", "score": 0.88, "how": "subset-soft", "reason": "", "best_guess": ""}}
        M.resolve_collisions(res, teams, set())
        self.assertEqual(res["1"]["key"], "scotland/dundee")
        self.assertIsNone(res["2"]["key"])
        self.assertIn("also claimed", res["2"]["reason"])
        self.assertEqual(M.resolve_collisions({}, {}, set()), None)

    def test_a_dead_heat_gives_nobody_the_crest(self):
        teams = {"1": {"name": "A"}, "2": {"name": "B"}}
        r = {"key": "x/y", "score": 0.92, "how": "subset", "reason": "", "best_guess": ""}
        res = {"1": dict(r), "2": dict(r)}
        M.resolve_collisions(res, teams, set())
        self.assertIsNone(res["1"]["key"])
        self.assertIsNone(res["2"]["key"])

    def test_shared_slugs_are_allowed(self):
        teams = {"1": {"name": "AFC Wimbledon"}, "2": {"name": "AFC Wimbledon"}}
        r = {"key": "england/afc-wimbledon", "score": 1.0, "how": "exact", "reason": "", "best_guess": ""}
        res = {"1": dict(r), "2": dict(r)}
        M.resolve_collisions(res, teams, {"england/afc-wimbledon"})
        self.assertEqual(res["2"]["key"], "england/afc-wimbledon")

    def test_aliases_win_and_are_checked(self):
        res = {"360": {"key": "england/manchester-city", "score": 1.0, "how": "exact", "reason": "", "best_guess": ""},
               "382": {"key": "england/manchester-city", "score": 1.0, "how": "exact", "reason": "", "best_guess": ""}}
        problems = M.apply_aliases(res, {"360": "england/manchester-united", "7": "england/no-such-club"}, self.index)
        self.assertEqual(res["360"]["key"], "england/manchester-united")
        self.assertEqual(len(problems), 1)
        self.assertEqual(problems[0]["id"], "7")
        self.assertIsNone(res["7"]["key"])


if __name__ == "__main__":
    unittest.main()
