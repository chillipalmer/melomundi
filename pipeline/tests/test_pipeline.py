"""Offline tests: python3 pipeline/tests/test_pipeline.py"""
import json
import shutil
import os
import sys
import tempfile
import textwrap
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import build      # noqa: E402
import curation   # noqa: E402
import edtf       # noqa: E402
import extract    # noqa: E402
import harvest    # noqa: E402

E = harvest.WD


def u(q):
    return {"type": "uri", "value": E + q}


def lit(v, lang=None):
    d = {"type": "literal", "value": str(v)}
    if lang:
        d["xml:lang"] = lang
    return d


PLACES = {  # qid: (label, lat, lon, class)
    "Q200": ("Catumbi", -22.92, -43.20, "neighborhood of Rio de Janeiro"),
    "Q201": ("Rio de Janeiro", -22.9, -43.2, "city"),
    "Q203": ("Rio de Janeiro State", None, None, "state of Brazil"),
    "Q207": ("Guanabara", None, None, "state of Brazil"),
    "Q202": ("Brazil", -10, -55, "member state of the United Nations"),
    "Q204": ("Alfama", 38.71, -9.13, "civil parish"),
    "Q206": ("Lisbon", 38.7, -9.1, "municipality of Portugal"),
    "Q205": ("Portugal", 39, -8, "country"),
    "Q208": ("Buenos Aires", -34.6, -58.4, "city"),
}
PARENTS = [  # place, relation, parent, start, end
    ("Q200", "admin", "Q201", None, None), ("Q200", "country", "Q202", None, None),
    ("Q201", "admin", "Q207", "1960-01-01T00:00:00Z", "1975-03-15T00:00:00Z"),
    ("Q201", "admin", "Q203", "1975-03-15T00:00:00Z", None), ("Q201", "country", "Q202", None, None),
    ("Q203", "admin", "Q202", None, None), ("Q203", "country", "Q202", None, None),
    ("Q207", "country", "Q202", None, None),
    ("Q202", "country", "Q202", None, None),
    ("Q204", "admin", "Q206", None, None), ("Q204", "country", "Q205", None, None),
    ("Q206", "country", "Q205", None, None), ("Q205", "country", "Q205", None, None),
]


def asked(q, qid):
    return f"wd:{qid} " in q + " "


ESCOLA_WIKITEXT = (
    "{{Info/Escola de samba\n| nome = Test Escola\n"
    "| fundação = {{dni|28|4|1928}}<ref>{{citar web|url=http://x|título=y}}</ref>\n"
    "| bairro = Catumbi\n| cores = Verde e rosa\n}}\n"
    "'''Test Escola''' é uma escola de samba.\n== História ==\n")
PIXINGUINHA_WIKITEXT = (
    "'''Pixinguinha''' ([[Rio de Janeiro]], 1897) foi um compositor.\n== Biografia ==\n"
    "Nasceu no bairro do [[Catumbi]]. Em 1912 mudou-se para [[Lisboa]]. "
    "Acompanhou [[Amália Rodrigues]] em 1950. Foi aluno de [[Teacher Person]].")
GHARANA_WIKITEXT ="'''Kirana gharana''' is a [[gharana]] founded by [[Abdul Karim Khan]] in [[Kairana]]."


WD_ENTITIES = {}         # full items the fake Wikidata API returns (most tests: none)

SEED_HITS = {
    "Pixinguinha": [{"id": "Q100", "label": "Pixinguinha", "match": {"text": "Pixinguinha"}},
                    {"id": "Q901", "label": "Pixinguinha (film)"}],
    "Amália Rodrigues": [{"id": "Q102", "label": "Amália Rodrigues"}],
    "Ambiguous Name": [{"id": "Q910", "label": "Ambiguous Name"}, {"id": "Q911", "label": "Ambiguous Name"}],
    "Newcomer": [{"id": "Q120", "label": "Newcomer"}],
    "Love": [{"id": "Q140", "label": "Famous Rapper", "match": {"type": "alias", "text": "Love"}},
             {"id": "Q141", "label": "Love", "match": {"type": "label", "text": "Love"}}],
    "Poet Person": [{"id": "Q150", "label": "Poet Person"}],
}
SEED_HITS_OTHER = {("Waldir Azevedo", "pt"): [{"id": "Q130", "label": "Waldir Azevedo",
                                                 "match": {"text": "Waldir Azevedo", "language": "pt"}}]}
SEED_HITS_LABEL = {"Q130": "Waldir Azevedo", "Q140": "Famous Rapper", "Q141": "Love", "Q150": "Poet Person", "Q120": "Newcomer", "Q100": "Pixinguinha", "Q102": "Amália Rodrigues", "Q910": "Ambiguous Name", "Q911": "Ambiguous Name"}
SEED_INFO = {"Q100": (30, True, True, False), "Q901": (2, False, False, False), "Q102": (40, True, True, False),
             "Q910": (10, True, True, False), "Q911": (8, True, True, False), "Q120": (5, True, True, False), "Q130": (12, True, True, False),
             "Q140": (90, True, True, False), "Q141": (20, False, False, True), "Q150": (7, True, False, False),
             "Q160": (0, False, False, False), "Q170": (9, True, True, False)}   # sitelinks, human, music, group


class FakeNet(harvest.Net):
    searched = []

    def wd_entities(self, name, lang="en", limit=10):
        FakeNet.searched.append(name)
        if name in ("Choro", "Choro music"):
            return [{"id": "Q900", "label": "choro"}, {"id": "Q901", "label": "Pixinguinha (film)"}]
        if lang != "en":
            return SEED_HITS_OTHER.get((name, lang), [])
        return SEED_HITS.get(name, [])

    def wd_api(self, **p):
        return {"entities": {q: (WD_ENTITIES.get(q) or {"id": q, "missing": ""}) for q in p["ids"].split("|")}}

    def wiki(self, lang, **p):
        if p.get("list") == "search":
            return {"query": {"search": [{"title": "Amédé Spelling"}]}} if p["srsearch"] == "Amédée Spelling" else {}
        pages = {"Test Escola (escola de samba)": (11, 123, ESCOLA_WIKITEXT,
                                                   ["Categoria:Escolas de samba da cidade do Rio de Janeiro"]),
                 "Kirana gharana": (12, 456, GHARANA_WIKITEXT, ["Category:Hindustani music"]),
                 "Pixinguinha": (13, 789, PIXINGUINHA_WIKITEXT, []),
                 "Choro": (14, 999, "O choro surgiu no bairro do [[Catumbi (Rio de Janeiro)|Catumbi]], no "
                                    "[[Rio de Janeiro]], por volta de 1870. Usa o [[cavaquinho]].", [])}
        asked = p.get("titles", "").split("|")
        if p.get("prop") == "info":
            FakeNet.info_calls = getattr(FakeNet, "info_calls", 0) + 1
            return {"query": {"pages": [{"title": t, "pageid": pages[t][0], "lastrevid": pages[t][1]}
                                        for t in asked if t in pages]}}
        if p.get("prop") == "revisions|categories":
            FakeNet.fetched = getattr(FakeNet, "fetched", []) + [t for t in asked if t in pages]
            return {"query": {"pages": [{"title": t, "pageid": pages[t][0],
                                         "revisions": [{"revid": pages[t][1], "slots": {"main": {"content": pages[t][2]}}}],
                                         "categories": [{"title": c} for c in pages[t][3]]}
                                        for t in asked if t in pages]}}
        if p.get("prop") == "pageprops":       # "Catumbi (Rio de Janeiro)" redirects, as does "Catumbi"
            known = {"Catumbi (bairro do Rio de Janeiro)": "Q200", "Kirana": "Q790", "Lisboa": "Q206",
                     "Amália Rodrigues": "Q102", "Teacher Person": "Q500", "Rio de Janeiro": "Q201"}
            redirects = {"Catumbi (Rio de Janeiro)": "Catumbi (bairro do Rio de Janeiro)",
                         "Catumbi": "Catumbi (bairro do Rio de Janeiro)"}
            asked = p["titles"].split("|")
            finals = {redirects.get(t, t) for t in asked}
            return {"query": {"redirects": [{"from": t, "to": redirects[t]} for t in asked if t in redirects],
                              "pages": [{"title": t, "pageprops": {"wikibase_item": known[t]}}
                                        for t in finals if t in known]}}
        return {}

    def wd_search(self, term, limit=500):
        return ["Q711", "Q712", "Q710"] if term == "gharana" else []

    def sparql(self, q):
        rows = self._sparql(q)
        for var in ("item", "p", "a", "o"):   # mimic VALUES filtering
            if f"VALUES ?{var} " in q:
                rows = [r for r in rows if var not in r or asked(q, r[var]["value"].rsplit("/", 1)[-1])]
        return rows

    ORGS = {  # qid: (label, class)
        "Q700": ("Test Escola", "samba school"), "Q701": ("Test Conservatory", "conservatory"),
        "Q702": ("Test Records", "record label"), "Q703": ("Some Party", "political party"),
        "Q710": ("Test Gharana", "gharana"), "Q711": ("Kirana gharana", "musical tradition"),
    }

    def _sparql(self, q):
        # ---- seed musicians and page views
        if "schema:isPartOf <https://en.wikipedia.org/>" in q and "d\\u00e9 Spelling" in q:
            return [{"t": lit("Amédé Spelling", "en"), "c": u("Q170")}]
        if "?sl ?genre WHERE" in q:        # Melomundi genre candidates: Q900 is a music genre
            return [{"c": u(k), "l": lit(l, "en"), "sl": lit(n), "genre": lit(str(gen).lower())}
                    for k, l, n, gen in (("Q900", "choro", 40, True), ("Q901", "Pixinguinha (film)", 2, False))
                    if asked(q, k)]
        if "SELECT ?g ?prop ?v" in q:      # where it began
            return [{"g": u("Q900"), "prop": lit("P740"), "v": u("Q201")}] if asked(q, "Q900") else []
        if "SELECT ?g ?t ?prec" in q:      # when
            return [{"g": u("Q900"), "t": lit("1870-01-01T00:00:00Z"), "prec": lit(9)}] if asked(q, "Q900") else []
        songs = [("Q100", "Q950", "Song of Home", "composer", "P840", "Q201"),
                 ("Q100", "Q951", "Song of Elsewhere", "composer", "P921", "Q208"),
                 ("Q100", "Q952", "Song of Alfama", "composer", "P138", "Q204"),
                 ("Q100", "Q953", "Song About Nothing", "composer", None, None)]
        if "SELECT ?item ?w ?crole" in q:  # works by these creators
            return [{"item": u(a), "w": u(w), "crole": lit(c)} for a, w, _, c, _, _ in songs if asked(q, a)]
        if "SELECT ?w ?rel ?place" in q:   # which of them have a place
            return [{"w": u(w), "rel": lit(r_), "place": u(p)} for _, w, _, _, r_, p in songs if p and asked(q, w)]
        if "SELECT ?w ?wl" in q:           # their titles
            return [{"w": u(w), "wl": lit(t_, "en")} for _, w, t_, _, _, _ in songs if asked(q, w)]
        if "SELECT DISTINCT ?item ?e ?c" in q:     # events Q100 performed at
            return [{"item": u("Q100"), "e": u(e), "c": u(c)} for e, c in (("Q960", "Q182832"), ("Q961", "Q1573906"))
                    ] if asked(q, "Q100") else []
        if "?e ?l ?sl ?loc ?pit" in q:
            rows = []
            if asked(q, "Q960"):
                rows.append({"e": u("Q960"), "l": lit("Famous Night at Catumbi", "en"), "sl": lit(3), "loc": u("Q200"),
                             "pit": lit("1922-05-01T00:00:00Z"), "part": u("Q961")})
            if asked(q, "Q961"):
                rows.append({"e": u("Q961"), "l": lit("Grand Tour", "en"), "sl": lit(0),
                             "start": lit("1922-01-01T00:00:00Z"), "end": lit("1923-01-01T00:00:00Z")})
            return rows
        if "wdt:P424 ?code" in q:          # language codes: Q202 (the fixtures' Brazil) speaks Portuguese
            return [{"x": u("Q202"), "code": lit("pt")}] if asked(q, "Q202") else []
        if "BIND(2 AS ?t)" in q:          # exact label/alias lookup: no extra matches in these fixtures
            return []
        if "VALUES (?t ?site)" in q:
            pages = {"Pinned Page": "Q130", "Some Disambiguation": "Q160"}
            return [{"t": lit(tt, "en"), "site": {"type": "uri", "value": "https://en.wikipedia.org/"}, "c": u(qq)}
                    for tt, qq in pages.items() if json.dumps(tt) in q]
        if "?human ?mus ?grp" in q:
            return [{"c": u(k), "l": lit(SEED_HITS_LABEL.get(k, k), "en"), "sl": lit(v[0]),
                     "human": lit(str(v[1]).lower()), "mus": lit(str(v[2]).lower()), "grp": lit(str(v[3]).lower())}
                    for k, v in SEED_INFO.items() if asked(q, k)]
        # ---- organisations
        if "schema:about ?o" in q:
            titles = {"Q700": ("pt", "Test Escola (escola de samba)"), "Q711": ("en", "Kirana gharana"),
                      "Q100": ("pt", "Pixinguinha"), "Q900": ("pt", "Choro")}
            return [{"o": u(k), "t": lit(v[1], v[0])} for k, v in titles.items()
                    if asked(q, k) and f"{v[0]}.wikipedia" in q]
        if "?o wdt:P31 ?c . ?c rdfs:label ?cl" in q:
            return [{"o": u(k), "cl": lit(v[1], "en")} for k, v in self.ORGS.items() if asked(q, k)]
        if "?o wdt:P31/wdt:P279 ?c" in q:
            return []
        if "?o wdt:P31/wdt:P279* ?c" in q:
            if '"samba school"' in q:
                return [{"o": u("Q700")}]
            if '"gharana"' in q:
                return [{"o": u("Q710")}]
            return []
        if "wdt:P527 wdt:P3342 wdt:P112" in q:
            return [{"a": u("Q720")}]
        if "SELECT ?o ?l WHERE" in q:             # name-search candidates
            labels = {"Q711": "Kirana gharana", "Q712": "Gharana Mogudu"}
            return [{"o": u(k), "l": lit(v, "en")} for k, v in labels.items() if asked(q, k)]
        if "SELECT ?o ?l ?t" in q:
            return [{"o": u(k), "l": lit(v[0], "en"), "t": lit("label")} for k, v in self.ORGS.items() if asked(q, k)]
        if "SELECT ?o ?prop ?v ?start" in q:
            return [r for r in [
                {"o": u("Q700"), "prop": lit("P159"), "v": u("Q200")},
                {"o": u("Q700"), "prop": lit("P112"), "v": u("Q100")},
                {"o": u("Q700"), "prop": lit("P131"), "v": u("Q201")},
                {"o": u("Q710"), "prop": lit("P131"), "v": u("Q201")},
            ] if asked(q, r["o"]["value"].rsplit("/", 1)[-1])]
        if "SELECT ?o ?prop ?t ?prec" in q:
            return [{"o": u("Q700"), "prop": lit("P571"), "t": lit("+1928-04-28T00:00:00Z"), "prec": lit(11)}] \
                if asked(q, "Q700") else []
        if "SELECT ?o ?lat ?lon" in q:
            return [{"o": u("Q700"), "lat": lit(-22.91), "lon": lit(-43.21)}] if asked(q, "Q700") else []
        if "(wdt:P856" in q:
            return []
        # ---- everything else
        if "Q188451" in q:
            if '"choro"' in q:
                return [{"g": u("Q1"), "label": lit("choro", "en"), "n": lit(3)}]
            if '"fado"' in q:
                return [{"g": u("Q2"), "label": lit("fado", "en"), "n": lit(1)}]
            return []
        if "wikibase:sitelinks" in q:
            if "wd:Q1 " in q:
                return [{"a": u("Q100"), "type": u("Q5"), "sl": lit(30)},
                        {"a": u("Q101"), "type": u("Q999"), "sl": lit(5)},
                        {"a": u("Q103"), "type": u("Q998"), "sl": lit(5)}]   # a record label: excluded
            return [{"a": u("Q102"), "type": u("Q5"), "sl": lit(40)},
                    {"a": u("Q106"), "type": u("Q5"), "sl": lit(1)}]          # no labels, BCE date
        if "?t wdt:P279* ?gc" in q:
            return [{"t": u("Q999")}] if "wd:Q999" in q else []
        if "SELECT ?a ?type WHERE" in q:          # curated or connected artists
            types = {"Q100": "Q5", "Q105": "Q5", "Q500": "Q5", "Q600": "Q43229", "Q720": "Q5"}
            return [{"a": u(k), "type": u(v)} for k, v in types.items()]
        if "skos:altLabel" in q:
            return [{"item": u("Q100"), "l": lit("Pixinguinha", "en"), "t": lit("label")},
                    {"item": u("Q100"), "l": lit("Alfredo da Rocha Vianna Filho", "pt"), "t": lit("legal")},
                    {"item": u("Q101"), "l": lit("Os Oito Batutas", "en"), "t": lit("label")},
                    {"item": u("Q102"), "l": lit("Amália Rodrigues", "en"), "t": lit("label")},
                    {"item": u("Q105"), "l": lit("Curated-only Artist", "en"), "t": lit("label")},
                    {"item": u("Q500"), "l": lit("Teacher Person", "en"), "t": lit("label")},
                    {"item": u("Q720"), "l": lit("Gharana Singer", "en"), "t": lit("label")}]
        if "?ps ?prop" in q:
            return [{"item": u("Q100"), "prop": lit("P19"), "v": u("Q200")},
                    {"item": u("Q100"), "prop": lit("P27"), "v": u("Q202")},
                    {"item": u("Q100"), "prop": lit("P1303"), "v": u("Q300")},
                    {"item": u("Q100"), "prop": lit("P551"), "v": u("Q201"), "start": lit("1920-01-01T00:00:00Z")},
                    {"item": u("Q101"), "prop": lit("P740"), "v": u("Q201")},
                    {"item": u("Q102"), "prop": lit("P19"), "v": u("Q204")},
                    {"item": u("Q102"), "prop": lit("P19"), "v": u("Q201")},      # conflicting birthplace
                    {"item": u("Q106"), "prop": lit("P1303"), "v": u("Q300")},
                    # connections
                    {"item": u("Q100"), "prop": lit("P1066"), "v": u("Q500")},        # student of a teacher outside the genres
                    {"item": u("Q100"), "prop": lit("P463"), "v": u("Q101"), "start": lit("1919-01-01T00:00:00Z")},
                    {"item": u("Q101"), "prop": lit("P527"), "v": u("Q100")},        # same membership, other side
                    {"item": u("Q100"), "prop": lit("P737"), "v": u("Q600")},        # an organisation: dropped
                    {"item": u("Q500"), "prop": lit("P19"), "v": u("Q201")},
                    # affiliations
                    {"item": u("Q100"), "prop": lit("P463"), "v": u("Q700"), "start": lit("1930-01-01T00:00:00Z")},
                    {"item": u("Q100"), "prop": lit("P69"), "v": u("Q701")},
                    {"item": u("Q100"), "prop": lit("P108"), "v": u("Q701")},
                    {"item": u("Q100"), "prop": lit("P264"), "v": u("Q702")},
                    {"item": u("Q100"), "prop": lit("P463"), "v": u("Q703")},          # a party: dropped
                    {"item": u("Q720"), "prop": lit("P463"), "v": u("Q710")}]
        if "VALUES (?p ?prop)" in q:
            return [{"item": u("Q100"), "prop": lit("P434"), "v": lit("mbid-pix")},
                    {"item": u("Q100"), "prop": lit("P18"),
                     "v": lit("http://commons.wikimedia.org/wiki/Special:FilePath/Pixinguinha.jpg")}]
        if "wikibase:timePrecision" in q:
            return [{"item": u("Q100"), "prop": lit("P569"), "t": lit("+1898-04-23T00:00:00Z"), "prec": lit(11)},
                    {"item": u("Q101"), "prop": lit("P571"), "t": lit("+1919-01-01T00:00:00Z"), "prec": lit(9)},
                    {"item": u("Q102"), "prop": lit("P569"), "t": lit("+1920-07-23T00:00:00Z"), "prec": lit(11)},
                    {"item": u("Q106"), "prop": lit("P569"), "t": lit("-0020-00-00T00:00:00Z"), "prec": lit(9)}]
        if "wdt:P1071" in q:
            return [{"item": u("Q100"), "w": u("Q400"), "wl": lit("Carinhoso", "en"),
                     "role": lit("composed"), "loc": u("Q201")}]
        if "COUNT(DISTINCT ?w)" in q:
            return [{"item": u("Q100"), "role": lit("composed"), "n": lit(12)}]
        if "wikibase:geoLatitude" in q:
            out = []
            for qq, (lab, lat, lon, _) in PLACES.items():
                if asked(q, qq):
                    r = {"p": u(qq), "label": lit(lab, "en")}
                    if lat is not None:
                        r["lat"], r["lon"] = lit(lat), lit(lon)
                    out.append(r)
            return out
        if "(p:P131 ps:P131" in q:
            out = []
            for pl, rel, par, start, end in PARENTS:
                if asked(q, pl):
                    r = {"p": u(pl), "rel": lit(rel), "parent": u(par)}
                    if start:
                        r["start"] = lit(start)
                    if end:
                        r["end"] = lit(end)
                    out.append(r)
            return out
        if "?p wdt:P31 ?c" in q:
            return [{"p": u(qq), "cl": lit(v[3], "en")} for qq, v in PLACES.items() if asked(q, qq)]
        if "?i rdfs:label" in q:
            return [{"i": u("Q300"), "l": lit("flute", "en")}, {"i": u("Q1"), "l": lit("choro", "en")}]
        return []


