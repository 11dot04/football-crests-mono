# football-crests-mono

Single-colour club crests as one-path SVGs, with a map from ESPN team ids to the crest file.

- `svg/<country>/<slug>.svg` the crests (flattened to one `evenodd` path, details knocked out)
- `mappings/espn.json` ESPN team id -> `country/slug`
- `mappings/teams.json` every ESPN team seen: name, leagues, the crest it got, how it was matched
- `mappings/unmatched.json` teams without a crest, each with the reason
- `mappings/aliases.json` hand-made matches; they beat the matcher and are checked against the catalogue
- `mappings/shared.json` crests that two ESPN ids may legitimately share
- `mappings/audit.json` what to look at after a run (see below)
- `masks.json` per-crest hand overrides for the flattening

## Matching rules

1. Words that only say what kind of club it is (FC, CF, SC, ...) are ignored. Words that say which club it is
   (united, city, real, inter, atletico, ...) are kept, and two names that carry different ones never match.
2. A league with a country only looks in that country's folder.
3. A team seen only in continental competitions may match anywhere, but a name that exists in two countries is
   reported as ambiguous instead of picking one.
4. National teams are looked up as `<country>/<country>-national-team`.
5. One crest, one team: if two ESPN ids end up on the same crest, the better match keeps it.
6. Anything below that bar goes to `unmatched.json`. Fix it with an alias.

`python3 -m unittest discover -s tests` runs the rules against a frozen copy of the catalogue and of ESPN's team list
(`tests/fixtures/`), so the tests do not move when the site adds crests. To refresh the fixtures, copy
`mappings/catalog.txt` and `mappings/teams.json` over them and check the expectations in `tests/test_pipeline.py`.

## After a run

`mappings/audit.json` lists what is worth a look: loose matches, crests whose country differs from the neighbouring
ESPN ids, ids whose crest changed since the last run, and `svg/` files that nothing points to any more.
The `strict` option of the *Fetch & Map Crests* workflow stops the run before any download when the audit finds a
blocking problem (two teams on one crest, a bad alias, a league that returned no teams).

## Source and rights

The crest artwork comes from [football-logos.cc](https://football-logos.cc), which asks anyone using its logos to
credit and link to it. Please keep that credit wherever these files are shown. Club crests are trademarks of their owners.

## Flattening

The site's own one-colour file is used when a crest page has one (`mappings/sources.json` says which crests came from
it and which from the colour file). A one-colour file is rendered as drawn and thresholded, so outlines, strokes and
opacity survive. A colour file is judged path by path: white, or a colour that differs from what it sits on, is knocked
out; a path painted by its outline alone is judged by the colour of that outline. `masks.json` still wins for a crest
that needs a hand.

To redo crests that came out wrong, run the workflow with `redo` set (for example `england/chelsea,brazil/santos`).
The source SVGs of every run are kept as the `sources` artifact for two weeks.

## When the site has a page the sitemap does not list

The sitemap can lag behind the site. For a team without a crest, the script asks the site for the obvious page
(`<country>/<slug>`, or `<country>/<country>-national-team`) and keeps what it finds in `mappings/probed.json`.
`mappings/catalog_stats.json` says what the sitemap contained and what was left out.
