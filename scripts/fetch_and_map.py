#!/usr/bin/env python3
"""
Fetch team lists from ESPN's unofficial API, match them against football-logos.cc's
sitemap catalog, download source SVGs politely, and flatten them into svg/.
"""
import argparse
import difflib
import json
import re
import sys
import tempfile
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import flatten  # noqa: E402

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}

ESPN_BASE = "https://site.api.espn.com/apis/site/v2/sports/soccer"

# ESPN league slug -> preferred football-logos.cc country folder (None for international/continental)
DEFAULT_LEAGUES: dict[str, str | None] = {
    "eng.1": "england",
    "eng.2": "england",
    "eng.fa": "england",
    "eng.league_cup": "england",
    "uefa.champions": None,
    "uefa.europa": None,
    "uefa.europa.conf": None,
    "esp.1": "spain",
    "ita.1": "italy",
    "ger.1": "germany",
    "fra.1": "france",
    "ned.1": "netherlands",
    "por.1": "portugal",
    "sco.1": "scotland",
    "tur.1": "turkey",
    "usa.1": "usa",
    "bra.1": "brazil",
    "arg.1": "argentina",
    "mex.1": "mexico",
    "sau.1": "saudi-arabia",
    "ind.1": "india",
    "fifa.world": None,
}

EXCLUDED_FIRST_SEGMENTS = {
    "all", "brands", "collections", "dls", "kit-maker", "logo-history",
    "map", "national-teams", "new", "request", "submit", "tournaments",
    "wallpapers", "about", "contact", "privacy", "terms", "search",
}

STOPWORDS = {
    "fc", "cf", "sc", "ac", "as", "afc", "rc", "cd", "ud", "sd", "sv", "vfb",
    "vfl", "tsg", "rb", "fk", "sk", "bk", "if", "nk", "gnk", "ss", "ssc", "us",
    "club", "clube", "de", "la", "el", "los", "las", "the", "united", "city",
    "sporting", "atletico", "real", "inter", "olympique", "borussia",
}


def http_get(url: str, referer: str | None = None, timeout: int = 20) -> bytes:
    hdrs = dict(HEADERS)
    if referer:
        hdrs["Referer"] = referer
    req = urllib.request.Request(url, headers=hdrs)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def norm(text: str) -> str:
    s = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii")
    s = s.lower()
    s = re.sub(r"[^a-z0-9]+", " ", s).strip()
    return s


def strip_stops(text: str) -> str:
    tokens = [t for t in norm(text).split() if t not in STOPWORDS]
    return " ".join(tokens) if tokens else norm(text)


def load_sitemap_catalog(sitemap_url: str = "https://football-logos.cc/sitemap-index.xml") -> list[str]:
    """Return sorted list of 'country/slug' keys from football-logos.cc sitemap."""
    urls: list[str] = []

    def walk(url: str) -> None:
        raw = http_get(url)
        root = ET.fromstring(raw)
        ns = {"sm": "http://www.sitemaps.org/schemas/sitemap/0.9"}
        sub = root.findall("sm:sitemap/sm:loc", ns)
        if sub:
            for loc in sub:
                if loc.text:
                    walk(loc.text.strip())
            return
        for loc in root.findall("sm:url/sm:loc", ns):
            if loc.text:
                urls.append(loc.text.strip())

    walk(sitemap_url)

    keys: set[str] = set()
    for u in urls:
        parsed = urllib.parse.urlparse(u)
        parts = [p for p in parsed.path.strip("/").split("/") if p]
        if len(parts) != 2:
            continue
        country, slug = parts
        if country in EXCLUDED_FIRST_SEGMENTS:
            continue
        keys.add(f"{country}/{slug}")
    return sorted(keys)


