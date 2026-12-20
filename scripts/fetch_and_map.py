#!/usr/bin/env python3
"""
Fetch team lists from ESPN's unofficial API, match them against football-logos.cc's
sitemap catalog, download source SVGs politely, and flatten them into svg/.
"""
import argparse
import html as html_lib
import json
import re
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import audit  # noqa: E402
import flatten  # noqa: E402
import matching  # noqa: E402

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}

ESPN_BASE = "https://site.api.espn.com/apis/site/v2/sports/soccer"

# Leagues whose "teams" are countries: matched against <country>/<country>-national-team
NATIONAL_LEAGUES = {"fifa.world"}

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
    "ksa.1": "saudi-arabia",
    "ind.1": "india",
    "fifa.world": None,
}

EXCLUDED_FIRST_SEGMENTS = {
    "all", "brands", "collections", "dls", "kit-maker", "logo-history",
    "map", "national-teams", "new", "request", "submit", "tournaments",
    "wallpapers", "about", "contact", "privacy", "terms", "search",
}

def http_get(url: str, referer: str | None = None, timeout: int = 20) -> bytes:
    hdrs = dict(HEADERS)
    if referer:
        hdrs["Referer"] = referer
    req = urllib.request.Request(url, headers=hdrs)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


SITEMAP_STATS: dict = {}


def load_sitemap_catalog(sitemap_url: str = "https://football-logos.cc/sitemap-index.xml") -> list[str]:
    """Return sorted list of 'country/slug' keys from football-logos.cc sitemap."""
    urls: list[str] = []
    files: list[str] = []

    def walk(url: str) -> None:
        raw = http_get(url)
        files.append(url)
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
    by_depth: dict[str, int] = {}
    dropped: dict[str, int] = {}
    for u in urls:
        parsed = urllib.parse.urlparse(u)
        parts = [p for p in parsed.path.strip("/").split("/") if p]
        by_depth[str(len(parts))] = by_depth.get(str(len(parts)), 0) + 1
        if len(parts) != 2:
            label = f"depth {len(parts)}: country and index pages" if len(parts) <= 1 else f"depth {len(parts)}: /{'/'.join(parts[:2])}"
            dropped[label] = dropped.get(label, 0) + 1
            continue
        country, slug = parts
        if country in EXCLUDED_FIRST_SEGMENTS:
            dropped[f"excluded: {country}"] = dropped.get(f"excluded: {country}", 0) + 1
            continue
        keys.add(f"{country}/{slug}")
    top = dict(sorted(dropped.items(), key=lambda kv: -kv[1])[:25])
    SITEMAP_STATS.update({"sitemap_files": len(files), "urls": len(urls), "urls_by_path_depth": by_depth,
                          "kept": len(keys), "dropped_most_common": top})
    return sorted(keys)


def probe_unmatched(unmatched: dict, teams: dict, mapping: dict, index, delay: float, limit: int) -> dict[str, str]:
    """For a team without a crest, ask the site whether the obvious page exists (the sitemap can lag behind the site)."""
    found: dict[str, str] = {}
    used = set(mapping.values())
    asked = 0
    for tid in sorted(unmatched, key=lambda x: int(x) if x.isdigit() else 0):
        t = teams.get(tid)
        if not t:
            continue
        for key in matching.probe_keys(t, index):
            if key in used:
                continue
            if asked >= limit:
                return found
            asked += 1
            time.sleep(delay)
            try:
                page = http_get(f"https://football-logos.cc/{key}/").decode("utf-8", errors="replace")
            except Exception:  # noqa: BLE001  (404 and friends: not there)
                continue
            if extract_svg_url(page, key):
                found[tid] = key
                used.add(key)
                print(f"[probe] {t['name']}: {key}")
                break
    print(f"[probe] asked {asked} pages, found {len(found)}")
    return found