def write(base, rel, text):
    path = os.path.join(base, rel)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(textwrap.dedent(text))


def curation_fixture(base):
    write(base, "sources.toml", """
        [test-book]
        kind = "publication"
        citation = "A. Author, A Book About Choro (1998)"
        """)
    write(base, "places/test-square.toml", """
        place = "mm:test-square"
        name = "Test Square"
        precision = "site"
        lat = -22.908
        lon = -43.197
        radius_m = 120
        exists = "1846/1942"
        sources = [{ ref = "test-book", locator = "p. 12" }]
        names = [{ name = "Old Square Name", lang = "pt", date = "1846/1890" }]
        [[parent]]
        place = "wd:Q201"
        relation = "admin"
        """)
    write(base, "artists/pixinguinha.toml", """
        artist = "wd:Q100"
        names = [{ name = "Pizindin", lang = "pt", type = "nickname" }]
        [ids]
        cravo_albin = "pixinguinha"

        [[fact]]
        role = "born"
        place = "wd:Q200"
        date = "1897-04-23"
        sources = [{ ref = "test-book", locator = "p. 34", quote = "nasceu em 23 de abril de 1897" }]

        [[fact]]
        role = "lived"
        place = "mm:test-square"
        date = "1915~/1920"
        sources = [{ ref = "test-book", locator = "p. 40" }]

        [[reject_affiliation]]
        organisation = "wd:Q702"
        role = "signed_to"
        reason = "Never recorded for this label"

        [[reject_connection]]
        type = "influenced_by"
        artist = "wd:Q105"
        reason = "Confused with someone else"

        [[reject]]
        role = "born"
        date = "1898-04-23"
        reason = "The 1898 date comes from an error corrected by the birth record"
        sources = [{ ref = "test-book", locator = "p. 34" }]
        """)
    write(base, "artists/curated-only.toml", """
        artist = "wd:Q105"
        [[connection]]
        type = "student_of"
        artist = "wd:Q100"
        place = "mm:test-square"
        date = "1930/1935"
        sources = [{ ref = "test-book", locator = "p. 50" }]
        [[connection]]
        type = "played_with"
        artist = "mm:test-player"
        sources = [{ ref = "test-book" }]
        [[affiliation]]
        organisation = "wd:Q700"
        role = "composer"
        date = "1935/1950"
        sources = [{ ref = "test-book", locator = "p. 80" }]
        [[fact]]
        role = "born"
        place = "wd:Q201"
        date = "1900~"
        sources = [{ ref = "test-book" }]
        """)
    write(base, "artists/new-player.toml", """
        artist = "mm:test-player"
        name = "Test Player"
        kind = "person"
        [[fact]]
        role = "active"
        place = "mm:test-square"
        date = "1930/1935"
        sources = [{ ref = "test-book", locator = "p. 99" }]
        """)
    write(base, "organisations/test-bloco.toml", """
        organisation = "mm:test-bloco"
        name = "Test Bloco"
        type = "club"
        [[fact]]
        role = "based"
        place = "mm:test-square"
        date = "1920/1930"
        sources = [{ ref = "test-book", locator = "p. 70" }]
        """)
    write(base, "organisations/test-escola.toml", """
        organisation = "wd:Q700"
        [[link]]
        type = "successor_of"
        organisation = "mm:test-bloco"
        date = "1928"
        sources = [{ ref = "test-book", locator = "p. 71" }]
        """)
    write(base, "genres.toml", """
        [choro]
        name = "Choro"
        region = "Brazil"
        [samba]
        name = "Samba"
        region = "Brazil"
        [[samba.fact]]
        role = "originated"
        place = "wd:Q200"
        date = "1910/1920"
        sources = [{ url = "https://example.org/samba-history" }]
        [fado]
        name = "Fado"
        region = "Europe"
        [choro-and-other]
        name = "Choro & Something Unknown"
        region = "Brazil"
        """)
    write(base, "seed_musicians.csv",
          "name,genres,wikidata,note\n"
          "Pixinguinha,choro;samba,,\n"
          "Amália Rodrigues,fado,,\n"
          "Ambiguous Name,choro,,\n"
          "Nobody,samba,,\n"
          "Teacher Person,choro,Q500,\n"
          "Waldir Azevedo,choro,,\n"
          "Love,samba,,\n"
          "Poet Person,samba,,\n"
          "By Article,samba,enwiki:Pinned Page,\n"
          "Bad Pin,samba,enwiki:Some Disambiguation,\n"
          "Amédée Spelling,samba,,\n")
    write(base, "artists/_template.toml", "this is not valid toml and must be ignored = = =")


def fact_of(q, subject):
    return q("SELECT id FROM fact WHERE subject_id = ?", subject)[0][0]


class UnitTests(unittest.TestCase):
    def test_labels(self):
        c = harvest.classify_label
        self.assertEqual(c("neighborhood of Rio de Janeiro"), "neighbourhood")
        self.assertEqual(c("municipality of Brazil"), "locality")
        self.assertEqual(c("metropolitan city of Italy"), "region")
        self.assertEqual(c("sovereign state"), "country")
        self.assertEqual(c("hospital"), "site")
        self.assertEqual(c("civil parish"), "ambiguous")
        self.assertEqual(c("locality of Mexico"), "locality")
        self.assertEqual(c("urban district of Bavaria"), "locality")
        self.assertEqual(c("city district"), "neighbourhood")
        self.assertIsNone(c("taxon"))

    def test_classify_places(self):
        places = {"M": {"classes": {"big city", "university town"}, "parents": set()},
                  "H": {"classes": {"hospital"}, "parents": {"M"}},
                  "X": {"classes": {"some unrecognised class"}, "parents": {"M"}},
                  "A": {"classes": {"civil parish"}, "parents": {"M"}}}
        harvest.classify_places(places)
        self.assertEqual([places[k]["precision"] for k in "MHXA"], ["locality", "site", "unknown", "neighbourhood"])

    def test_edtf(self):
        self.assertEqual(edtf.bounds("1897-04-23"), ("1897-04-23", "1897-04-23"))
        self.assertEqual(edtf.bounds("189X"), ("1890-01-01", "1899-12-31"))
        self.assertEqual(edtf.bounds("1925~"), ("1923-01-01", "1927-12-31"))
        self.assertEqual(edtf.bounds("1931/.."), ("1931-01-01", None))
        self.assertEqual(edtf.from_wikidata("+1895-00-00T00:00:00Z", 8), "189X")
        self.assertEqual(edtf.year_interval("1960-01-01T00:00:00Z", "1975-03-15T00:00:00Z"), "1960/1975")
        self.assertFalse(edtf.valid("1930/1920"))
        self.assertEqual(edtf.year_interval("-0020-01-01T00:00:00Z", "1500-01-01T00:00:00Z"), "../1500")

    def test_curation_validation(self):
        with tempfile.TemporaryDirectory() as d:
            write(d, "sources.toml", '[ok]\ncitation = "x"\n')
            write(d, "artists/bad.toml", """
                artist = "wd:Q1"
                [[fact]]
                role = "born"
                date = "23/04/1897"
                sources = [{ ref = "missing" }]
                [[reject]]
                role = "died"
                date = "1900"
                [[fact]]
                role = "lived"
                place = "mm:nowhere"
                sources = [{ ref = "ok" }]
                [[connection]]
                type = "pupil_of"
                artist = "mm:ghost"
                sources = [{ ref = "ok" }]
                """)
            c = curation.load(d)
            msgs = "\n".join(c.errors)
            self.assertIn("not a valid EDTF date", msgs)
            self.assertIn("unknown source 'missing'", msgs)
            self.assertIn("needs a reason", msgs)
            self.assertIn("mm:nowhere has no file", msgs)
            self.assertIn("type must be one of", msgs)
            self.assertIn("artist mm:ghost has no file", msgs)
            write(d, "artists/bad2.toml", """
                artist = "wd:Q2"
                [[affiliation]]
                organisation = "mm:no-org"
                role = "drummer"
                sources = [{ ref = "ok" }]
                """)
            msgs = "\n".join(curation.load(d).errors)
            self.assertIn("role must be one of", msgs)
            self.assertIn("organisation mm:no-org has no file", msgs)


