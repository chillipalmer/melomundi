#!/usr/bin/env python3
"""Split bundled genres (curation/genre_splits.json) into their parts.

  python pipeline/genre_split.py fetch out.json   (needs the network: runs in GitHub Actions)
      For each part: its Wikidata item and the head of its Wikipedia article (infobox and lead).
      For each musician seeded in a bundled genre: their Wikidata genres (P136) and the genres in their
      English article's infobox, each resolved to a Wikidata item, plus the broader genres (P279) of those
      items, two steps up.
  python pipeline/genre_split.py sort out.json    (offline) which part(s) each musician belongs to
"""
import csv
import json
import os
import re
import sys
import urllib.parse

sys.path.insert(0, os.path.dirname(__file__))
import core_read as C

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WD = "https://www.wikidata.org/w/api.php?"
EN = "https://en.wikipedia.org/w/api.php?"


def q(api, **p):
    p.setdefault("format", "json")
    p.setdefault("formatversion", "2")
    return C.get_json(api + urllib.parse.urlencode(p))


def entities(ids, props="claims|labels|sitelinks"):
    out = {}
    ids = [i for i in dict.fromkeys(ids) if i]
    for i in range(0, len(ids), 50):
        d = q(WD, action="wbgetentities", ids="|".join(ids[i:i + 50]), props=props, languages="en",
              sitefilter="enwiki")
        out.update(d.get("entities", {}))
    return out


def vals(e, p):
    return [c["mainsnak"]["datavalue"]["value"]["id"] for c in e.get("claims", {}).get(p, [])
            if c["mainsnak"].get("datavalue")]


def titles_to_q(titles):
    """English Wikipedia titles (redirects followed) → Wikidata ids."""
    out = {}
    titles = [t for t in dict.fromkeys(titles) if t]
    for i in range(0, len(titles), 50):
        d = q(EN, action="query", titles="|".join(titles[i:i + 50]), redirects=1, prop="pageprops",
              ppprop="wikibase_item")
        norm = {x["from"]: x["to"] for x in d["query"].get("normalized", [])}
        red = {x["from"]: x["to"] for x in d["query"].get("redirects", [])}
        pages = {p["title"]: p.get("pageprops", {}).get("wikibase_item") for p in d["query"]["pages"]}
        for t in titles[i:i + 50]:
            u = norm.get(t, t)
            u = red.get(u, u)
            if pages.get(u):
                out[t] = pages[u]
    return out


def head(title):
    d = q(EN, action="parse", page=title, prop="wikitext", section=0, redirects=1)
    return d.get("parse", {}).get("wikitext", "")


def field(wt, names):
    for n in names:
        m = re.search(r"\|\s*" + n + r"\s*=(.*?)(?=\n\s*\|\s*[\w ]+=|\n\}\})", wt, re.S | re.I)
        if m:
            return m.group(1).strip()
    return ""


def links(s):
    return [re.split(r"[|#]", m)[0].strip() for m in re.findall(r"\[\[([^\]]+)\]\]", s)]


def seeds(splits):
    path = os.environ.get("IDENT", os.path.join(ROOT, "output", "core_identified.json"))
    ident = json.load(open(path, encoding="utf-8")) if os.path.exists(path) else {}
    names = {v["subject"].lower(): k for k, v in ident.items()}
    for e in json.load(open(os.path.join(ROOT, "curation", "reading_queue.json"), encoding="utf-8"))["queue"]:
        if isinstance(e, dict) and e.get("qid") and e.get("label"):
            names.setdefault(e["label"].lower(), e["qid"])
    rows = []
    for r in csv.DictReader(open(os.path.join(ROOT, "curation", "seed_musicians.csv"), encoding="utf-8")):
        gs = [g.strip() for g in r["genres"].split(";")]
        if any(g in splits for g in gs):
            qid = (r["wikidata"] or "").replace("wd:", "") if (r["wikidata"] or "").startswith(("Q", "wd:")) else ""
            rows.append({"name": r["name"], "genres": gs, "qid": qid or names.get(r["name"].lower(), "")})
    return rows


