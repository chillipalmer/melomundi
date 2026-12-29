#!/usr/bin/env python3
"""The full text and the infobox of every article in the genre lists, to look origins up in and to check quotes
against. Writes reports/genre_text2.json.gz."""
import gzip
import html
import json
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
import genre_split as G

ts = []
ts += json.load(open(os.path.join(G.ROOT, "pipeline", "genre_extra.json")))
ts = [t for t in dict.fromkeys(ts) if t]
out = {}
for s_ in ("Pop Melayu musik genre", "carimbó origem século"):
    lg = "id" if "Pop" in s_ else "pt"
    r = G.q(f"https://{lg}.wikipedia.org/w/api.php?", action="query", list="search", srsearch=s_, srlimit=8)
    print([x["title"] for x in r["query"]["search"]])
    ts += [lg + ":" + x["title"] for x in r["query"]["search"][:3]]
for i, t in enumerate(ts):
    m = t.split(":", 1); lang, tt = (m[0], m[1]) if len(m) == 2 and len(m[0]) == 2 else ("en", t)
    d = G.q(f"https://{lang}.wikipedia.org/w/api.php?", action="query", prop="extracts|revisions|pageprops", titles=tt.split("#")[0], redirects=1, explaintext=1, rvprop="ids|content", rvslots="main")
    pg = (d.get("query", {}).get("pages") or [{}])[0]
    rv = (pg.get("revisions") or [{}])[0]
    out[t] = {"title": pg.get("title"), "rev": rv.get("revid"), "qid": pg.get("pageprops", {}).get("wikibase_item"), "text": pg.get("extract", ""), "head": rv.get("slots", {}).get("main", {}).get("content", "")[:6000]}
    if i % 50 == 0:
        print(i, t, flush=True)
with gzip.open(os.path.join(G.ROOT, "reports", "genre_text2.json.gz"), "wt", encoding="utf-8") as f:
    json.dump(out, f, ensure_ascii=False)
print(len(out), sum(bool(x["text"]) for x in out.values()))
# 1798423278
