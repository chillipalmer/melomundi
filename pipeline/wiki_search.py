#!/usr/bin/env python3
"""Search local-language Wikipedias for names Wikidata's search missed. Writes reports/wiki_search.json."""
import json, os, sys
sys.path.insert(0, os.path.dirname(__file__))
import genre_split as G
T = {"Zé Miguel": [("pt", "Zé Miguel cantor compositor Amapá"), ("pt", "Zé Miguel músico Macapá")], "Spiridon Shishigin": [("ru", "Шишигин Спиридон хомус"), ("sah", "Шишигин Спиридон"), ("en", "Shishigin khomus")],
 "Neuber Uchôa": [("pt", "Neuber Uchôa Roraima cantor")], "Mestrinho": [("pt", "Mestrinho sanfoneiro Sergipe"), ("en", "Mestrinho accordionist")], "Genésio Tocantins": [("pt", "Genésio Tocantins cantor")],
 "David Angu": [("en", "David Angu Arunachal singer")], "Mukund Nayak": [("en", "Mukund Nayak folk singer Jharkhand"), ("hi", "मुकुंद नायक")], "Tapta": [("en", "Tapta Manipuri singer Loukrakpam Jayenta"), ("mni", "Tapta")],
 "Xu Feiping": [("en", "Xu Feiping pianist"), ("zh", "许斐平 钢琴家")], "Ren Tongxiang": [("en", "Ren Tongxiang suona"), ("zh", "任同祥 唢呐")], "Su Yang": [("zh", "苏阳 民谣 银川 歌手"), ("en", "Su Yang singer Yinchuan")],
 "Buyi": [("zh", "布衣乐队 银川"), ("en", "Buyi rock band Ningxia")], "Shanren": [("en", "Shanren band Yunnan"), ("zh", "山人乐队 云南")], "Jack Gladstone": [("en", "Jack Gladstone Blackfeet singer")],
 "Semyon Nyaruy": [("ru", "Няруй Семён Николаевич композитор ненецкий"), ("ru", "Семён Няруй Сейко")], "Hasan Bahasyuan": [("id", "Hasan Bahasyuan"), ("id", "Hasan Bahasyuan pencipta lagu Kaili")],
 "Iwan Tompo": [("id", "Iwan Tompo penyanyi Makassar")], "Rafly": [("id", "Rafly Kande penyanyi Aceh")], "Sabjilar": [("ru", "Сабжилар хакасский ансамбль"), ("en", "Sabjilar Khakas")], "Ramón Navarro": [("es", "Ramón Navarro chayero La Rioja cantautor")]}
out = {}
for name, qs in T.items():
    out[name] = []
    for lang, s in qs:
        try:
            d = G.q(f"https://{lang}.wikipedia.org/w/api.php?", action="query", generator="search", gsrsearch=s, gsrlimit=4, prop="pageprops|extracts", ppprop="wikibase_item", exintro=1, explaintext=1, exsentences=1, exlimit=4)
        except Exception as e:
            out[name].append([lang, "ERR", str(e)[:80], ""]); continue
        for p in sorted(d.get("query", {}).get("pages", []), key=lambda p: p.get("index", 9)):
            out[name].append([lang, p["title"], p.get("pageprops", {}).get("wikibase_item", ""), (p.get("extract") or "")[:160]])
json.dump(out, open(os.path.join(G.ROOT, "reports", "wiki_search.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1)
