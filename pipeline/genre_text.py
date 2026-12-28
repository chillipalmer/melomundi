#!/usr/bin/env python3
"""The full text and the infobox of every article in the genre lists, to look origins up in and to check quotes
against. Writes reports/genre_text.json.gz."""
import gzip
import html
import json
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
import genre_split as G

ts = [html.unescape(e.get("article") or e["title"]) for e in json.load(open(os.path.join(G.ROOT, "reports", "genre_list.json")))]
ts += json.load(open(os.path.join(G.ROOT, "pipeline", "genre_extra.json")))
ts = [t for t in dict.fromkeys(ts) if t and not t.startswith(("Music of", "Culture of"))]
out = {}
for i, t in enumerate(ts):
    d = G.q(G.EN, action="query", prop="extracts|revisions|pageprops", titles=t.split("#")[0], redirects=1, explaintext=1, rvprop="ids|content", rvslots="main")
    pg = (d.get("query", {}).get("pages") or [{}])[0]
    rv = (pg.get("revisions") or [{}])[0]
    out[t] = {"title": pg.get("title"), "rev": rv.get("revid"), "qid": pg.get("pageprops", {}).get("wikibase_item"), "text": pg.get("extract", ""), "head": rv.get("slots", {}).get("main", {}).get("content", "")[:3500]}
    if i % 50 == 0:
        print(i, t, flush=True)
with gzip.open(os.path.join(G.ROOT, "reports", "genre_text.json.gz"), "wt", encoding="utf-8") as f:
    json.dump(out, f, ensure_ascii=False)
print(len(out), sum(bool(x["text"]) for x in out.values()))
