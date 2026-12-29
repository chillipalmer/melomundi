#!/usr/bin/env python3
"""The remaining articles for the genre check: links that give only a version number, and named extras."""
import gzip, json, os, sys
sys.path.insert(0, os.path.dirname(__file__))
import genre_split as G
P = os.path.join(G.ROOT, "reports", "genre_check.json.gz")
R = json.load(gzip.open(P, "rt", encoding="utf-8")); X = json.load(open(os.path.join(G.ROOT, "pipeline", "genre_extra2.json"))); T = R["texts"]
def page(lang, **kw):
    d = G.q(f"https://{lang}.wikipedia.org/w/api.php?", action="query", prop="extracts|revisions|pageprops", explaintext=1, rvprop="ids|content", rvslots="main", redirects=1, **kw)
    pg = (d.get("query", {}).get("pages") or [{}])[0]; rv = (pg.get("revisions") or [{}])[0]
    return {"title": pg.get("title"), "rev": rv.get("revid"), "qid": pg.get("pageprops", {}).get("wikibase_item"), "text": (pg.get("extract") or "")[:60000], "head": rv.get("slots", {}).get("main", {}).get("content", "")[:5000]}
for k, vs in X["old"].items():
    a = [x for x in R["genres"][k]["articles"] if not x.endswith(":/w/index.php")]
    for v in vs:
        lang, o = v.split(":")
        try:
            d = G.q(f"https://{lang}.wikipedia.org/w/api.php?", action="query", prop="revisions", revids=o, rvprop="ids|content", rvslots="main")
            pg = d["query"]["pages"][0]; key = lang + ":" + pg["title"]
            if key not in T:
                T[key] = page(lang, titles=pg["title"])
            T[key].setdefault("old", {})[o] = pg["revisions"][0]["slots"]["main"]["content"][:60000]
            T.setdefault("#rev", {})[v] = key
            if key not in a: a.append(key)
        except Exception as e:
            print(k, v, e)
    R["genres"][k]["articles"] = a
for k, ts in X["extra"].items():
    if k not in R["genres"]: print("?", k); continue
    for key in ts:
        if key not in T:
            T[key] = page(key[:2], titles=key[3:])
        if T[key]["text"] and key not in R["genres"][k]["articles"]: R["genres"][k]["articles"].append(key)
for v in R["genres"].values():
    v["articles"] = [a for a in v["articles"] if T.get(a, {}).get("text")]
print("no text", [k for k, v in R["genres"].items() if not v["articles"]])
with gzip.open(P, "wt", encoding="utf-8") as f: json.dump(R, f, ensure_ascii=False)
