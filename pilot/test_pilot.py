"""Offline tests: python3 -m unittest pilot/test_pilot.py"""
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pilot  # noqa: E402

E = pilot.WD


def u(q):
    return {"type": "uri", "value": E + q}


def lit(v, lang=None):
    d = {"type": "literal", "value": str(v)}
    if lang:
        d["xml:lang"] = lang
    return d


PLACES = {  # qid: (label, lat, lon, country, parent, class)
    "Q200": ("Catumbi", -22.92, -43.20, "Q202", "Q201", "neighborhood of Rio de Janeiro"),
    "Q201": ("Rio de Janeiro", -22.9, -43.2, "Q202", "Q203", "city"),
    "Q203": ("Rio de Janeiro State", None, None, "Q202", "Q202", "state of Brazil"),
    "Q202": ("Brazil", -10, -55, "Q202", None, "member state of the United Nations"),
    "Q204": ("Alfama", 38.71, -9.13, "Q205", "Q206", "civil parish"),
    "Q206": ("Lisbon", 38.7, -9.1, "Q205", None, "municipality of Portugal"),
    "Q205": ("Portugal", 39, -8, "Q205", None, "country"),
}


class FakeNet(pilot.Net):
    def sparql(self, q):
        rows = self._sparql(q)
        # mimic VALUES filtering: only return rows for items the query asked about
        if "VALUES ?item" in q:
            rows = [r for r in rows if f"wd:{r['item']['value'].rsplit('/', 1)[-1]} " in q + " "]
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
            return [{"a": u("Q102"), "type": u("Q5"), "sl": lit(40)}]
        if "?t wdt:P279* ?gc" in q:
            return [{"t": u("Q999")}] if "wd:Q999" in q else []
        if "skos:altLabel" in q:
            return [{"item": u("Q100"), "l": lit("Pixinguinha", "en"), "t": lit("label")},
                    {"item": u("Q100"), "l": lit("Alfredo da Rocha Vianna Filho", "pt"), "t": lit("legal")},
                    {"item": u("Q101"), "l": lit("Os Oito Batutas", "en"), "t": lit("label")},
                    {"item": u("Q102"), "l": lit("Amália Rodrigues", "en"), "t": lit("label")}]
        if "?ps ?prop" in q:
            return [{"item": u("Q100"), "prop": lit("P19"), "v": u("Q200")},
                    {"item": u("Q100"), "prop": lit("P27"), "v": u("Q202")},
                    {"item": u("Q100"), "prop": lit("P1303"), "v": u("Q300")},
                    {"item": u("Q100"), "prop": lit("P551"), "v": u("Q201"), "start": lit("1920-01-01T00:00:00Z")},
                    {"item": u("Q101"), "prop": lit("P740"), "v": u("Q201")},
                    {"item": u("Q102"), "prop": lit("P19"), "v": u("Q204")}]
        if "VALUES (?p ?prop)" in q:
            return [{"item": u("Q100"), "prop": lit("P434"), "v": lit("mbid-pix")},
                    {"item": u("Q100"), "prop": lit("P18"), "v": lit("http://commons.wikimedia.org/wiki/Special:FilePath/Pixinguinha.jpg")}]
        if "wikibase:timePrecision" in q:
            return [{"item": u("Q100"), "prop": lit("P569"), "t": lit("+1897-04-23T00:00:00Z"), "prec": lit(11)},
                    {"item": u("Q101"), "prop": lit("P571"), "t": lit("+1919-01-01T00:00:00Z"), "prec": lit(9)}]
        if "wdt:P1071" in q:
            return [{"item": u("Q100"), "w": u("Q400"), "wl": lit("Carinhoso", "en"), "role": lit("composed"), "loc": u("Q201")}]
        if "COUNT(DISTINCT ?w)" in q:
            return [{"item": u("Q100"), "role": lit("composed"), "n": lit(12)}]
        if "wikibase:geoLatitude" in q:
            out = []
            for qq, (lab, lat, lon, c, par, _) in PLACES.items():
                if f"wd:{qq} " in q + " ":
                    r = {"p": u(qq), "label": lit(lab, "en"), "country": u(c)}
                    if lat is not None:
                        r["lat"], r["lon"] = lit(lat), lit(lon)
                    if par:
                        r["parent"] = u(par)
                    out.append(r)
            return out
        if "?p wdt:P31 ?c" in q:
            return [{"p": u(qq), "cl": lit(v[5], "en")} for qq, v in PLACES.items() if f"wd:{qq} " in q + " "]
        if "?i rdfs:label" in q:
            return [{"i": u("Q300"), "l": lit("flute", "en")}, {"i": u("Q1"), "l": lit("choro", "en")}]
        return []

    def mb(self, path, **params):
        if path.startswith("artist/"):
            return {"type": "Person", "aliases": [{"name": "Pizindin", "locale": None, "type": "Artist name"}],
                    "begin-area": {"id": "area-catumbi", "name": "Catumbi", "type": "District"}}
        if path == "recording":
            return {"recording-count": 250, "recordings": [
                {"id": "rec1", "title": "Carinhoso", "relations": [
                    {"type": "recorded at", "place": {"id": "pl1", "name": "Odeon studio",
                                                      "coordinates": {"latitude": "-22.9", "longitude": "-43.18"},
                                                      "type": "Studio", "area": {"id": "area-rio", "name": "Rio de Janeiro"}}}]},
                {"id": "rec2", "title": "Lamento", "relations": []}]}
        if path == "release":
            return {"release-count": 0, "releases": []}
        if path == "area/area-catumbi":
            return {"type": "District", "relations": [{"type": "wikidata", "url": {"resource": "https://www.wikidata.org/wiki/Q200"}}]}
        if path == "area/area-rio":
            return {"type": "City", "relations": [{"type": "wikidata", "url": {"resource": "https://www.wikidata.org/wiki/Q201"}}]}
        return None