def fetch_espn_teams(leagues: list[str]) -> tuple[dict[str, dict], dict[str, dict]]:
    """Fetch team metadata keyed by ESPN numeric team ID, plus how many teams each league returned."""
    teams: dict[str, dict] = {}
    stats: dict[str, dict] = {}
    for lg in leagues:
        url = f"{ESPN_BASE}/{lg}/teams?limit=200"
        data = None
        err = ""
        for attempt in range(3):
            try:
                data = json.loads(http_get(url).decode("utf-8"))
                break
            except Exception as e:  # noqa: BLE001
                err = f"{type(e).__name__}: {e}"
                time.sleep(1.5 * (attempt + 1))
        if data is None:
            print(f"[espn] FAILED {lg}: {err}")
            stats[lg] = {"teams": 0, "error": err}
            continue
        n = 0
        for sport in data.get("sports", []):
            for league in sport.get("leagues", []):
                for entry in league.get("teams", []):
                    t = entry.get("team", entry)
                    tid = str(t.get("id", "")).strip()
                    if not tid:
                        continue
                    n += 1
                    if tid not in teams:
                        teams[tid] = {
                            "id": tid,
                            "name": t.get("displayName") or t.get("name") or "",
                            "short": t.get("shortDisplayName") or "",
                            "slug": t.get("slug") or "",
                            "country_hint": DEFAULT_LEAGUES.get(lg),
                            "national": lg in NATIONAL_LEAGUES,
                            "leagues": [],
                        }
                    elif not teams[tid]["country_hint"] and DEFAULT_LEAGUES.get(lg):
                        teams[tid]["country_hint"] = DEFAULT_LEAGUES[lg]
                    # a team that also plays in a club league is a club, not a national team
                    if lg not in NATIONAL_LEAGUES:
                        teams[tid]["national"] = False
                    teams[tid]["leagues"].append(lg)
        stats[lg] = {"teams": n}
        print(f"[espn] {lg}: {n} teams")
        time.sleep(0.2)
    return teams, stats


def extract_svg(page_html: str, key: str) -> tuple[str, str] | None:
    """(url, kind) of the best SVG on a crest page: the site's own one-colour file when it has one, else the colour one."""
    country, slug = key.split("/", 1)
    unescaped = html_lib.unescape(page_html).replace('\\"', '"')
    found = {}
    import re
    for m in re.finditer(r'"id"\s*:\s*"([^"]+)"[^{}]*?"h"\s*:\s*"([0-9a-f]{72})"', unescaped):
        found.setdefault(m.group(1), m.group(2))
    for kind, preferred in (("mono", f"{slug}--black-monochrome"), ("colour", slug)):
        if preferred in found:
            return f"https://images.football-logos.cc/{country}/{preferred}.{found[preferred][64:72]}.svg", kind
    return None


def extract_svg_url(page_html: str, key: str) -> str | None:
    got = extract_svg(page_html, key)
    return got[0] if got else None


def download_svg(key: str) -> tuple[bytes, str] | None:
    page_url = f"https://football-logos.cc/{key}/"
    page_html = http_get(page_url).decode("utf-8", errors="replace")
    got = extract_svg(page_html, key)
    if not got:
        return None
    svg_url, kind = got
    data = http_get(svg_url, referer=page_url)
    return (data, kind) if b"<svg" in data[:1024].lower() else None

def read_json(path: Path, default):
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else default


