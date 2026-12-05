#!/usr/bin/env python3
"""Melomundi multi-genre pilot harvest.

Pulls artists for a set of genres from Wikidata (and a sample from MusicBrainz),
classifies every place by geographic precision (site / neighbourhood / locality /
region / country), loads everything into the Melomundi schema, and writes a
coverage report showing how much sub-city detail the open data actually has.

Standard library only. Python 3.10+.

Environment variables
  PILOT_OUT              output directory (default ./output)
  PILOT_GENRES           comma-separated genre keys from genres.json (default: all)
  MAX_ARTISTS_PER_GENRE  cap per genre, highest-sitelink artists first (default 1500)
  MB_PER_GENRE           artists per genre to enrich from MusicBrainz (default 20; 0 = skip)
"""
from __future__ import annotations

import csv
import json
import os
import pickle
import re
import sqlite3
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter, defaultdict
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
OUT = os.environ.get("PILOT_OUT", os.path.join(REPO, "output"))
SCHEMA = os.path.join(REPO, "schema", "melomundi.sql")
UA = "Melomundi/0.4 (https://github.com/chillipalmer/melomundi; open-data pilot)"
WDQS = "https://query.wikidata.org/sparql"
MBWS = "https://musicbrainz.org/ws/2/"
WD = "http://www.wikidata.org/entity/"
BATCH = 200
NAME_LANGS = ["en", "pt", "es", "fr", "it", "de", "el", "ja", "ar", "ur", "hi", "pa", "yo", "zh", "kea"]
TODAY = datetime.now(timezone.utc).date().isoformat()

PRECISION_RANK = {"site": 1, "neighbourhood": 2, "locality": 3, "region": 4, "country": 5, "unknown": 9}
PRECISIONS = ["site", "neighbourhood", "locality", "region", "country", "unknown"]
DATE_PRECISION = {11: "day", 10: "month", 9: "year", 8: "decade", 7: "century"}


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


def qid(uri: str) -> str:
    return uri.rsplit("/", 1)[-1] if uri else uri


def chunks(seq, n=BATCH):
    seq = list(seq)
    for i in range(0, len(seq), n):
        yield seq[i:i + n]


# =====================================================================  network
class Net:
    """HTTP access with polite rate limiting and retry/backoff. Tests subclass this."""

    def __init__(self):
        self.last = {"wd": 0.0, "mb": 0.0}
        self.interval = {"wd": 1.0, "mb": 1.15}

    def _get_json(self, host, url, data=None, headers=None, tries=6):
        last_err = None
        timeouts = 0
        for attempt in range(tries):
            wait = self.last[host] + self.interval[host] - time.time()
            if wait > 0:
                time.sleep(wait)
            self.last[host] = time.time()
            req = urllib.request.Request(url, data=data, headers={"User-Agent": UA, **(headers or {})})
            try:
                t0 = time.time()
                with urllib.request.urlopen(req, timeout=90) as r:
                    out = json.load(r)
                if time.time() - t0 > 20:
                    log(f"  slow {host} request: {time.time() - t0:.0f}s")
                return out
            except urllib.error.HTTPError as e:
                if e.code == 404:
                    return None
                if e.code in (429, 503):          # throttling: back off and keep trying
                    ra = e.headers.get("Retry-After") if e.headers else None
                    delay = float(ra) if ra and ra.strip().isdigit() else min(60, 3 * 2 ** attempt)
                    last_err = f"HTTP {e.code}"
                elif e.code in (500, 502, 504):   # usually a query timeout: retrying rarely helps
                    timeouts += 1
                    last_err = f"HTTP {e.code}"
                    if timeouts >= 2:
                        break
                    delay = 5
                else:
                    raise
                log(f"  {host} {last_err}, retry in {delay:.0f}s")
                time.sleep(delay)
            except (urllib.error.URLError, TimeoutError, ConnectionError, json.JSONDecodeError) as e:
                timeouts += 1
                last_err = repr(e)
                if timeouts >= 2:
                    break
                log(f"  {host} {last_err}, retry in 5s")
                time.sleep(5)
        raise RuntimeError(f"gave up ({last_err}): {url[:200]}")

    def sparql(self, query: str) -> list[dict]:
        data = urllib.parse.urlencode({"query": query}).encode()
        res = self._get_json("wd", WDQS, data=data, headers={
            "Accept": "application/sparql-results+json",
            "Content-Type": "application/x-www-form-urlencoded"})
        return res["results"]["bindings"] if res else []

    def mb(self, path: str, **params) -> dict | None:
        params["fmt"] = "json"
        return self._get_json("mb", MBWS + path + "?" + urllib.parse.urlencode(params),
                              headers={"Accept": "application/json"})


def val(row, key):
    v = row.get(key)
    if not v:
        return None
    return qid(v["value"]) if v["type"] == "uri" and v["value"].startswith(WD) else v["value"]


def lang_of(row, key):
    v = row.get(key)
    return v.get("xml:lang") if v else None


def values_clause(var, qids):
    return f"VALUES ?{var} {{ {' '.join('wd:' + q for q in qids)} }}"


# =====================================================================  place precision
# Wikidata place classes are free text ("neighborhood of Rio de Janeiro",
# "municipality of Brazil", "freguesia of Portugal"). We classify by keyword on the
# class label, in priority order, then resolve ambiguous classes ("district",
# "parish") structurally: if the place sits inside a locality it is sub-city.
COUNTRY_EXACT = {
    "country", "sovereign state", "historical country", "former country", "colony",
    "empire", "kingdom", "dominion", "protectorate", "island country", "unitary state",
    "federal republic", "constitutional monarchy", "republic", "realm", "crown colony",
    "former colony", "historical unrecognized state", "socialist state", "communist state",
}
RULES = [  # (regex on lowercased class label, level) — first match wins
    (r"\b(building|hospital|maternity|venue|studio|house|street|square|plaza|church|chapel|"
     r"cathedral|theatre|theater|club|nightclub|stadium|palace|school|farm|plantation|estate|"
     r"station|avenue|road|hotel|cinema|concert hall|monastery|convent|mosque|temple|shrine|"
     r"prison|apartment|address|restaurant|bar|café|cafe|cemetery|castle|manor|villa|"
     r"tenement|hall|casino|university|college|conservatory|park|garden|market|port facility|"
     r"terreiro|quilombo|ranch|hacienda|engenho|sugar mill)\b", "site"),
    (r"\burban district of (bavaria|north rhine|baden|hesse|lower saxony|saxony|thuringia|"
     r"rhineland|schleswig|brandenburg|mecklenburg|saarland|germany)", "locality"),   # kreisfreie Stadt
    (r"\b(neighbou?rhood|quarter|suburb|barrio|bairro|favela|slum|ward|borough|arrondissement|"
     r"city district|urban district|district of (a|the) city|subdistrict|colonia|"
     r"frazione|mahalle|mahalla|kampung|sub-?locality|historic district|"
     r"chome|administrative region of rio de janeiro|planning area)\b", "neighbourhood"),
    (r"\b(metropolitan city|metropolitan area|metropolitan region|prefecture-level city|"
     r"sub-provincial city|urban agglomeration|conurbation)\b", "region"),
    (r"\b(county seat|capital|big city|city|town|village|municipality|commune|comune|"
     r"settlement|hamlet|metropolis|megacity|township|locality|urban area|cidade|vila|"
     r"pueblo|municipio|gemeinde|stadt|dorf|aldeia|seaport|port city|census-designated place|"
     r"populated place|human settlement|urban-type settlement|ciudad|localidad)\b", "locality"),
    (r"\b(province|state|county|prefecture|governorate|department|region|oblast|krai|kray|"
     r"voivodeship|canton|island|archipelago|territory|shire|federal subject|autonomous community|"
     r"emirate|mesoregion|microregion|raion|okrug|division|regency|subprefecture|"
     r"island group|parish of louisiana|comarca|concelho|land|bundesland)\b", "region"),
    (r"\b(district|parish|freguesia|zone|area|subdivision|sector|civil parish|"
     r"administrative territorial entity|census tract|ward)\b", "ambiguous"),
]
RULES = [(re.compile(rx), lvl) for rx, lvl in RULES]


