# Melomundi

Explore music through geography and time: where musicians were born, lived, worked,
recorded and composed — down to the town and, where the evidence exists, the neighbourhood
or the building.

## Layout

- `schema/melomundi.sql` — the data model. Stable text ids (`wd:Q…`, `mm:…`); every
  claim is a `fact` (subject, role, place, EDTF date) with any number of sources and a
  status (accepted / disputed / rejected); connections between artists (taught,
  influenced, member of, played with…) and affiliations with organisations (escolas de
  samba, gharanas, academies, radio stations, record labels…) work the same way; places have a precision level, a radius and a
  dated position in the administrative hierarchy.
- `curation/` — permanent hand-made data (see `curation/README.md`).
- `pipeline/` — builds the database:
  - `harvest.py` — disposable harvest from Wikidata (+ optional MusicBrainz sample), per genre
  - `build.py` — merges harvests and curation into `melomundi.sqlite`, writes the coverage report
  - `curation.py` — loads and checks curation files (`python pipeline/curation.py check`)
  - `edtf.py` — date parsing; `genres.json` — genres to harvest; `tests/` — offline tests

## Running

Everything runs on GitHub Actions (*Melomundi build*), in one of two modes:

- **rebuild** (about 2 minutes): rebuilds the database from the stored harvest snapshot
  plus `curation/`. Happens automatically when you push changes to curation, the schema or
  the build code.
- **refresh** (15–20 minutes): downloads everything from Wikidata again, one job per
  genre plus one for all escolas de samba and gharanas, stores the result as a dated
  snapshot on the `harvests` branch (tagged `harvest-YYYYMMDD-HHMM`), then builds.
  Happens when the harvest code or `genres.json` / `organisations.json` change, on the
  1st of each month (once this is on the default branch), or on request: Actions →
  *Melomundi build* → Run workflow → mode `refresh` (optionally for some genres only).

Nothing queries Wikidata between refreshes: the database is a snapshot. The latest build
is published to the `pilot-results` branch: `melomundi.sqlite`, `coverage.md`,
`changes.md` (what changed since the previous build), `builds.log` (one line per build),
`manifest.json` (which code, snapshot and curation produced it), `candidates.md` and
`candidates/` (suggestions from Wikipedia text, ready to review into `curation/`),
`place_classes.csv` and the GeoJSON files. Old snapshots stay in the history of `harvests`, so any past database
can be rebuilt.

Locally (Python 3.11+):
```
PILOT_GENRES=choro python pipeline/harvest.py          # needs internet access
PILOT_IN=path/to/harvests python pipeline/build.py     # offline, from snapshot files
```

## Data sources

Wikidata (CC0) and MusicBrainz (core data CC0). Photos are referenced as Wikimedia Commons
file names; each image's own licence and attribution must be shown where it is displayed.

The earlier `audit.py` connectivity test and its workflow are kept for reference.