class ClassifyTest(unittest.TestCase):
    def test_labels(self):
        c = pilot.classify_label
        self.assertEqual(c("neighborhood of Rio de Janeiro"), "neighbourhood")
        self.assertEqual(c("barrio of Buenos Aires"), "neighbourhood")
        self.assertEqual(c("municipality of Brazil"), "locality")
        self.assertEqual(c("big city"), "locality")
        self.assertEqual(c("village"), "locality")
        self.assertEqual(c("metropolitan city of Italy"), "region")
        self.assertEqual(c("state of Brazil"), "region")
        self.assertEqual(c("sovereign state"), "country")
        self.assertEqual(c("hospital"), "site")
        self.assertEqual(c("civil parish"), "ambiguous")
        self.assertEqual(c("district of Portugal"), "ambiguous")
        self.assertIsNone(c("taxon"))
        self.assertEqual(c("locality of Mexico"), "locality")
        self.assertEqual(c("urban district of Bavaria"), "locality")
        self.assertEqual(c("city district"), "neighbourhood")

    def test_city_that_is_also_a_university_town(self):
        places = {"M": {"classes": {"big city", "university town"}, "parents": set()},
                  "H": {"classes": {"hospital"}, "parents": {"M"}},
                  "X": {"classes": {"some unrecognised class"}, "parents": {"M"}}}
        pilot.classify_places(places)
        self.assertEqual(places["M"]["precision"], "locality")
        self.assertEqual(places["H"]["precision"], "site")
        self.assertEqual(places["X"]["precision"], "unknown")

    def test_ambiguous_by_ancestry(self):
        places = {
            "A": {"classes": {"civil parish"}, "parents": {"L"}},
            "L": {"classes": {"municipality of Portugal"}, "parents": set()},
            "R": {"classes": {"district of Portugal"}, "parents": {"C"}},
            "C": {"classes": {"country"}, "parents": set(), "country": "C"},
        }
        pilot.classify_places(places)
        self.assertEqual(places["A"]["precision"], "neighbourhood")
        self.assertEqual(places["R"]["precision"], "region")
        self.assertEqual(places["C"]["precision"], "country")

    def test_dates(self):
        self.assertEqual(pilot.wd_date("+1897-04-23T00:00:00Z", 11), ("1897-04-23", "day"))
        self.assertEqual(pilot.wd_date("+1897-00-00T00:00:00Z", 9), ("1897", "year"))
        self.assertEqual(pilot.wd_date("+1895-00-00T00:00:00Z", 8), ("1890", "decade"))


class EndToEndTest(unittest.TestCase):
    def test_pipeline(self):
        with tempfile.TemporaryDirectory() as d:
            pilot.OUT = d
            os.environ["PILOT_GENRES"] = "choro,fado"
            os.environ["MB_PER_GENRE"] = "5"
            db = pilot.main(FakeNet())
            q = lambda s: db.execute(s).fetchall()
            self.assertEqual(q("SELECT COUNT(*) FROM artist")[0][0], 3)
            prec = dict(q("""SELECT a.display_name, p.precision FROM located_fact f JOIN artist a ON a.id=f.subject_id
                             JOIN place p ON p.id=f.place_id WHERE f.role='born' AND f.source_id IN
                             (SELECT id FROM source WHERE kind='wikidata')"""))
            self.assertEqual(prec["Pixinguinha"], "neighbourhood")
            self.assertEqual(prec["Amália Rodrigues"], "neighbourhood")   # civil parish inside Lisbon
            self.assertEqual(q("SELECT precision FROM place WHERE name='Brazil'")[0][0], "country")
            self.assertEqual(q("SELECT precision FROM place WHERE name='Rio de Janeiro'")[0][0], "locality")
            # MB studio recording located at a site, with coordinates
            r = q("""SELECT r.title, p.precision, p.lat FROM recording r JOIN located_fact f
                     ON f.subject_kind='recording' AND f.subject_id=r.id JOIN place p ON p.id=f.place_id""")
            self.assertIn(("Carinhoso", "site", -22.9), r)
            self.assertEqual(q("SELECT start_date, start_precision FROM artist WHERE display_name='Pixinguinha'")[0],
                             ("1897-04-23", "day"))
            names = {n for (n,) in q("SELECT name FROM artist_name")}
            self.assertTrue({"Pizindin", "Alfredo da Rocha Vianna Filho"} <= names)
            self.assertTrue(os.path.exists(os.path.join(d, "coverage.md")))
            self.assertTrue(q("SELECT COUNT(*) FROM fact_map WHERE lat IS NOT NULL")[0][0] >= 5)

    def test_split_and_merge(self):
        with tempfile.TemporaryDirectory() as d:
            pilot.OUT = d
            os.environ["MB_PER_GENRE"] = "5"
            os.environ["PILOT_STAGE"] = "harvest"
            for g in ("choro", "fado"):
                os.environ["PILOT_GENRES"] = g
                self.assertIsNone(pilot.main(FakeNet()))
            os.environ["PILOT_STAGE"] = "build"
            os.environ["PILOT_GENRES"] = ""
            db = pilot.main(None)
            del os.environ["PILOT_STAGE"]
            self.assertEqual(db.execute("SELECT COUNT(*) FROM artist").fetchone()[0], 3)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM pilot_genre").fetchone()[0], 2)
            self.assertEqual(db.execute(
                "SELECT precision FROM place WHERE name='Alfama'").fetchone()[0], "neighbourhood")


if __name__ == "__main__":
    unittest.main()
