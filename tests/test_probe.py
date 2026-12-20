import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import fetch_and_map as F  # noqa: E402
import matching as M  # noqa: E402
from test_matching import catalog  # noqa: E402


class Probe(unittest.TestCase):
    def test_a_page_the_sitemap_lacks_is_found(self):
        page = '<script>{"id":"churchill-brothers","h":"' + "ab" * 36 + '"}</script>'

        def fake(url, referer=None, timeout=20):
            if url == "https://football-logos.cc/india/churchill-brothers/":
                return page.encode()
            raise OSError("404")

        old = F.http_get
        F.http_get = fake
        self.addCleanup(setattr, F, "http_get", old)
        teams = {
            "1": {"name": "Churchill Brothers", "short": "", "country_hint": "india", "national": False},
            "2": {"name": "Atlantis", "short": "", "country_hint": None, "national": True},
            "3": {"name": "Nowhere FC", "short": "", "country_hint": None, "national": False},
        }
        found = F.probe_unmatched({k: {} for k in teams}, teams, {}, M.Index(catalog()), 0, 10)
        self.assertEqual(found, {"1": "india/churchill-brothers"})

    def test_the_budget_is_respected(self):
        asked = []

        def fake(url, referer=None, timeout=20):
            asked.append(url)
            raise OSError("404")

        old = F.http_get
        F.http_get = fake
        self.addCleanup(setattr, F, "http_get", old)
        teams = {str(i): {"name": f"Club {i}", "short": "", "country_hint": "india", "national": False} for i in range(30)}
        F.probe_unmatched({k: {} for k in teams}, teams, {}, M.Index(catalog()), 0, 5)
        self.assertEqual(len(asked), 5)


if __name__ == "__main__":
    unittest.main()