def fetch(out):
    splits = {k: v for k, v in json.load(open(os.path.join(ROOT, "curation", "genre_splits.json"))).items()
              if not k.startswith("_")}
    parts = [p for v in splits.values() for p in v]
    pq = titles_to_q([p[2] for p in parts])
    res = {"parts": {}, "musicians": [], "items": {}}
    for key, name, title, origin, *qs in parts:
        wt = head(title)
        res["parts"][key] = {"name": name, "title": title, "origin": origin,
                             "qids": qs[0].split(",") if qs else [pq.get(title)] if pq.get(title) else [],
                             "cultural_origins": field(wt, ["cultural_origins", "cultural origins"]),
                             "lead": re.sub(r"\{\{[^{}]*\}\}|<ref[^>]*/>|<ref.*?</ref>", "",
                                            wt.split("\n'''", 1)[-1], flags=re.S)[:1500]}
        print(key, pq.get(title), res["parts"][key]["cultural_origins"][:80], flush=True)
    rows = seeds(splits)
    miss = [r["name"] for r in rows if not r["qid"]]
    found = titles_to_q(miss)
    for r in rows:
        r["qid"] = r["qid"] or found.get(r["name"], "")
    ents = entities([r["qid"] for r in rows])
    infob = {}
    for r in rows:
        e = ents.get(r["qid"], {})
        r["p136"] = vals(e, "P136")
        r["p27"] = vals(e, "P27") + vals(e, "P495")
        t = e.get("sitelinks", {}).get("enwiki", {}).get("title")
        r["enwiki"] = t
        if t:
            g = field(head(t), ["genre", "genres"])
            r["infobox"] = links(g)
            infob.update({x: None for x in r["infobox"]})
        print(r["name"], r["qid"], len(r["p136"]), len(r.get("infobox", [])), flush=True)
    iq = titles_to_q(list(infob))
    for r in rows:
        r["infobox_q"] = [iq.get(x) for x in r.get("infobox", [])]
    res["musicians"] = rows
    # broader genres, two steps up, so a tag for a sub-genre counts for its parent part
    level = {x for r in rows for x in r["p136"] + [y for y in r["infobox_q"] if y]}
    for _ in range(2):
        es = entities([x for x in level if x not in res["items"]], props="claims|labels")
        nxt = set()
        for k, e in es.items():
            res["items"][k] = {"label": e.get("labels", {}).get("en", {}).get("value", k),
                               "up": vals(e, "P279") + vals(e, "P361")}
            nxt.update(res["items"][k]["up"])
        level = nxt
    json.dump(res, open(out, "w", encoding="utf-8"), ensure_ascii=False, indent=1)


def sort(path):
    d = json.load(open(path, encoding="utf-8"))
    splits = {k: v for k, v in json.load(open(os.path.join(ROOT, "curation", "genre_splits.json"))).items()
              if not k.startswith("_")}
    items = d["items"]
    cty = json.load(open(os.path.join(ROOT, "curation", "genre_splits.json")))["_countries"]

    pq = {}
    for v in splits.values():
        for key, name, title, origin, *qs in v:
            for x in (qs[0].split(",") if qs else d["parts"][key].get("qids") or [d["parts"][key].get("qid")]):
                if x:
                    pq[x] = key

    def nearest(x, allowed):
        """The parts a genre tag is, or the nearest parts it falls under (two steps up at most)."""
        level, seen = {x}, set()
        for _ in range(3):
            hit = {pq[y] for y in level if y in pq and pq[y] in allowed}
            if hit:
                return hit
            seen |= level
            level = {u for y in level for u in items.get(y, {}).get("up", [])} - seen
        return set()
    for r in d["musicians"]:
        tags = list(dict.fromkeys(r["p136"] + [x for x in r["infobox_q"] if x]))
        r["parts"] = {}
        for g in r["genres"]:
            if g in splits:
                allowed = {p[0] for p in splits[g]}
                hit = set().union(*[nearest(t, allowed) for t in tags]) if tags else set()
                if not hit:
                    hit = {k for k in allowed if cty.get(k) in r.get("p27", [])}
                r["parts"][g] = sorted(hit, key=[p[0] for p in splits[g]].index)
                continue
                r["parts"][g] = sorted(set().union(*[nearest(t, allowed) for t in tags]) if tags else set(),
                                       key=[p[0] for p in splits[g]].index)
    return d


