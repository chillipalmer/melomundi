# Reading musicians' Wikipedia articles for Melomundi

Each input file (`reading/in/<Q>_<lang>.txt`) is one Wikipedia article about a musician or group, S, split into numbered sentences: `[n] text`. Read the whole article in order, as a careful human reader would, using the surrounding sentences to work out who "he", "she", "they" or a surname refers to, and who the members of a group are.

List **every fact the article states about S** of the kinds below, one JSON object per line, in `reading/out/<Q>_<lang>.jsonl`:

```
{"n": 12, "kind": "place", "role": "born", "name": "Raiding", "date": "22 October 1811"}
{"n": 40, "kind": "person", "role": "student_of", "name": "Carl Czerny", "date": "1822"}
```

- `n`: the number of the sentence that states the fact (the one sentence that best supports it). If several sentences state the same fact, give one line per sentence.
- `name`: exactly as written in that sentence (keep the article's language and spelling). Never translate or normalise.
- `base`: only when the written name carries a grammatical ending, postposition or particle, or is an adjective (Hungarian "Bécsben" → "Bécs", "párizsi" → "Párizs"; Bengali "কলকাতায়" → "কলকাতা"; "Viennese" → "Vienna"): the form its Wikipedia article title would have, in the same language. Leave it out otherwise.
- `latin`: only when the name is not in Latin script (Japanese, Arabic, Bengali, Hindi, Russian…): the
  name as usually spelled in English ("ইহুদি মেনুহিনের" → "Yehudi Menuhin", "美空ひばり" → "Hibari Misora",
  "أحمد رامي" → "Ahmed Rami"). Leave it out if you don't know how it is usually spelled.
- `date`: as written in or near that sentence, or "".
- Only what the article states. Do not add what you know from elsewhere. When unsure, leave it out: a missing fact costs less than a wrong one.

## Who counts as a musician

Melomundi maps people known mainly as musicians (they have performed music live), and people who wrote the
music or the words that others perform. An actor who sometimes sings on Broadway or in a film is not a
musician (Meryl Streep); a singer who also acts is (Julie Andrews, Yves Montand). Do not be strict: when in
doubt, they count.

- If the article shows that S is plainly not one (an actor, a cleric, an aristocrat, a novelist), write an
  empty output file.
- Leave out people links to someone who is plainly not one: an actor in the cast, a television host, a
  footballer singing one duet, a politician, S's acting or drawing teacher. Librettists, lyricists and poets
  whose words were set or sung stay, and so do choreographers and impresarios who made works with S.

## Places (kind "place")

Only named geographic places where **S** was: a country, region, city, town, neighbourhood, street or address, or a building or venue (concert hall, theatre, club, church, school, conservatory, studio, hospital, house). Give the most specific place the sentence names, and if it names both a venue and its city, give both as separate lines.

Roles:
- `born` — S's own birth (not a child's or a parent's).
- `died` — S's own death. Not a burial, funeral or grave.
- `lived` — S made a home there: lived, grew up, moved to, settled, kept a residence, spent months or more there. Not a stay, stop, trip, visit, holiday, tour stop or hospital stay ("after stays in Como and Milan they settled in Venice": only Venice is lived).
- `studied` — studied at or in (a school, conservatory, university, or a city where S studied music).
- `active` — held a job, post or residency there; taught or directed there. Not merely being successful, famous or popular there.
- `performed` — S performed there in person: a concert, recital, tour stop, residency, festival appearance. Only when the sentence says or plainly implies S performed; visiting or passing through is not performing.
- `recorded` — S recorded there (a studio, a city).
- `composed` — S wrote a work there.
- `formed`, `based` — for a group: where it was founded / based.

Not place facts: success, fame or popularity in a place; a work of S performed, premiered, broadcast or published somewhere without S being there; a language, nationality or people ("Egyptian Arabic", "French"); cemeteries and burials; places in titles of works.

## People (kind "person") — read from S's side

- `family` — parent, child, sibling, spouse, partner, other relative, only if that relative is a musician
  (singer, instrumentalist, composer, conductor…) as the article says or plainly shows. Add
  `"musician": true` to every family line. Relatives who are not musicians (dancers, actors, writers,
  everyone else) are left out.
- `student_of` — S studied with them, took lessons from them, was trained or mentored by them. "Disciple of" counts only with a teaching cue, or in traditions where discipleship is formal study (Indian classical, Japanese 弟子/門下/師事, Portuguese/Spanish "discípulo").
- `teacher_of` — S taught, trained or mentored them.
- `influenced_by` — S's music was influenced by theirs (stated), or S admired/imitated their music. Musicians only; not patrons, writers, relatives.
- `influenced` — their music was influenced by S's.
- `collaborated` — S and they worked on the same work together and are both credited: co-wrote or
  co-composed it, lyricist and composer, produced it, a recorded or released duet, a shared album, a
  credited featured artist. Arranging or orchestrating someone's work is not this (see below), nor is
  finishing their work after their death (that is `work_arranged_by` / `arranged_work_by`), nor
  setting a poem or text to music without its author taking part (`set_text_by` / `text_set_by`). A
  poet who wrote the words with or for the musician — a lyricist working with them — is `collaborated`.
- `played_with` — S performed music with them without a shared credit: same stage, tour, band or
  orchestra, accompanied, session work, a duet sung live. A joint album or recording is BOTH `collaborated`
  and `played_with` (two lines). Acting together in a play or film counts only if the text says they sang or played music
  together in it (a musical, a film in which both sing).
- `member_of` — S was a member of that band, orchestra, choir or ensemble.
- `has_member` — (S is a group) they were a member of S: founders, line-ups, "the band consisted of …", former and later members.
- `performed_work_by` — S performed, conducted or recorded a work written by them, without working on it together. A singer's song whose words or music someone else wrote (Japanese 作詞/作曲 credits included) is this, not collaborated.
- `arranged_work_by` — S arranged or orchestrated a work written by them (this can be long after the
  author's death, so it is never `collaborated` on its own).
- `work_arranged_by` — they arranged or orchestrated a work written by S.
- `set_text_by` — S set to music a poem or text by them, without them taking part (often years after
  it was written or after their death): a song or setting of their poem, "musicalizó", "vertonte".
- `text_set_by` — they set to music a poem or text by S, without S taking part.
- `work_performed_by` — they performed or recorded a work written by S.

Not people links: actors who only appeared in a film with S, film directors S scored for, friends, acquaintances, meetings, rivals, lovers (unless spouse/partner — then family), patrons, employers, officials, dedicatees, critics, people S played FOR (a pope, a president), people only linked to S's relatives or teachers, and S themself.

## Output

Do not use scripts or keyword searches to find facts: read every sentence. If a file yields no facts, still create its output file, empty.

Write only the JSONL file (UTF-8, one object per line, no other text). When done, reply with one line: the file name and the number of facts written.
