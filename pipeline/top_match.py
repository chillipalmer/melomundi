#!/usr/bin/env python3
"""The leading artists of every genre (pipeline/top_in.json): candidates on Wikidata, and whether the candidate's own
Wikipedia articles name the genre, or the genre's article names them. Writes reports/top_<part>.json."""
import json, os, re, sys, time, unicodedata, urllib.parse
sys.path.insert(0, os.path.dirname(__file__))
import genre_split as G
P, NP = int(os.environ["PART"]), int(os.environ["PARTS"]); D = json.load(open("pipeline/top_in.json"))
ROWS = D["rows"][P::NP]; t0 = time.time()
LANG = "en|fr|de|es|pt|it|ru|ja|zh|ar|tr|id|th|pl|sv|fi|nl|ca|gl|eu|el|bg|sr|mk|uk|ro|cs|hu|da|no|lt|ko|vi|hi|bn|ta|te|mr|ne|fa|ku|ckb|he|hy|az|kk|kab|sw|mul"
def key(s): return re.sub(r"[\W_]+", " ", "".join(c for c in unicodedata.normalize("NFKD", (s or "").lower()) if not unicodedata.combining(c))).strip()
MU = re.compile(r"music|singer|fiddl|bagpip|qawwal|chant|performing|artist|noh |gagaku|dombra|compos|conduct|pianist|violin|guitar|rapper|band|songwrit|dj|disc jockey|drum|cell|instrument|orchestra|ensemble|duo|player|lute|poet|dancer|performer|vocal|opera|saxo|trumpet|oud|trio|group|griot|producer|choir|chorus|lyric|entertain|cantaor|bandura|musicolog|folklor|fiddl|bagpip|qawwal|chant|performing|artist|reciter|noh|gagaku|tanbur|kobyz|dombra|zither|poet|baul", re.I)
def wiki(l): return f"https://{l}.wikipedia.org/w/api.php?"
def text(l, t):
    try:
        d = G.q(wiki(l), action="query", prop="revisions", rvprop="content", rvslots="main", redirects=1, titles=t)
        return key(d["query"]["pages"][0]["revisions"][0]["slots"]["main"]["content"])
    except Exception: return ""
# the genres' names in all languages, and the text of their own articles
need = sorted({g for r in ROWS for g in r[2]}); term, gtext = {}, {}
ge = {}
ids = [D["gwd"][g] for g in need if g in D["gwd"]]
for i in range(0, len(ids), 50): ge.update(G.q(G.WD, action="wbgetentities", ids="|".join(ids[i:i + 50]), props="labels|aliases|sitelinks", languages=LANG).get("entities", {}))
for g in need:
    e = ge.get(D["gwd"].get(g), {}); s = {D["gname"].get(g, g)} | {x.strip() for x in re.split(r"[/(),]", D["gname"].get(g, g))}
    s |= {v["value"] for v in e.get("labels", {}).values()} | {a["value"] for v in e.get("aliases", {}).values() for a in v}
    arts = [[k[:-4], v["title"]] for k, v in e.get("sitelinks", {}).items() if k.endswith("wiki") and len(k) < 8] or D["art"].get(g, [])
    s |= {re.sub(r"\s*\(.*?\)", "", t) for l, t in arts}
    s = {key(x) for x in s}; term[g] = {x for x in s if len(x) > 3 or (x and not re.search(r"[a-z]", x))} or s
    arts = [[l, urllib.parse.unquote(t)] for l, t in arts]; arts.sort(key=lambda a: (a[0] != "en", a[0] not in ("es", "fr", "pt", "de", "ja", "ru")))
    gtext[g] = " " + " ".join(text(l, t) for l, t in arts[:4]) + " "
print("genres", len(need), int(time.time() - t0), flush=True)
def cands(name, given):
    if given: return [given]
    ids = []
    for s in dict.fromkeys([name, re.sub(r"[-’']", " ", name)]):
        for lang in ("en", "fr", "es"):
            ids += [x["id"] for x in G.q(G.WD, action="wbsearchentities", search=s, language=lang, uselang="en", type="item", limit=10).get("search", [])]
        if len(set(ids)) >= 3: break
    if len(set(ids)) < 3: ids += [x["title"] for x in G.q(G.WD, action="query", list="search", srsearch=name, srlimit=6).get("query", {}).get("search", [])]
    return [x for x in dict.fromkeys(ids) if re.fullmatch(r"Q\d+", x)][:12]
