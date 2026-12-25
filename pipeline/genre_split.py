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
    for key, name, title, origin in parts:
        wt = head(title)
        res["parts"][key] = {"name": name, "title": title, "qid": pq.get(title), "origin": origin,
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

    def ups(x, n=2):
        s = {x}
        for _ in range(n):
            s |= {u for y in s for u in items.get(y, {}).get("up", [])}
        return s
    for r in d["musicians"]:
        tags = set(r["p136"]) | {x for x in r["infobox_q"] if x}
        r["parts"] = {}
        for g in r["genres"]:
            if g not in splits:
                continue
            hit = [p[0] for p in splits[g] if d["parts"][p[0]]["qid"]
                   and any(d["parts"][p[0]]["qid"] in ups(t) for t in tags)]
            r["parts"][g] = hit
    return d


if __name__ == "__main__":
    if sys.argv[1] == "fetch":
        fetch(sys.argv[2])
    else:
        d = sort(sys.argv[2])
        for r in d["musicians"]:
            print(r["name"], r["parts"])
