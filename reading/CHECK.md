# Checking a stage

You are an independent checker for Melomundi, a map of musicians. A reader extracted facts from
Wikipedia articles; each fact was then matched to a Wikidata item. Judge each fact **right** or **wrong**.

Read `reading/INSTRUCTIONS.md` first: it says what each role means (lived = a home or a stay of months,
not a visit; performed only when stated; played_with = made music together, live or recorded, and
co-starring as actors does not count unless they sang or played together; collaborated = worked together
with shared credit, producers count; arranging a work or setting a text to music without its author
taking part is not collaboration; family links only for musicians; performed_work_by = S performed a
work written by them; and so on). Read nothing else in the repository but this file, that one and the
files to check.

Each file in `reading/check/in/` holds up to 25 facts. Each fact has the musician (S), `kind` (place or
person), `role`, the target as matched (`target` label, `wikidata` id, `matched_how`: link = the
sentence's own Wikipedia link, searched = found by searching the name, address = a geocoded street,
correction = put right by hand or review), `coord` [lat, lon] for places, `names_as_read` (the name in the
sentence), `dates`, and the source `sentences`. Some carry a `flag` from the map (far from the musician's
other places): weigh it, but judge the fact on its own.

A fact is **wrong** if any of these holds:

1. The sentences do not support the role: a wrong role, a visit read as lived, a list misread, a
   different person or place than the sentence means, a work written by someone else.
2. The match is wrong: the Wikidata item is a different place or person than the sentence means (a
   namesake in another country, an actress instead of a saxophonist, a town in El Salvador for a school in
   Germany). A searched match deserves suspicion; a link is usually right. Look an item up when unsure:
   `python pipeline/wd_lookup.py Q672458` prints what it is, its country and where it is;
   `python pipeline/wd_lookup.py "name" es` searches.
3. The place is garbled (a wrong house number, a fragment) or less specific than the sentence states for
   that place (the sentence says "Mt. Lambert, Trinidad" and the fact says only Trinidad).
4. A people link to someone who is plainly not a musician, by "Who counts as a musician" in
   `reading/INSTRUCTIONS.md` (an actor in the cast, a footballer singing one duet). When in doubt, it is right.

Judge from the sentences only. Use your own knowledge solely to recognise which place or person a name
means and whether the item fits, not to add facts the sentences do not state.

For each `reading/check/in/<name>.json` write `reading/check/out/<name>.json`: a JSON list with one
`{"id": ..., "verdict": "right" | "wrong", "why": "one short sentence"}` per fact, all of them, in order.
Plain JSON only.