class EndToEnd(unittest.TestCase):
    def run_pipeline(self, d, cdir):
        harvest.OUT = d
        for keys in (["choro"], ["fado"], ["@curation"], ["@organisations"], ["@seed:0/2"], ["@seed:1/2"],
                     ["@genres"]):
            harvest.run(FakeNet(), keys, curation_dir=cdir)
        import concerts
        concerts.save_archive(os.path.join(d, "concerts_setlistfm.json.gz"), {"artists": {}, "concerts": {
            "s9": {"mbid": "mbid-pix", "date": "1960-07-04", "tour": None,
                   "venue": {"id": "v9", "name": "Teatro Municipal"},
                   "city": {"id": "c9", "name": "Rio de Janeiro", "country": "Brazil", "lat": -22.9, "lon": -43.2}}}})
        return build.main(harvest_dir=d, out=d, curation_dir=cdir)

    def test_concerts_from_setlistfm(self):
        import concerts
        import datetime as dt
        pages = {("mbid-1", 1): {"total": 3, "itemsPerPage": 2, "setlist": [
                     {"id": "s1", "eventDate": "21-03-1999", "tour": {"name": "Big Tour"},
                      "venue": {"id": "v1", "name": "Teatro Municipal",
                                "city": {"id": "c1", "name": "Rio de Janeiro", "coords": {"lat": -22.9, "long": -43.2},
                                         "country": {"code": "BR", "name": "Brazil"}}},
                      "sets": {"set": [{"song": [{"name": "Carinhoso"}]}]}},
                     {"id": "s2", "eventDate": "20-03-1999", "venue": {"id": "v1", "name": "Teatro Municipal",
                      "city": {"id": "c1", "name": "Rio de Janeiro", "coords": {"lat": -22.9, "long": -43.2}}}}]},
                 ("mbid-1", 2): {"total": 3, "itemsPerPage": 2, "setlist": [
                     {"id": "s3", "eventDate": "01-01-1990", "venue": {"id": "v2", "name": "Olympia",
                      "city": {"id": "c2", "name": "Paris", "coords": {"lat": 48.86, "long": 2.35}}}}]}}

        class FakeClient:
            def __init__(self, budget):
                self.left, self.calls = budget, []

            def get(self, path, p):
                if self.left <= 0:
                    raise concerts.Quota("budget")
                self.left -= 1
                mbid = path.split("/")[2]
                self.calls.append((mbid, p))
                return pages.get((mbid, p))

        archive = {"artists": {}, "concerts": {}}
        order = [("mbid-0", "Q1"), ("mbid-1", "Q100")]          # mbid-0: unknown to setlist.fm
        c = FakeClient(2)
        with self.assertRaises(concerts.Quota):                  # budget runs out mid-artist
            concerts.collect(c, archive, order, dt.date(2026, 12, 8))
        self.assertEqual(archive["artists"]["mbid-1"]["next_page"], 2)
        concerts.collect(FakeClient(10), archive, order, dt.date(2026, 12, 9))   # next day: continues on page 2
        self.assertEqual(sorted(archive["concerts"]), ["s1", "s2", "s3"])
        self.assertTrue(archive["artists"]["mbid-1"]["done"])
        s1 = archive["concerts"]["s1"]
        self.assertEqual((s1["date"], s1["venue"]["name"], s1["city"]["lat"], s1["tour"]), ("1999-03-21", "Teatro Municipal", -22.9, "Big Tour"))
        self.assertNotIn("sets", s1)                             # songs are not kept
        self.assertEqual(c.calls, [("mbid-0", 1), ("mbid-1", 1)])

    def test_seed_additions_fetch_only_new_names(self):
        with tempfile.TemporaryDirectory() as d:
            cdir = os.path.join(d, "curation")
            curation_fixture(cdir)
            harvest.OUT = d
            for keys in (["@curation"], ["@seed:0/2"], ["@seed:1/2"]):
                harvest.run(FakeNet(), keys, curation_dir=cdir)
            with open(os.path.join(cdir, "seed_musicians.csv"), encoding="utf-8") as fh:
                csv_text = fh.read()
            # a new name, and Pixinguinha's genres edited: only the new name is looked up
            csv_text = csv_text.replace("Pixinguinha,choro;samba,,", "Pixinguinha,choro,,") + "Newcomer,fado,,\n"
            with open(os.path.join(cdir, "seed_musicians.csv"), "w", encoding="utf-8") as fh:
                fh.write(csv_text)
            # a listed artist goes through the same process as a pilot-genre one: its articles in its
            # languages (Brazilian → Portuguese) and the people it's connected to
            shard = harvest.load_snapshot(os.path.join(d, "harvest_seed_0_of_2.json.gz"))
            self.assertIn("pt", shard.articles.get("Q100", {}))
            self.assertIn("Q700", shard.orgs)                     # its organisations were collected too
            os.environ["PREVIOUS_HARVEST"] = d
            try:
                FakeNet.searched = []
                harvest.run(FakeNet(), ["@seed:new"], curation_dir=cdir)
                self.assertIn("Newcomer", FakeNet.searched)
                self.assertIn("Nobody", FakeNet.searched)                      # unresolved names are retried
                self.assertNotIn("Pixinguinha", FakeNet.searched)              # resolved ones are not
                # re-matching a stored shard re-runs the name lookups but fetches no details it already has
                class CountingNet(FakeNet):
                    queries = []
                    def sparql(self, q):
                        CountingNet.queries.append(q)
                        return super().sparql(q)
                FakeNet.searched = []
                h = harvest.run(CountingNet(), ["@seed:0/2:rematch"], curation_dir=cdir)
                self.assertIn("Pixinguinha", FakeNet.searched)
                self.assertEqual(h.seed["Pixinguinha"]["qid"], "Q100")
                # the search results are kept, and choosing again from them gives the same answer:
                # matching rules can change with a rebuild
                import seedmatch
                self.assertTrue(h.seed_evidence["Pixinguinha"])
                rows = [r for r in curation.load(cdir).seed if r["name"] in h.seed_evidence]
                again, _ = seedmatch.choose(rows, h.seed_evidence, h.seed_info, h.seed_articles)
                self.assertEqual({n: e["qid"] for n, e in again.items()}, {n: h.seed[n]["qid"] for n in again})
                self.assertFalse(any("wd:Q100" in q and "P569" in q for q in CountingNet.queries))
            finally:
                del os.environ["PREVIOUS_HARVEST"]
            db = build.main(harvest_dir=d, out=d, curation_dir=cdir)
            q = lambda s, *a: db.execute(s, a).fetchall()
            self.assertEqual(q("SELECT status FROM seed_musician WHERE name='Newcomer'"), [("ok",)])
            self.assertEqual(q("SELECT COUNT(*) FROM artist WHERE id='wd:Q120'"), [(1,)])
            self.assertEqual(q("""SELECT genre_id FROM artist_genre WHERE artist_id='wd:Q100' AND genre_id LIKE 'mm:%'"""),
                             [("mm:choro",)])
            # a name removed from the list takes its artist out of the database entirely
            self.assertEqual(q("SELECT COUNT(*) FROM artist WHERE id='wd:Q910'"), [(1,)])
            with open(os.path.join(cdir, "seed_musicians.csv"), "w", encoding="utf-8") as fh:
                fh.write(csv_text.replace("Ambiguous Name,choro,,\n", ""))
            db = build.main(harvest_dir=d, out=os.path.join(d, "removed"), curation_dir=cdir)
            q = lambda s, *a: db.execute(s, a).fetchall()
            for table, col in (("artist", "id"), ("artist_genre", "artist_id"), ("artist_name", "artist_id"),
                               ("fact", "subject_id"), ("external_id", "entity_id")):
                self.assertEqual(q(f"SELECT COUNT(*) FROM {table} WHERE {col}='wd:Q910'"), [(0,)], table)
            self.assertEqual(q("SELECT COUNT(*) FROM artist WHERE id='wd:Q100'"), [(1,)])

    def test_pipeline(self):
        with tempfile.TemporaryDirectory() as d:
            cdir = os.path.join(d, "curation")
            curation_fixture(cdir)
            db = self.run_pipeline(d, cdir)
            q = lambda s, *a: db.execute(s, a).fetchall()

            # stable text ids
            self.assertEqual(q("SELECT display_name FROM artist WHERE id='wd:Q100'"), [("Pixinguinha",)])
            self.assertEqual(q("SELECT kind, display_name FROM artist WHERE id='mm:test-player'"), [("person", "Test Player")])
            self.assertEqual(q("SELECT display_name FROM artist WHERE id='wd:Q105'"), [("Curated-only Artist",)])

            # the circulating wrong birth date is kept but rejected; the curated one is accepted
            born = dict(q("SELECT date_edtf, status FROM fact WHERE subject_id='wd:Q100' AND role='born'"))
            self.assertEqual(born, {"1898-04-23": "rejected", "1897-04-23": "accepted"})
            # ...but Wikidata's birthplace (Catumbi) still stands, now supporting the curated claim
            srcs = q("""SELECT fs.source_id FROM fact f JOIN fact_source fs ON fs.fact_id=f.id
                        WHERE f.subject_id='wd:Q100' AND f.role='born' AND f.status='accepted'""")
            self.assertEqual(sorted(r[0] for r in srcs), ["src:test-book", "wd:Q100"])
            self.assertEqual(q("SELECT origin, place_id FROM fact WHERE subject_id='wd:Q100' AND role='born' AND status='accepted'"),
                             [("both", "wd:Q200")])
            self.assertEqual(q("SELECT start_edtf FROM artist_life WHERE artist_id='wd:Q100'"), [("1897-04-23",)])
            refuting = q("""SELECT COUNT(*) FROM fact_source fs JOIN fact f ON f.id=fs.fact_id
                            WHERE f.subject_id='wd:Q100' AND f.status='rejected' AND fs.stance='refutes'""")
            self.assertEqual(refuting, [(1,)])

            # two unrelated birthplaces from Wikidata -> both disputed
            self.assertEqual(set(r[0] for r in q("SELECT status FROM fact WHERE subject_id='wd:Q102' AND role='born'")),
                             {"disputed"})

            # curated place with a parent and a lifetime; curated fact placed there
            self.assertEqual(q("SELECT precision, precision_origin, exists_latest FROM place WHERE id='mm:test-square'"),
                             [("site", "curated", "1942-12-31")])
            self.assertEqual(q("SELECT parent_id FROM place_current_parent WHERE place_id='mm:test-square'"), [("wd:Q201",)])
            lived = q("SELECT date_edtf, date_earliest, origin FROM fact WHERE subject_id='wd:Q100' AND role='lived' AND place_id='mm:test-square'")
            self.assertEqual(lived, [("1915~/1920", "1913-01-01", "curated")])

            # dated hierarchy: Rio under Guanabara until 1975, then RJ state
            pp = dict(q("SELECT parent_id, date_edtf FROM place_parent WHERE place_id='wd:Q201' AND relation='admin'"))
            self.assertEqual(pp, {"wd:Q207": "1960/1975", "wd:Q203": "1975/.."})
            self.assertEqual(q("SELECT parent_id FROM place_current_parent WHERE place_id='wd:Q201'"), [("wd:Q203",)])

            # names and ids from curation
            self.assertIn(("Pizindin",), q("SELECT name FROM artist_name WHERE artist_id='wd:Q100'"))
            self.assertIn(("cravo_albin", "pixinguinha"),
                          q("SELECT authority, value FROM external_id WHERE entity_id='wd:Q100'"))
            self.assertEqual(q("SELECT precision FROM place WHERE id='wd:Q204'"), [("neighbourhood",)])
            self.assertTrue(os.path.exists(os.path.join(d, "coverage.md")))
            self.assertTrue(q("SELECT COUNT(*) FROM fact_map WHERE lat IS NOT NULL")[0][0] >= 5)
            ids1 = {r[0] for r in q("SELECT id FROM fact UNION SELECT id FROM connection UNION SELECT id FROM affiliation")}

            # connections
            conns = {(r[0], r[1], r[2]): r[3:] for r in q(
                "SELECT type, from_id, to_id, date_edtf, status, origin, place_id FROM connection")}
            self.assertEqual(conns[("taught", "wd:Q500", "wd:Q100")][1:3], ("accepted", "harvest"))
            self.assertEqual(conns[("member_of", "wd:Q100", "wd:Q101")][0], "1919/..")   # both sides merged
            self.assertEqual(sum(1 for k in conns if k[0] == "member_of"), 1)
            self.assertEqual(conns[("taught", "wd:Q100", "wd:Q105")], ("1930/1935", "accepted", "curated", "mm:test-square"))
            self.assertIn(("played_with", "mm:test-player", "wd:Q105"), conns)                # symmetric, ordered ids
            self.assertEqual(conns[("influenced", "wd:Q105", "wd:Q100")][1], "rejected")
            self.assertFalse(any("Q600" in k[1] for k in conns))                              # organisation dropped
            self.assertEqual(q("SELECT display_name FROM artist WHERE id='wd:Q500'"), [("Teacher Person",)])
            self.assertEqual(q("SELECT COUNT(*) FROM pilot_genre_artist WHERE artist_id='wd:Q500'"), [(0,)])
            self.assertTrue(os.path.exists(os.path.join(d, "connections.geojson")))
            self.assertEqual(q("SELECT place_name FROM connection_map WHERE from_id='wd:Q100' AND to_id='wd:Q105'"),
                             [("Test Square",)])

            # organisations
            orgs = dict(q("SELECT id, type FROM organisation"))
            self.assertEqual(orgs, {"wd:Q700": "samba_school", "wd:Q701": "academy", "wd:Q702": "record_label",
                                    "wd:Q710": "gharana", "wd:Q711": "gharana", "mm:test-bloco": "club"})
            aff = {(r[0], r[1], r[2]): r[3:] for r in q(
                "SELECT role, artist_id, organisation_id, date_edtf, status, origin FROM affiliation")}
            self.assertEqual(aff[("member", "wd:Q100", "wd:Q700")][0], "1930/..")
            self.assertIn(("founder", "wd:Q100", "wd:Q700"), aff)
            self.assertIn(("studied_at", "wd:Q100", "wd:Q701"), aff)
            self.assertIn(("taught_at", "wd:Q100", "wd:Q701"), aff)                    # employer + academy
            self.assertEqual(aff[("signed_to", "wd:Q100", "wd:Q702")][1], "rejected")
            self.assertEqual(aff[("composer", "wd:Q105", "wd:Q700")], ("1935/1950", "accepted", "curated"))
            self.assertEqual(aff[("belongs_to", "wd:Q720", "wd:Q710")][1], "accepted")   # found via @organisations
            # the escola: founded 1928, based in Catumbi and at its own site; point = most precise base
            self.assertEqual(q("""SELECT role, place_id, date_edtf FROM fact WHERE subject_kind='organisation'
                                  AND subject_id='wd:Q700' ORDER BY role, place_id"""),
                             [("based", "wd:Q200", None), ("based", "wd:Q700", None), ("formed", None, "1928-04-28")])
            self.assertEqual(q("SELECT precision, lat FROM organisation_anchor WHERE organisation_id='wd:Q700'"),
                             [("site", -22.91)])
            self.assertEqual(q("SELECT place_id FROM fact WHERE subject_id='wd:Q710' AND role='formed'"), [("wd:Q201",)])
            self.assertEqual(q("SELECT type, from_id, to_id, date_edtf FROM organisation_link"),
                             [("successor_of", "wd:Q700", "mm:test-bloco", "1928")])
            self.assertEqual(q("SELECT place_id, date_edtf FROM fact WHERE subject_id='mm:test-bloco'"),
                             [("mm:test-square", "1920/1930")])
            self.assertTrue(os.path.exists(os.path.join(d, "organisations.geojson")))
            # article statements: the Lisbon residence (dated) goes straight in, marked as from article text;
            # playing with Amália is a suggestion for review; the birthplace (Catumbi) and the teacher
            # (already linked) are not proposed again
            self.assertEqual(q("""SELECT f.date_edtf, f.note, fs.source_id FROM fact f JOIN fact_source fs ON fs.fact_id = f.id
                                  WHERE f.subject_id='wd:Q100' AND f.role='lived' AND f.place_id='wd:Q206'"""),
                             [("1912", "From Wikipedia article text", "wp:pt:789")])
            cfile = [f for f in os.listdir(os.path.join(d, "candidates", "artists")) if "Q100" in f]
            self.assertEqual(len(cfile), 1)
            with open(os.path.join(d, "candidates", "artists", cfile[0]), encoding="utf-8") as fh:
                ctext = fh.read()
            self.assertNotIn('role = "lived"', ctext)
            self.assertIn('type = "played_with"\nartist = "wd:Q102"', ctext)
            self.assertNotIn("wd:Q200", ctext)
            self.assertNotIn("wd:Q500", ctext)
            self.assertIn("oldid=789", ctext)
            self.assertEqual(curation.load(os.path.join(d, "candidates")).errors, [])   # valid curation as-is
            with open(os.path.join(d, "review_links.json"), encoding="utf-8") as fh:
                links = json.load(fh)
            genre_cards = [x for x in links if x["type"] == "genre_origin"]
            self.assertTrue(genre_cards and all(x["from"].startswith("mm:") for x in genre_cards))
            disputes = [x for x in links if x["type"] == "dispute"]
            self.assertEqual([(x["from"], x["role"], len(x["places"])) for x in disputes], [("wd:Q102", "born", 2)])
            links = [x for x in links if x["type"] not in ("genre_origin", "dispute")]
            self.assertEqual([(x["from"], x["type"], x["to"]) for x in links],
                             [("wd:Q100", "played_with", "wd:Q102"), ("wd:Q100", "lived", "wd:Q206")])
            # Wikipedia: infobox parameters, revision, city from categories, resolved bairro, gharana lead
            h = harvest.load_snapshot(os.path.join(d, "harvest_organisations.json.gz"))
            e = h.wiki["Q700"]
            self.assertEqual((e["revid"], e["cities"], e["params"]["bairro"]), (123, ["Rio de Janeiro"], "Catumbi"))
            self.assertEqual(e["candidates"]["bairro"], ["Catumbi (Rio de Janeiro)", "Catumbi"])
            self.assertEqual(h.wiki_titles["pt:Catumbi (Rio de Janeiro)"], "Q200")
            self.assertEqual(h.wiki_titles["pt:Catumbi"], "Q200")          # both redirects resolved
            # escola: founding date and bairro from the infobox, sourced to the revision
            self.assertIn(("based", "wd:Q200", "wp:pt:123"), q("""SELECT f.role, f.place_id, fs.source_id FROM fact f
                JOIN fact_source fs ON fs.fact_id = f.id WHERE f.subject_id = 'wd:Q700'"""))
            self.assertIn("founded by [[Abdul Karim Khan]]", h.wiki["Q711"]["lead"])
            self.assertEqual(h.wiki["Q711"]["candidates"]["_title_town"], ["Kirana"])

            # snapshots are deterministic, and the build does not depend on input order
            snap = os.path.join(d, "harvest_choro.json.gz")
            with open(snap, "rb") as fh:
                before = fh.read()
            h = harvest.load_snapshot(snap)
            harvest.save_snapshot(h, snap)
            with open(snap, "rb") as fh:
                self.assertEqual(before, fh.read())
            shuffled = os.path.join(d, "shuffled")
            os.makedirs(shuffled)
            shutil.copy(os.path.join(d, "concerts_setlistfm.json.gz"), shuffled)
            shutil.copytree(os.path.join(d, "docs"), os.path.join(shuffled, "docs"))     # full article texts
            for f in os.listdir(d):
                if f.startswith("harvest_"):
                    h = harvest.load_snapshot(os.path.join(d, f))
                    h.artists = dict(reversed(list(h.artists.items())))
                    for a in h.artists.values():
                        for p in a["stmts"]:
                            a["stmts"][p] = list(reversed(a["stmts"][p]))
                    h.works = list(reversed(h.works))
                    harvest.save_snapshot(h, os.path.join(shuffled, f))
            db3 = build.main(harvest_dir=shuffled, out=os.path.join(d, "shuffled-out"), curation_dir=cdir)
            for table in ("fact", "connection", "affiliation", "place_parent"):
                self.assertEqual(sorted(q(f"SELECT * FROM {table}"), key=repr),
                                 sorted(db3.execute(f"SELECT * FROM {table}").fetchall(), key=repr), table)

            # where genres were born: matched to Wikidata (Q900), harvested origin, and a curated place
            self.assertEqual(q("SELECT wikidata, match_status FROM genre WHERE id='mm:choro'"), [("Q900", "ok")])
            self.assertEqual(q("SELECT match_status FROM genre WHERE id='mm:fado'"), [("unresolved",)])
            # a combined genre is matched part by part: one part found, one not
            self.assertEqual(q("SELECT wikidata, match_status FROM genre WHERE id='mm:choro-and-other'"), [("Q900", "partial")])
            self.assertEqual(q("SELECT role, place_id, date_edtf, origin FROM genre_map WHERE genre_id='mm:choro'"),
                             [("originated", "wd:Q200", "1870", "harvest")])   # the article names the bairro:
            # Rio de Janeiro (Wikidata, and the same sentence) only contains it
            with open(os.path.join(d, "review_links.json"), encoding="utf-8") as fh:
                card = next(x for x in json.load(fh) if x["from"] == "mm:choro")
            self.assertEqual([(p["place"], [(s_["kind"], s_.get("where")) for s_ in p["sources"]]) for p in card["places"]],
                             [("wd:Q200", [("wikipedia", "text")])])
            self.assertIn("surgiu no bairro", card["places"][0]["sources"][0]["quote"])
            self.assertEqual(q("SELECT role, place_id, date_edtf, origin FROM genre_map WHERE genre_id='mm:samba'"),
                             [("originated", "wd:Q200", "1910/1920", "curated")])
            with open(os.path.join(d, "genres.geojson"), encoding="utf-8") as fh:   # choro, samba, and the
                self.assertEqual(len(json.load(fh)["features"]), 3)              # combined genre via choro
            # migration route: birthplace first, then dated residences
            with open(os.path.join(d, "routes.geojson"), encoding="utf-8") as fh:
                routes = {f["properties"]["artist_id"]: f for f in json.load(fh)["features"]}
            stops = routes["wd:Q100"]["properties"]["stops"]
            self.assertEqual((stops[0]["role"], stops[0]["place_id"]), ("born", "wd:Q200"))
            self.assertIn("wd:Q201", [s["place_id"] for s in stops])
            dated = [s["date"][:4] for s in stops[1:] if s["role"] not in ("died", "dissolved")]
            self.assertEqual(dated, sorted(dated))                       # residences in date order
            self.assertEqual(q("SELECT seq FROM artist_route WHERE artist_id='wd:Q100' AND role='born'"), [(1,)])
            # songs about places: kept only where the composer has a tie to the place
            self.assertEqual(q("SELECT subject_id, place_id FROM fact WHERE role='about' ORDER BY 1"),
                             [("wd:Q950", "wd:Q201"), ("wd:Q952", "wd:Q204")])
            # Alfama is in Lisbon, where the article says he lived: that's the recorded tie
            self.assertIn("lived in Lisbon", q("SELECT note FROM fact WHERE subject_id='wd:Q952'")[0][0])
            self.assertEqual(q("SELECT title FROM work WHERE id='wd:Q951'"), [])
            self.assertIn(("wd:Q100", "composer"), q("SELECT artist_id, role FROM credit WHERE subject_id='wd:Q950'"))
            # concerts and tours: the concert with its own article is a landmark gig; the performer gets a fact
            self.assertEqual(q("SELECT id, kind, venue_place_id, date_edtf, part_of, landmark FROM event WHERE id LIKE 'wd:%' ORDER BY id"),
                             [("wd:Q960", "concert", "wd:Q200", "1922-05-01", "wd:Q961", 1),
                              ("wd:Q961", "tour", None, "1922/1923", None, 0)])
            self.assertEqual(q("SELECT title, performers FROM landmark_gigs"), [("Famous Night at Catumbi", "Pixinguinha")])
            self.assertEqual(q("SELECT place_id, date_edtf FROM fact WHERE subject_id='wd:Q100' AND role='performed' AND place_id LIKE 'wd:%'"),
                             [("wd:Q200", "1922-05-01")])
            # a setlist.fm concert: an event at a venue inside its city, and a fact for the performer
            self.assertEqual(q("""SELECT e.kind, e.venue_place_id, e.date_edtf, p.name FROM event e JOIN place p
                                  ON p.id = e.venue_place_id WHERE e.id = 'sfm:s9'"""),
                             [("concert", "sfm:venue:v9", "1960-07-04", "Teatro Municipal")])
            self.assertEqual(q("""SELECT lat, coord_from_ancestor FROM fact_map WHERE subject_id='wd:Q100'
                                  AND role='performed' AND place_id='sfm:venue:v9'"""), [(-22.9, 1)])
            # the change report can describe genre facts (a new genre place shows as "Choro · originated · …")
            gid = q("SELECT id FROM fact WHERE subject_kind='genre' AND subject_id='mm:choro'")[0][0]
            self.assertTrue(build._describe(db, "fact", gid).startswith("Choro · originated"))
            # a pilot-genre artist gets the Melomundi genre too
            self.assertIn(("mm:choro", "src:melomundi-pilot"),
                          q("SELECT genre_id, source_id FROM artist_genre WHERE artist_id='wd:Q101'"))
            # seed musicians: matched by name, several genres each
            st = dict(q("SELECT name, status FROM seed_musician"))
            self.assertEqual(st, {"Pixinguinha": "ok", "Amália Rodrigues": "ok", "Ambiguous Name": "ambiguous",
                                  "Nobody": "unresolved", "Teacher Person": "confirmed",
                                  "Waldir Azevedo": "ok",        # found by the second-pass (Portuguese) search
                                  "Love": "ok",                  # the band whose label is "Love", not the alias
                                  "Poet Person": "unverified",   # exact name, not recorded as a musician
                                  "By Article": "confirmed",     # pinned to a Wikipedia article
                                  "Bad Pin": "unresolved",       # the article isn't about a person or group
                                  "Amédée Spelling": "inexact"}) # found through Wikipedia's search
            self.assertEqual(q("SELECT artist_id FROM seed_musician WHERE name='Love'"), [("wd:Q141",)])
            self.assertEqual(q("SELECT artist_id FROM seed_musician WHERE name='By Article'"), [("wd:Q130",)])
            self.assertEqual(sorted(r[0] for r in q("""SELECT genre_id FROM artist_genre
                                                       WHERE artist_id='wd:Q100' AND genre_id LIKE 'mm:%'""")),
                             ["mm:choro", "mm:samba"])
            self.assertEqual(q("SELECT COUNT(*) FROM artist WHERE id='wd:Q100'"), [(1,)])     # no duplicate artist
            with open(os.path.join(d, "seed_review.csv"), encoding="utf-8") as fh:
                review = fh.read()
            self.assertIn("Ambiguous Name", review)
            self.assertIn("Nobody", review)
            self.assertNotIn("Pixinguinha,", review)

            # rebuilding gives identical ids; the change report compares with the previous build
            os.environ["PREVIOUS_DB"] = os.path.join(d, "melomundi.sqlite")
            os.environ["PREVIOUS_LOG"] = os.path.join(d, "builds.log")
            write(cdir, "artists/new-player.toml", """
                artist = "mm:test-player"
                name = "Test Player"
                kind = "person"
                [[fact]]
                role = "active"
                place = "mm:test-square"
                date = "1930/1936"
                sources = [{ ref = "test-book", locator = "p. 99" }]
                """)
            db2 = build.main(harvest_dir=d, out=os.path.join(d, "again"), curation_dir=cdir)
            del os.environ["PREVIOUS_DB"], os.environ["PREVIOUS_LOG"]
            with open(os.path.join(d, "again", "changes.md"), encoding="utf-8") as fh:
                changes = fh.read()
            self.assertIn("| fact | 1 | 1 | 0 |", changes)
            self.assertIn("Test Player · active · Test Square · 1930/1936 (accepted)", changes)
            with open(os.path.join(d, "again", "builds.log"), encoding="utf-8") as fh:
                self.assertEqual(len(fh.read().splitlines()), 2)
            ids1 = {i for i in ids1 if i != fact_of(q, "mm:test-player")}
            ids2 = {r[0] for r in db2.execute(
                "SELECT id FROM fact UNION SELECT id FROM connection UNION SELECT id FROM affiliation")}
            self.assertEqual(ids1, ids2 - {fact_of(lambda s, *a: db2.execute(s, a).fetchall(), "mm:test-player")})



