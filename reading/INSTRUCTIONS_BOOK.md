# Reading books for Melomundi

Read `reading/INSTRUCTIONS.md` first: everything there applies, with these differences.

Each input file (`reading/in/<slug>__<part>.txt`) is one part of a book (about 500 numbered sentences,
with chapter headings marked `##`). A book is not about one musician S: it can tell facts about many.
The file's first line says which book it is, and whether it is a biography of one person.

- Give every fact a `who`: the musician or group the fact is about, by the fullest name the book
  uses for them (use the surrounding sentences to work out who "he", "she", "they", a nickname or a
  surname alone refers to). In a biography, facts about its subject have the subject as `who`.
- Facts are about `who` exactly as they would be about S: `born` is who's own birth, `student_of`
  means who studied with `name`, and so on.
- Only musicians and groups are a `who`. Facts about patrons, critics, relatives and others who are
  not musicians are left out, unless the fact is a link to a musician (then make the musician `who`).
- If a part begins in the middle of a story, use what the part itself makes clear; do not guess who
  "he" is if the part never says.

Output: `reading/out/<slug>__<part>.jsonl`, one object per line, e.g.

```
{"n": 1204, "who": "Pixinguinha", "kind": "place", "role": "performed", "name": "Paris", "date": "1922"}
{"n": 1205, "who": "Pixinguinha", "kind": "person", "role": "member_of", "name": "Oito Batutas", "date": "1919"}
```

`base` works as in the main instructions.
