#!/usr/bin/env python3
"""
Look for crests that are probably wrong. Works on the files in mappings/ (no network), and is also called by
fetch_and_map.py after every run.

  python3 scripts/audit.py            print the report
  python3 scripts/audit.py --strict   exit 1 when something blocks (two teams on one crest, a bad alias, a league that
                                      returned nothing)

Writes mappings/audit.json.
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MAPPINGS = ROOT / "mappings"


def load(path: Path, default):
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else default


def neighbour_anomalies(mapping: dict[str, str]) -> list[dict]:
    """ESPN ids come in blocks per league. A crest from another country than its id neighbours is worth a look."""
    ids = sorted(int(k) for k in mapping if k.isdigit())
    out = []
    for i in ids:
        near = [mapping[str(j)].split("/")[0] for j in ids if j != i and abs(j - i) <= 12]
        if len(near) < 4:
            continue
        country, n = Counter(near).most_common(1)[0]
        own = mapping[str(i)].split("/")[0]
        if own != country and n >= 0.6 * len(near):
            out.append({"id": str(i), "crest": mapping[str(i)], "neighbours_mostly": country})
    return out


def build_report(
    mapping: dict[str, str],
    teams: dict[str, dict],
    results: dict[str, dict],
    alias_problems: list[dict],
    shared: set[str],
    league_stats: dict[str, dict],
    previous: dict[str, str],
    svg_dir: Path,
) -> dict:
    def name(i: str) -> str:
        return teams.get(i, {}).get("name") or i

    by_slug: dict[str, list[str]] = {}
    for tid, key in mapping.items():
        by_slug.setdefault(key, []).append(tid)
    collisions = {k: [f"{name(i)} ({i})" for i in ids] for k, ids in by_slug.items() if len(ids) > 1 and k not in shared}

    review = [
        {"id": tid, "name": name(tid), "crest": r["key"], "how": r["how"], "score": r["score"]}
        for tid, r in sorted(results.items(), key=lambda kv: kv[1]["how"])
        if r["key"] and r["how"] in ("subset", "subset-soft", "fuzzy")
    ]
    changed = [
        {"id": tid, "name": name(tid), "was": previous[tid], "now": mapping.get(tid)}
        for tid in sorted(previous, key=lambda x: int(x) if x.isdigit() else 0)
        if tid in teams and previous[tid] != mapping.get(tid)
    ]
    leagues_bad = {lg: s for lg, s in league_stats.items() if s.get("error") or s.get("teams", 0) == 0}
    referenced = set(mapping.values())
    orphans = []
    if svg_dir.exists():
        for p in sorted(svg_dir.rglob("*.svg")):
            key = p.relative_to(svg_dir).with_suffix("").as_posix()
            if key not in referenced:
                orphans.append(p.relative_to(svg_dir.parent).as_posix())

    blocking = {}
    if collisions:
        blocking["two_teams_one_crest"] = collisions
    if alias_problems:
        blocking["bad_aliases"] = alias_problems
    if leagues_bad:
        blocking["leagues_with_no_teams"] = leagues_bad
    return {
        "blocking": blocking,
        "check_these": {
            "loose_matches": review,
            "country_differs_from_id_neighbours": neighbour_anomalies(mapping),
            "changed_since_last_run": changed,
            "svg_files_nobody_points_to": orphans,
        },
        "counts": {
            "teams_fetched": len(teams),
            "mapped": len(mapping),
            "unmatched": sum(1 for r in results.values() if not r["key"]),
        },
        "leagues": league_stats,
    }


def print_report(rep: dict) -> None:
    c = rep["counts"]
    print(f"[audit] {c['teams_fetched']} teams fetched, {c['mapped']} mapped, {c['unmatched']} unmatched")
    for section, data in rep["blocking"].items():
        print(f"[audit] BLOCKING {section}: {len(data)}")
        items = data.items() if isinstance(data, dict) else enumerate(data)
        for k, v in list(items)[:20]:
            print(f"          {k}: {v}")
    for section, data in rep["check_these"].items():
        if data:
            print(f"[audit] check {section}: {len(data)}")
            for row in data[:8]:
                print(f"          {row}")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--strict", action="store_true")
    args = ap.parse_args()
    mapping = load(MAPPINGS / "espn.json", {})
    teams = load(MAPPINGS / "teams.json", {})
    shared = set(load(MAPPINGS / "shared.json", []))
    results = {tid: {"key": mapping.get(tid), "how": t.get("how", ""), "score": t.get("score", 0)} for tid, t in teams.items()}
    rep = build_report(mapping, teams, results, [], shared, load(MAPPINGS / "leagues.json", {}), {}, ROOT / "svg")
    (MAPPINGS / "audit.json").write_text(json.dumps(rep, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print_report(rep)
    return 1 if args.strict and rep["blocking"] else 0


if __name__ == "__main__":
    sys.exit(main())
