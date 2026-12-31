"""Candidates on Wikidata for place names, and a few articles. Writes reports/place_find.json."""
import json, os, sys
sys.path.insert(0, os.path.dirname(__file__))
import genre_split as G
N = "Santiago Cape Verde;Santiago Island;Luapula Province;Zanzibar;Unguja;Telouet;Souss;Souss-Massa;High Atlas;Middle Atlas;Chaouia;Doukkala;Abda;Safi;Levant;Yorubaland;Ijebu;Ijebu Ode;Central Africa;Congo Basin;Mashonaland;Suez Canal;Hormozgan Province;Bandar Abbas;Kasai;Kasaï Province;Kasai region;Yabassi;Littoral Region Cameroon;Nyong-et-Kéllé;Eséka;Oranie;Oran Province;Inhambane Province;Zavala District;Zavala Mozambique;Persian Gulf;Boa Vista Cape Verde".split(";")
out = {}
for n in N:
    ids = [x["id"] for x in G.q(G.WD, action="wbsearchentities", search=n, language="en", uselang="en", type="item", limit=5).get("search", [])]
    if len(ids) < 2: ids += [x["title"] for x in G.q(G.WD, action="query", list="search", srsearch=n, srlimit=4).get("query", {}).get("search", [])]
    e = G.q(G.WD, action="wbgetentities", ids="|".join(dict.fromkeys(ids)), props="claims|labels|descriptions", languages="en").get("entities", {}) if ids else {}
    out[n] = [[q, x.get("labels", {}).get("en", {}).get("value"), x.get("descriptions", {}).get("en", {}).get("value"), [[round(c["mainsnak"]["datavalue"]["value"][k], 2) for k in ("latitude", "longitude")] for c in x.get("claims", {}).get("P625", []) if c["mainsnak"].get("datavalue")][:1]] for q, x in e.items()]
T = {}
for t in ("en:Timbila (instrument)", "pt:Timbila", "fr:Timbila", "en:Chopi people", "en:Aita (music)", "en:Aita (Moroccan music)", "en:Hawzi", "en:Mbira dzavadzimu", "en:Mchiriku", "fr:Chaabi marocain", "en:Omutibo", "en:Music of Zanzibar"):
    l, tt = t.split(":", 1); d = G.q(f"https://{l}.wikipedia.org/w/api.php?", action="query", prop="extracts|revisions|pageprops", titles=tt, redirects=1, explaintext=1, rvprop="ids")
    p = (d.get("query", {}).get("pages") or [{}])[0]; T[t] = [p.get("title"), (p.get("revisions") or [{}])[0].get("revid"), p.get("pageprops", {}).get("wikibase_item"), p.get("extract", "")[:4000]]
json.dump({"places": out, "texts": T}, open("reports/place_find.json", "w"), ensure_ascii=False, indent=0)