def test_a_correction_moves_only_the_fact_that_was_wrong():
    """review_wrong.py (27 Dec 2026): Mel Collins and Camel's other links stay when Phil Collins is put right."""
    import review_wrong as R
    f = {"role": "played_with", "matched_label": "Mel Collins", "names_as_read": ["Mel Collins", "Collins", "Phil Collins"]}
    link = {"mark": {"kind": "link", "type": "played_with"}}
    assert R.misread(link, f) == ["Phil Collins"]
    assert R.misread(link, dict(f, role="has_member")) == []
    assert R.misread(link, dict(f, matched_label="Gil Evans", names_as_read=["Evans", "Gil Evans"])) == ["Evans"]
    assert R.misread({"mark": {"kind": "link", "type": "related"}}, {"role": "family", "names_as_read": ["Heinrich"]}) == ["Heinrich"]
    place = {"mark": {"kind": "fact", "role": "recorded"}}
    assert R.misread(place, {"role": "recorded", "matched_label": "London", "names_as_read": ["London", "Londres"]}) == ["London", "Londres"]

if __name__ == "__main__":
    unittest.main()


def test_article_relations():
    """Cases from the first round of link review (Dec 2026): chains of teaching, self-taught,
    relatives, denials, reversed lists, 'disciple of'."""
    import extract

    def rel(lang, subj, wt):
        rec = extract.analyse(wt, lang)
        return {(r["agent"] or subj, r["kind"], r["target"]) for r in extract.relations(rec, lang, [subj])}

    assert rel("pt", "Benedito Lacerda", "Dentre eles [[Benedito Lacerda]] na flauta e [[Jayme Florence]], o Meira, "
               "(mais tarde professor de músicos como [[Maurício Carrilho|Mauricio Carrilho]], [[Baden Powell]] "
               "e [[Raphael Rabello]]) no violão.") == {
        ("Jayme Florence", "teacher_of", t) for t in ("Maurício Carrilho", "Baden Powell", "Raphael Rabello")}
    assert rel("en", "Raphael Rabello", "He took guitar lessons with [[Jayme Florence|Jaime Florence]], the famous "
               "Meira, who had also taught [[Baden Powell]] in the 1940s.") == {
        ("Raphael Rabello", "student_of", "Jayme Florence"), ("Jayme Florence", "teacher_of", "Baden Powell")}
    assert rel("en", "Béla Bartók", "Bartók studied piano under [[István Thomán]], a former student of "
               "[[Franz Liszt]].") == {("Béla Bartók", "student_of", "István Thomán"),
                                      ("István Thomán", "student_of", "Franz Liszt")}
    assert rel("pt", "Raphael Rabello", "Ele nunca teve aulas com o violonista [[Dino 7 Cordas]].") == set()
    assert rel("en", "Joni Mitchell", "She taught herself guitar from a [[Pete Seeger]] songbook.") == set()
    assert rel("en", "Min Huifen", "Her father Min Jiqian was a student of the erhu master [[Liu Tianhua]].") == set()
    assert rel("en", "Derrick May", "Atkins taught May and [[Kevin Saunderson]] the essence of DJing.") == set()
    assert rel("en", "Dmitri Shostakovich", 'Sollertinsky "taught [him] to understand such masters as '
               '[[Johannes Brahms|Brahms]]".') == set()
    assert rel("en", "Héctor De Rosas", "Among those who studied with him were [[Juan Carlos Cobos]] and "
               "[[Rubén Juárez]].") == {("Héctor De Rosas", "teacher_of", "Juan Carlos Cobos"),
                                        ("Héctor De Rosas", "teacher_of", "Rubén Juárez")}
    assert rel("es", "Orlando Goñi", "Estudió piano con [[Vincenzo Scaramuzza|Vicente Scaramuzza]], también "
               "maestro de [[Osvaldo Pugliese]].") == {("Orlando Goñi", "student_of", "Vincenzo Scaramuzza"),
                                                      ("Vincenzo Scaramuzza", "teacher_of", "Osvaldo Pugliese")}
    assert rel("es", "Olga Pericet", "Se formó en el Conservatorio y estudió con maestros como [[Matilde Coral]] "
               "y [[José Granero]].") == {("Olga Pericet", "student_of", "Matilde Coral"),
                                          ("Olga Pericet", "student_of", "José Granero")}
    assert rel("en", "Bernard Herrmann", "Herrmann, a disciple of [[Richard Wagner|Wagner]], was bound to "
               "lose.") == {("Bernard Herrmann", "disciple", "Richard Wagner")}
    assert rel("es", "George Gershwin", "Se cuenta que intentó ser discípulo de [[Ígor Stravinski]].") == set()


