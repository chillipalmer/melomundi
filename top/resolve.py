"""Wikidata items of the articles named in top/out/*.json, and candidates for the names without an article: top/qid.json."""
import collections, glob, json, os, time, urllib.parse, urllib.request

def get(host, **p):
    p.update(format="json", formatversion=2, maxlag=5)
    for n in range(6):
        try:
            h = {"User-Agent": "Melomundi/1.0 (https://github.com/chillipalmer/melomundi)"}
            if os.environ.get("WIKIMEDIA_TOKEN"): h["Authorization"] = "Bearer " + os.environ["WIKIMEDIA_TOKEN"]
            d = json.load(urllib.request.urlopen(urllib.request.Request(f"https://{host}/w/api.php?" + urllib.parse.urlencode(p), headers=h), timeout=60))
            if "error" not in d: return d
        except Exception: pass
        time.sleep(4 * (n + 1))
    return {}

out = json.load(open("top/qid.json", encoding="utf-8")) if os.path.exists("top/qid.json") else {}
T, names = collections.defaultdict(list), {}
for f in glob.glob("top/out/*.json"):
    for a in json.load(open(f, encoding="utf-8"))["artists"]:
        if a.get("wiki"):
            l, t = a["wiki"].split(":", 1)
            if a["wiki"] not in out: T[l].append(t)
        elif "name:" + a["name"] not in out: names[a["name"]] = a.get("native")
for l, ts in T.items():
    ts = list(dict.fromkeys(ts))
    for i in range(0, len(ts), 40):
        d = get(f"{l}.wikipedia.org", action="query", prop="pageprops", ppprop="wikibase_item|disambiguation", redirects=1, titles="|".join(ts[i:i + 40])).get("query", {})
        back = {}
        for k in ("normalized", "redirects"):
            for r in d.get(k, []): back.setdefault(r["to"], []).append(r["from"])
        for p in d.get("pages", []):
            q = p.get("pageprops", {}); v = None if "disambiguation" in q else q.get("wikibase_item"); todo = [p["title"]]
            while todo:
                x = todo.pop(); out[f"{l}:{x}"] = v; todo += back.get(x, [])
for n, nat in names.items():
    ids = []
    for s, lg in ((n, "en"), (nat, "en")):
        if s: ids += [[x["id"], x.get("label"), x.get("description")] for x in get("www.wikidata.org", action="wbsearchentities", search=s, language=lg, uselang="en", type="item", limit=5).get("search", [])]
    out["name:" + n] = ids[:6]
json.dump(out, open("top/qid.json", "w", encoding="utf-8"), ensure_ascii=False, indent=0)
print(len(out), sum(1 for v in out.values() if v))
# languages of the articles, kind and occupation of every item: top/links.json
links = json.load(open("top/links.json", encoding="utf-8")) if os.path.exists("top/links.json") else {}
todo = sorted({v for v in out.values() if isinstance(v, str)} - set(links))
for i in range(0, len(todo), 50):
    for q, e in get("www.wikidata.org", action="wbgetentities", ids="|".join(todo[i:i + 50]), props="sitelinks|claims|labels|descriptions", languages="en").get("entities", {}).items():
        val = lambda p: [c["mainsnak"]["datavalue"]["value"]["id"] for c in e.get("claims", {}).get(p, []) if c["mainsnak"].get("datavalue")]
        links[q] = {"label": e.get("labels", {}).get("en", {}).get("value"), "desc": e.get("descriptions", {}).get("en", {}).get("value"),
                    "wikis": [k[:-4] for k in e.get("sitelinks", {}) if k.endswith("wiki") and k not in ("commonswiki", "specieswiki", "simplewiki")], "p31": val("P31"), "p106": val("P106"), "p27": val("P27")}
json.dump(links, open("top/links.json", "w", encoding="utf-8"), ensure_ascii=False, indent=0)
print(len(links), "items with their languages")
