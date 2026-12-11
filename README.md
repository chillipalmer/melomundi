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
  plus `curation/`. Happens automatically on every push. Every interpretation rule (article
  extraction, name and genre matching, place classification) runs here, on stored source
  data, so changing a rule never needs a download.
- **refresh**: downloads what changed since the last snapshot, stores it on the `harvests`
  branch (tagged `harvest-YYYYMMDD-HHMM`), then builds. Only on the 1st of each month or on
  request: Actions → *Melomundi build* → Run workflow → mode `refresh` (optionally for some
  targets).

**What a snapshot keeps.** Source data whole, not just what today's rules use:
- `docs/wp/<lang>/…` the full wikitext of every Wikipedia page read (artists' articles,
  escola and gharana pages), one file per page, replaced when the page is edited; plus which
  Wikidata item every link in those pages points to.
- `docs/wd/…` every Wikidata item in the database (artists, organisations, places, genres,
  events, works) whole: all statements with qualifiers and their main references, names in
  ~30 languages, sitelinks. One file per item, replaced when the item is edited.
- every search result used to match the musicians list and the Melomundi genres.

A refresh asks Wikipedia and Wikidata which pages and items changed (one cheap request per 50)
and downloads only those. Something never downloaded still needs a refresh: a new genre
list, or a person or place that no stored page or item links to.

`pipeline/docstore.py` is written for other sources too (books, websites). Texts that may not
be republished must not go in this public repository: the build also reads a private
document folder named by `PRIVATE_DOCS`, and only what is extracted (facts, short quotes,
page references) reaches the database.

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

## The web app (`app/`, `worker/`)

A globe (MapLibre GL, bundled in `app/vendor/`, with OpenFreeMap tiles) showing musicians' births,
deaths and homes, genre origins, teacher and band connections, schools and clubs, landmark gigs and
songs about places, with a genre filter, a timeline and search. Each build exports its data with
`pipeline/export_app.py` (`app-data/` on `pilot-results`); `.github/workflows/site.yml` deploys
`app/` with that data to Cloudflare as the Worker `melomundi` (`worker/`).

**Developer mode** (button at the bottom of the side panel) works through the Worker's `/api/`
routes, behind Cloudflare Access: you log in with your email, and the Worker, which holds the GitHub
token as a secret, appends your edits to the curation files (`curation/artists/…`,
`curation/organisations/…`) as `[[fact]]`, `[[reject]]`, `[[connection]]` and
`[[reject_connection]]` blocks, one commit per file; notes go to `curation/app_notes.md`. The
Worker checks the Access token and an email allow-list itself, so nothing is written without both.
The push starts a build, and the site updates when it finishes.
