"""Offline tests: python3 pipeline/tests/test_pipeline.py"""
import os
import sys
import tempfile
import textwrap
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import build      # noqa: E402
import curation   # noqa: E402
import edtf       # noqa: E402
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


class FakeNet(harvest.Net):
    def sparql(self, q):
        rows = self._sparql(q)
        for var in ("item", "p", "a"):        # mimic VALUES filtering
            if f"VALUES ?{var} " in q:
                rows = [r for r in rows if var not in r or asked(q, r[var]["value"].rsplit("/", 1)[-1])]
        return rows

    def _sparql(self, q):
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
            types = {"Q100": "Q5", "Q105": "Q5", "Q500": "Q5", "Q600": "Q43229"}
            return [{"a": u(k), "type": u(v)} for k, v in types.items()]
        if "skos:altLabel" in q:
            return [{"item": u("Q100"), "l": lit("Pixinguinha", "en"), "t": lit("label")},
                    {"item": u("Q100"), "l": lit("Alfredo da Rocha Vianna Filho", "pt"), "t": lit("legal")},
                    {"item": u("Q101"), "l": lit("Os Oito Batutas", "en"), "t": lit("label")},
                    {"item": u("Q102"), "l": lit("Amália Rodrigues", "en"), "t": lit("label")},
                    {"item": u("Q105"), "l": lit("Curated-only Artist", "en"), "t": lit("label")},
                    {"item": u("Q500"), "l": lit("Teacher Person", "en"), "t": lit("label")}]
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
                    {"item": u("Q500"), "prop": lit("P19"), "v": u("Q201")}]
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
    write(base, "artists/_template.toml", "this is not valid toml and must be ignored = = =")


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


class EndToEnd(unittest.TestCase):
    def run_pipeline(self, d, cdir):
        harvest.OUT = d
        for keys in (["choro"], ["fado"], ["@curation"]):
            harvest.run(FakeNet(), keys, curation_dir=cdir)
        return build.main(harvest_dir=d, out=d, curation_dir=cdir)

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
            ids1 = {r[0] for r in q("SELECT id FROM fact UNION SELECT id FROM connection")}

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

            # rebuilding gives identical ids
            db2 = build.main(harvest_dir=d, out=os.path.join(d, "again"), curation_dir=cdir)
            self.assertEqual(ids1, {r[0] for r in db2.execute("SELECT id FROM fact UNION SELECT id FROM connection")})


if __name__ == "__main__":
    unittest.main()
