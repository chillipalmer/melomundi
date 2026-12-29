#!/usr/bin/env python3
"""Candidates on Wikidata for a list of musicians' names (pipeline/names.json). Writes reports/name_match.json."""
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(__file__))
import genre_split as G

names = json.load(open(os.path.join(G.ROOT, "pipeline", "names.json")))
ALT = json.load(open(os.path.join(G.ROOT, "pipeline", "names_alt.json")))
cand = {}
by = {}
for r in names:                                   # "enwiki:Kaleo (band)" -> its item
    m = re.fullmatch(r"([a-z_]+)wiki:(.+)", r[1])
    if m:
        by.setdefault(m.group(1), []).append(r)
for lang, rs in by.items():
    for i in range(0, len(rs), 50):
        ts = [r[1].split(":", 1)[1] for r in rs[i:i + 50]]
        d = G.q(f"https://{lang}.wikipedia.org/w/api.php?", action="query", titles="|".join(ts), redirects=1, prop="pageprops", ppprop="wikibase_item")["query"]
        mv = {x["from"]: x["to"] for x in d.get("normalized", [])}
        rd = {x["from"]: x["to"] for x in d.get("redirects", [])}
        pg = {x["title"]: x.get("pageprops", {}).get("wikibase_item", "") for x in d["pages"]}
        for r, t in zip(rs[i:i + 50], ts):
            t = mv.get(t, t)
            r[1] = pg.get(rd.get(t, t), "")
for name, q, note, genres in names:
    ids = [q] if q else []
    if not q:
        for s in dict.fromkeys(ALT.get(name, []) + [name, re.sub(r"\s*\(.*?\)", "", name), re.sub(r"[-’']", " ", name), re.sub(r"\s+(I|II|III|IV|V|VI|VII|X|XIV)$", "", name)]):
            for lang in ("en", "zh", "ru", "es") if s in ALT.get(name, []) else ("en", "fr", "de"):
                d = G.q(G.WD, action="wbsearchentities", search=s, language=lang, uselang="en", type="item", limit=8)
                ids += [x["id"] for x in d.get("search", [])]
            if len(set(ids)) >= 5:
                break
        d = G.q(G.WD, action="query", list="search", srsearch=ALT.get(name, [re.sub(r"\(.*?\)", "", name)])[0], srlimit=6)
        ids += [x["title"] for x in d.get("query", {}).get("search", [])]
    cand[name] = [x for x in dict.fromkeys(ids) if re.fullmatch(r"Q\d+", x)][:16]
allq = [q for v in cand.values() for q in v]
ents = {}
for i in range(0, len(allq), 50):
    d = G.q(G.WD, action="wbgetentities", ids="|".join(dict.fromkeys(allq[i:i + 50])), props="claims|labels|descriptions|aliases|sitelinks", languages="en|fr|de|es|mul|ja|ar|th|zh|pt|ru|id")
    ents.update(d.get("entities", {}))
occ = G.entities([o for e in ents.values() for p in ("P106", "P31", "P27", "P495", "P1303") for o in G.vals(e, p)], props="labels")
lab = lambda q: occ.get(q, {}).get("labels", {}).get("en", {}).get("value", q)


def yr(e, p):
    for c in e.get("claims", {}).get(p, []):
        v = c["mainsnak"].get("datavalue", {}).get("value")
        if v:
            return v["time"][1:5]


out = []
for name, q, note, genres in names:
    cs = []
    for x in cand[name]:
        e = ents.get(x, {})
        if "claims" not in e:
            continue
        L = e.get("labels", {})
        cs.append({"q": e.get("id", x), "label": next((L[k]["value"] for k in ("en", "mul", "fr", "de", "es", "ja", "ar", "th", "zh", "pt", "ru", "id") if k in L), None),
                   "alias": [a["value"] for a in e.get("aliases", {}).get("en", [])][:6], "desc": e.get("descriptions", {}).get("en", {}).get("value"),
                   "is": [lab(o) for o in G.vals(e, "P31")][:3], "occ": [lab(o) for o in G.vals(e, "P106")][:6], "from": [lab(o) for o in G.vals(e, "P27") + G.vals(e, "P495")][:3],
                   "born": yr(e, "P569"), "died": yr(e, "P570"),
                   "wikis": {k[:-4]: v["title"] for k, v in e.get("sitelinks", {}).items() if k.endswith("wiki") and k not in ("commonswiki", "specieswiki")}})
    out.append({"name": name, "given": q, "note": note, "genres": genres, "cand": cs})
json.dump(out, open(os.path.join(G.ROOT, "reports", "name_match.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1)
print(len(out), sum(bool(x["cand"]) for x in out))
