"""Look up Wikidata items by name, for Claude's review of Wrong marks (reading/REVIEW.md).

  python pipeline/wd_lookup.py "Michaelisschule" de      items whose name matches, with what they are,
  python pipeline/wd_lookup.py Q672458                   their country and where they are
"""
import os
import sys
import urllib.parse

sys.path.insert(0, os.path.dirname(__file__))
import core_read as C

API = "https://www.wikidata.org/w/api.php?"


def show(ids):
    if not ids:
        print("nothing found")
        return
    d = C.get_json(API + urllib.parse.urlencode({"action": "wbgetentities", "ids": "|".join(ids), "format": "json",
                                                 "props": "labels|descriptions|claims|sitelinks", "languages": "en|de|fr|es|pt|it"}))
    ents = d.get("entities", {})
    countries = {c["mainsnak"]["datavalue"]["value"]["id"] for e in ents.values()
                 for c in e.get("claims", {}).get("P17", [])[:1] if c["mainsnak"].get("datavalue")}
    names = {}
    if countries:
        cd = C.get_json(API + urllib.parse.urlencode({"action": "wbgetentities", "ids": "|".join(countries),
                                                      "format": "json", "props": "labels", "languages": "en"}))
        names = {k: v.get("labels", {}).get("en", {}).get("value", k) for k, v in cd.get("entities", {}).items()}
    for q in ids:
        e = ents.get(q, {})
        lab = next((e["labels"][l]["value"] for l in ("en", "de", "fr", "es", "pt", "it") if l in e.get("labels", {})), q)
        desc = next((e["descriptions"][l]["value"] for l in ("en", "de", "fr", "es", "pt") if l in e.get("descriptions", {})), "")
        cl = e.get("claims", {})
        co = cl.get("P625", [{}])[0].get("mainsnak", {}).get("datavalue", {}).get("value")
        cty = [names.get(c["mainsnak"]["datavalue"]["value"]["id"]) for c in cl.get("P17", [])[:1] if c["mainsnak"].get("datavalue")]
        wiki = ", ".join(k for k in e.get("sitelinks", {}) if k in ("enwiki", "dewiki", "frwiki", "eswiki", "ptwiki"))
        print(f"{q}  {lab} — {desc} | country: {cty[0] if cty else '?'} | "
              f"{f'{co['latitude']:.3f}, {co['longitude']:.3f}' if co else 'no coordinates'} | {wiki}")


if __name__ == "__main__":
    a = sys.argv[1]
    if a.startswith("Q") and a[1:].isdigit():
        show([a])
    else:
        lang = sys.argv[2] if len(sys.argv) > 2 else "en"
        r = C.get_json(API + urllib.parse.urlencode({"action": "wbsearchentities", "search": a, "language": lang,
                                                     "uselang": lang, "limit": 10, "format": "json"}))
        show([x["id"] for x in r.get("search", [])])