def classify_label(label: str) -> str | None:
    l = (label or "").lower().strip()
    if not l:
        return None
    if l in COUNTRY_EXACT or "historical country" in l or "former country" in l:
        return "country"
    for rx, lvl in RULES:
        if rx.search(l):
            return lvl
    return None


def classify_places(places: dict[str, dict]) -> None:
    """Sets place['precision'] and place['class_used'] for every place."""
    # pass 1: own classes
    for key, p in places.items():
        if p.get("precision_fixed"):
            continue
        if p.get("country") == key:
            p["precision"], p["class_used"] = "country", "self-country"
            continue
        found = []
        for lab in sorted(p.get("classes", ())):
            lvl = classify_label(lab)
            if lvl:
                found.append((lvl, lab))
        if not found:
            for lab in sorted(p.get("superclasses", ())):
                lvl = classify_label(lab)
                if lvl:
                    found.append((lvl, lab + " (superclass)"))
        definite = [f for f in found if f[0] != "ambiguous"]
        if definite:
            # A place that is both 'neighborhood' and 'human settlement' is a neighbourhood; a city
            # that is also a 'university town' is a city, not a site. Site only if nothing else matched.
            pref = {"neighbourhood": 0, "locality": 1, "region": 2, "country": 3, "site": 4}
            lvl, lab = min(definite, key=lambda f: pref[f[0]])
            p["precision"], p["class_used"] = lvl, lab
        elif found:
            p["precision"], p["class_used"] = "ambiguous", found[0][1]
        else:
            p["precision"], p["class_used"] = "unknown", None

    # pass 2: ambiguous / unknown resolved by ancestry
    def ancestors(key, depth=0, seen=None):
        seen = seen or set()
        for par in places.get(key, {}).get("parents", ()):
            if par in seen or par not in places:
                continue
            seen.add(par)
            yield par, depth + 1
            if depth < 5:
                yield from ancestors(par, depth + 1, seen)

    for key, p in places.items():
        if p["precision"] not in ("ambiguous", "unknown"):
            continue
        anc_levels = [places[a]["precision"] for a, _ in ancestors(key)]
        if p["precision"] == "unknown":
            continue   # no class evidence at all: do not guess, leave for review
        if "locality" in anc_levels or "neighbourhood" in anc_levels:
            p["precision"] = "neighbourhood"
            p["class_used"] = (p["class_used"] or "unclassified") + " [inside a locality]"
        elif p["precision"] == "ambiguous":
            p["precision"] = "region"
            p["class_used"] = (p["class_used"] or "") + " [not inside a locality]"
        # unknown with no locality ancestor stays unknown


MB_AREA_LEVEL = {"Country": "country", "Subdivision": "region", "County": "region", "Island": "region",
                 "Municipality": "locality", "City": "locality", "District": "neighbourhood"}


