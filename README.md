# Melomundi

Explore music through geography and time: where musicians were born, lived, worked,
recorded and composed — down to the town and, where the evidence exists, the neighbourhood
or the building.

## Layout

- `schema/melomundi.sql` — core data model. Every geographic claim is a dated, sourced
  `located_fact`; every place carries a precision level (site / neighbourhood / locality /
  region / country) and sits in a time-aware place hierarchy.
- `pilot/` — multi-genre pilot harvest from Wikidata and MusicBrainz, measuring how much
  sub-city detail the open data actually holds.
  - `genres.json` — genres in the pilot
  - `pilot.py` — harvester, loader and coverage report (standard library only)
  - `test_pilot.py` — offline tests (`python pilot/test_pilot.py`)

## Running the pilot

GitHub: Actions → *Melomundi pilot harvest* → Run workflow, or push to a `pilot/**` branch.
The run uploads `pilot-output` (SQLite database, `coverage.md`, `place_classes.csv`,
`located_facts.geojson`) and shows the report in the run summary.

Locally: `python pilot/pilot.py` (Python 3.10+, internet access). Options via environment
variables are documented at the top of `pilot.py`.

## Data sources

Wikidata (CC0) and MusicBrainz (core data CC0). Photos are referenced as Wikimedia Commons
file names; each image's own licence and attribution must be shown where it is displayed.

The earlier `audit.py` connectivity test and its workflow are kept for reference.