def test_documents_are_kept_and_reused():
    """Full article texts go to the document store; a later harvest downloads only pages whose
    revision changed, and the build reads the text from the store."""
    import docstore
    with tempfile.TemporaryDirectory() as d:
        h = harvest.Harvest(FakeNet(), [])
        h.docs = docstore.DocStore(write_root=os.path.join(d, "first", "docs"))
        FakeNet.fetched = []
        got = h.fetch_docs("pt", ["Pixinguinha"])
        assert got["Pixinguinha"]["text"] == PIXINGUINHA_WIKITEXT
        assert got["Pixinguinha"]["id"] == "wp:pt:13" and got["Pixinguinha"]["version"] == 789
        assert FakeNet.fetched == ["Pixinguinha"]
        # next harvest: same revision, so nothing is downloaded and nothing new is written
        h2 = harvest.Harvest(FakeNet(), [])
        h2.docs = docstore.DocStore(read_roots=[os.path.join(d, "first", "docs")],
                                    write_root=os.path.join(d, "second", "docs"))
        FakeNet.fetched = []
        got = h2.fetch_docs("pt", ["Pixinguinha"])
        assert FakeNet.fetched == [] and h2.docs.written == 0 and h2.docs_reused == 1
        assert got["Pixinguinha"]["text"] == PIXINGUINHA_WIKITEXT
        # every link in the text is resolved, not only those the current rules use
        h2.resolve_links("pt", got.values())
        assert h2.wiki_titles["pt:Teacher Person"] == "Q500" and h2.wiki_titles["pt:Lisboa"] == "Q206"


def test_full_wikidata_items():
    """Whole items are stored once per revision; the build reads every item-valued property from
    them, including ones no harvest query asks for."""
    import docstore
    item = {"id": "Q100", "lastrevid": 55,
            "labels": {"en": {"language": "en", "value": "Pixinguinha"}, "xx": {"language": "xx", "value": "dropped"}},
            "aliases": {"pt": [{"language": "pt", "value": "Pizindin"}]},
            "claims": {
                "P19": [{"rank": "normal", "mainsnak": {"snaktype": "value", "property": "P19",
                         "datavalue": {"type": "wikibase-entityid", "value": {"id": "Q200"}}}}],
                "P101": [{"rank": "normal", "mainsnak": {"snaktype": "value", "property": "P101",
                          "datavalue": {"type": "wikibase-entityid", "value": {"id": "Q9999"}}},
                          "qualifiers": {"P580": [{"snaktype": "value", "property": "P580",
                                                   "datavalue": {"value": {"time": "+1915-00-00T00:00:00Z", "precision": 9}}}]}}],
                "P27": [{"rank": "deprecated", "mainsnak": {"snaktype": "value", "property": "P27",
                         "datavalue": {"type": "wikibase-entityid", "value": {"id": "Q1"}}}}],
                "P569": [{"rank": "normal", "mainsnak": {"snaktype": "value", "property": "P569",
                          "datavalue": {"value": {"time": "+1897-04-23T00:00:00Z", "precision": 11}}}}],
                "P434": [{"rank": "normal", "mainsnak": {"snaktype": "value", "property": "P434",
                          "datavalue": {"value": "mbid-1", "type": "string"}}}]},
            "sitelinks": {"ptwiki": {"site": "ptwiki", "title": "Pixinguinha", "badges": []}}}
    WD_ENTITIES["Q100"] = item
    try:
        with tempfile.TemporaryDirectory() as d:
            h = harvest.Harvest(FakeNet(), [])
            h.docs = docstore.DocStore(write_root=os.path.join(d, "docs"))
            h._add_artist("Q100", "person", 0)
            h.store_entities()
            stored = h.docs.get("wd:Q100")
            assert stored["version"] == 55 and "xx" not in stored["data"]["labels"]
            assert stored["data"]["sitelinks"] == {"ptwiki": "Pixinguinha"}
            h2 = harvest.Harvest(FakeNet(), [])
            h2.docs = docstore.DocStore(read_roots=[os.path.join(d, "docs")], write_root=os.path.join(d, "new", "docs"))
            h2._add_artist("Q100", "person", 0)
            h2.store_entities()
            assert h2.docs.written == 0                       # unchanged: not downloaded again
            build.read_entities(h, d)
            a = h.artists["Q100"]
            assert a["stmts"]["P101"] == [{"v": "Q9999", "start": "1915-00-00T00:00:00Z", "end": None, "pit": None}]
            assert a["stmts"]["P19"][0]["v"] == "Q200" and "P27" not in a["stmts"]
            assert a["dates"]["P569"] == "1897-04-23"
            assert ("Pizindin", "pt", "alias") in a["names"]
            assert "mbid-1" in a["ids"]["musicbrainz"]
    finally:
        WD_ENTITIES.clear()


def test_article_relations_round2():
    """Spot check of 8 Dec 2026: family trees, unlinked people in relative clauses, works by
    someone, 'orientação' of a government, Japanese particles."""
    import extract

    def rel(lang, subj, wt):
        rec = extract.analyse(wt, lang)
        if rec is None:
            return set()
        return {(r["agent"] or subj, r["kind"], r["target"]) for r in extract.relations(rec, lang, [subj])}

    assert rel("en", "Fareed Ayaz", "Their roots can be traced to the family tree of one of the earliest "
               "disciples of [[Amir Khusrau|Amir Khusro]].") == set()
    assert rel("ja", "真山一郎", "その他、[[杉良太郎]]、[[横山やすし]]等も初代門下で修業した。") == set()
    assert rel("pt", "Pixinguinha", "Depois através da orientação do governo de [[Getúlio Vargas]].") == set()
    assert rel("es", "Juan Carlos Cobián", "Allí estudió con Numa Rossotti, que había sido discípulo de "
               "[[Vincent d'Indy]], en París.") == set()
    assert rel("en", "Michael Laucke", "Laucke taught deLucía music by Bach and [[Heitor Villa-Lobos|Villa-Lobos]].") == set()
    assert rel("ja", "黒川真一朗", "その後作曲家の[[水森英夫]]の内弟子になり、改名した。") == {("黒川真一朗", "student_of", "水森英夫")}
    assert rel("es", "Astor Piazzolla", "Un húngaro al que Piazzolla le atribuyó la condición de alumno de "
               "[[Serguéi Rajmáninov]], cuyo nombre era Bela Wilda.") == set()
    assert rel("ja", "美空ひばり", "[[古賀政男]]に師事し、作曲を学んだ。") == {("美空ひばり", "student_of", "古賀政男")}
    assert rel("ja", "北島三郎", "作曲家・[[船村徹]]門下出身で、同門会では名誉相談役を務める。") == {("北島三郎", "student_of", "船村徹")}
    assert rel("ja", "原田悠里", "「二葉組」と称して[[二葉百合子]]門下生で定期的に集まっている。") == {("原田悠里", "student_of", "二葉百合子")}
    assert rel("en", "Ali Akbar Khan", "He taught [[Grateful Dead]] drummers [[Mickey Hart]] and, by extension, "
               "[[Bill Kreutzmann]].") == {("Ali Akbar Khan", "teacher_of", "Mickey Hart")}
    assert rel("en", "Ali Akbar Khan", "He taught [[Grateful Dead]] drummers Mickey Hart and Bill Kreutzmann.") == set()
    assert rel("en", "Bo Diddley", "On March 25, 1972, he played with the [[Grateful Dead]] at the Academy of Music.") == {
        ("Bo Diddley", "played_with", "Grateful Dead")}
    assert rel("en", "Mickey Hart", "In 1967 he joined the [[Grateful Dead]].") == {("Mickey Hart", "member_of", "Grateful Dead")}
    assert rel("en", "Albert King", "On June 6, 1970, King joined [[The Doors|the Doors]] on stage at the Pacific Coliseum.") == set()
    assert rel("en", "Christine Anu", "She sang for the Rainmakers, which included Neil Murray, formerly founder-member of "
               "[[Warumpi Band]].") == set()
    assert rel("pt", "Tom Zé", "Foi descoberto por David Byrne, ex-membro da banda [[Talking Heads]].") == set()
    assert rel("en", "Lorde", "Lorde joined the surviving members of [[Nirvana (band)|Nirvana]] to perform a song.") == set()
    assert rel("pt", "Sérgio Mendes", "Ele foi acompanhado por Aloísio de Oliveira, um produtor do Rio que havia sido "
               "integrante do [[Bando da Lua]].") == set()
    assert rel("en", "Hideo Murata", "He studied rōkyoku under one of [[Kumoemon Tochuken]]'s disciples, Kumo Sakai.") == set()
    assert rel("es", "Horacio Castellanos", "De vuelta al hotel la estudió con [[Rodolfo Biagi]] y [[Domingo Moro]].") == set()
    assert rel("es", "Augusto Berto", "Lo aprendió con [[José Piazza]].") == {("Augusto Berto", "student_of", "José Piazza")}
    assert rel("en", "Fanna-Fi-Allah", "Kash Qalandar, a London-based musician and student of [[Tari Khan|Ustad Tari Khan]], "
               "joined Fanna-Fi-Allah.") == set()
    assert rel("es", "Alfredo Malerba", "Hizo un espectáculo con el maestro de ceremonia [[Juan José Piñeyro]].") == set()
    assert rel("ja", "出光仁美", "審査員をしていた[[水森英夫]]に弟子入りを懇願した。") == set()     # only asked
    assert rel("pt", "Pixinguinha", "Foi integrante dos [[Oito Batutas]].") == {("Pixinguinha", "member_of", "Oito Batutas")}
    assert rel("ja", "森こうこ", "2007年、[[細川たかし]]に見出され師事。") == {("森こうこ", "student_of", "細川たかし")}