out = []
for k in range(0, len(ROWS), 40):
    ch = ROWS[k:k + 40]; C = [cands(n, g) for n, g, _ in ch]; al = list(dict.fromkeys(x for c in C for x in c)); E = {}
    for i in range(0, len(al), 50): E.update(G.q(G.WD, action="wbgetentities", ids="|".join(al[i:i + 50]), props="claims|labels|descriptions|aliases|sitelinks", languages=LANG).get("entities", {}))
    occ = G.entities([o for e in E.values() for p in ("P106", "P31", "P27", "P495") for o in G.vals(e, p)], props="labels"); lab = lambda q: occ.get(q, {}).get("labels", {}).get("en", {}).get("value", q)
    for (name, given, gs), c in zip(ch, C):
        cs = []
        for x in c:
            e = E.get(x, {})
            if "claims" not in e: continue
            L = e.get("labels", {}); lb = next((L[l]["value"] for l in ("en", "mul", "es", "fr", "pt", "de") if l in L), next((v["value"] for v in L.values()), None))
            r = {"q": e.get("id", x), "label": lb, "desc": (e.get("descriptions", {}).get("en") or {}).get("value"), "is": [lab(o) for o in G.vals(e, "P31")][:3], "occ": [lab(o) for o in G.vals(e, "P106")][:6], "from": [lab(o) for o in G.vals(e, "P27") + G.vals(e, "P495")][:3], "p136": G.vals(e, "P136")}
            if not given and not MU.search(" ".join([r["desc"] or ""] + r["occ"] + r["is"])): continue
            nm = {key(v["value"]) for v in L.values()} | {key(a["value"]) for v in e.get("aliases", {}).values() for a in v}; w = {s[:-4]: v["title"] for s, v in e.get("sitelinks", {}).items() if s.endswith("wiki") and s not in ("commonswiki", "specieswiki")}
            nm |= {key(re.sub(r"\s*\(.*?\)", "", t)) for t in w.values()}
            r["exact"] = key(name) in nm; r["wikis"] = w; r["n"] = len(w); cs.append((r, nm))
        cs.sort(key=lambda z: (not z[0]["exact"], -z[0]["n"]))
        for r, nm in cs[:4]:
            w = r["wikis"]; ls = [l for l in ("en", "es", "fr", "pt", "de", "it", "ru", "ja", "zh", "tr", "ar", "id", "pl") if l in w][:3] or list(w)[:2]
            if len(ls) < 2: ls += [l for l in w if l not in ls][:1]
            tx = " " + " ".join(text(l, w[l]) for l in ls) + " "; r["read"] = [ls, len(tx)]
            r["ev"] = {g: [sum(tx.count(f" {t} ") if re.search(r"[a-z]", t) else tx.count(t) for t in term[g]), int(D["gwd"].get(g) in r["p136"]), sum(gtext[g].count(f" {a} ") for a in nm if len(a) > 4)] for g in gs}
        out.append({"name": name, "given": given, "genres": gs, "cand": [r for r, _ in cs[:4]]})
    json.dump(out, open(f"reports/toprg_{P}.json", "w"), ensure_ascii=False); print(k, int(time.time() - t0), flush=True)

# musicians that Wikidata itself puts under the genre
tags = {}
for g in D["tags"][P::NP]:
    q = D["gwd"].get(g)
    if not q: continue
    ids = [x["title"] for x in G.q(G.WD, action="query", list="search", srsearch=f"haswbstatement:P136={q}", srlimit=50, srsort="incoming_links_desc").get("query", {}).get("search", [])]
    E = {}
    for i in range(0, len(ids), 50): E.update(G.q(G.WD, action="wbgetentities", ids="|".join(ids[i:i + 50]), props="claims|labels|descriptions|sitelinks", languages="en|es|fr|pt|mul").get("entities", {}))
    tags[g] = []
    for x, e in E.items():
        w = [s for s in e.get("sitelinks", {}) if s.endswith("wiki") and s != "commonswiki"]; hum = "Q5" in G.vals(e, "P31"); L = e.get("labels", {})
        d = (e.get("descriptions", {}).get("en") or {}).get("value") or ""
        if w and (hum or re.search("band|group|ensemble|duo|orchestra|trio|musical act|choir", d, re.I)): tags[g].append([x, next((v["value"] for v in L.values()), None), d, len(w), w[:4]])
    tags[g].sort(key=lambda r: -r[3])
json.dump(tags, open(f"reports/toptagrg_{P}.json", "w"), ensure_ascii=False)


