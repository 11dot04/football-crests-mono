"""Matching ESPN teams to football-logos.cc catalogue entries.

Pure functions, no network, so the rules can be tested (tests/test_matching.py).

The rules, in short:
  * Words that only say what kind of club it is (FC, CF, SC, ...) are ignored. Words that say WHICH club it is
    (united, city, real, inter, atletico, ...) are kept, and two names that carry different ones never match:
    "Manchester United" is not "manchester-city", "Real Madrid" is not "atletico-madrid".
  * A league with a country only looks in that country's folder. A team seen only in continental competitions can
    match anywhere, but if the same name exists in two countries (Lugano in Argentina and Switzerland) it is
    reported as ambiguous instead of picking one alphabetically.
  * National teams are looked up directly as "<country>/<country>-national-team".
  * Two ESPN ids can never end up on the same crest: the better match keeps it, the other goes to the unmatched list.
  * mappings/aliases.json beats everything, and its targets are checked against the catalogue.
"""
from __future__ import annotations

import difflib
import re
import unicodedata
from dataclasses import dataclass

# Words that only say what kind of club it is. Ignored when names are compared.
LEGAL = {
    "fc", "cf", "sc", "ac", "as", "afc", "rc", "cd", "ud", "sd", "sv", "vfb", "vfl", "tsg", "fk", "sk", "bk", "nk",
    "gnk", "ss", "ssc", "us", "club", "clube", "de", "del", "da", "do", "la", "el", "the", "y", "e", "and", "1",
    "fsv", "tsv", "bv", "spvgg", "sg", "kv", "krc", "rsc", "kaa", "ksv", "kfc",
}

# Words that say WHICH club it is. Kept in names; different ones on the two sides rule a match out.
SOFT = {"united", "city", "real", "inter", "atletico", "sporting", "olympique", "borussia"}

# The same place under two spellings (ESPN says Cologne, the catalogue says Koln).
SYNONYMS = {
    "cologne": "koln", "prague": "praha", "munich": "munchen", "seville": "sevilla", "lisbon": "lisboa",
    "turin": "torino", "vienna": "wien", "copenhagen": "kobenhavn", "moscow": "moskva",
}

# Catalogue entries that are not a club's first team; skipped unless the ESPN name itself says so.
NON_FIRST_TEAM = {
    "women", "womens", "ladies", "feminino", "femenino", "femenil", "u15", "u16", "u17", "u18", "u19", "u20",
    "u21", "u23", "reserves", "academy", "ii", "iii",
}

# ESPN country name -> the folder names the catalogue might use for it, best guess first.
NATIONAL_FOLDERS = {
    "united states": ["usa", "united-states"],
    "usa": ["usa", "united-states"],
    "turkiye": ["turkey", "turkiye"],
    "czechia": ["czech-republic", "czechia"],
    "congo dr": ["dr-congo", "congo-dr", "democratic-republic-of-the-congo"],
    "dr congo": ["dr-congo", "congo-dr", "democratic-republic-of-the-congo"],
    "ivory coast": ["ivory-coast", "cote-d-ivoire", "cote-divoire"],
    "cote d ivoire": ["ivory-coast", "cote-d-ivoire", "cote-divoire"],
    "cape verde": ["cape-verde", "cabo-verde"],
    "south korea": ["south-korea", "korea-republic"],
    "bosnia herzegovina": ["bosnia-and-herzegovina"],
    "bosnia and herzegovina": ["bosnia-and-herzegovina"],
    "curacao": ["curacao"],
    "north macedonia": ["north-macedonia", "macedonia"],
    "republic of ireland": ["republic-of-ireland", "ireland"],
    "ireland": ["republic-of-ireland", "ireland"],
}
NATIONAL_SKIP = ("women", "u15", "u16", "u17", "u18", "u19", "u20", "u21", "u23", "futsal", "olympic", "beach")

HOW_RANK = {"alias": 5, "exact": 4, "core": 3, "subset": 2, "subset-soft": 1, "fuzzy": 0}


def norm(text: str) -> str:
    text = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode().lower()
    text = text.replace("&", " and ")
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9]+", " ", text)).strip()


def tokenize(text: str) -> tuple[str, ...]:
    """Ordered tokens of a name, spellings unified and the 'kind of club' words dropped (unless nothing else is left)."""
    toks = [SYNONYMS.get(t, t) for t in norm(text).split()]
    kept = [t for t in toks if t not in LEGAL]
    return tuple(kept or toks)


