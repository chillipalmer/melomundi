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

GitHub: Actions → *Melomundi build* → Run workflow; or push to `main` or a `pilot/**`
branch. One job per genre, one for the Wikidata items curation refers to, one for all escolas
de samba and gharanas (`pipeline/organisations.json`), then a build job. Results (database, `coverage.md`, `place_classes.csv`, `located_facts.geojson`,
`connections.geojson`, `organisations.geojson`) are
published to the `pilot-results` branch.

Locally (Python 3.11+, internet access):
```
PILOT_GENRES=choro python pipeline/harvest.py
PILOT_GENRES=@curation python pipeline/harvest.py
python pipeline/build.py
```

## Data sources

Wikidata (CC0) and MusicBrainz (core data CC0). Photos are referenced as Wikimedia Commons
file names; each image's own licence and attribution must be shown where it is displayed.

The earlier `audit.py` connectivity test and its workflow are kept for reference.