# =====================================================================  harvest
class Harvest:
    def __init__(self, net: Net, genres_cfg: list[dict]):
        self.net = net
        self.genres_cfg = genres_cfg
        self.genres = {}                 # key -> {qid, label, artists}
        self.artists = {}                # qid -> dict
        self.places = {}                 # key (QID or mb:place:id) -> dict
        self.labels = {}                 # qid -> en label (genres, instruments, languages)
        self.works = []                  # dicts
        self.work_counts = {}
        self.mb = {}                     # artist qid -> dict
        self.mb_areas = {}               # mb area id -> dict
        self.mb_status = "not run"
        self.errors = []

    # ---------------------------------------------------------------- genres
    def resolve_genres(self):
        for g in self.genres_cfg:
            variants = {v for l in g["labels"] for v in (l, l.lower(), l[:1].upper() + l[1:])}
            labs = " ".join(json.dumps(l) + "@en" for l in sorted(variants))
            q = f"""
            SELECT ?g ?label (COUNT(DISTINCT ?a) AS ?n) WHERE {{
              VALUES ?label {{ {labs} }}
              ?g rdfs:label ?label .
              ?g wdt:P31/wdt:P279* wd:Q188451 .
              OPTIONAL {{ ?sub wdt:P279* ?g . ?a wdt:P136 ?sub . }}
            }} GROUP BY ?g ?label"""
            try:
                rows = self.net.sparql(q)
            except Exception as e:
                self.errors.append(f"genre {g['key']}: {e}")
                log("  genre resolve failed", g["key"], e)
                continue
            if not rows:
                self.errors.append(f"genre {g['key']}: no Wikidata music-genre item for {g['labels']}")
                log("  genre not found", g["key"])
                continue
            # earlier labels in genres.json win (e.g. "son cubano" before a generic "son")
            order = [l.lower() for l in g["labels"]]
            first = min(order.index(val(r, "label").lower()) for r in rows)
            rows = [r for r in rows if order.index(val(r, "label").lower()) == first]
            best = max(rows, key=lambda r: int(val(r, "n") or 0))
            self.genres[g["key"]] = {"qid": val(best, "g"), "label": val(best, "label"),
                                     "home": g.get("home"), "candidates": len(rows),
                                     "wd_artist_count": int(val(best, "n") or 0), "artists": []}
            log(f"  {g['key']}: {val(best, 'g')} ({val(best, 'n')} items tagged)")

    # ---------------------------------------------------------------- artists per genre
    def collect_artists(self, cap):
        # Two cheap queries instead of one expensive one: (1) everything tagged with the
        # genre and its instance-of classes, (2) which of those classes are musical groups.
        # A single query with ?a wdt:P31/wdt:P279* ?group times out on Wikidata.
        group_classes = {"Q215380", "Q2088357"}
        for key, g in self.genres.items():
            q = f"""
            SELECT ?a ?type ?sl WHERE {{
              ?sub wdt:P279* wd:{g['qid']} . ?a wdt:P136 ?sub .
              ?a wdt:P31 ?type .
              OPTIONAL {{ ?a wikibase:sitelinks ?sl }}
            }}"""
            try:
                rows = self.net.sparql(q)
            except Exception as e:
                self.errors.append(f"artists {key}: {e}")
                log("  artist query failed", key, e)
                continue
            types = defaultdict(set)
            sl = {}
            for r in rows:
                types[val(r, "a")].add(val(r, "type"))
                sl[val(r, "a")] = int(val(r, "sl") or 0)
            unknown = {t for ts in types.values() for t in ts} - group_classes - {"Q5"} - self.__dict__.setdefault("_nongroup", set())
            for batch in chunks(sorted(unknown)):
                try:
                    res = self.net.sparql(f"""SELECT ?t WHERE {{ {values_clause('t', batch)}
                        VALUES ?gc {{ wd:Q215380 wd:Q2088357 }} ?t wdt:P279* ?gc }}""")
                except Exception as e:
                    self.errors.append(f"group classes {key}: {e}")
                    res = []
                found = {val(r, "t") for r in res}
                group_classes |= found
                self._nongroup |= set(batch) - found
            seen = {}
            for a, ts in types.items():
                kind = "person" if "Q5" in ts else "group" if ts & group_classes else None
                if kind:
                    seen[a] = (kind, sl[a])
            ranked = sorted(seen.items(), key=lambda kv: -kv[1][1])[:cap]
            g["artists"] = [a for a, _ in ranked]
            g["artists_found"] = len(seen)
            for a, (kind, s_l) in ranked:
                art = self.artists.setdefault(a, {"kind": kind, "sitelinks": s_l, "genres": set(),
                                                  "names": set(), "dates": {}, "stmts": defaultdict(list),
                                                  "ids": defaultdict(set)})
                art["genres"].add(key)
            log(f"  {key}: {len(seen)} artists of {len(types)} tagged items (keeping {len(ranked)})")

    # ---------------------------------------------------------------- artist details
    ITEM_PROPS = {"P19": "born", "P20": "died", "P740": "formed", "P551": "lived", "P937": "active",
                  "P27": "citizenship", "P495": "origin", "P136": "genre", "P1303": "instrument",
                  "P1412": "language", "P103": "native_language", "P527": "has_member"}
    ID_PROPS = {"P18": "commons_image", "P434": "musicbrainz", "P1953": "discogs", "P1902": "spotify",
                "P2850": "apple_music", "P2722": "deezer", "P2397": "youtube", "P1728": "allmusic"}

    def artist_details(self):
        qids = list(self.artists)
        for i, batch in enumerate(chunks(qids)):
            log(f"  artist batch {i + 1}/{(len(qids) + BATCH - 1) // BATCH}")
            vc = values_clause("item", batch)
            langs = ",".join(json.dumps(l) for l in NAME_LANGS)
            self._run(f"""
              SELECT ?item ?l ?t WHERE {{ {vc}
                {{ ?item rdfs:label ?l BIND("label" AS ?t) }} UNION {{ ?item skos:altLabel ?l BIND("alias" AS ?t) }}
                UNION {{ ?item wdt:P742 ?l BIND("pseudonym" AS ?t) }} UNION {{ ?item wdt:P1449 ?l BIND("nickname" AS ?t) }}
                UNION {{ ?item wdt:P1559 ?l BIND("native" AS ?t) }} UNION {{ ?item wdt:P1477 ?l BIND("legal" AS ?t) }}
                FILTER(LANG(?l) = "" || LANG(?l) IN ({langs}))
              }}""", self._names)
            pairs = " ".join(f"(p:{p} ps:{p} \"{p}\")" for p in self.ITEM_PROPS)
            self._run(f"""
              SELECT ?item ?prop ?v ?start ?end ?pit WHERE {{ {vc}
                VALUES (?p ?ps ?prop) {{ {pairs} }}
                ?item ?p ?st . ?st ?ps ?v .
                FILTER NOT EXISTS {{ ?st wikibase:rank wikibase:DeprecatedRank }}
                OPTIONAL {{ ?st pq:P580 ?start }} OPTIONAL {{ ?st pq:P582 ?end }} OPTIONAL {{ ?st pq:P585 ?pit }}
              }}""", self._stmts)
            idpairs = " ".join(f"(wdt:{p} \"{p}\")" for p in self.ID_PROPS)
            self._run(f"""
              SELECT ?item ?prop ?v WHERE {{ {vc}
                VALUES (?p ?prop) {{ {idpairs} }} ?item ?p ?v . }}""", self._ids)
            self._run(f"""
              SELECT ?item ?prop ?t ?prec WHERE {{ {vc}
                {{ ?item p:P569/psv:P569 ?n . ?n wikibase:timeValue ?t ; wikibase:timePrecision ?prec . BIND("P569" AS ?prop) }} UNION {{ ?item p:P570/psv:P570 ?n . ?n wikibase:timeValue ?t ; wikibase:timePrecision ?prec . BIND("P570" AS ?prop) }} UNION {{ ?item p:P571/psv:P571 ?n . ?n wikibase:timeValue ?t ; wikibase:timePrecision ?prec . BIND("P571" AS ?prop) }} UNION {{ ?item p:P576/psv:P576 ?n . ?n wikibase:timeValue ?t ; wikibase:timePrecision ?prec . BIND("P576" AS ?prop) }}
              }}""", self._dates)
            self._run(f"""
              SELECT ?item ?w ?wl ?role ?loc WHERE {{ {vc}
                {{ ?w wdt:P86 ?item . ?w wdt:P1071 ?loc . BIND("composed" AS ?role) }}
                UNION {{ ?w wdt:P175 ?item . ?w wdt:P483 ?loc . BIND("recorded" AS ?role) }}
                OPTIONAL {{ ?w rdfs:label ?wl FILTER(LANG(?wl) = "en") }}
              }}""", self._works)
            self._run(f"""
              SELECT ?item ?role (COUNT(DISTINCT ?w) AS ?n) WHERE {{ {vc}
                {{ ?w wdt:P86 ?item . BIND("composed" AS ?role) }} UNION {{ ?w wdt:P175 ?item . BIND("performed" AS ?role) }}
              }} GROUP BY ?item ?role""", self._work_counts)

    def _run(self, q, handler):
        try:
            for r in self.net.sparql(q):
                handler(r)
        except Exception as e:
            self.errors.append(f"query failed ({handler.__name__}): {e}")
            log("  query failed", handler.__name__, e)

    def _names(self, r):
        self.artists[val(r, "item")]["names"].add((val(r, "l"), lang_of(r, "l") or None, val(r, "t")))

    def _stmts(self, r):
        v = val(r, "v")
        if v and re.fullmatch(r"Q\d+", v):
            self.artists[val(r, "item")]["stmts"][val(r, "prop")].append(
                {"v": v, "start": val(r, "start"), "end": val(r, "end"), "pit": val(r, "pit")})

    def _ids(self, r):
        self.artists[val(r, "item")]["ids"][self.ID_PROPS[val(r, "prop")]].add(val(r, "v"))

    def _dates(self, r):
        t, prec = val(r, "t"), int(val(r, "prec") or 0)
        d = wd_date(t, prec)
        if d:
            cur = self.artists[val(r, "item")]["dates"].get(val(r, "prop"))
            if not cur or DATE_ORDER.index(d[1]) < DATE_ORDER.index(cur[1]):   # keep most precise
                self.artists[val(r, "item")]["dates"][val(r, "prop")] = d

    def _works(self, r):
        self.works.append({"artist": val(r, "item"), "work": val(r, "w"), "title": val(r, "wl") or val(r, "w"),
                           "role": val(r, "role"), "place": val(r, "loc")})

    def _work_counts(self, r):
        self.work_counts.setdefault(val(r, "item"), {})[val(r, "role")] = int(val(r, "n") or 0)

    # ---------------------------------------------------------------- MusicBrainz sample
    def musicbrainz(self, per_genre):
        if per_genre <= 0:
            self.mb_status = "skipped (MB_PER_GENRE=0)"
            return
        chosen = []
        for key, g in self.genres.items():
            with_mbid = [a for a in g["artists"] if self.artists[a]["ids"].get("musicbrainz")]
            for a in with_mbid[:per_genre]:
                if a not in chosen:
                    chosen.append(a)
        log(f"  MusicBrainz sample: {len(chosen)} artists")
        failures = 0
        done = 0
        for n, a in enumerate(chosen):
            mbid = sorted(self.artists[a]["ids"]["musicbrainz"])[0]
            try:
                art = self.net.mb(f"artist/{mbid}", inc="aliases")
                failures = 0
            except Exception as e:
                failures += 1
                self.errors.append(f"MusicBrainz {a}/{mbid}: {e}")
                if failures >= 2:
                    self.mb_status = f"aborted after repeated failures ({e}); {done} artists enriched"
                    log("  MusicBrainz unreachable, stopping sample")
                    return
                continue
            recs = self._mb_try("recording", artist=mbid, inc="place-rels area-rels", limit=100)
            rels = self._mb_try("release", artist=mbid, inc="place-rels area-rels", limit=100)
            entry = {"mbid": mbid, "aliases": [], "areas": {}, "recordings_seen": 0, "recording_count": 0,
                     "releases_seen": 0, "release_count": 0, "located": []}
            if art:
                entry["type"] = art.get("type")
                for al in art.get("aliases", []):
                    entry["aliases"].append((al.get("name"), al.get("locale"), al.get("type")))
                for k in ("area", "begin-area", "end-area"):
                    if art.get(k):
                        entry["areas"][k] = art[k]["id"]
                        self._mb_area(art[k])
            for kind, payload in (("recording", recs), ("release", rels)):
                if not payload:
                    continue
                items = payload.get(kind + "s", [])
                entry[kind + "s_seen"] = len(items)
                entry[kind + "_count"] = payload.get(kind + "-count", len(items))
                for it in items:
                    for rel in it.get("relations", []):
                        if not rel.get("type", "").startswith("recorded"):
                            continue
                        loc = None
                        if rel.get("place"):
                            pl = rel["place"]
                            key = "mb:place:" + pl["id"]
                            c = pl.get("coordinates") or {}
                            self.places.setdefault(key, {
                                "label": pl.get("name"), "lat": _f(c.get("latitude")), "lon": _f(c.get("longitude")),
                                "precision": "site", "precision_fixed": True,
                                "class_used": "MusicBrainz place: " + (pl.get("type") or "unspecified"),
                                "parents": set(), "classes": set(), "mb_area": (pl.get("area") or {}).get("id")})
                            if pl.get("area"):
                                self._mb_area(pl["area"])
                            loc = key
                        elif rel.get("area"):
                            self._mb_area(rel["area"])
                            loc = "mb:area:" + rel["area"]["id"]
                        if loc:
                            entry["located"].append({"kind": kind, "id": it["id"], "title": it.get("title"),
                                                     "date": it.get("date") or (rel.get("begin") or None),
                                                     "place": loc})
            self.mb[a] = entry
            done += 1
            if n % 20 == 0:
                log(f"  MB {n + 1}/{len(chosen)}")
        # resolve area types and Wikidata links
        for aid in list(self.mb_areas):
            ar = self.mb_areas[aid]
            if ar.get("resolved"):
                continue
            try:
                full = self.net.mb(f"area/{aid}", inc="url-rels")
            except Exception as e:
                self.errors.append(f"MB area {aid}: {e}")
                continue
            if full:
                ar["type"] = full.get("type") or ar.get("type")
                for rel in full.get("relations", []):
                    if rel.get("type") == "wikidata":
                        ar["wikidata"] = qid(rel["url"]["resource"])
            ar["resolved"] = True
        self.mb_status = f"ok; {done} artists enriched"

    def _mb_try(self, path, **params):
        try:
            return self.net.mb(path, **params)
        except Exception as e:
            msg = f"MusicBrainz {path} browse: {e}"
            if msg not in self.errors:
                self.errors.append(msg)
            return None

    def _mb_area(self, area):
        a = self.mb_areas.setdefault(area["id"], {"name": area.get("name")})
        if area.get("type"):
            a["type"] = area["type"]

    # ---------------------------------------------------------------- places
    def harvest_places(self):
        wanted = set()
        for a in self.artists.values():
            for prop in ("P19", "P20", "P740", "P551", "P937", "P27", "P495"):
                wanted.update(s["v"] for s in a["stmts"].get(prop, []))
        wanted.update(w["place"] for w in self.works if w["place"])
        wanted.update(ar["wikidata"] for ar in self.mb_areas.values() if ar.get("wikidata"))
        depth = 0
        while wanted and depth < 6:
            new = [q for q in wanted if q not in self.places]
            log(f"  places round {depth + 1}: {len(new)} to fetch")
            parents = set()
            for batch in chunks(new):
                for q in batch:
                    self.places[q] = {"label": None, "lat": None, "lon": None, "country": None,
                                      "parents": set(), "classes": set(), "superclasses": set(),
                                      "inception": None, "dissolved": None, "names": set()}
                vc = values_clause("p", batch)
                self._run(f"""
                  SELECT ?p ?label ?lat ?lon ?country ?parent ?inc ?dis WHERE {{ {vc}
                    OPTIONAL {{ ?p rdfs:label ?label FILTER(LANG(?label) = "en") }}
                    OPTIONAL {{ ?p p:P625/psv:P625 ?c . ?c wikibase:geoLatitude ?lat ; wikibase:geoLongitude ?lon }}
                    OPTIONAL {{ ?p wdt:P17 ?country }}
                    OPTIONAL {{ ?p wdt:P131 ?parent }}
                    OPTIONAL {{ ?p wdt:P571 ?inc }} OPTIONAL {{ ?p wdt:P576 ?dis }}
                  }}""", self._place_row)
                langs = ",".join(json.dumps(l) for l in NAME_LANGS if l != "en")
                self._run(f"""
                  SELECT ?p ?l WHERE {{ {vc} ?p rdfs:label ?l FILTER(LANG(?l) IN ({langs})) }}""",
                          self._place_name)
                self._run(f"""
                  SELECT ?p ?cl WHERE {{ {vc} ?p wdt:P31 ?c . ?c rdfs:label ?cl FILTER(LANG(?cl) = "en") }}""",
                          lambda r: self.places[val(r, "p")]["classes"].add(val(r, "cl")))
                for q in batch:
                    parents |= self.places[q]["parents"]
                    if self.places[q]["country"]:
                        parents.add(self.places[q]["country"])
            wanted = parents
            depth += 1
        # superclass labels for places whose own classes matched nothing
        orphans = [k for k, p in self.places.items()
                   if not k.startswith("mb:") and not any(classify_label(c) for c in p["classes"])]
        for batch in chunks(orphans):
            vc = values_clause("p", batch)
            self._run(f"""
              SELECT ?p ?scl WHERE {{ {vc} ?p wdt:P31/wdt:P279 ?sc . ?sc rdfs:label ?scl FILTER(LANG(?scl) = "en") }}""",
                      lambda r: self.places[val(r, "p")]["superclasses"].add(val(r, "scl")))
        # MB areas without Wikidata link become places of their own
        for aid, ar in self.mb_areas.items():
            if not ar.get("wikidata"):
                self.places.setdefault("mb:area:" + aid, {
                    "label": ar.get("name"), "lat": None, "lon": None, "country": None, "parents": set(),
                    "classes": set(), "precision": MB_AREA_LEVEL.get(ar.get("type"), "unknown"),
                    "precision_fixed": True, "class_used": "MusicBrainz area: " + (ar.get("type") or "?")})
        for key, p in self.places.items():   # MB places: parent = their MB area's Wikidata place
            if key.startswith("mb:place:") and p.get("mb_area"):
                ar = self.mb_areas.get(p["mb_area"], {})
                p["parents"] = {ar["wikidata"]} if ar.get("wikidata") else {"mb:area:" + p["mb_area"]}

    def _place_row(self, r):
        p = self.places[val(r, "p")]
        p["label"] = p["label"] or val(r, "label")
        if p["lat"] is None and val(r, "lat"):
            p["lat"], p["lon"] = float(val(r, "lat")), float(val(r, "lon"))
        p["country"] = p["country"] or val(r, "country")
        if val(r, "parent"):
            p["parents"].add(val(r, "parent"))
        p["inception"] = p["inception"] or (val(r, "inc") or "")[:10] or None
        p["dissolved"] = p["dissolved"] or (val(r, "dis") or "")[:10] or None

    def _place_name(self, r):
        p = self.places[val(r, "p")]
        p["names"].add((val(r, "l"), lang_of(r, "l")))
        if not p["label"]:
            p["label"] = val(r, "l")

    # ---------------------------------------------------------------- vocab labels
    def vocab_labels(self):
        need = set(g["qid"] for g in self.genres.values())
        for a in self.artists.values():
            for prop in ("P136", "P1303", "P1412", "P103"):
                need.update(s["v"] for s in a["stmts"].get(prop, []))
        for batch in chunks(need):
            self._run(f"""SELECT ?i ?l WHERE {{ {values_clause('i', batch)}
                          ?i rdfs:label ?l FILTER(LANG(?l) = "en") }}""",
                      lambda r: self.labels.__setitem__(val(r, "i"), val(r, "l")))