def slugify(text: str) -> str:
    return norm(text).replace(" ", "-")


@dataclass(frozen=True)
class Entry:
    key: str
    country: str
    order: tuple
    toks: frozenset
    soft: frozenset
    joined: str
    national: bool
    reserve: bool  # women / youth / reserve side


class Index:
    def __init__(self, catalog: list[str]):
        self.keys = set(catalog)
        self.all: list[Entry] = []
        self.by_country: dict[str, list[Entry]] = {}
        for key in sorted(self.keys):
            parts = key.split("/")
            if len(parts) != 2:
                continue
            country, slug = parts
            order = tokenize(slug.replace("-", " "))
            ts = frozenset(order)
            e = Entry(
                key, country, order, ts, frozenset(ts & SOFT), " ".join(order),
                national=slug.endswith("national-team"),
                reserve=bool(ts & NON_FIRST_TEAM),
            )
            self.all.append(e)
            self.by_country.setdefault(country, []).append(e)

    def clubs(self, country: str | None, allow_reserve: bool) -> list[Entry]:
        pool = self.by_country.get(country, []) if country else self.all
        return [e for e in pool if not e.national and (allow_reserve or not e.reserve)]


def variants_for(team: dict) -> list[tuple[str, tuple]]:
    out = []
    for kind, text in (("name", team.get("name")), ("short", team.get("short")), ("slug", team.get("slug"))):
        if not text:
            continue
        if kind == "slug":
            text = text.split(".", 1)[-1].replace("_", " ").replace("-", " ")
        toks = tokenize(text)
        if toks and (kind, toks) not in out:
            out.append((kind, toks))
    return out


def score_entry(variants: list[tuple[str, tuple]], e: Entry) -> tuple[float, str]:
    best = (0.0, "")
    for kind, toks in variants:
        ts = set(toks)
        soft = ts & SOFT
        if soft and e.soft and soft != e.soft:
            continue  # "united" against "city": different clubs
        if toks == e.order:
            return 1.0, "exact"
        if ts == e.toks:
            cand = (0.97, "core")
        elif kind == "name" and ts and e.toks and (ts < e.toks or e.toks < ts):
            extra = (e.toks - ts) or (ts - e.toks)
            cand = (0.88, "subset-soft") if extra & SOFT else (0.92, "subset")
        elif kind == "name":
            joined = " ".join(toks)
            sm = difflib.SequenceMatcher(None, joined, e.joined)
            if sm.real_quick_ratio() < 0.8 or sm.quick_ratio() < 0.8:
                continue
            cand = (sm.ratio(), "fuzzy")
        else:
            continue
        if cand > best:
            best = cand
    return best


def _unmatched(reason: str, guess: str | None = None, score: float = 0.0) -> dict:
    return {"key": None, "score": round(score, 3), "how": "", "reason": reason, "best_guess": guess}


def match_club(team: dict, index: Index) -> dict:
    hint = team.get("country_hint")
    variants = variants_for(team)
    if not variants:
        return _unmatched("no usable name")
    name_toks = set(variants[0][1])
    pool = index.clubs(hint, allow_reserve=bool(name_toks & NON_FIRST_TEAM))
    if hint and not pool:
        return _unmatched(f"no '{hint}' folder in the catalogue")
    scored = []
    for e in pool:
        s, how = score_entry(variants, e)
        if s > 0:
            scored.append((s, how, e))
    if not scored:
        return _unmatched("no candidate" + (f" in {hint}" if hint else ""))
    scored.sort(key=lambda x: (-x[0], x[2].key))
    top_s, top_how, top_e = scored[0]
    accept = top_how in ("exact", "core", "subset", "subset-soft") or (top_how == "fuzzy" and hint and top_s >= 0.93)
    if not accept:
        return _unmatched(f"best guess too weak ({top_how} {top_s:.2f})", top_e.key, top_s)
    ties = sorted({e.key for s, h, e in scored if abs(s - top_s) < 1e-9})
    if len(ties) > 1:
        return _unmatched("ambiguous: " + ", ".join(ties[:5]), top_e.key, top_s)
    return {"key": top_e.key, "score": round(top_s, 3), "how": top_how, "reason": "", "best_guess": top_e.key}


def national_candidates(name: str) -> list[str]:
    n = norm(name)
    return NATIONAL_FOLDERS.get(n) or [slugify(name)]


