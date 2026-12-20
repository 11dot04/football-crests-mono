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

HOW_RANK = {"alias": 6, "exact": 5, "core": 4, "stem": 3, "subset": 2, "subset-soft": 1, "fuzzy": 0}


# letters that do not decompose into ascii (Nordsjælland, Brøndby, Łódź ...)
TRANSLIT = str.maketrans({"æ": "ae", "œ": "oe", "ø": "o", "ß": "ss", "đ": "d", "ð": "d", "þ": "th", "ł": "l", "ı": "i"})


def norm(text: str) -> str:
    text = unicodedata.normalize("NFKD", (text or "").lower().translate(TRANSLIT)).encode("ascii", "ignore").decode()
    text = text.replace("&", " and ")
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9]+", " ", text)).strip()


def tokenize(text: str) -> tuple[str, ...]:
    """Ordered tokens of a name, spellings unified and the 'kind of club' words dropped (unless nothing else is left)."""
    toks = [SYNONYMS.get(t, t) for t in norm(text).split()]
    kept = [t for t in toks if t not in LEGAL]
    return tuple(kept or toks)


def slugify(text: str) -> str:
    return norm(text).replace(" ", "-")


def raw_tokens(text: str) -> tuple[str, ...]:
    """Tokens with the 'kind of club' words kept: 'Racing Club' and 'racing-club' are the same thing, 'racing' is not."""
    return tuple(SYNONYMS.get(t, t) for t in norm(text).split())


@dataclass(frozen=True)
class Entry:
    key: str
    country: str
    raw: tuple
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
                key, country, raw_tokens(slug.replace("-", " ")), order, ts, frozenset(ts & SOFT), " ".join(order),
                national=slug.endswith("national-team"),
                reserve=bool(ts & NON_FIRST_TEAM),
            )
            self.all.append(e)
            self.by_country.setdefault(country, []).append(e)

    def clubs(self, country: str | None, allow_reserve: bool) -> list[Entry]:
        pool = self.by_country.get(country, []) if country else self.all
        return [e for e in pool if not e.national and (allow_reserve or not e.reserve)]


VARIANT_RANK = {"name": 0, "short": 1, "slug": 2}


def variants_for(team: dict) -> list[tuple[str, tuple, tuple]]:
    """(kind, tokens without the legal words, raw tokens) for the name, the short name and ESPN's slug."""
    out = []
    for kind, text in (("name", team.get("name")), ("short", team.get("short")), ("slug", team.get("slug"))):
        if not text:
            continue
        if kind == "slug":
            text = text.split(".", 1)[-1].replace("_", " ").replace("-", " ")
        toks = tokenize(text)
        if toks and not any(k == kind and t == toks for k, t, _ in out):
            out.append((kind, toks, raw_tokens(text)))
    return out


def token_like(a: str, b: str) -> bool:
    """Same word, or one a longer form of the other (hamburg / hamburger)."""
    if a == b:
        return True
    short, long_ = sorted((a, b), key=len)
    return len(short) >= 7 and long_.startswith(short) and len(long_) - len(short) <= 3


def in_order(short: tuple, long_: tuple) -> bool:
    """The words of [short] appear in [long_] in the same order ('manchester united' is not 'united of manchester')."""
    it = iter(long_)
    return all(w in it for w in short)


def sets_like(a: frozenset, b: frozenset) -> bool:
    if len(a) != len(b):
        return False
    return all(token_like(x, y) for x, y in zip(sorted(a), sorted(b)))


def score_entry(variants: list[tuple[str, tuple, tuple]], e: Entry) -> tuple[float, str, int, bool]:
    """(score, how, variant rank, raw-exact) of the best variant against one catalogue entry."""
    best = (0.0, "", 9, False)
    for kind, toks, raw in variants:
        rank = VARIANT_RANK[kind]
        ts = set(toks)
        soft = ts & SOFT
        if soft and e.soft and soft != e.soft:
            continue  # "united" against "city": different clubs
        if toks == e.order:
            cand = (1.0, "exact", rank, raw == e.raw)
        elif ts == e.toks:
            cand = (0.97, "core", rank, raw == e.raw)
        elif sets_like(frozenset(ts), e.toks):
            cand = (0.95, "stem", rank, False)
        elif kind == "name" and ts and e.toks and (
            (ts < e.toks and in_order(toks, e.order)) or (e.toks < ts and in_order(e.order, toks))
        ):
            extra = (e.toks - ts) or (ts - e.toks)
            cand = (0.88, "subset-soft", rank, False) if extra & SOFT else (0.92, "subset", rank, False)
        elif kind == "name":
            joined = " ".join(toks)
            sm = difflib.SequenceMatcher(None, joined, e.joined)
            if sm.real_quick_ratio() < 0.8 or sm.quick_ratio() < 0.8:
                continue
            cand = (sm.ratio(), "fuzzy", rank, False)
        else:
            continue
        if (cand[0], -cand[2]) > (best[0], -best[2]):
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
        s, how, rank, rawx = score_entry(variants, e)
        if s > 0:
            scored.append((s, how, rank, rawx, e))
    if not scored:
        return _unmatched("no candidate" + (f" in {hint}" if hint else ""))
    # best score first; at the same score the name beats the short name, which beats ESPN's slug
    scored.sort(key=lambda x: (-x[0], x[2], x[4].key))
    top_s, top_how, top_rank, _, top_e = scored[0]
    accept = top_how in ("exact", "core", "stem", "subset", "subset-soft") or (top_how == "fuzzy" and hint and top_s >= 0.93)
    if not accept:
        return _unmatched(f"best guess too weak ({top_how} {top_s:.2f})", top_e.key, top_s)
    tied = [x for x in scored if abs(x[0] - top_s) < 1e-9 and x[2] == top_rank]
    if len(tied) > 1:
        exact_raw = [x for x in tied if x[3]]  # "Racing Club" is 'racing-club', not 'racing'
        if len(exact_raw) == 1:
            tied = exact_raw
    if len(tied) > 1:
        keys = sorted({x[4].key for x in tied})
        return _unmatched("ambiguous: " + ", ".join(keys[:5]), top_e.key, top_s)
    best = tied[0]
    return {"key": best[4].key, "score": round(best[0], 3), "how": best[1], "reason": "", "best_guess": best[4].key}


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
    have = [f for f in tried if index.by_country.get(f)]
    if have:
        return _unmatched(f"the '{have[0]}' folder has no national-team crest")
    return _unmatched("no national-team folder found, tried: " + ", ".join(tried))


def match_team(team: dict, index: Index) -> dict:
    return match_national(team, index) if team.get("national") else match_club(team, index)


def probe_keys(team: dict, index: Index) -> list[str]:
    """Crest pages worth asking the site for directly. The sitemap can lag behind the site, so a team the catalogue
    does not know may still have a page at the obvious address."""
    out: list[str] = []
    if team.get("national"):
        out = [f"{f}/{f}-national-team" for f in national_candidates(team.get("name", ""))]
    else:
        hint = team.get("country_hint")
        if not hint:
            return []
        for text in (team.get("name"), team.get("short")):
            if not text:
                continue
            toks = norm(text).split()
            for toks_ in (toks, [t for t in toks if t not in LEGAL]):
                if toks_:
                    out.append(f"{hint}/" + "-".join(toks_))
    return [k for k in dict.fromkeys(out) if k not in index.keys]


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
