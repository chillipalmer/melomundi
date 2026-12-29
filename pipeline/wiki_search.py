#!/usr/bin/env python3
"""Search local-language Wikipedias for names Wikidata's search missed. Writes reports/wiki_search.json."""
import json, os, sys
sys.path.insert(0, os.path.dirname(__file__))
import genre_split as G
T = {'Gopal Nayak': [['en', 'Gopal Nayak'], ['en', 'Gopal Nayak musician Deccan Amir Khusrau'], ['hi', 'गोपाल नायक संगीतकार']], 'Rana Kumbha': [['en', 'Kumbha of Mewar']], 'Hermann Damen': [['de', 'Hermann Damen Sangspruchdichter'], ['en', 'Hermann Damen Minnesänger']], 'Der Kanzler': [['de', 'Der Kanzler Sangspruchdichter'], ['de', 'Kanzler Minnesänger Codex Manesse']], 'Nikephoros Ethikos': [['el', 'Νικηφόρος Ηθικός μελουργός'], ['en', 'Nikephoros Ethikos composer']], 'Ioannis Glykys': [['el', 'Ιωάννης Γλυκύς πρωτοψάλτης'], ['en', 'Ioannis Glykys composer protopsaltes']], 'Regenbogen': [['en', 'Barthel Regenbogen'], ['de', 'Barthel Regenbogen']]}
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