def match_national(team: dict, index: Index) -> dict:
    tried = []
    for folder in national_candidates(team["name"]):
        tried.append(folder)
        entries = index.by_country.get(folder)
        if not entries:
            continue
        exact = f"{folder}/{folder}-national-team"
        if exact in index.keys:
            return {"key": exact, "score": 1.0, "how": "exact", "reason": "", "best_guess": exact}
        cands = [e.key for e in entries if e.national and not any(w in e.key for w in NATIONAL_SKIP)]
        if len(cands) == 1:
            return {"key": cands[0], "score": 0.95, "how": "core", "reason": "", "best_guess": cands[0]}
        if len(cands) > 1:
            return _unmatched("ambiguous: " + ", ".join(cands[:5]), cands[0])
    return _unmatched("no national-team folder found, tried: " + ", ".join(tried))


def match_team(team: dict, index: Index) -> dict:
    return match_national(team, index) if team.get("national") else match_club(team, index)


def apply_aliases(results: dict[str, dict], aliases: dict[str, str], index: Index) -> list[dict]:
    """Aliases beat the matcher. A target that is not in the catalogue is reported, never used."""
    problems = []
    for tid, key in aliases.items():
        if key in index.keys:
            results[tid] = {"key": key, "score": 2.0, "how": "alias", "reason": "", "best_guess": key}
        else:
            close = difflib.get_close_matches(key, sorted(index.keys), n=3, cutoff=0.6)
            problems.append({"id": tid, "alias": key, "did_you_mean": close})
            results[tid] = _unmatched(f"alias target not in the catalogue: {key}", close[0] if close else None)
    return problems


def resolve_collisions(results: dict[str, dict], teams: dict[str, dict], shared: set[str]) -> None:
    """One crest, one team: the best match keeps a slug, the others are sent back to the unmatched list."""
    by_key: dict[str, list[str]] = {}
    for tid, r in results.items():
        if r["key"] and r["key"] not in shared:
            by_key.setdefault(r["key"], []).append(tid)
    for key, ids in by_key.items():
        if len(ids) < 2:
            continue
        ranked = sorted(ids, key=lambda i: (-HOW_RANK.get(results[i]["how"], 0), -results[i]["score"], int(i) if i.isdigit() else 0))
        top = ranked[0]
        tie = [i for i in ranked[1:] if (HOW_RANK.get(results[i]["how"], 0), results[i]["score"]) == (HOW_RANK.get(results[top]["how"], 0), results[top]["score"])]
        losers = ranked[1:]
        if tie:
            losers = ranked  # a dead heat: nobody gets it, a human decides
        for i in losers:
            others = [x for x in ranked if x != i]
            who = ", ".join(f"{teams.get(x, {}).get('name', x)} ({x})" for x in others)
            results[i] = _unmatched(f"{key} is also claimed by {who}", key, results[i]["score"])


def map_teams(
    teams: dict[str, dict],
    index: Index,
    aliases: dict[str, str],
    shared: set[str],
    existing: dict[str, str],
) -> tuple[dict[str, str], dict[str, dict], dict[str, dict], list[dict]]:
    """ESPN teams -> crest keys. Returns (mapping, unmatched, per-team results, alias problems)."""
    results = {tid: match_team(t, index) for tid, t in teams.items()}
    alias_problems = apply_aliases(results, {k: v for k, v in aliases.items() if not k.startswith("_")}, index)
    resolve_collisions(results, teams, shared)

    mapping: dict[str, str] = {}
    for tid, r in results.items():
        if r["key"]:
            mapping[tid] = r["key"]
    # ids not fetched this time keep their old crest, as long as it still exists and nobody else has taken it
    taken = {k for k in mapping.values() if k not in shared}
    carried: dict[str, list[str]] = {}
    for tid, key in existing.items():
        if tid in teams or tid in mapping or key not in index.keys or key in taken:
            continue
        carried.setdefault(key, []).append(tid)
    for key, ids in carried.items():
        if len(ids) == 1 or key in shared:  # two old ids on one crest: neither is trusted any more
            for tid in ids:
                mapping[tid] = key

    unmatched = {}
    for tid, r in results.items():
        if r["key"]:
            continue
        t = teams.get(tid, {})
        unmatched[tid] = {
            "name": t.get("name", ""),
            "country_hint": t.get("country_hint"),
            "national": bool(t.get("national")),
            "best_guess": r["best_guess"],
            "score": r["score"],
            "reason": r["reason"],
        }
    return mapping, unmatched, results, alias_problems