def test_curation_harvest_is_incremental():
    """A rebuild after a curation edit that mentions nothing new asks Wikidata nothing: the stored
    curation snapshot is reused."""
    with tempfile.TemporaryDirectory() as d:
        cdir = os.path.join(d, "curation")
        curation_fixture(cdir)
        harvest.OUT = d
        harvest.run(FakeNet(), ["@curation"], curation_dir=cdir)
        first = harvest.load_snapshot(os.path.join(d, "harvest_curation.json.gz"))

        class CountingNet(FakeNet):
            queries = []

            def sparql(self, q):
                CountingNet.queries.append(q)
                return super().sparql(q)
        out2 = os.path.join(d, "second")
        os.makedirs(out2)
        harvest.OUT = out2
        os.environ["PREVIOUS_HARVEST"] = d
        try:
            harvest.run(CountingNet(), ["@curation"], curation_dir=cdir)
        finally:
            del os.environ["PREVIOUS_HARVEST"]
            harvest.OUT = d
        second = harvest.load_snapshot(os.path.join(out2, "harvest_curation.json.gz"))
        assert CountingNet.queries == []
        assert set(second.artists) == set(first.artists) and set(second.places) == set(first.places)


def test_near_places():
    """"Afissos, a fishing village near Volos": the linked place is only a reference point."""
    import extract
    r = extract.analyse("In 1935 they moved to Afissos, a fishing village near [[Volos]].", "en")
    assert [{k: v for k, v in l.items() if k not in ("pos", "end", "ppos")} for l in r["links"]] == [
        {"title": "Volos", "kind": "lived", "near": True, "near_of": "Afissos"}]
    r = extract.analyse("The family moved to [[Leith]], a port on the outskirts of [[Edinburgh]].", "en")
    assert [l.get("near") for l in r["links"]] == [None, True]
    r = extract.analyse("He moved to Battersea Rise, near [[Clapham Junction]].", "en")
    assert r["links"][0]["near_of"] == "Battersea Rise"
    r = extract.analyse("Nasceu no distrito de São José, perto de [[Campinas]].", "pt")
    assert r["links"][0]["near_of"] == "São José"


def test_place_in_place_from_text():
    """'X em/in/de Y' is a statement about X's location, not a second place for the artist."""
    import build as B
    gap = B.Build.CONTAINER_GAP if hasattr(B, "Build") else None
    cls = [c for c in vars(B).values() if isinstance(c, type) and hasattr(c, "CONTAINER_GAP")][0]
    for g in [", em ", " de ", " in the ", " en ", ", in "]:
        assert cls.CONTAINER_GAP.fullmatch(g), g
    for g in [", ", " and ", ", where she met "]:
        assert not cls.CONTAINER_GAP.fullmatch(g), g


def test_street_addresses():
    """Streets named in article text are placed on OpenStreetMap's present-day street of that name (or a
    former name) inside the place the sentence names; one not found there is left as written."""
    import extract

    class OsmNet(FakeNet):
        def osm_search(self, **p):
            if p["q"] in ("Bunnerong Road",):
                return [{"category": "highway", "type": "residential", "osm_type": "way", "osm_id": 11,
                         "lat": "-33.95", "lon": "151.24", "namedetails": {"name": "Bunnerong Road"}}]
            if p["q"] in ("Rua Ceará", "ceara"):
                return [{"category": "highway", "type": "residential", "osm_type": "way", "osm_id": 22,
                         "lat": "-22.91", "lon": "-43.24", "namedetails": {"name": "Rua Nova", "old_name": "Rua Ceará"}}]
            return []

        def sparql(self, q):
            if "P625" in q:
                u = lambda q: {"type": "uri", "value": "http://www.wikidata.org/entity/" + q}
                lit = lambda v: {"type": "literal", "value": v}
                return [{"i": u("Q1"), "c": lit("Point(151.24 -33.95)")}, {"i": u("Q2"), "c": lit("Point(-43.24 -22.91)")},
                        {"i": u("Q3"), "c": lit("Point(-58.38 -34.6)")}]
            return []
    h = harvest.Harvest(OsmNet(), [])
    h.wiki_titles.update({"en:Maroubra": "Q1", "pt:Tijuca": "Q2", "en:Buenos Aires": "Q3"})
    for q, lang, t in [("Q7", "en", "The Gibb family lived at 171 Bunnerong Road, [[Maroubra]], in Sydney."),
                       ("Q8", "pt", "Morou na Rua Ceará, na [[Tijuca]]."),
                       ("Q9", "en", "They lived at 280 Talcahuano Street in [[Buenos Aires]].")]:
        h._sentences[(q, lang)] = [extract.analyse(t, lang)]
    h.place_addresses()
    pick = lambda k: harvest.choose_street(k.split("|")[1], h.address_matches[k])
    assert pick("en|Bunnerong Road|Q1")["osm"] == "way/11"
    assert pick("pt|Rua Ceará|Q2")["matched_on"] == "old_name"          # renamed since
    assert pick("en|Talcahuano Street|Q3") is None                        # not guessed
    # an exact name beats a bare-name match, and a closer one beats a farther one
    entry = {"y": [-22.898, -43.18], "results": [
        {"category": "highway", "osm_type": "way", "osm_id": 1, "lat": "-22.97", "lon": "-43.33", "namedetails": {"name": "acre"}},
        {"category": "highway", "osm_type": "way", "osm_id": 2, "lat": "-22.95", "lon": "-43.30", "namedetails": {"name": "Avenida Acre"}},
        {"category": "highway", "osm_type": "way", "osm_id": 3, "lat": "-22.899", "lon": "-43.181", "namedetails": {"name": "Rua do Acre"}}]}
    assert harvest.choose_street("Rua do Acre", entry)["osm"] == "way/3"


def test_place_statements_about_the_subject():
    import extract
    r = extract.analyse("Nació en el barrio de Abasto y tenía 4 años cuando la familia se muda al de [[La Paternal]].", "es")
    assert not r or all(l["kind"] != "born" for l in r["links"])
    r = extract.analyse("Moon grew up in [[Wembley]], and had been drumming since 1961.", "en")
    assert not extract.about_subject(r["text"], r["links"][0]["ppos"], "en", ["The Who"], "lived")
    r = extract.analyse("(Dark nasceu em [[Abolição]], e Paulete é de Padre Miguel)", "pt")
    assert not extract.about_subject(r["text"], r["links"][0]["ppos"], "pt", ["Marcelo D2"], "born")
    r = extract.analyse("His family moved to [[Rio de Janeiro]] when he was three.", "en")
    assert extract.about_subject(r["text"], r["links"][0]["ppos"], "en", ["Pixinguinha"], "lived")
    r = extract.analyse("Pixinguinha nasceu em [[Rio de Janeiro]].", "pt")
    assert extract.about_subject(r["text"], r["links"][0]["ppos"], "pt", ["Pixinguinha"], "born")


def test_place_subject_runs():
    import extract
    ok = lambda t, lang, names, kind="lived": extract.about_subject(
        extract.analyse(t, lang)["text"], extract.analyse(t, lang)["links"][0]["ppos"], lang, names, kind)
    assert ok("For this reason, Chiquinha and João Batista moved to [[Lisbon]].", "en", ["Chiquinha Gonzaga"])
    assert ok("Nessa época, Mário Sergio morou em [[Ramos (Rio de Janeiro)|Ramos]].", "pt", ["Mário Sérgio"])
    assert ok("Born in Beinan, A-Mei moved to [[Taipei]] at age 20.", "en", ["A-Mei"])
    assert ok("Pronto se trasladó a [[Madrid]].", "es", ["Maruja Garrido"])
    assert ok("Filho de baianos, Erasmo nasceu no bairro da [[Tijuca]].", "pt", ["Erasmo Carlos"], "born")
    assert ok("Era hijo de inmigrantes italianos y nació en el barrio del [[Abasto]].", "es", ["Héctor Lagna Fietta"], "born")
    assert not ok("Novoselic y Cobain se mudaron a [[Tacoma]].", "es", ["Nirvana"])
    r = extract.analyse("Carpendale was born in [[Hanover]] and grew up in [[Siegen]].", "en")
    assert extract.about_subject(r["text"], r["links"][1]["ppos"], "en", ["Annemarie Carpendale"], "lived")
    # a relative with the same surname ("Hendrix and Moore" were Jimi's father and stepmother) is not caught
    assert ok("Hendrix and Moore relocated to [[Vancouver]].", "en", ["Jimi Hendrix"])


def test_house_number_after_street():
    import extract
    r = extract.analyse("Aníbal Troilo nació en la calle Cabrera 2937, entre Anchorena y Laprida (en pleno barrio del [[Abasto]]).", "es")
    a = r["addresses"][0]
    assert (a["street"], a["number"]) == ("calle Cabrera", "2937")


def test_round5_places():
    import extract
    r = extract.analyse("Nacido en la esquina de Rosario en [[Caracas]], en las inmediaciones del [[Nuevo Circo de Caracas]].", "es")
    assert [(l["title"], l["kind"], bool(l.get("near"))) for l in r["links"]] == [
        ("Caracas", "born", False), ("Nuevo Circo de Caracas", "born", True)]
    r = extract.analyse("Poderia ter deixado o rapper em [[Madureira]], onde morava o casal, mas dona Paulete preferiu "
                        "dar à luz num hospital em [[São Cristóvão (Rio de Janeiro)|São Cristovão]].", "pt")
    assert [(l["title"], l["kind"]) for l in r["links"]][-1] == ("São Cristóvão (Rio de Janeiro)", "born")


def test_genre_origins_from_article():
    import extract
    t = """{{Infobox music genre
| name = Afrobeat
| stylistic_origins = [[Highlife]], [[jazz]]
| cultural_origins = Late 1960s, [[Lagos]], [[Nigeria]] and [[Accra]], [[Ghana]]
}}
'''Afrobeat''' is a genre that originated in [[Nigeria]] in the 1960s. It uses [[conga]]s.
== Instruments ==
The drums originated in [[Cuba]].
== History ==
=== Beginnings ===
The style emerged in [[Lagos]] around 1968, when [[Fela Kuti]] returned.
"""
    got = [(s["where"], [l["title"] for l in s["links"]], s["date"]) for s in extract.genre_origins(t, "en")]
    assert got == [("infobox", ["Lagos", "Nigeria", "Accra", "Ghana"], "196X"),
                   ("text", ["Nigeria"], "196X")]                      # the lead only
    s = extract.genre_origins("{{Infobox music genre\n| cultural_origins = Années 1920, [[Ghana]] ; années 1970, "
                              "[[Nigeria]]\n}}\nThe word comes from [[Latin]]. It is said to have originated, "
                              "according to some sources that were written much later, in [[Spain]].", "fr")
    assert [(l["title"], l["date"]) for l in s[0]["links"]] == [("Ghana", "192X"), ("Nigeria", "197X")]
    assert len(s) == 1                    # etymology, and a place far from the phrase, are not origins
    s = extract.genre_origins("O '''choro''' surgiu no [[Rio de Janeiro]] em meados do século XIX.", "pt")
    assert [([l["title"] for l in x["links"]], x["date"]) for x in s] == [(["Rio de Janeiro"], "18XX")]
    assert extract.origin_date("década de 1870") == "187X"


def test_preferred_place_of_birth():
    import entities
    e = {"format": entities.FORMAT, "labels": {}, "aliases": {},
         "claims": {"P19": [["Q1345", "p", {}, []], ["Q5092", "", {}, []]],
                    "P106": [["Q1", "p", {}, []], ["Q2", "", {}, []]]}}
    st = entities.statements(e)
    assert [x["v"] for x in st["P19"]] == ["Q1345"]          # Baltimore is ranked below Philadelphia
    assert [x["v"] for x in st["P106"]] == ["Q1", "Q2"]      # occupations are all kept


def test_place_coordinates_from_wikipedia():
    import harvest as hv

    class Net:
        def wiki(self, lang, **p):
            assert lang == "pt" and p["prop"] == "coordinates"
            return {"query": {"normalized": [{"from": "Jurunas_x", "to": "Jurunas"}],
                              "pages": [{"title": "Jurunas", "coordinates": [{"lat": -1.47, "lon": -48.49, "globe": "earth"}]},
                                        {"title": "Itacibá"}]}}
    h = hv.Harvest(Net(), [])
    h.places = {"Q1": {"lat": None}, "Q2": {"lat": None}, "Q3": {"lat": 5.0, "lon": 5.0}}
    u = lambda v: {"type": "uri", "value": v}
    lit = lambda v: {"type": "literal", "value": v}
    rows = [{"o": u("http://www.wikidata.org/entity/Q1"), "t": lit("Jurunas_x"), "w": u("https://pt.wikipedia.org/")},
            {"o": u("http://www.wikidata.org/entity/Q2"), "t": lit("Itacibá"), "w": u("https://pt.wikipedia.org/")}]
    h._run = lambda query, f: [f(r) for r in rows]
    h.place_coordinates()
    assert (h.places["Q1"]["lat"], h.places["Q1"]["coord_source"]) == (-1.47, "https://pt.wikipedia.org/wiki/Jurunas")
    assert h.places["Q2"]["lat"] is None and h.places["Q2"]["coord_checked"]
    h.place_coordinates()                                   # nothing left to ask


