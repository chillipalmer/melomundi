# Curation

This folder is Melomundi's permanent, hand-made data. Everything else (the stored Wikidata
items and Wikipedia pages) comes from outside and is kept in harvest snapshots; these files
are the only place your own decisions live. Each build
merges them on top of the harvest.

```
curation/
  sources.toml          bibliography: one entry per book, website, archive, interview…
  artists/<name>.toml   one file per artist: extra facts, rejections, names, ids
  places/<name>.toml    one file per place: new places (a bar, a demolished square) or
                        corrections to Wikidata places (precision, coordinates, parents)
  organisations/<name>.toml  one file per organisation: escola de samba, gharana,
                        academy, radio station, record label, orchestra, club
```

Start from `artists/_template.toml` and `places/_template.toml` (files starting with `_`
are ignored). Check your edits before committing:

```
python pipeline/curation.py check
```

Pushing a change to `curation/` rebuilds the database on GitHub Actions in a couple of
minutes, from the stored Wikidata snapshot (no new download). The result is published to
the `pilot-results` branch, with `changes.md` listing exactly what your edit changed.

## Musicians list and genres

`genres.toml` is the Melomundi genre list (key, name, region, origin). `seed_musicians.csv` lists
musicians and ensembles to include, one row per name:

```
name,genres,wikidata,note
Pixinguinha,choro;samba,,
```

- `genres`: one or more genre keys from `genres.toml`, separated by `;`. A musician can be in any
  number of genres; list them once, not once per genre.
- `wikidata`: leave blank and the harvest matches the name to Wikidata. Fill it in (`wd:Q…`) to
  fix a wrong or ambiguous match; `seed_review.csv` in each build lists the names that need a look.
- Two names that turn out to be the same Wikidata item become one artist with both sets of genres.

What a change costs:
- adding names: only the new names (and any still unresolved) are looked up (a few minutes);
- editing genres, or `genres.toml`: no download, just a rebuild (~2 minutes);
- removing names: no download, just a rebuild; the artist leaves the database;
- everything is re-downloaded from Wikidata and Wikipedia monthly (1st of the month), or when you
  ask: GitHub → Actions → Melomundi build → Run workflow → mode `refresh`. Changes to the harvest
  code don't trigger a download on their own.

## Who is left out

`not_musicians.json` lists people who do not belong in a map of musicians (Meryl Streep). `people` and
`names` leave the map altogether; `article_only` keeps musicians' links to a writer (Borges) but not the
facts of the writer's own article. It is applied each time the readings are matched.

A poet or writer whose words were only set to music or sung, without them taking part, is left out by the matching
itself (Shakespeare, Rilke). A collaboration in any article read keeps them; `worked_with_musicians` names
those who did work with musicians although the articles do not say so (Edith Sitwell, Tasso).

## Candidates from Wikipedia

Each build also publishes suggestions to the `pilot-results` branch: `candidates.md` (a
summary) and `candidates/artists/*.toml`, one file per artist, already in curation
format. They come from sentences in the artists' Wikipedia articles (Portuguese, Spanish,
Greek, Japanese and English) that say where someone was born or lived, or who they
studied or played with, and only include what the database does not already have: a
bairro inside the known birth city, a birthplace where none is known, a residence, or a
teacher, student or collaborator who is already in the database. Every block quotes its
sentence and links to the article revision.

