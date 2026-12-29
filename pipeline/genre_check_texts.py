#!/usr/bin/env python3
"""Current text and infobox of the articles behind every genre origin, the genre's own article where the source
is another one, and other languages' articles for genres without a date. Writes reports/genre_check.json.gz."""
import gzip, json, os, sys
sys.path.insert(0, os.path.dirname(__file__))
import genre_split as G
L = ["es", "pt", "fr", "de", "it", "ru", "ar", "tr", "id", "ms", "ja", "ko", "hi", "bn", "th", "vi", "uk", "ca", "gl", "eu", "da", "sv", "no", "pl", "hy", "az", "fa", "ku", "ur"]
D = json.load(open(os.path.join(G.ROOT, "pipeline", "genre_articles.json")))
texts = {}


def get(key):
    if key in texts:
        return texts[key]
    lang, t = key.split(":", 1)
    d = G.q(f"https://{lang}.wikipedia.org/w/api.php?", action="query", prop="extracts|revisions|pageprops|langlinks", titles=t, redirects=1, explaintext=1, rvprop="ids|content", rvslots="main", lllimit=500)
    pg = (d.get("query", {}).get("pages") or [{}])[0]
    rv = (pg.get("revisions") or [{}])[0]
    w = rv.get("slots", {}).get("main", {}).get("content", "")
    texts[key] = {"title": pg.get("title"), "rev": rv.get("revid"), "qid": pg.get("pageprops", {}).get("wikibase_item"), "text": (pg.get("extract") or "")[:60000],
                  "head": w[:5000], "ll": {x["lang"]: x["title"] for x in pg.get("langlinks", [])}}
    return texts[key]


for i, (k, v) in enumerate(D.items()):
    a = list(v["articles"])
    if v["wikidata"] or not a:
        try:
            q = v["wikidata"]
            if q:
                e = G.q(G.WD, action="wbgetentities", ids=q, props="sitelinks", sitefilter="enwiki")["entities"][q]
                t = e.get("sitelinks", {}).get("enwiki", {}).get("title")
                if t and "en:" + t not in a:
                    a.append("en:" + t)
        except Exception as x:
            print(k, "wikidata", x)
    if "en:" + v["name"] not in a and not a:
        a.append("en:" + v["name"])
    for key in list(a):
        try:
            r = get(key)
            if not v["dated"] and key.startswith("en:"):
                for l in L:
                    if l in r["ll"] and len(a) < 9:
                        a.append(l + ":" + r["ll"][l]); get(a[-1])
        except Exception as x:
            print(k, key, x)
    v["articles"] = list(dict.fromkeys(a))
    if i % 50 == 0:
        print(i, k, flush=True)
for t in texts.values():
    t.pop("ll", None)
with gzip.open(os.path.join(G.ROOT, "reports", "genre_check.json.gz"), "wt", encoding="utf-8") as f:
    json.dump({"genres": D, "texts": texts}, f, ensure_ascii=False)
print(len(D), len(texts), sum(bool(t["text"]) for t in texts.values()))
