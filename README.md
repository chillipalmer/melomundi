# Melomundi articles

The Wikipedia articles Claude has read, one file per article and language: `<Wikidata id>_<lang>.json`
with the title, the revision id and its full wikitext. Each is the exact revision the readings in
`curation/core_claude/` (branch `pilot/llm-readings`) were made from, as pinned in
`curation/core_claude/revisions.json`; sentence numbers in the readings refer to it.

Files are added by the reading workflow and never refreshed on their own. Re-reading an article at a
newer revision replaces its file, its pin and its reading together.

Wikipedia text is licensed CC BY-SA 4.0: each file names its article and revision, which is the
attribution (https://<lang>.wikipedia.org/w/index.php?oldid=<revid>). Copyrighted text, such as
books, never goes on this branch or anywhere in this public repository.