def fetch_espn_teams(leagues: list[str]) -> dict[str, dict]:
    """Fetch team metadata keyed by ESPN numeric team ID."""
    teams: dict[str, dict] = {}
    for lg in leagues:
        url = f"{ESPN_BASE}/{lg}/teams?limit=200"
        try:
            data = json.loads(http_get(url).decode("utf-8"))
        except Exception as e:
            print(f"[espn] skip {lg}: {e}")
            continue
        for sport in data.get("sports", []):
            for league in sport.get("leagues", []):
                for entry in league.get("teams", []):
                    t = entry.get("team", entry)
                    tid = str(t.get("id", "")).strip()
                    if not tid:
                        continue
                    if tid not in teams:
                        teams[tid] = {
                            "id": tid,
                            "name": t.get("displayName") or t.get("name") or "",
                            "short": t.get("shortDisplayName") or "",
                            "slug": t.get("slug") or "",
                            "country_hint": DEFAULT_LEAGUES.get(lg),
                        }
                    elif not teams[tid]["country_hint"] and DEFAULT_LEAGUES.get(lg):
                        teams[tid]["country_hint"] = DEFAULT_LEAGUES[lg]
        time.sleep(0.2)
    return teams


def match_espn_to_catalog(
    teams: dict[str, dict],
    catalog: list[str],
    existing: dict[str, str],
) -> tuple[dict[str, str], dict[str, dict]]:
    """Match ESPN teams to 'country/slug' entries. Preserves existing manual mappings."""
    by_country: dict[str, list[tuple[str, str, str]]] = {}
    all_entries: list[tuple[str, str, str]] = []
    for key in catalog:
        country, slug = key.split("/", 1)
        n_full = norm(slug.replace("-", " "))
        n_core = strip_stops(slug.replace("-", " "))
        item = (key, n_full, n_core)
        by_country.setdefault(country, []).append(item)
        all_entries.append(item)

    mapping = dict(existing)
    unmatched: dict[str, dict] = {}

    for tid, info in sorted(teams.items(), key=lambda kv: int(kv[0]) if kv[0].isdigit() else 0):
        if tid in mapping:
            continue

        candidates_names = [info["name"], info["short"]]
        if info["slug"]:
            # ESPN slug looks like "eng.arsenal" or "usa.inter_miami"
            slug_tail = info["slug"].split(".", 1)[-1].replace("_", " ").replace("-", " ")
            candidates_names.append(slug_tail)
        cand_norms = [norm(x) for x in candidates_names if x]
        cand_cores = [strip_stops(x) for x in candidates_names if x]

        pool = by_country.get(info["country_hint"] or "", []) if info["country_hint"] else all_entries
        search_pools = [pool, all_entries] if pool is not all_entries else [all_entries]

        best_key = None
        best_score = 0.0

        for p_list in search_pools:
            for key, n_full, n_core in p_list:
                # Exact match on full or core name
                if n_full in cand_norms or n_core in cand_cores:
                    best_key = key
                    best_score = 1.0
                    break
                for cn, cc in zip(cand_norms, cand_cores):
                    s1 = difflib.SequenceMatcher(None, cn, n_full).ratio()
                    s2 = difflib.SequenceMatcher(None, cc, n_core).ratio()
                    sc = max(s1, s2)
                    if sc > best_score:
                        best_score = sc
                        best_key = key
            if best_score >= 0.88:
                break

        if best_key and best_score >= 0.86:
            mapping[tid] = best_key
        else:
            unmatched[tid] = {
                "name": info["name"],
                "country_hint": info["country_hint"],
                "best_guess": best_key,
                "score": round(best_score, 3),
            }

    return mapping, unmatched


def extract_svg_url(page_html: str, page_url: str) -> str | None:
    """Find the SVG download link on a football-logos.cc club page."""
    # Prefer explicit .svg hrefs or download links
    patterns = [
        r"""href=["']([^"']+\.svg(?:\?[^"']*)?)["']""",
        r"""href=["']([^"']*(?:download|svg)[^"']*)["'][^>]*>[^<]*SVG""",
        r"""src=["']([^"']+\.svg(?:\?[^"']*)?)["']""",
    ]
    for pat in patterns:
        for m in re.finditer(pat, page_html, re.I):
            href = m.group(1)
            if "favicon" in href.lower() or "logo-site" in href.lower():
                continue
            return urllib.parse.urljoin(page_url, href)
    return None