def test_near_the_city_of():
    import extract
    a = extract.analyse("Riley B. King was born on a plantation in [[Berclair, Mississippi|Berclair]] in "
                        "[[Leflore County, Mississippi|Leflore County]] near the city of [[Itta Bena, Mississippi|Itta Bena]].", "en")
    assert [(l["title"], bool(l.get("near"))) for l in a["links"]] == [
        ("Berclair, Mississippi", False), ("Leflore County, Mississippi", False), ("Itta Bena, Mississippi", True)]


def test_infobox_places():
    import extract
    t = ("{{Infobox musical artist\n| name = Bix\n| birth_place = [[Davenport, Iowa]], U.S.\n"
         "| death_place = [[Sunnyside, Queens|Sunnyside]], [[Queens]], [[New York City]]\n}}\nBix was a cornetist.")
    got = extract.infobox_places(t)
    assert got["born"]["titles"] == ["Davenport, Iowa"]
    assert got["died"]["titles"] == ["Sunnyside, Queens", "Queens", "New York City"]
    pt = extract.infobox_places("{{Info/Música/artista\n| nascimento_local = [[Tijuca]], [[Rio de Janeiro]]\n}}")
    assert pt["born"]["titles"] == ["Tijuca", "Rio de Janeiro"]


CC_INDEX = '''<ul class="listing"><li><a href="/cards/view/964" class="transition">Pixinguinha<ul>
<li>Rio de Janeiro</li><li>∙ RJ</li><li>∙</li></ul></a></li>
<li><a href="/cards/view/42" class="transition">P. Bailão<ul><li></li><li></li></ul></a></li></ul>
<a href="/Cards/index/page:2?letra=P">2</a><a href="/Cards/index/page:7?letra=P">7</a>'''
CC_CARD = '''<h2 class="font-special-bold">Fulano de Tal  </h2>
<h5>Tal, Fulano de  </h5>
<ul class="list_activities"><li>Compositor</li><li>∙ Flautista</li></ul>
<div class="content_txt"><p>Nascido no subúrbio de Piedade, Fulano estudou flauta. Tocou em bailes.</p></div>
<h3>Data detalhada de nascimento</h3> <span>23.04.1897</span>
<h3>Data detalhada de falecimento</h3> <span>00.00.1973</span>
<h3>Natural</h3> <span>Rio de Janeiro - RJ</span>'''


def test_casadochoro_parsing():
    import casadochoro as cc
    assert cc.parse_index(CC_INDEX) == [{"id": 964, "name": "Pixinguinha", "natural": "Rio de Janeiro - RJ"},
                                        {"id": 42, "name": "P. Bailão", "natural": None}]
    assert cc.last_page(CC_INDEX, "P") == 7
    c = cc.parse_card(CC_CARD)
    assert (c["name"], c["full_name"], c["roles"], c["born"], c["died"], c["natural"]) == (
        "Fulano de Tal", "Tal, Fulano de", ["Compositor", "Flautista"], "1897-04-23", "1973", "Rio de Janeiro - RJ")
    assert c["born_sentence"].startswith("Nascido no subúrbio de Piedade")
    assert "Tocou em bailes" not in json.dumps(c)          # the biography is not kept
    assert cc.split_natural("Itaocara - RJ") == ("Itaocara", "RJ")


def test_place_osm_coordinates():
    import harvest as hv
    asked = []

    class Net:
        def osm_search(self, **p):
            asked.append(p["q"])
            if p["q"] == "Jurunas, Belém":
                return [{"type": "river", "lat": "0", "lon": "0", "osm_type": "way", "osm_id": 1},
                        {"type": "suburb", "lat": "-1.47", "lon": "-48.49", "osm_type": "relation", "osm_id": 7}]
            return []
    h = hv.Harvest(Net(), [])
    h.places = {"Q1": {"label": "Jurunas", "lat": None, "classes": {"neighborhood of Brazil"}, "parents": {"Q155"}},
                "Q2": {"label": "Itacibá", "lat": None, "classes": {"neighborhood"}, "parents": {"Q155"}},
                "Q155": {"label": "Brazil", "lat": -14.0, "lon": -53.0, "classes": {"country"}, "parents": set()}}
    u = lambda v: {"type": "uri", "value": v}
    lit = lambda v: {"type": "literal", "value": v}
    h._run = lambda query, f: [f(r) for r in [{"o": u("http://www.wikidata.org/entity/Q1"), "d": lit("bairro de Belém, Pará")}]]
    h.place_osm_coordinates()
    assert (h.places["Q1"]["lat"], h.places["Q1"]["coord_source"]) == (-1.47, "https://www.openstreetmap.org/relation/7")
    assert asked == ["Jurunas, Belém"]           # Itacibá: no city known, not searched blind
    assert h.places["Q2"]["lat"] is None


def test_casadochoro_placeholders():
    import casadochoro as cc
    assert cc.edtf_of("01.01.1908") == "1908" and cc.edtf_of("31.12.1999") == "1999"
    assert cc.split_natural("Compositor estrangeiro") == (None, None)
    assert cc.split_natural("Local não identificado") == (None, None) and cc.split_natural("-") == (None, None)


def test_infobox_dates():
    import extract
    t = "{{Info/Música/artista\n| nascimento_data = {{dni|23|4|1897}}\n| morte_data = [[17 de fevereiro]] de [[1973]] (75 anos)\n}}\nX"
    assert extract.infobox_dates(t) == {"born": "1897-04-23", "died": "1973-02-17"}


def test_divisions_named_after_their_seat():
    import harvest
    places = {
        "Q1": {"classes": {"city"}, "parents": set()},
        "Q2": {"classes": {"local government area of Nigeria"}, "parents": set()},   # Mushin
        "Q3": {"classes": {"kecamatan"}, "parents": {"Q1"}},                         # a district of a city
        "Q4": {"classes": {"district of Japan"}, "parents": set()},                  # a gun: a region
    }
    harvest.classify_places(places)
    assert places["Q2"]["precision"] == "locality"
    assert places["Q3"]["precision"] == "neighbourhood"
    assert places["Q4"]["precision"] == "region"


def test_careers_from_article_text():
    text = """Intro.
== Köthen (1717–1723) ==
In 1717, [[Johann Sebastian Bach|Bach]] was hired by [[Leopold, Prince of Anhalt-Köthen]] as director in [[Köthen]].
== Arnstadt and Mühlhausen (1703–1708) ==
In 1703, he worked as a musician for churches in [[Arnstadt]] and [[Mühlhausen]].
His brother [[Johann Jacob Bach]] (1682–1722) moved to [[Stockholm]].
He declined an offer to work in [[Halle]].
The ballet Pulcinella was written with Bach; it premiered in [[Paris]] in May 1720.
== References ==
Bach lived in [[Berlin]] in 1740.
"""
    got = {(c["kind"], c["title"], c["date"]) for c in extract.careers(text, "Johann Sebastian Bach")}
    assert ("active", "Köthen", "1717/1723") in got
    assert ("active", "Arnstadt", "1703") in got
    assert not any(t == "Mühlhausen" and d for _, t, d in got)      # the year may be Arnstadt's only
    assert not any(t in ("Stockholm", "Halle", "Berlin") for _, t, _ in got)
    assert not any(t == "Arnstadt" and d == "1703/1708" for _, t, d in got)



def test_language_model_readings():
    """Readings from llm_read.py: two readings that agree win; a third settles a split; with no
    majority the weaker link is kept as uncertain; a reading becomes a link the right way round."""
    import readings
    import llm_read
    assert llm_read.settle("collaborated", "collaborated", None) == ("collaborated", "agreed")
    assert llm_read.settle("collaborated", "played_with", "played_with") == ("played_with", "tiebreak")
    assert llm_read.settle("collaborated", "played_with", "none") == ("played_with", "uncertain")
    assert llm_read.settle("student_of", "none", "influenced_by")[1] == "uncertain"
    assert llm_read.settle("none", "none", None) == ("none", "agreed")
    r = {"a": "wd:Q1", "b": "wd:Q2", "relation": "student_of", "status": "settled"}
    assert readings.as_link(r) == ("taught", "wd:Q2", "wd:Q1", None)
    assert readings.as_link({**r, "relation": "performed_work_by"}) == ("performed_work", "wd:Q1", "wd:Q2", None)
    assert readings.as_link({**r, "relation": "played_with", "status": "uncertain"})[3] == "disputed"
    assert readings.as_link({**r, "relation": "none"}) is None
    assert readings.candidate_id("wd:Q1", "wd:Q2", "x") == readings.candidate_id("wd:Q2", "wd:Q1", "x")


def test_same_name_is_the_same_person():
    """A name nothing was found for is the person the same article already ties to the musician under
    that name (duplicates found 26 Dec 2026), but never a guess between namesakes."""
    import core_identify as I
    person = lambda label, kin=(): {"label": label, "labels": {"en": label}, "p31": ["Q5"], "p106": [], "kin": list(kin)}
    cache = {"items": {"Q1": person("Bilal"), "Q2": person("J Dilla"), "Q3": person("Ángel Parra"),
                       "Q4": person("Ángel Parra"), "Q5": person("MC Stan"), "Q6": person("João Gilberto"),
                       "Q7": person("Debby Boone"), "Q8": person("Rosemary Clooney", ["Q7"]),
                       "Q9": dict(person("Duran Duran"), p31=["Q215380"]), "Q10": person("Aníbal Troilo")}}
    subj = {"Q1": "Bilal", "Q8": "Rosemary Clooney", "Q10": "Aníbal Troilo"}

    def fact(s, name, qid=None, how=None, role="collaborated"):
        return {"_s": s, "subject": subj.get(s, s), "kind": "person", "role": role, "name": name, "qid": qid,
                "how": how or ("link" if qid else "unidentified")}

    def match(*facts):
        I.same_name(list(facts), cache)
        return facts[-1]["qid"], facts[-1]["how"]

    # linked in one sentence, only named in another; accents and capitals don't matter
    assert match(fact("Q1", "J Dilla", "Q2"), fact("Q1", "j dilla")) == ("Q2", "same name")
    # another musician's article says nothing about this one
    assert match(fact("Q8", "J Dilla", "Q2"), fact("Q1", "J Dilla")) == (None, "unidentified")
    # the other way round: Troilo's own article links Bilal, whose article only names Troilo
    assert match(fact("Q10", "Bilal", "Q1"), fact("Q1", "Aníbal Troilo")) == ("Q10", "same name")
    # father and son of one name: not guessed
    assert match(fact("Q1", "Ángel Parra", "Q3"), fact("Q1", "Ángel Parra", "Q4"), fact("Q1", "Ángel Parra"))[0] is None
    # a search result is known only by its full name; a linked one also by the name as read
    assert match(fact("Q1", "Stan", "Q5", "searched"), fact("Q1", "Stan"))[0] is None
    assert match(fact("Q1", "Gilberto", "Q6"), fact("Q1", "Gilberto"))[0] == "Q6"
    # a link that leads elsewhere (a drummer to his band) names nobody
    assert match(fact("Q1", "Chris Vatalaro", "Q9"), fact("Q1", "Chris Vatalaro"))[0] is None
    # relatives share names: only one that Wikidata records
    assert match(fact("Q1", "João Gilberto", "Q6"), fact("Q1", "João Gilberto", role="family"))[0] is None
    assert match(fact("Q8", "Debby Boone", "Q7"), fact("Q8", "Debby Boone", role="family"))[0] == "Q7"
    # a match the review judged wrong for one role does not come back for another
    fs = [fact("Q1", "J Dilla", "Q2"), fact("Q1", "J Dilla", role="played_with")]
    I.same_name(fs, cache, {("Q1", "collaborated", "Q2")})
    assert fs[1]["qid"] is None
    assert all(len(x) == 3 and x[2].startswith("Q") for x in I.judged_wrong())
    # a name kept by hand as a person without an item stays one
    assert match(fact("Q1", "J Dilla", "Q2"), dict(fact("Q1", "J Dilla"), by_name=True))[0] is None


def test_writers_only_set_to_music_are_left_out():
    """Noah, 26 Dec 2026: a poet with no work with musicians in his lifetime is not in the database. One
    collaboration in any article keeps the writer and every link; a lyricist or composer always stays."""
    import core_identify as I
    item = lambda *occ: {"p31": ["Q5"], "p106": list(occ), "p279": []}
    cache = {"items": {"Q1": item("Q49757"), "Q2": item("Q49757"), "Q3": item("Q822146"), "Q4": item("Q49757"),
                       "Q49757": {"p279": []}, "Q822146": {"p279": []}}}

    def left(*links, out={}):
        fs = [{"_s": s, "kind": "person", "role": r, "qid": q, "name": n} for s, r, q, n in links]
        fetch, I.items = I.items, lambda cache, qids: None        # everything needed is in the cache above
        try:
            I.text_only_writers(fs, cache, out)
        finally:
            I.items = fetch
        return [f["name"] for f in fs if "drop" not in f]

    assert left(("Q8", "set_text_by", "Q1", "Rilke"), ("Q9", "performed_work_by", "Q1", "Rilke")) == []
    assert left(("Q8", "set_text_by", "Q2", "Shawqi"), ("Q9", "collaborated", "Q2", "Shawqi")) == ["Shawqi"] * 2
    assert left(("Q8", "set_text_by", "Q3", "a lyricist")) == ["a lyricist"]
    assert left(("Q8", "set_text_by", "Q4", "Tasso"), out={"worked": {"Q4"}}) == ["Tasso"]
    assert left(("Q8", "set_text_by", None, "Tibbs"), ("Q8", "performed_work_by", None, "A Composer")) == ["A Composer"]
    # only sung, never "set": a poet goes too (Noah, 2 Jan 2027: all poets out), another writer doesn't
    assert left(("Q8", "performed_work_by", "Q1", "Mir Taqi Mir")) == []
    assert left(("Q8", "performed_work_by", "Q5", "unknown to Wikidata")) == ["unknown to Wikidata"]
    d = I.left_out()
    assert "Q168962" in d["worked"] and not d["worked"] & set(d["people"])