def check(out, names):
    """Each part's Wikidata item as its English article title resolves, with label and description, and
    Wikidata search results for names whose article is missing or is an umbrella article."""
    splits = {k: v for k, v in json.load(open(os.path.join(ROOT, "curation", "genre_splits.json"))).items()
              if not k.startswith("_")}
    parts = [p for v in splits.values() for p in v]
    pq = titles_to_q([p[2] for p in parts if not p[2].startswith("wd:")])
    pq.update({p[2]: p[2][3:] for p in parts if p[2].startswith("wd:")})
    es = entities(list(pq.values()), props="labels|descriptions")
    res = {"parts": {}, "search": {}}
    for p in parts:
        x = pq.get(p[2])
        e = es.get(x, {})
        res["parts"][p[0]] = [x, e.get("labels", {}).get("en", {}).get("value"),
                              e.get("descriptions", {}).get("en", {}).get("value")]
    for n in names:
        d = q(WD, action="wbsearchentities", search=n, language="en", limit=7, type="item")
        res["search"][n] = [[s["id"], s.get("label"), s.get("description")] for s in d.get("search", [])]
    json.dump(res, open(out, "w", encoding="utf-8"), ensure_ascii=False, indent=1)


LANGS = ["en", "es", "pt", "fr", "tr", "ro", "bg", "mk", "sr", "hr", "bs", "el", "fa", "ar", "id", "ms", "si", "bn",
         "hi", "kk", "ky", "mn", "am", "zh", "de", "it"]


def texts(inp, out):
    """Full articles (up to three languages) of the musicians no genre tag placed, with their Wikidata
    description and countries, so the parts their articles name can be counted; names with no Wikidata id
    are searched on Wikidata."""
    d = json.load(open(inp, encoding="utf-8"))
    res = {"musicians": {}, "search": {}}
    for n in d["names"]:
        s = q(WD, action="wbsearchentities", search=n, language="en", limit=30, type="item")
        res["search"][n] = [[x["id"], x.get("label"), x.get("description")] for x in s.get("search", [])]
    ids = d["qids"]
    for i in range(0, len(ids), 50):
        es = q(WD, action="wbgetentities", ids="|".join(ids[i:i + 50]), props="labels|descriptions|claims|sitelinks",
               languages="en")["entities"]
        for k, e in es.items():
            sl = e.get("sitelinks", {})
            langs = [l for l in LANGS if l + "wiki" in sl][:3]
            arts = {}
            for l in langs:
                api = f"https://{l}.wikipedia.org/w/api.php?"
                p = q(api, action="parse", page=sl[l + "wiki"]["title"], prop="wikitext", redirects=1)
                arts[l] = p.get("parse", {}).get("wikitext", "")
            res["musicians"][k] = {"label": e.get("labels", {}).get("en", {}).get("value"),
                                   "description": e.get("descriptions", {}).get("en", {}).get("value"),
                                   "p27": vals(e, "P27") + vals(e, "P495"), "articles": arts}
            print(k, langs, flush=True)
    json.dump(res, open(out, "w", encoding="utf-8"), ensure_ascii=False)


def places(out, titles):
    """English Wikipedia titles → Wikidata item, label, description, instance of (P31) and coordinates."""
    tq = titles_to_q(titles)
    es = entities(list(tq.values()), props="labels|descriptions|claims")
    res = {}
    for t in titles:
        e = es.get(tq.get(t), {})
        res[t] = [tq.get(t), e.get("labels", {}).get("en", {}).get("value"), e.get("descriptions", {}).get("en", {}).get("value"),
                  vals(e, "P31")[:3], bool(e.get("claims", {}).get("P625"))]
    json.dump(res, open(out, "w", encoding="utf-8"), ensure_ascii=False, indent=1)


if __name__ == "__main__":
    if sys.argv[1] == "places":
        places(sys.argv[2], sys.argv[3:])
    elif sys.argv[1] == "texts":
        texts(sys.argv[2], sys.argv[3])
    elif sys.argv[1] == "check":
        check(sys.argv[2], sys.argv[3:])
    elif sys.argv[1] == "fetch":
        fetch(sys.argv[2])
    else:
        d = sort(sys.argv[2])
        for r in d["musicians"]:
            print(r["name"], r["parts"])
