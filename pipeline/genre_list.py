#!/usr/bin/env python3
"""The genres under "Classical" and "Regional" in Wikipedia's List of music genres and styles, with what their
articles say about where and when they began. Runs in GitHub Actions; writes reports/genre_list.json."""
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(__file__))
import genre_split as G

LIST = "List of music genres and styles"
CUE = re.compile(r"originat|emerg|\bborn\b|develop|creat|invent|appear|began|begin|birthplace|pioneer|popular|evolv|"
                 r"trace|root|first|introduc|century|\b1[0-9]{3}s?\b|\b20[0-2][0-9]s?\b", re.I)


def entries():
    secs = G.q(G.EN, action="parse", page=LIST, prop="sections")["parse"]["sections"]
    out, top, seen = [], None, {}
    for s in secs:
        if s["level"] == "2":
            top = s["line"]
        if top not in ("Classical", "Regional") or (s["level"] == "2" and top == "Regional"):
            continue
        wt = G.q(G.EN, action="parse", page=LIST, prop="wikitext", section=s["index"])["parse"]["wikitext"]
        region, parents = s["line"], []
        for line in wt.split("\n"):
            m = re.match(r"(\*+)\s*(.*)", line)
            if not m:
                continue
            depth, body = len(m.group(1)), m.group(2)
            lk = re.search(r"\[\[([^\]|]+)(?:\|([^\]]*))?\]\]", body)
            name = (lk.group(2) or lk.group(1)) if lk else re.sub(r"[\[\]'{}]", "", body)
            name = name.strip()
            parents = parents[:depth - 1] + [name]
            title = lk.group(1).strip() if lk else ""
            k = title or name
            if k in seen:
                seen[k]["also"].append([region] + parents[:-1])
                continue
            seen[k] = {"name": name, "title": title, "region": region, "parents": parents[:-1], "also": []}
            out.append(seen[k])
    return out


def sentences(text):
    out = []
    for sec in re.split(r"\n+", text):
        if sec.startswith("=="):
            continue
        out += [x.strip() for x in re.split(r"(?<=[.!?])\s+(?=[A-Z\"“])", sec) if len(x.strip()) > 25]
    return out


def main():
    es = [{"name": t, "title": t, "region": "extra", "parents": [], "also": []}
          for t in json.load(open(os.path.join(G.ROOT, "pipeline", "genre_extra.json")))]
    print(len(es), "entries", flush=True)
    qs = G.titles_to_q([e["title"].split("#")[0] for e in es])
    ents = {}
    ents.update(G.entities([q for q in qs.values() if q]))
    for i, e in enumerate(es):
        t = e["title"].split("#")[0]
        e["qid"] = qs.get(t) if "#" not in e["title"] else None
        w = ents.get(qs.get(t) or "", {})
        e["wikidata"] = {p: [c["mainsnak"]["datavalue"]["value"].get("time") or c["mainsnak"]["datavalue"]["value"].get("id")
                             for c in w.get("claims", {}).get(p, []) if isinstance(c["mainsnak"].get("datavalue", {}).get("value"), dict)]
                         for p in ("P31", "P571", "P495", "P740", "P279", "P1071") if w.get("claims", {}).get(p)}
        if not t:
            continue
        wt = G.head(t)
        box = G.field(wt, ["cultural_origins", "cultural origins", "origin", "etymology_origin"])
        e["box"] = re.sub(r"<ref[^>]*/>|<ref.*?</ref>", "", box, flags=re.S)[:400]
        d = G.q(G.EN, action="query", prop="extracts|revisions", titles=t, redirects=1, explaintext=1, rvprop="ids")
        pg = (d.get("query", {}).get("pages") or [{}])[0]
        e["article"], e["rev"] = pg.get("title"), (pg.get("revisions") or [{}])[0].get("revid")
        ss = sentences(pg.get("extract") or "")
        e["lead"] = ss[:2]
        e["cues"] = [s for s in ss[2:60] if CUE.search(s)][:12]
        # the places the infobox and the first lines link to, as Wikidata items
        e["links"] = [x for x in dict.fromkeys(G.links(e["box"]) + G.links(re.sub(r"<ref.*?</ref>", "", wt.split("\n'''", 1)[-1], flags=re.S)[:2500])) if ":" not in x][:25]
        if i % 25 == 0:
            print(i, e["name"], flush=True)
    lq = G.titles_to_q([x for e in es for x in e.get("links", [])])
    li = G.entities(list(lq.values()), props="claims|labels")
    place = {q: x["labels"].get("en", {}).get("value", q) for q, x in li.items() if x.get("claims", {}).get("P625")}
    for e in es:
        e["places"] = {x: lq[x] for x in e.pop("links", []) if lq.get(x) in place}
    out = os.path.join(G.ROOT, "reports", "genre_extra.json")
    json.dump(es, open(out, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print("written", sum(bool(e.get("rev")) for e in es), "with an article", flush=True)


if __name__ == "__main__":
    main()