DATE_ORDER = ["day", "month", "year", "decade", "century"]


def wd_date(t: str | None, prec: int):
    if not t or prec not in DATE_PRECISION:
        return None
    m = re.match(r"([+-]?)(\d+)-(\d\d)-(\d\d)", t)
    if not m:
        return None
    sign, y, mo, d = m.groups()
    y = int(y) * (-1 if sign == "-" else 1)
    p = DATE_PRECISION[prec]
    if p == "day":
        s = f"{y:04d}-{mo}-{d}"
    elif p == "month":
        s = f"{y:04d}-{mo}"
    elif p == "year":
        s = f"{y:04d}"
    elif p == "decade":
        s = f"{y - y % 10:04d}"
    else:
        s = f"{y - y % 100:04d}"
    return s, p


def _f(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def short_date(v):
    return v[:10] if v else None


# =====================================================================  load into SQLite
class Loader:
    def __init__(self, path):
        if os.path.exists(path):
            os.remove(path)
        self.db = sqlite3.connect(path)
        with open(SCHEMA, encoding="utf-8") as fh:
            self.db.executescript(fh.read())
        self.db.executescript("""
          CREATE TABLE pilot_genre (key TEXT PRIMARY KEY, genre_id INTEGER, wikidata TEXT, label TEXT, home TEXT,
                                    artists_found INTEGER, artists_kept INTEGER);
          CREATE TABLE pilot_genre_artist (genre_key TEXT, artist_id INTEGER, PRIMARY KEY (genre_key, artist_id));
          CREATE TABLE pilot_counts (artist_id INTEGER PRIMARY KEY, wd_works_composed INTEGER, wd_works_performed INTEGER,
                                     mb_sampled INTEGER, mb_recording_count INTEGER, mb_recordings_seen INTEGER,
                                     mb_release_count INTEGER, mb_releases_seen INTEGER);""")
        self.ids = {}
        self.sources = {}

    def source(self, kind, citation):
        k = (kind, citation)
        if k not in self.sources:
            cur = self.db.execute("INSERT INTO source(kind, citation, retrieved_at) VALUES (?,?,?)",
                                  (kind, citation, TODAY))
            self.sources[k] = cur.lastrowid
        return self.sources[k]

    def vocab(self, table, qid_, name):
        k = (table, qid_)
        if k not in self.ids:
            cur = self.db.execute(f"INSERT INTO {table}(name) VALUES (?)", (name or qid_,))
            self.ids[k] = cur.lastrowid
            self.db.execute("INSERT INTO external_id VALUES (?,?,?,?)", (table, cur.lastrowid, "wikidata", qid_))
        return self.ids[k]

    def load(self, h: Harvest):
        db = self.db
        # places (two passes so parent ids exist)
        for key, p in h.places.items():
            src = self.source("wikidata", "https://www.wikidata.org/wiki/" + key) if not key.startswith("mb:") \
                else self.source("musicbrainz", "https://musicbrainz.org/" + key.split(":")[1] + "/" + key.split(":")[2])
            cur = db.execute("""INSERT INTO place(name, precision, place_class, lat, lon, coord_source_id, valid_from, valid_to)
                                VALUES (?,?,?,?,?,?,?,?)""",
                             (p.get("label") or key, p["precision"], p.get("class_used"), p.get("lat"), p.get("lon"),
                              src if p.get("lat") is not None else None, p.get("inception"), p.get("dissolved")))
            self.ids[("place", key)] = cur.lastrowid
            if key.startswith("mb:"):
                db.execute("INSERT INTO external_id VALUES ('place',?,?,?)",
                           (cur.lastrowid, "musicbrainz_" + key.split(":")[1], key.split(":")[2]))
            else:
                db.execute("INSERT INTO external_id VALUES ('place',?,?,?)", (cur.lastrowid, "wikidata", key))
            for name, lang in p.get("names", ()):
                db.execute("INSERT OR IGNORE INTO place_name(place_id, name, lang, source_id) VALUES (?,?,?,?)",
                           (cur.lastrowid, name, lang, src))
        for key, p in h.places.items():
            parent = next((self.ids.get(("place", x)) for x in sorted(p.get("parents", ())) if ("place", x) in self.ids), None)
            country = self.ids.get(("place", p.get("country")))
            db.execute("UPDATE place SET parent_id=?, country_id=? WHERE id=?", (parent, country, self.ids[("place", key)]))

        def place_id(key):
            if key and key.startswith("mb:area:"):
                ar = h.mb_areas.get(key.split(":")[2], {})
                if ar.get("wikidata"):
                    key = ar["wikidata"]
            return self.ids.get(("place", key))

        # genres
        for gk, g in h.genres.items():
            gid = self.vocab("genre", g["qid"], h.labels.get(g["qid"], g["label"]))
            db.execute("INSERT INTO pilot_genre VALUES (?,?,?,?,?,?,?)",
                       (gk, gid, g["qid"], g["label"], g.get("home"), g.get("artists_found", 0), len(g["artists"])))

        role_for = {"P19": "born", "P20": "died", "P740": "formed", "P551": "lived", "P937": "active",
                    "P27": "citizenship", "P495": "origin"}
        for aq, a in h.artists.items():
            names = sorted(a["names"], key=lambda n: (n[2] != "label", n[1] != "en"))
            display = next((n[0] for n in names if n[2] == "label" and n[1] == "en"),
                           next((n[0] for n in names if n[2] == "label"), aq))
            start = a["dates"].get("P569") or a["dates"].get("P571") or (None, None)
            end = a["dates"].get("P570") or a["dates"].get("P576") or (None, None)
            kind = a["kind"] if a["kind"] in ("person", "group") else "other"
            cur = db.execute("""INSERT INTO artist(kind, display_name, start_date, start_precision, end_date, end_precision)
                                VALUES (?,?,?,?,?,?)""", (kind, display, start[0], start[1], end[0], end[1]))
            aid = cur.lastrowid
            self.ids[("artist", aq)] = aid
            src = self.source("wikidata", "https://www.wikidata.org/wiki/" + aq)
            db.execute("INSERT INTO external_id VALUES ('artist',?,?,?)", (aid, "wikidata", aq))
            for name, lang, t in names:
                nt = {"label": "primary", "alias": "alias"}.get(t, t)
                if nt == "primary" and name != display:
                    nt = "alias"   # labels in other languages are aliases of the display name
                db.execute("INSERT OR IGNORE INTO artist_name VALUES (?,?,?,?,?)", (aid, name, lang, nt, src))
            for auth, vals in a["ids"].items():
                for v in vals:
                    if auth == "commons_image":
                        v = urllib.parse.unquote(v.rsplit("/", 1)[-1])
                    db.execute("INSERT OR IGNORE INTO external_id VALUES ('artist',?,?,?)", (aid, auth, v))
            for gk in a["genres"]:
                db.execute("INSERT OR IGNORE INTO pilot_genre_artist VALUES (?,?)", (gk, aid))
            for prop, table in (("P136", "genre"), ("P1303", "instrument")):
                for s in a["stmts"].get(prop, []):
                    vid = self.vocab(table, s["v"], h.labels.get(s["v"]))
                    db.execute(f"INSERT OR IGNORE INTO artist_{table} VALUES (?,?,?)", (aid, vid, src))
            for prop, usage in (("P103", "native"), ("P1412", "unknown")):
                for s in a["stmts"].get(prop, []):
                    vid = self.vocab("language", s["v"], h.labels.get(s["v"]))
                    db.execute("INSERT OR IGNORE INTO artist_language VALUES (?,?,?,?)", (aid, vid, usage, src))
            for prop, role in role_for.items():
                for s in a["stmts"].get(prop, []):
                    pid = place_id(s["v"])
                    if not pid:
                        continue
                    sd = sp = ed = ep = None
                    if role in ("born", "formed"):
                        sd, sp = start
                    elif role == "died":
                        sd, sp = end
                    elif role in ("lived", "active"):
                        # qualifier dates come back without precision; keep only the year
                        s0 = s["start"] or s["pit"]
                        sd, sp = (s0[:4], "year") if s0 else (None, None)
                        ed, ep = (s["end"][:4], "year") if s["end"] else (None, None)
                    db.execute("""INSERT INTO located_fact(subject_kind, subject_id, role, place_id, start_date,
                                  start_precision, end_date, end_precision, source_id)
                                  VALUES ('artist',?,?,?,?,?,?,?,?)""",
                               (aid, role, pid, sd, sp, ed, ep,
                                self.source("wikidata", f"https://www.wikidata.org/wiki/{aq}#{prop}")))
            wc = h.work_counts.get(aq, {})
            mb = h.mb.get(aq)
            db.execute("INSERT INTO pilot_counts VALUES (?,?,?,?,?,?,?,?)",
                       (aid, wc.get("composed", 0), wc.get("performed", 0), 1 if mb else 0,
                        mb and mb["recording_count"], mb and mb["recordings_seen"],
                        mb and mb["release_count"], mb and mb["releases_seen"]))

        # Wikidata works with composition / recording locations
        made = {}
        for w in h.works:
            aid = self.ids.get(("artist", w["artist"]))
            pid = place_id(w["place"])
            if not (aid and pid):
                continue
            table = "work" if w["role"] == "composed" else "recording"
            k = (table, w["work"])
            if k not in made:
                cur = db.execute(f"INSERT INTO {table}(title) VALUES (?)", (w["title"],))
                made[k] = cur.lastrowid
                db.execute("INSERT INTO external_id VALUES (?,?,?,?)", (table, made[k], "wikidata", w["work"]))
            src = self.source("wikidata", "https://www.wikidata.org/wiki/" + w["work"])
            db.execute("INSERT INTO credit VALUES (?,?,?,?,?)",
                       (table, made[k], aid, "composer" if table == "work" else "performer", src))
            db.execute("""INSERT INTO located_fact(subject_kind, subject_id, role, place_id, source_id)
                          VALUES (?,?,?,?,?)""", (table, made[k], w["role"], pid, src))

        # MusicBrainz enrichment
        for aq, m in h.mb.items():
            aid = self.ids[("artist", aq)]
            src = self.source("musicbrainz", "https://musicbrainz.org/artist/" + m["mbid"])
            for name, locale, typ in m["aliases"]:
                if name:
                    nt = {"Legal name": "legal", "Search hint": "alias"}.get(typ or "", "alias")
                    db.execute("INSERT OR IGNORE INTO artist_name VALUES (?,?,?,?,?)", (aid, name, locale, nt, src))
            ba = m["areas"].get("begin-area")
            if ba:
                pid = place_id("mb:area:" + ba)
                if pid:
                    role = "formed" if (m.get("type") or "").lower() in ("group", "orchestra", "choir") else "born"
                    db.execute("""INSERT INTO located_fact(subject_kind, subject_id, role, place_id, source_id)
                                  VALUES ('artist',?,?,?,?)""", (aid, role, pid, src))
            for loc in m["located"]:
                pid = place_id(loc["place"])
                if not pid:
                    continue
                k = ("mb_" + loc["kind"], loc["id"])
                if k not in made:
                    cur = db.execute("INSERT INTO recording(title, date) VALUES (?,?)", (loc["title"], loc["date"]))
                    made[k] = cur.lastrowid
                    db.execute("INSERT INTO external_id VALUES ('recording',?,?,?)",
                               (made[k], "musicbrainz_" + loc["kind"], loc["id"]))
                    rsrc = self.source("musicbrainz", f"https://musicbrainz.org/{loc['kind']}/{loc['id']}")
                    db.execute("INSERT INTO credit VALUES ('recording',?,?,?,?)", (made[k], aid, "performer", rsrc))
                    db.execute("""INSERT INTO located_fact(subject_kind, subject_id, role, place_id, start_date, source_id)
                                  VALUES ('recording',?,?,?,?,?)""", (made[k], "recorded", pid, loc["date"], rsrc))
        db.commit()
        return db


# =====================================================================  report
def pct(n, d):
    n = n or 0
    return f"{100 * n / d:.0f}%" if d else "–"


def best_precision_by_artist(db, roles, source_kind=None):
    q = f"""SELECT pga.genre_key, f.subject_id, MIN(CASE p.precision
                WHEN 'site' THEN 1 WHEN 'neighbourhood' THEN 2 WHEN 'locality' THEN 3
                WHEN 'region' THEN 4 WHEN 'country' THEN 5 ELSE 9 END)
            FROM located_fact f JOIN place p ON p.id = f.place_id
            JOIN pilot_genre_artist pga ON pga.artist_id = f.subject_id
            {"JOIN source s ON s.id = f.source_id" if source_kind else ""}
            WHERE f.subject_kind = 'artist' AND f.role IN ({','.join('?' * len(roles))})
            {"AND s.kind = ?" if source_kind else ""}
            GROUP BY pga.genre_key, f.subject_id"""
    args = list(roles) + ([source_kind] if source_kind else [])
    inv = {v: k for k, v in PRECISION_RANK.items()}
    out = defaultdict(Counter)
    for g, _, r in db.execute(q, args):
        out[g][inv[r]] += 1
    return out


def report(db, h: Harvest, started):
    gen = [r for r in db.execute("SELECT key, label, wikidata, home, artists_found, artists_kept FROM pilot_genre")]
    tot = dict(db.execute("SELECT genre_key, COUNT(*) FROM pilot_genre_artist GROUP BY genre_key"))
    born_wd = best_precision_by_artist(db, ["born", "formed"], "wikidata")
    born_any = best_precision_by_artist(db, ["born", "formed"])
    lived = best_precision_by_artist(db, ["lived"])
    active = best_precision_by_artist(db, ["active"])

    def per_genre(sql):
        return dict(db.execute(sql))

    def ext(auth):
        return per_genre(f"""SELECT pga.genre_key, COUNT(DISTINCT pga.artist_id) FROM pilot_genre_artist pga
                             JOIN external_id e ON e.entity_kind='artist' AND e.entity_id=pga.artist_id
                             WHERE e.authority='{auth}' GROUP BY 1""")

    has_date = per_genre("""SELECT genre_key, SUM(a.start_date IS NOT NULL) FROM pilot_genre_artist pga
                            JOIN artist a ON a.id=pga.artist_id GROUP BY 1""")
    day_date = per_genre("""SELECT genre_key, SUM(a.start_precision='day') FROM pilot_genre_artist pga
                            JOIN artist a ON a.id=pga.artist_id GROUP BY 1""")
    instr = per_genre("""SELECT genre_key, COUNT(DISTINCT pga.artist_id) FROM pilot_genre_artist pga
                         JOIN artist_instrument ai ON ai.artist_id=pga.artist_id GROUP BY 1""")
    langs = per_genre("""SELECT genre_key, COUNT(DISTINCT pga.artist_id) FROM pilot_genre_artist pga
                         JOIN artist_language al ON al.artist_id=pga.artist_id GROUP BY 1""")
    aliases = per_genre("""SELECT genre_key, ROUND(AVG(n),1) FROM (SELECT pga.genre_key, pga.artist_id,
                             (SELECT COUNT(DISTINCT name) FROM artist_name an WHERE an.artist_id=pga.artist_id) n
                           FROM pilot_genre_artist pga) GROUP BY 1""")
    composed = per_genre("""SELECT genre_key, SUM(c.wd_works_composed > 0) FROM pilot_genre_artist pga
                            JOIN pilot_counts c ON c.artist_id=pga.artist_id GROUP BY 1""")
    composed_loc = per_genre("""SELECT pga.genre_key, COUNT(DISTINCT cr.artist_id) FROM pilot_genre_artist pga
                                JOIN credit cr ON cr.artist_id=pga.artist_id AND cr.subject_kind='work'
                                JOIN located_fact f ON f.subject_kind='work' AND f.subject_id=cr.subject_id GROUP BY 1""")
    rec_wd = per_genre("""SELECT pga.genre_key, COUNT(DISTINCT cr.artist_id) FROM pilot_genre_artist pga
                          JOIN credit cr ON cr.artist_id=pga.artist_id AND cr.subject_kind='recording'
                          JOIN located_fact f ON f.subject_kind='recording' AND f.subject_id=cr.subject_id
                          JOIN source s ON s.id=f.source_id AND s.kind='wikidata' GROUP BY 1""")
    mbs = {r[0]: r[1:] for r in db.execute("""
        SELECT pga.genre_key, SUM(c.mb_sampled), SUM(c.mb_recordings_seen), SUM(c.mb_releases_seen)
        FROM pilot_genre_artist pga JOIN pilot_counts c ON c.artist_id=pga.artist_id GROUP BY 1""")}
    mb_loc = {r[0]: r[1:] for r in db.execute("""
        SELECT pga.genre_key, COUNT(DISTINCT cr.artist_id), COUNT(DISTINCT f.subject_id)
        FROM pilot_genre_artist pga JOIN credit cr ON cr.artist_id=pga.artist_id AND cr.subject_kind='recording'
        JOIN located_fact f ON f.subject_kind='recording' AND f.subject_id=cr.subject_id
        JOIN source s ON s.id=f.source_id AND s.kind='musicbrainz' GROUP BY 1""")}

    def dist(c: Counter, n):
        fine = c["site"] + c["neighbourhood"]
        return (pct(sum(c.values()), n), pct(fine, n),
                " / ".join(str(c[k]) for k in ["site", "neighbourhood", "locality", "region", "country", "unknown"]))

    L = []
    L.append("# Melomundi pilot coverage report\n")
    L.append(f"Generated {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')} "
             f"in {(time.time() - started) / 60:.0f} min. Sources: Wikidata (all artists), "
             f"MusicBrainz (sample; status: {h.mb_status}).\n")
    L.append("Precision buckets are site / neighbourhood / locality / region / country / unknown. "
             "\"Sub-city\" = site or neighbourhood, the level Melomundi is aiming for. "
             "Each artist is counted once, at the most precise place any statement gives.\n")
    L.append("## Genres\n")
    L.append("| genre | Wikidata item | home | artists found | kept |")
    L.append("|---|---|---|---:|---:|")
    for key, label, q, home, found, kept in gen:
        L.append(f"| {key} | {label} ({q}) | {home} | {found} | {kept} |")
    L.append("\n## Birth / formation place\n")
    L.append("| genre | n | any place (WD) | sub-city (WD) | WD: site/nbhd/loc/reg/ctry/unk | sub-city (WD+MB) | start date | exact day |")
    L.append("|---|---:|---:|---:|---|---:|---:|---:|")
    for key, *_ in gen:
        n = tot.get(key, 0)
        a, f, d = dist(born_wd[key], n)
        _, f2, _ = dist(born_any[key], n)
        L.append(f"| {key} | {n} | {a} | {f} | {d} | {f2} | {pct(has_date.get(key, 0), n)} | {pct(day_date.get(key, 0), n)} |")
    L.append("\n## Residence and activity\n")
    L.append("| genre | n | lived: any | lived: sub-city | lived: site/nbhd/loc/reg/ctry/unk | active (work location): any | active: sub-city |")
    L.append("|---|---:|---:|---:|---|---:|---:|")
    for key, *_ in gen:
        n = tot.get(key, 0)
        a, f, d = dist(lived[key], n)
        a2, f2, _ = dist(active[key], n)
        L.append(f"| {key} | {n} | {a} | {f} | {d} | {a2} | {f2} |")
    L.append("\n## Recording and composition locations\n")
    L.append("| genre | n | composer of ≥1 WD work | with a composition location | WD recording location | MB sampled | MB recordings+releases seen | MB items with recording location | MB artists with ≥1 |")
    L.append("|---|---:|---:|---:|---:|---:|---:|---:|---:|")
    for key, *_ in gen:
        n = tot.get(key, 0)
        s, rs, rl = mbs.get(key, (0, 0, 0))
        la, li = mb_loc.get(key, (0, 0))
        L.append(f"| {key} | {n} | {composed.get(key, 0)} | {composed_loc.get(key, 0)} | {rec_wd.get(key, 0)} | "
                 f"{s or 0} | {(rs or 0) + (rl or 0)} | {li} | {la} |")
    L.append("\n## Other fields\n")
    L.append("| genre | n | instruments | languages | photo (Commons) | MusicBrainz | Discogs | Spotify | Apple Music | YouTube | avg names |")
    L.append("|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|")
    E = {k: ext(k) for k in ("commons_image", "musicbrainz", "discogs", "spotify", "apple_music", "youtube")}
    for key, *_ in gen:
        n = tot.get(key, 0)
        L.append(f"| {key} | {n} | {pct(instr.get(key, 0), n)} | {pct(langs.get(key, 0), n)} | "
                 + " | ".join(pct(E[k].get(key, 0), n) for k in E) + f" | {aliases.get(key, '–')} |")

    # places
    L.append("\n## Places\n")
    pc = Counter(r[0] for r in db.execute("SELECT precision FROM place"))
    nocoord = Counter(r[0] for r in db.execute("SELECT precision FROM place WHERE lat IS NULL"))
    L.append("| precision | places | without own coordinates |")
    L.append("|---|---:|---:|")
    for k in PRECISIONS:
        L.append(f"| {k} | {pc[k]} | {nocoord[k]} |")

    L.append("\n## Sample of sub-city facts (check these by eye)\n")
    L.append("| artist | genre | role | place | precision | within | source |")
    L.append("|---|---|---|---|---|---|---|")
    rows = db.execute("""
        SELECT a.display_name, (SELECT group_concat(genre_key) FROM pilot_genre_artist WHERE artist_id=a.id),
               f.role, p.name, p.precision, pp.name, s.citation
        FROM located_fact f JOIN artist a ON a.id=f.subject_id AND f.subject_kind='artist'
        JOIN place p ON p.id=f.place_id LEFT JOIN place pp ON pp.id=p.parent_id
        JOIN source s ON s.id=f.source_id
        WHERE p.precision IN ('site','neighbourhood') ORDER BY random() LIMIT 40""").fetchall()
    for r in rows:
        L.append("| " + " | ".join(str(x or "") for x in r) + " |")

    if h.errors:
        L.append("\n## Errors\n")
        for e in h.errors[:50]:
            L.append(f"- {e}")
    return "\n".join(L) + "\n"


def write_extras(db, out):
    # class labels that drove (or failed to drive) classification
    with open(os.path.join(out, "place_classes.csv"), "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["precision", "class_used", "places"])
        for r in db.execute("SELECT precision, place_class, COUNT(*) FROM place GROUP BY 1,2 ORDER BY 1, 3 DESC"):
            w.writerow(r)
    feats = []
    for r in db.execute("""
        SELECT fm.subject_kind, fm.subject_id, fm.role, fm.place_name, fm.precision, fm.lat, fm.lon,
               fm.start_date, fm.end_date,
               CASE fm.subject_kind WHEN 'artist' THEN (SELECT display_name FROM artist WHERE id=fm.subject_id)
                    WHEN 'work' THEN (SELECT title FROM work WHERE id=fm.subject_id)
                    ELSE (SELECT title FROM recording WHERE id=fm.subject_id) END
        FROM fact_map fm WHERE fm.lat IS NOT NULL"""):
        kind, sid, role, place, prec, lat, lon, sd, ed, name = r
        feats.append({"type": "Feature", "geometry": {"type": "Point", "coordinates": [lon, lat]},
                      "properties": {"subject": name, "kind": kind, "id": sid, "role": role, "place": place,
                                     "precision": prec, "start": sd, "end": ed}})
    with open(os.path.join(out, "located_facts.geojson"), "w", encoding="utf-8") as fh:
        json.dump({"type": "FeatureCollection", "features": feats}, fh, ensure_ascii=False)


# =====================================================================  merge / main
def merge(harvests: list[Harvest]) -> Harvest:
    m = Harvest(None, [])
    statuses = []
    for h in harvests:
        m.genres.update(h.genres)
        for k, a in h.artists.items():
            if k in m.artists:
                m.artists[k]["genres"] |= a["genres"]
            else:
                m.artists[k] = a
        for k, p in h.places.items():
            if k in m.places:
                for f in ("parents", "classes", "superclasses", "names"):
                    if f in p:
                        m.places[k].setdefault(f, set()).update(p[f])
            else:
                m.places[k] = p
        m.labels.update(h.labels)
        m.works.extend(h.works)
        m.work_counts.update(h.work_counts)
        m.mb.update(h.mb)
        for k, ar in h.mb_areas.items():
            if k not in m.mb_areas or ar.get("resolved"):
                m.mb_areas[k] = ar
        m.errors.extend(h.errors)
        statuses.append(f"{','.join(h.genres) or '?'}: {h.mb_status}")
    seen = set()
    m.works = [w for w in m.works if not ((k := (w["artist"], w["work"], w["role"], w["place"])) in seen or seen.add(k))]
    m.mb_status = "; ".join(statuses)
    return m


def checkpoint(h: Harvest, path):
    net, h.net = h.net, None
    with open(path + ".tmp", "wb") as fh:
        pickle.dump(h, fh)
    os.replace(path + ".tmp", path)
    h.net = net


def harvest(net, cfg, tag):
    h = Harvest(net, cfg)
    path = os.path.join(OUT, f"harvest_{tag}.pkl")
    stages = [("Resolving genres", h.resolve_genres),
              ("Collecting artists", lambda: h.collect_artists(int(os.environ.get("MAX_ARTISTS_PER_GENRE", "1500")))),
              ("Artist details", h.artist_details),
              ("MusicBrainz sample", lambda: h.musicbrainz(int(os.environ.get("MB_PER_GENRE", "20")))),
              ("Places", h.harvest_places),
              ("Vocabulary labels", h.vocab_labels)]
    for name, fn in stages:
        t0 = time.time()
        log(name)
        try:
            fn()
        except Exception as e:   # keep going: a partial harvest is still informative
            h.errors.append(f"stage '{name}' failed: {e!r}")
            log("STAGE FAILED", name, repr(e))
        log(f"{name}: {time.time() - t0:.0f}s")
        checkpoint(h, path)
    return h


def build(h: Harvest, started):
    log("Classifying places")
    classify_places(h.places)
    log("Loading database")
    db = Loader(os.path.join(OUT, "melomundi_pilot.sqlite")).load(h)
    md = report(db, h, started)
    with open(os.path.join(OUT, "coverage.md"), "w", encoding="utf-8") as fh:
        fh.write(md)
    write_extras(db, OUT)
    print(md)
    return db


def main(net: Net | None = None):
    """PILOT_STAGE=harvest  harvest the selected genres to output/harvest_<tag>.pkl
       PILOT_STAGE=build    merge every harvest_*.pkl under PILOT_IN (default OUT) and build the database
       (unset)              both, in one process"""
    started = time.time()
    os.makedirs(OUT, exist_ok=True)
    with open(os.path.join(HERE, "genres.json"), encoding="utf-8") as fh:
        cfg = json.load(fh)
    sel = [s.strip() for s in os.environ.get("PILOT_GENRES", "").split(",") if s.strip()]
    if sel:
        cfg = [g for g in cfg if g["key"] in sel]
    stage = os.environ.get("PILOT_STAGE", "")
    if stage == "build":
        src = os.environ.get("PILOT_IN", OUT)
        files = sorted(os.path.join(d, f) for d, _, fs in os.walk(src) for f in fs
                       if f.startswith("harvest_") and f.endswith(".pkl"))
        log(f"Merging {len(files)} harvests")
        hs = []
        for f in files:
            with open(f, "rb") as fh:
                hs.append(pickle.load(fh))
        db = build(merge(hs), started)
    else:
        tag = "_".join(g["key"] for g in cfg) if len(cfg) <= 3 else "all"
        h = harvest(net or Net(), cfg, tag)
        db = build(h, started) if stage != "harvest" else None
    log("done")
    return db


if __name__ == "__main__":
    main()