def test_people_who_are_not_musicians_are_left_out():
    """curation/not_musicians.json (26 Dec 2026): Meryl Streep is neither read nor linked; Borges stays as a
    link from Piazzolla, without his own article; a list entry never touches a namesake with another item."""
    import core_identify as I
    out = {"people": {"Q873": {"label": "Meryl Streep", "why": "actor"}},
           "article_only": {"Q909": {"label": "Borges", "why": "writer"}}, "names": {"kofi annan"}}

    def kept(s, qid, name, kind="person"):
        f = {"_s": s, "kind": kind, "qid": qid, "name": name}
        I.leave_out([f], out)
        return "drop" not in f

    assert not kept("Q873", "Q5", "Summit", "place")          # her own article
    assert not kept("Q18", "Q873", "Meryl Streep")            # The Chieftains' link to her
    assert kept("Q18", "Q1", "Van Morrison")
    assert not kept("Q909", "Q5", "Geneva", "place")          # Borges's own article
    assert kept("Q2", "Q909", "Jorge Luis Borges")            # Piazzolla's link to him
    assert not kept("Q3", None, "Kofi Annan")                 # a name with no item
    assert kept("Q3", "Q4", "Kofi Annan")                     # a namesake with an item of his own

    d = I.left_out()                                          # the real list
    assert "Q873" in d["people"] and "Q909" in d["article_only"]
    assert not set(d["people"]) & set(d["article_only"])
    assert all(v["label"] and v["why"] for k in ("people", "article_only") for v in d[k].values())
    assert I.not_musician({"items": {}}, "Q873") == "left out by hand: actor"     # so she is never queued again


def test_borrowed_coordinates():
    """London shares its coordinates with the old United Kingdom, which lists itself as its country: that must not
    cost London its own, nor move it to Wessex. A school still takes its town's."""
    import core_identify as I
    def it(coord, up=(), p31=()):
        return {"label": "x", "coord": coord, "up": list(up), "p31": list(p31), "life": [None, None]}
    london, wessex, uk = [51.50722, -0.1275], [51.2, -2], [51.50722, -0.1275]
    wikidata = {"Q84": it(london, ["Q105313", "Q174193"]), "Q142": it([47, 2], ["Q142"]), "Q1": it(None, ["Q105313", "Q84"]),
                "Q2": it(None, ["Q105313"])}
    asked = []

    def fake(cache, qids):
        for q in qids:
            if q not in cache["items"]:
                asked.append(q)
                cache["items"][q] = dict(wikidata[q])

    def world(london_now):
        return {"items": {"Q84": it(london_now, ["Q105313", "Q174193"]),
                          "Q105313": it(wessex, p31=["Q3024240"]), "Q174193": it(uk, ["Q174193"], ["Q3024240"]),
                          "Q1": it(None, ["Q105313", "Q84"]), "Q2": it(None, ["Q105313"]),
                          "Q142": it(None, ["Q142"])}}      # France, its own country, had lost its coordinates
    real, I.items = I.items, fake
    try:
        for now in (london, wessex):              # right in the lookups, and as it was on the site
            c = world(now)
            fs = [{"kind": "place", "wd_fix": q} for q in ("Q84", "Q142", "Q1", "Q2")]
            I.town_coordinates(c, fs)
            assert c["items"]["Q84"]["coord"] == london
            assert c["items"]["Q142"]["coord"] == [47, 2]
            assert c["items"]["Q1"]["coord"] == london and c["items"]["Q1"]["borrowed"] == "Q84"
            assert c["items"]["Q2"]["coord"] is None      # a former kingdom's middle is no place at all
            n = len(asked)
            I.town_coordinates(c, fs)
            assert len(asked) == n                        # asked once, not at every build
    finally:
        I.items = real


def test_misplaced_places_stop_the_build():
    import sqlite3
    import build_v2 as B
    db = sqlite3.connect(":memory:")
    db.executescript("CREATE TABLE place (id, name, lat, lon); CREATE TABLE fact (place_id);"
                     "INSERT INTO place VALUES ('wd:Q84','London',51.2,-2.0), ('wd:Q90','Paris',48.857,2.352),"
                     "('wd:Q9','Unknown',1,1); INSERT INTO fact VALUES ('wd:Q84');")
    known = {"Q84": [51.50722, -0.1275], "Q90": [48.85667, 2.35222]}
    assert [(p, n) for _, p, _, n in B.misplaced(db, known)] == [("wd:Q84", 1)]


def test_no_musician_facts_on_whole_continents():
    import build_v2 as B
    assert {"Q46", "Q15", "Q48", "Q49", "Q18"} <= B.CONTINENTS
    assert not {"Q408", "Q51", "Q21195"} & B.CONTINENTS   # Australia the country, Antarctica, Scandinavia


def test_vague_regions_give_way_to_precise_places():
    import build_v2 as B
    with tempfile.TemporaryDirectory() as t:
        d = B.DB(os.path.join(t, "x.sqlite"))
        d.db.execute("PRAGMA foreign_keys = OFF")
        for fid, who, role, place, status, origin in [
                ("a", "wd:Q1", "performed", "wd:Q21195", "accepted", "harvest"),    # Scandinavia, and Oslo
                ("b", "wd:Q1", "performed", "wd:Q585", "accepted", "harvest"),
                ("c", "wd:Q1", "lived", "wd:Q21195", "accepted", "harvest"),        # another role: all there is
                ("d", "wd:Q2", "performed", "wd:Q21195", "accepted", "harvest"),    # two regions, nothing finer
                ("e", "wd:Q2", "performed", "wd:Q12585", "accepted", "harvest"),
                ("f", "wd:Q3", "performed", "wd:Q21195", "accepted", "harvest"),    # the finer one is rejected
                ("g", "wd:Q3", "performed", "wd:Q585", "rejected", "harvest"),
                ("h", "wd:Q4", "performed", "wd:Q21195", "accepted", "curated"),    # confirmed by hand
                ("i", "wd:Q4", "performed", "wd:Q585", "accepted", "harvest"),
                ("j", "wd:Q5", "performed", "wd:Q21195", "accepted", "harvest"),    # London is not in Scandinavia
                ("k", "wd:Q5", "performed", "wd:Q84", "accepted", "harvest")]:
            d.x("INSERT INTO fact (id, subject_kind, subject_id, role, place_id, status, origin) VALUES (?,'artist',?,?,?,?,?)",
                fid, who, role, place, status, origin)
        assert B.vague(d, {"Q585": {"Q20"}, "Q84": {"Q145"}}) == 1
        assert {i for i, in d.x("SELECT id FROM fact")} == set("bcdefghijk")
        d.db.close()


def test_flag_checks_after_a_build():
    """db_sweep.py flags (26 Dec 2026): what the rules flag among the facts no check has seen."""
    import auto_check as A
    import core_identify as I
    import db_sweep as D
    keep = I.items, I.musical_occupations
    I.items, I.musical_occupations = (lambda cache, qids: None), (lambda cache, occs, roots=None: {"Q639669"})
    human = lambda occ: {"p31": ["Q5"], "p106": [occ]}
    cache = {"items": {"Q1": dict(human("Q639669"), life=[1940, 1990]), "Q30": {"p31": ["Q6256"]},
                       "Q51": human("Q33999"), "Q52": human("Q639669")}}

    def place(qid, name, coord, role="performed", dates=(), how="link"):
        return {"kind": "place", "role": role, "qid": qid, "label": name, "names": [name], "how": how, "coord": coord,
                "dates": list(dates), "sources": [{"lang": "en", "sentence": "…"}]}

    def person(qid, name, how="searched"):
        return dict(place(qid, name, None, "played_with", how=how), kind="person")

    a = [place("Q10", "Paris", [48.9, 2.4]), place("Q11", "Lyon", [45.8, 4.8]), place("Q12", "Lille", [50.6, 3.1]),
         place("Q13", "Lima", [-12.0, -77.0]), place("Q30", "United States", [39.8, -98.6]),
         place("Q10", "Paris", [48.9, 2.4], "recorded", ["1999"]),
         person("Q51", "An Actor"), person("Q52", "Борис"), person("Q53", "Анна"),
         dict(person("Q55", "Анна", "correction"), role="collaborated")]   # put right by hand: no namesake flag
    b = [person("Q54", "Анна"), dict(person("Q54", "Анна"), role="collaborated")]
    ident = {"Q1": {"subject": "S", "facts": a}, "Q2": {"subject": "T", "facts": b}}
    try:
        cases, flags = D.unchecked(ident, cache, set())
        why = {(cases[i]["role"], cases[i]["target"]): v.split(":")[0] for i, v in flags.items()}
        assert why == {("performed", "Lima"): "far",                  # but not the United States, a country
                       ("recorded", "Paris"): "date",                 # nine years after the musician's death
                       ("played_with", "An Actor"): "musician",
                       ("played_with", "Анна"): "namesake"}           # but not Борис: another Cyrillic name
        lima = next(i for i in flags if cases[i]["target"] == "Lima")
        assert lima not in D.unchecked(ident, cache, {lima})[1]       # checked facts are not flagged again
        text = D.flag_report(cases, flags, before=set(flags) - {lima})
        assert "4 of them flagged, 1 new since the last build" in text
        assert text.index("**S** — performed — Lima") < text.index("## Flagged earlier")
    finally:
        I.items, I.musical_occupations = keep


def test_put_right_gives_the_reviewed_place_for_that_role_only(tmp_path, monkeypatch):
    """A birthplace found by the review stands though Wikidata names only the city (27 Dec 2026)."""
    import core_identify as I
    d = tmp_path / "curation" / "core_claude"
    d.mkdir(parents=True)
    (d / "reviews.json").write_text(json.dumps({
        "Q1|fact|born|wd:Q2|": {"verdict": "wrong_match", "right_item": "Q3"},
        "Q1|fact|performed|wd:Q2|": {"verdict": "wrong_reading", "right_item": None},
        "Q1|link|played_with|wd:Q5": {"verdict": "wrong_match", "right_item": "Q6"}}))
    monkeypatch.setattr(I.C, "ROOT", str(tmp_path))
    assert I.put_right() == {("Q1", "born", "Q3")}


def test_musicians_picked_by_hand_are_read(monkeypatch):
    """A queue entry marked seed is read whatever Wikidata calls them; the by-hand list still comes first."""
    import core_identify as I
    monkeypatch.setattr(I, "hand_picked", lambda: {"Q526989", "Q873"})          # Mei Lanfang, Peking opera
    assert I.not_musician({"items": {}}, "Q526989") is None
    assert I.not_musician({"items": {}}, "Q873") == "left out by hand: actor"


def test_the_infobox_fills_only_gaps(monkeypatch):
    """Skepta's London is only in the infobox; a birthplace from the text is never replaced (28 Dec 2026)."""
    import core_claude as K
    import core_identify as I
    box = "{{Infobox musical artist\n| name = X\n| birth_place = [[Tottenham]], London, England\n}}\nX is a rapper."
    fs = K.infobox_facts("Q1", "X", "X", 5, box)
    assert [(f["role"], f["name"], f["link"], f["box"]) for f in fs] == [
        ("born", "Tottenham", "Tottenham", 0), ("born", "London", None, 1), ("born", "England", None, 2)]
    ids = {"Tottenham": "Q10", "London": "Q11", "England": "Q12"}
    items = {q: {"p31": ["Q515"], "coord": [1, 1]} for q in ids.values()}
    items["Q1"] = {"p31": ["Q5"], "p19": ["Q11"]}

    def left(extra, wrong=()):
        facts = [dict(f, _s="Q1", qid=ids[f["name"]], how="link" if f["link"] else "searched") for f in fs] + extra
        I.infobox_gaps(facts, {"items": items}, set(wrong))
        return [f["qid"] for f in facts if not f.get("drop")]
    text = {"_s": "Q1", "kind": "place", "role": "born", "qid": "Q12", "how": "link"}
    assert left([]) == ["Q10"]
    assert left([dict(text)]) == ["Q12"]
    assert left([dict(text, role="lived")]) == ["Q10", "Q12"]
    assert left([], [("Q1", "place", "born", "Q10")]) == ["Q11"]


def test_marks_the_review_takes_back(tmp_path, monkeypatch):
    """A fact the review finds right goes back on the map, and so does the wider birthplace when the exact one
    has no item; a link to an actress does not, and a mark of Noah's is never touched (28 Dec 2026)."""
    import review_wrong as R
    less = "Claude's stage check: database check: The sentence names Zhideli, so the district is less specific."
    born = {"musician_qid": "Q1", "matched_to": "Q2", "mark": {"kind": "fact", "role": "born", "reason": less}}
    assert R.stands(born, {"verdict": "wrong_match", "qid": None})
    assert not R.stands(born, {"verdict": "wrong_match", "qid": "Q9"})
    assert not R.stands(dict(born, mark=dict(born["mark"], role="performed")), {"verdict": "wrong_match", "qid": None})
    link = {"mark": {"kind": "link", "type": "played_with", "reason": "database check: She is an actress, not mainly a musician."}}
    assert not R.stands(link, {"verdict": "right"})
    assert R.stands({"mark": dict(link["mark"], reason="database check: not stated.")}, {"verdict": "right"})
    d = tmp_path / "curation" / "artists"
    d.mkdir(parents=True)
    block = '[[reject]]\nrole = "{}"\nplace = "wd:Q2"\nreason = "{}"\nreview = true\n'
    f = d / "x--Q1.toml"
    f.write_text('artist = "wd:Q1"\n\n' + block.format("born", less) + "\n" + block.format("lived", less))
    monkeypatch.setattr(R.C, "ROOT", str(tmp_path))
    assert R.unmark(born)
    assert 'role = "born"' not in f.read_text() and 'role = "lived"' in f.read_text()
    f.write_text(block.format("born", "Noah: wrong"))
    assert not R.unmark(born)
