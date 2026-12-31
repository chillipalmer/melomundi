#!/usr/bin/env python3
"""The genres of the database's musicians: Wikidata's (P136) and those the infobox of the English article links to.
Writes reports/artist_genres_s14.json.gz; what becomes of them is decided offline."""
import gzip
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(__file__))
import genre_split as G

ids = json.load(open(os.path.join(G.ROOT, "pipeline", "artist_ids.json")))
art, t0 = {}, time.time()
for i in range(0, len(ids), 500):
    for q, e in G.entities(ids[i:i + 500], props="claims|sitelinks|labels").items():
        art[q] = {"name": e.get("labels", {}).get("en", {}).get("value"), "p136": G.vals(e, "P136"),
                  "en": e.get("sitelinks", {}).get("enwiki", {}).get("title")}
    print(i, round(time.time() - t0), flush=True)
back = {a["en"]: q for q, a in art.items() if a["en"]}
ts = list(back)
for i in range(0, len(ts), 50):
    d = G.q(G.EN, action="query", titles="|".join(ts[i:i + 50]), prop="revisions", rvprop="content|ids", rvslots="main", rvsection=0)
    for p in d.get("query", {}).get("pages", []):
        rv = (p.get("revisions") or [{}])[0]
        wt = rv.get("slots", {}).get("main", {}).get("content", "")
        if p.get("title") in back:
            a = art[back[p["title"]]]
            a["rev"], a["box"] = rv.get("revid"), G.links(G.field(wt, ["genres?"]))[:20]
    if i % 1000 == 0:
        print("articles", i, round(time.time() - t0), flush=True)
tq = G.titles_to_q([x for a in art.values() for x in a.get("box", [])])
for a in art.values():
    a["box"] = list(dict.fromkeys(tq[x] for x in a.get("box", []) if tq.get(x)))
genres, todo = {}, {g for a in art.values() for g in a["p136"] + a["box"]}
for _ in range(6):
    todo -= set(genres)
    if not todo:
        break
    nxt = set()
    for q, e in G.entities(sorted(todo), props="claims|labels").items():
        genres[q] = {"name": e.get("labels", {}).get("en", {}).get("value"), "up": G.vals(e, "P279"), "p31": G.vals(e, "P31")}
        nxt |= set(genres[q]["up"])
    todo = nxt
with gzip.open(os.path.join(G.ROOT, "reports", "artist_genres_s14.json.gz"), "wt", encoding="utf-8") as f:
    json.dump({"artists": art, "genres": genres}, f, ensure_ascii=False)
print(len(art), "artists,", sum(bool(a["p136"]) for a in art.values()), "with a Wikidata genre,",
      sum(bool(a["box"]) for a in art.values()), "with one in the infobox;", len(genres), "genres")