def download_svg(key: str) -> bytes | None:
    page_url = f"https://football-logos.cc/{key}/"
    html = http_get(page_url).decode("utf-8", errors="replace")
    svg_url = extract_svg_url(html, page_url)
    if not svg_url:
        return None
    data = http_get(svg_url, referer=page_url)
    if b"<svg" not in data[:1024].lower():
        return None
    return data


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=["espn", "batch", "map-only"], default="espn")
    ap.add_argument("--limit", type=int, default=100, help="Max SVGs to download & flatten per run")
    ap.add_argument("--delay", type=float, default=0.75, help="Seconds between HTTP requests")
    ap.add_argument("--leagues", help="Comma-separated ESPN league slugs (defaults to DEFAULT_LEAGUES)")
    ap.add_argument("--out-dir", type=Path, default=Path("svg"))
    ap.add_argument("--masks", type=Path, default=Path("masks.json"))
    ap.add_argument("--svgo-config", type=Path, default=Path("svgo.config.mjs"))
    ap.add_argument("--mapping", type=Path, default=Path("mappings/espn.json"))
    ap.add_argument("--unmatched", type=Path, default=Path("mappings/unmatched.json"))
    args = ap.parse_args()

    print("Loading football-logos.cc sitemap...")
    catalog = load_sitemap_catalog()
    print(f"Found {len(catalog)} logo entries in sitemap.")

    existing_map: dict[str, str] = {}
    if args.mapping.exists():
        existing_map = json.loads(args.mapping.read_text(encoding="utf-8"))

    if args.mode in ("espn", "map-only"):
        leagues = [x.strip() for x in args.leagues.split(",")] if args.leagues else list(DEFAULT_LEAGUES.keys())
        print(f"Fetching ESPN teams for {len(leagues)} leagues...")
        teams = fetch_espn_teams(leagues)
        print(f"Found {len(teams)} unique ESPN teams.")
        mapping, unmatched = match_espn_to_catalog(teams, catalog, existing_map)
        args.mapping.parent.mkdir(parents=True, exist_ok=True)
        args.mapping.write_text(json.dumps(mapping, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        args.unmatched.write_text(json.dumps(unmatched, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        print(f"Mapped {len(mapping)} teams ({len(unmatched)} unmatched).")
        if args.mode == "map-only":
            return
        targets = sorted(set(mapping.values()))
    else:
        targets = catalog

    masks: dict[str, list[int]] = {}
    if args.masks.exists():
        masks = json.loads(args.masks.read_text(encoding="utf-8"))

    # Skip any crest already flattened in svg/
    pending = [k for k in targets if not (args.out_dir / f"{k}.svg").exists()]
    batch = pending[: args.limit]
    print(f"{len(pending)} pending; processing {len(batch)} this run...")

    ok = 0
    failed = 0
    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)
        for idx, key in enumerate(batch, 1):
            try:
                svg_bytes = download_svg(key)
                if not svg_bytes:
                    print(f"[{idx}/{len(batch)}] SKIP {key}: no SVG link found")
                    failed += 1
                    time.sleep(args.delay)
                    continue

                raw_path = tmp_dir / f"{key.replace('/', '__')}.svg"
                raw_path.write_bytes(svg_bytes)
                dst_path = args.out_dir / f"{key}.svg"
                _, err = flatten.flatten_one((raw_path, dst_path, masks.get(key), args.svgo_config.resolve(), 1024))
                if err:
                    print(f"[{idx}/{len(batch)}] FAIL flatten {key}: {err}")
                    failed += 1
                else:
                    print(f"[{idx}/{len(batch)}] OK {key}")
                    ok += 1
            except urllib.error.HTTPError as e:
                print(f"[{idx}/{len(batch)}] HTTP {e.code} on {key}")
                failed += 1
                if e.code in (403, 429):
                    print("Rate-limited or blocked — stopping batch early to preserve progress.")
                    break
            except Exception as e:
                print(f"[{idx}/{len(batch)}] ERR {key}: {e}")
                failed += 1

            time.sleep(args.delay)

    print(f"Batch complete: {ok} flattened, {failed} failed, {max(0, len(pending) - len(batch))} remaining.")


if __name__ == "__main__":
    main()
