# Curation

This folder is Melomundi's permanent, hand-made data. Everything else (the Wikidata and
MusicBrainz harvest) can be thrown away and re-fetched; these files cannot. Each build
merges them on top of the harvest.

```
curation/
  sources.toml          bibliography: one entry per book, website, archive, interview…
  artists/<name>.toml   one file per artist: extra facts, rejections, names, ids
  places/<name>.toml    one file per place: new places (a bar, a demolished square) or
                        corrections to Wikidata places (precision, coordinates, parents)
```

Start from `artists/_template.toml` and `places/_template.toml` (files starting with `_`
are ignored). Check your edits before committing:

```
python pipeline/curation.py check
```

Pushing a change to `curation/` rebuilds the database on GitHub Actions; the result is
published to the `pilot-results` branch.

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

## Dates (EDTF)

| write | means |
|---|---|
| `1897-04-23` / `1897-04` / `1897` | day / month / year |
| `189X` / `18XX` | some year in the 1890s / the 1800s |
| `1925~` | circa 1925 (treated as 1923–1927) |
| `1925?` | 1925, but uncertain |
| `1925/1930` | from 1925 to 1930 |
| `1931/..` / `../1935` | from 1931 on / until 1935 |