def write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8")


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
    ap.add_argument("--aliases", type=Path, default=Path("mappings/aliases.json"))
    ap.add_argument("--shared", type=Path, default=Path("mappings/shared.json"))
    ap.add_argument("--strict", action="store_true", help="Fail the run when the audit finds a blocking problem")
    ap.add_argument("--no-probe", action="store_true", help="Do not ask the site for pages the sitemap does not list")
    ap.add_argument("--redo", default="", help="Comma-separated crest keys (country/slug) to download and flatten again")
    ap.add_argument("--keep-sources", type=Path, help="Also save every downloaded source SVG here (for debugging a bad crest)")
    ap.add_argument("--probe-limit", type=int, default=80, help="Max pages to ask for directly")
    args = ap.parse_args()
    maps = args.mapping.parent

    print("Loading football-logos.cc sitemap...")
    catalog = load_sitemap_catalog()
    print(f"Found {len(catalog)} logo entries in sitemap.")
    print(f"[sitemap] {SITEMAP_STATS}")
    maps.mkdir(parents=True, exist_ok=True)
    write_json(maps / "catalog_stats.json", SITEMAP_STATS)
    # pages that exist on the site but were not in the sitemap, found by an earlier probe
    catalog = sorted(set(catalog) | set(read_json(maps / "probed.json", [])))
    (maps / "catalog.txt").write_text("\n".join(catalog) + "\n", encoding="utf-8")  # lets the audit and the tests run offline
    index = matching.Index(catalog)

    existing_map: dict[str, str] = read_json(args.mapping, {})
    blocked = False

    if args.mode in ("espn", "map-only"):
        leagues = [x.strip() for x in args.leagues.split(",")] if args.leagues else list(DEFAULT_LEAGUES.keys())
        print(f"Fetching ESPN teams for {len(leagues)} leagues...")
        teams, stats = fetch_espn_teams(leagues)
        print(f"Found {len(teams)} unique ESPN teams.")

        aliases = read_json(args.aliases, {})
        shared = set(read_json(args.shared, []))
        mapping, unmatched, results, alias_problems = matching.map_teams(teams, index, aliases, shared, existing_map)
        if unmatched and not args.no_probe:
            probed = probe_unmatched(unmatched, teams, mapping, index, args.delay, args.probe_limit)
            for tid, key in probed.items():
                mapping[tid] = key
                results[tid] = {"key": key, "score": 1.0, "how": "probe", "reason": "", "best_guess": key}
                unmatched.pop(tid, None)
            if probed:
                write_json(maps / "probed.json", sorted(set(read_json(maps / "probed.json", [])) | set(probed.values())))
        report = audit.build_report(mapping, teams, results, alias_problems, shared, stats, existing_map, args.out_dir)

        write_json(args.mapping, mapping)
        write_json(args.unmatched, unmatched)
        write_json(maps / "leagues.json", stats)
        write_json(maps / "audit.json", report)
        write_json(maps / "teams.json", {
            tid: {
                "name": t["name"], "short": t["short"], "slug": t["slug"], "country_hint": t["country_hint"],
                "national": t["national"], "leagues": sorted(set(t["leagues"])),
                "crest": results[tid]["key"], "how": results[tid]["how"], "score": results[tid]["score"],
                "reason": results[tid]["reason"],
            }
            for tid, t in teams.items()
        })
        print(f"Mapped {len(mapping)} teams ({len(unmatched)} unmatched).")
        audit.print_report(report)
        for section in report["blocking"]:
            print(f"::warning title=Crest audit::{section} (see mappings/audit.json)")
        blocked = bool(report["blocking"])
        if args.mode == "map-only":
            sys.exit(1 if (args.strict and blocked) else 0)
        if args.strict and blocked:
            print("Strict mode: stopping before any download.")
            sys.exit(1)
        targets = sorted(set(mapping.values()))
    else:
        targets = catalog

    masks: dict[str, list[int]] = {}
    if args.masks.exists():
        masks = json.loads(args.masks.read_text(encoding="utf-8"))

    # Skip any crest already flattened in svg/
    redo = [k.strip() for k in args.redo.split(",") if k.strip()]
    targets = sorted(set(targets) | set(redo))
    pending = [k for k in targets if k in redo or not (args.out_dir / f"{k}.svg").exists()]
    kinds: dict[str, str] = read_json(maps / "sources.json", {})
    batch = pending[: args.limit]
    print(f"{len(pending)} pending; processing {len(batch)} this run...")

    ok = 0
    failed = 0
    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)
        for idx, key in enumerate(batch, 1):
            try:
                got = download_svg(key)
                if not got:
                    print(f"[{idx}/{len(batch)}] SKIP {key}: no SVG link found")
                    failed += 1
                    time.sleep(args.delay)
                    continue
                svg_bytes, kind = got

                raw_path = tmp_dir / f"{key.replace('/', '__')}.svg"
                raw_path.write_bytes(svg_bytes)
                if args.keep_sources:
                    keep = args.keep_sources / f"{key}.svg"
                    keep.parent.mkdir(parents=True, exist_ok=True)
                    keep.write_bytes(svg_bytes)
                dst_path = args.out_dir / f"{key}.svg"
                _, err = flatten.flatten_one((raw_path, dst_path, masks.get(key), args.svgo_config.resolve(), 1024))
                if err:
                    print(f"[{idx}/{len(batch)}] FAIL flatten {key}: {err}")
                    failed += 1
                else:
                    print(f"[{idx}/{len(batch)}] OK {key} ({kind})")
                    kinds[key] = kind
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

    if kinds:
        write_json(maps / "sources.json", kinds)  # which crests came from the site's one-colour file and which from the colour one
    print(f"Batch complete: {ok} flattened, {failed} failed, {max(0, len(pending) - len(batch))} remaining.")


if __name__ == "__main__":
    main()
