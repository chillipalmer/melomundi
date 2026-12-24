# Reviewing Wrong marks

Noah marked these facts wrong in the Melomundi app. Each file in `reading/review/in/` is one mark:
the musician, what was marked (`mark`: a place fact with its role, or a link to a person), the Wikidata
item it was matched to (`matched_to`), and the sentences it came from (`facts[].sentences`, each with its
language and text).

For each file `reading/review/in/<n>.json`, find out why the fact is wrong and write
`reading/review/out/<n>.json`:

```json
{"verdict": "wrong_match", "qid": "Q123", "why": "one or two sentences"}
```

Verdicts:

- `wrong_match` — the sentence does say it, but about a different place or person of the same name
  than the Wikidata item it was matched to (Bach's "St Michael's School" is the one in Lüneburg, not
  Toronto). Find the right Wikidata item and give it as `qid`. If none exists, give `"qid": null`.
  For a place, if `wd_lookup.py` shows the right item has no coordinates (many schools and churches),
  also give `"town"`: the Wikidata item of the town it is in, which has them.
  When the fact names a wider place than the sentence states ("Trinidad" where the sentence says
  "Mt. Lambert, Trinidad"), it is a `wrong_match` too: give the narrower place as `qid`.
- `wrong_reading` — the sentence does not say what the fact says: wrong role, wrong person, a visit
  read as "lived", a list misread, a different sentence's content.
- `right` — the sentence says it and the match is the right item. Say why, briefly: Noah looks at these
  again.

How to look:

- Read the sentences first. Decide from them what they say. Do not add knowledge of your own about the
  musician; you may use your knowledge only to recognise which place or person a name means when the
  sentence and the musician's other places make it plain (St Michael's School in a sentence about
  Bach's schooling in Lüneburg).
- Check the matched item: `python pipeline/wd_lookup.py Q672458` prints what it is, its country and
  where it is.
- Search for the right one: `python pipeline/wd_lookup.py "Michaelisschule Lüneburg" de` (try the name as
  read, in the sentence's language, then English; add the town). Pick only an item whose description,
  country and place fit the sentence. When unsure, give `"qid": null` and say so in `why`.
- Write plain JSON, one object per file, nothing else in the file.