To accept: open a file, delete the blocks that are wrong, move it into
`curation/artists/` (or copy its blocks into the artist's existing file), push.
Accepted suggestions stop being suggested.

## Identifiers

- `wd:Q381843` — anything in Wikidata (artist, place). Use the Q number from its page.
- `mm:some-slug` — something Melomundi creates: an artist or place not in Wikidata.
  Lowercase letters, digits, hyphens. Never rename one once used.

## Facts

A fact is a role, a place and/or a date, and at least one source:

```toml
[[fact]]
role = "lived"                     # born died formed dissolved origin lived active
place = "mm:praca-onze"            # studied performed recorded composed citizenship
date = "1915~/1920"
sources = [{ ref = "my-book", locator = "p. 40", quote = "morava na Praça Onze…" }]
```

The same claim from several sources (Wikidata, a book, an interview) becomes one fact
with several sources. Two claims that cannot both be true (two birth years, two
unrelated birthplaces) are marked **disputed** automatically. A curated, accepted fact
outranks the harvest: when it conflicts with Wikidata, only the Wikidata claim is
marked disputed.

## Connections between artists

```toml
[[connection]]
type = "student_of"                # from this artist's point of view
artist = "wd:Q281086"              # the other artist
place = "mm:some-place"            # optional
date = "1925/1930"                 # optional
sources = [{ ref = "my-book", locator = "p. 61" }]
```

| type | stored as |
|---|---|
| `teacher_of` / `student_of` | teacher → student |
| `influenced` / `influenced_by` | influence → influenced |
| `member_of` / `has_member` | member → group |
| `accompanied` / `accompanied_by` | accompanist → accompanied |
| `played_with`, `collaborated`, `related` | either way round |

Write each connection once, in either artist's file. Wikidata's own teacher, student,
influence and membership statements are harvested automatically, and people they point
to outside the genre lists are fetched as well (one step out). A curated connection that
matches a harvested one merges with it, filling in place and date. Wrong ones can be
rejected with `[[reject_connection]]` (type, artist, reason).

## Organisations and affiliations

An organisation has its own facts (`formed`, `based`, `dissolved`, each with a place
and/or date) and links to other organisations (`part_of`, `successor_of`, `split_from`).
See `organisations/_template.toml`. Artists link to organisations from their own file:

```toml
[[affiliation]]
organisation = "wd:Q…"             # or "mm:…" with a file in organisations/
role = "composer"
date = "1935/1950"
sources = [{ ref = "my-book", locator = "p. 80" }]
```

Roles: `member`, `founder`, `director`, `president`, `composer`, `puxador`,
`mestre_de_bateria`, `passista`, `belongs_to` (gharana), `studied_at`, `taught_at`,
`employee`, `performer`, `signed_to`, `associated`, `other`.

From Wikidata, every escola de samba and gharana is harvested with the people linked to
them, plus the academies, radio stations, record labels, orchestras and clubs that
harvested artists are linked to ("member of", "educated at", "employer", "record label",
"affiliation"). Political parties, companies and honorary academies are ignored. Wrong
affiliations can be rejected with `[[reject_affiliation]]` (organisation, role, reason).

## Rejecting a claim

```toml
[[reject]]
role = "born"
date = "1898-04-23"                # the wrong value as it circulates
reason = "Corrected by the birth record"
sources = [{ ref = "my-book", locator = "p. 34" }]
```

The wrong claim stays in the database, marked rejected, with the reason, so it is
documented rather than lost. Rejecting only a date keeps the place from the same claim
(and vice versa).

A reject matches every claim with that role, place and/or date: `place = "wd:Q2079"` alone
rejects Leipzig at any date. Add `exact = true` to reject one claim only: a place with no
date then means the undated claim, and the other half is not kept. The app's Wrong and Fix
buttons always write `exact = true`.

A genre's origin is rejected in `genres.toml` with `[[<key>.reject]]` (role `originated` or
`scene`, place and/or date, `exact`, reason), after the genre's own table.

An undated claim is not shown in the app when a dated claim with the same role and place is
(Bach "active in Leipzig" next to "active in Leipzig 1723–1750"); it stays in the database.

## Dates (EDTF)

| write | means |
|---|---|
| `1897-04-23` / `1897-04` / `1897` | day / month / year |
| `189X` / `18XX` | some year in the 1890s / the 1800s |
| `1925~` | circa 1925 (treated as 1923–1927) |
| `1925?` | 1925, but uncertain |
| `1925/1930` | from 1925 to 1930 |
| `1931/..` / `../1935` | from 1931 on / until 1935 |

## Web lookups (`web_lookups.jsonl`)

Answers to the open questions the build lists in `lookups.csv` (missing or country/region-level birth,
death and formation places and dates, unresolved conflicts), found by searching the web. One JSON
object per line:

    {"artist": "wd:Q963396", "role": "born", "place": "wd:Q20228695", "date": "1979-02-01",
     "quote": "<the sentence the answer was read from>", "url": "<its address>", "searched": "2026-12-11"}

or, when a search found nothing usable, `{"artist": …, "asks": …, "searched": …, "answer": "none"}`
(also `"conflicting"`: sources disagree; `"unplaced"`: the place has no Wikidata item yet; with a `note`).
An artist with any line is not listed in `lookups.csv` again.

These are claims like the harvested ones, not editorial decisions: each site is one vote when claims
conflict (a Wikipedia page already counted as an article does not vote twice), and a disagreement no
source settles becomes a conflict card on the review page. Rules for recording an answer:
- only a statement about this person's birth, death or founding; never a guess from "from X" or "based in X"
- Japanese 出身(地) is recorded as the birthplace only when nothing more specific is published
- quotes stay short (one sentence, ≤300 characters)
