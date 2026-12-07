#!/usr/bin/env python3
"""Melomundi harvest stage: Wikidata (+ optional MusicBrainz sample) -> harvest_<tag>.json.gz

The harvest is disposable: it can be re-run at any time. Permanent, hand-made data lives
in curation/ and is merged in by build.py.

Environment variables
  PILOT_OUT              output directory (default ./output)
  PILOT_GENRES           comma-separated genre keys from genres.json (default: all), or
                         "@curation": only the Wikidata items curation files refer to, or
                         "@organisations": every escola de samba / gharana (organisations.json)
                         and the people linked to them
  MAX_ARTISTS_PER_GENRE  cap per genre, highest-sitelink artists first (default 1500)
  MB_PER_GENRE           artists per genre to enrich from MusicBrainz (default 0)
"""
from __future__ import annotations

import glob
import gzip
import json
import os
import pickle
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

import edtf
import extract
import wikitext
from collections import Counter, defaultdict
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
OUT = os.environ.get("PILOT_OUT", os.path.join(REPO, "output"))
SCHEMA = os.path.join(REPO, "schema", "melomundi.sql")
UA = "Melomundi/0.5 (https://github.com/chillipalmer/melomundi; open-data pilot)"
WDQS = "https://query.wikidata.org/sparql"
MBWS = "https://musicbrainz.org/ws/2/"
WD = "http://www.wikidata.org/entity/"
BATCH = 200
NAME_LANGS = ["en", "mul", "pt", "es", "fr", "it", "de", "el", "ja", "ar", "ur", "hi", "pa", "yo", "zh", "kea"]
TODAY = datetime.now(timezone.utc).date().isoformat()

PRECISION_RANK = {"site": 1, "neighbourhood": 2, "locality": 3, "region": 4, "country": 5, "unknown": 9}
PRECISIONS = ["site", "neighbourhood", "locality", "region", "country", "unknown"]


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
        self.last = {"wd": 0.0, "mb": 0.0, "wiki": 0.0, "wdapi": 0.0, "pv": 0.0}
        self.interval = {"wd": 1.0, "mb": 1.15, "wiki": 0.5, "wdapi": 0.25, "pv": 0.55}   # Wikimedia allows ~100 page-view requests a minute per job
        self.lock = threading.Lock()

    def _get_json(self, host, url, data=None, headers=None, tries=6):
        last_err = None
        timeouts = 0
        for attempt in range(tries):
            with self.lock:                       # reserve the next free slot for this host (thread-safe)
                slot = max(time.time(), self.last[host] + self.interval[host])
                self.last[host] = slot
            if slot > time.time():
                time.sleep(slot - time.time())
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
                if e.code in (429, 502, 503):     # throttling / gateway hiccup: back off and keep trying
                    ra = e.headers.get("Retry-After") if e.headers else None
                    delay = float(ra) if ra and ra.strip().isdigit() else min(60, 3 * 2 ** attempt)
                    last_err = f"HTTP {e.code}"
                elif e.code in (500, 504):        # usually a query timeout: retrying rarely helps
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

    def wd_search(self, term: str, limit: int = 500) -> list[str]:
        """Item ids whose labels/aliases/descriptions match a term (Wikidata's search index)."""
        url = "https://www.wikidata.org/w/api.php?" + urllib.parse.urlencode(
            {"action": "query", "list": "search", "srsearch": term, "srnamespace": 0,
             "srlimit": min(limit, 500), "format": "json"})
        res = self._get_json("wd", url, headers={"Accept": "application/json"}) or {}
        return [x["title"] for x in res.get("query", {}).get("search", []) if re.fullmatch(r"Q\d+", x["title"])]

    def wd_entities(self, name: str, lang: str = "en", limit: int = 10) -> list[dict]:
        """Wikidata items whose label or alias matches a name (wbsearchentities)."""
        url = "https://www.wikidata.org/w/api.php?" + urllib.parse.urlencode(
            {"action": "wbsearchentities", "search": name, "language": lang, "uselang": lang,
             "type": "item", "limit": limit, "format": "json"})
        res = self._get_json("wdapi", url, headers={"Accept": "application/json"}) or {}
        return res.get("search", [])

    def pageviews(self, project: str, title: str, start: str, end: str) -> int:
        """Human (non-bot) page views of one article, all access methods, start..end (YYYYMMDD)."""
        t = urllib.parse.quote(title.replace(" ", "_"), safe="")
        url = (f"https://wikimedia.org/api/rest_v1/metrics/pageviews/per-article/{project}/all-access/user/"
               f"{t}/monthly/{start}00/{end}00")
        res = self._get_json("pv", url, headers={"Accept": "application/json"})
        return sum(i.get("views", 0) for i in (res or {}).get("items", []))

    def wiki(self, lang: str, **params) -> dict:
        params.update(format="json", formatversion=2)
        url = f"https://{lang}.wikipedia.org/w/api.php?" + urllib.parse.urlencode(params)
        return self._get_json("wiki", url, headers={"Accept": "application/json"}) or {}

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
    (r"\badministrative region of the federal district\b", "locality"),   # Brasília's satellite cities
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


# Organisation types, from Wikidata class labels (own class, then superclass). Rules are
# tried in order; a rule mapping to None marks classes to ignore (honour academies).
ORG_RULES = [(re.compile(rx), t) for rx, t in [
    (r"samba school|escola de samba|gr[eê]mio recreativo", "samba_school"),
    (r"\bgharana\b", "gharana"),
    (r"record label|record company|phonograph company|recording company", "record_label"),
    (r"radio station|radio network|radio broadcaster|broadcaster|broadcasting (company|organi[sz]ation)", "radio_station"),
    (r"orchestra|philharmonic|symphon", "orchestra"),
    (r"academy of (sciences?|letters|arts and letters|fine arts|medicine)|national academy|learned society", None),
    (r"conservator|music school|school of music|music academy|academy of music|music college|"
     r"college of music|institute of music|music institute|\bacademy\b", "academy"),
    (r"\bbloco\b|\brancho\b|cord[aã]o|sociedade|social club|music club|samba club|"
     r"cultural (center|centre|association)|\bclub\b", "club"),
]]


def classify_org(labels) -> str | None:
    best = None
    for lab in labels:
        l = (lab or "").lower()
        for i, (rx, t) in enumerate(ORG_RULES):
            if rx.search(l):
                if t is not None and (best is None or i < best[0]):
                    best = (i, t)
                break
    return best[1] if best else None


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
        self.extra_places = set()        # Wikidata places referenced by curation files
        self.orgs = {}                   # qid -> organisation dict
        self.wiki = {}                   # qid -> Wikipedia article: title, revid, infobox params, lead…
        self.wiki_titles = {}            # "lang:Title" -> qid, for links found in articles
        self.articles = {}               # artist qid -> {lang: {title, revid, sentences}}
        self.seed = {}                   # seed name -> how it was resolved to a Wikidata item
        self.pageviews = {}              # qid -> {project: [title, views]}
        self.pageview_window = None      # (first day, last day) counted by the latest fame() call
        self.pageview_windows = {}       # qid -> (first day, last day) its views cover
        self._nongroup = set()
        self.group_classes = {"Q215380", "Q2088357"}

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
            types, sl = defaultdict(set), {}
            for r in rows:
                types[val(r, "a")].add(val(r, "type"))
                sl[val(r, "a")] = int(val(r, "sl") or 0)
            kinds = self._kinds(types)
            ranked = sorted(kinds, key=lambda a: -sl[a])[:cap]
            g["artists"] = ranked
            g["artists_found"] = len(kinds)
            for a in ranked:
                self._add_artist(a, kinds[a], sl[a]).get("genres").add(key)
            log(f"  {key}: {len(kinds)} artists of {len(types)} tagged items (keeping {len(ranked)})")

    def collect_listed(self, qids):
        """Artists named in curation files, whatever their genre."""
        types = defaultdict(set)
        for batch in chunks(sorted(qids)):
            self._run(f"""SELECT ?a ?type WHERE {{ {values_clause('a', batch)} ?a wdt:P31 ?type }}""",
                      lambda r: types[val(r, "a")].add(val(r, "type")))
        kinds = self._kinds(types)
        for a in qids:
            self._add_artist(a, kinds.get(a, "other"), 0)
        log(f"  {len(qids)} artists listed by curation files")

    def _kinds(self, types: dict[str, set]) -> dict[str, str]:
        unknown = {t for ts in types.values() for t in ts} - self.group_classes - {"Q5"} - self._nongroup
        for batch in chunks(sorted(unknown)):
            try:
                res = self.net.sparql(f"""SELECT ?t WHERE {{ {values_clause('t', batch)}
                    VALUES ?gc {{ wd:Q215380 wd:Q2088357 }} ?t wdt:P279* ?gc }}""")
            except Exception as e:
                self.errors.append(f"group classes: {e}")
                res = []
            found = {val(r, "t") for r in res}
            self.group_classes |= found
            self._nongroup |= set(batch) - found
        out = {}
        for a, ts in types.items():
            if "Q5" in ts:
                out[a] = "person"
            elif ts & self.group_classes:
                out[a] = "group"
        return out

    def _add_artist(self, a, kind, sitelinks):
        return self.artists.setdefault(a, {"kind": kind, "sitelinks": sitelinks, "genres": set(),
                                           "names": set(), "dates": {}, "stmts": defaultdict(list),
                                           "ids": defaultdict(set)})

    # ---------------------------------------------------------------- artist details
    ITEM_PROPS = {"P19": "born", "P20": "died", "P740": "formed", "P551": "lived", "P937": "active",
                  "P27": "citizenship", "P495": "origin", "P136": "genre", "P1303": "instrument",
                  "P1412": "language", "P103": "native_language", "P527": "has_member",
                  "P463": "member_of", "P1066": "student_of", "P802": "student", "P737": "influenced_by",
                  "P69": "educated_at", "P108": "employer", "P264": "record_label", "P1416": "affiliation",
                  "P135": "movement"}
    AFFIL_PROPS = ("P463", "P69", "P108", "P264", "P1416", "P135")
    ORG_PROPS = ("P159", "P740", "P131", "P17", "P495", "P112", "P749", "P1365", "P527", "P3342")
    CONNECTION_PROPS = ("P527", "P463", "P1066", "P802", "P737")
    MAX_CONNECTED = 3000
    ID_PROPS = {"P18": "commons_image", "P434": "musicbrainz", "P1953": "discogs", "P1902": "spotify",
                "P2850": "apple_music", "P2722": "deezer", "P2397": "youtube", "P1728": "allmusic"}

    def connected_artists(self):
        """Artists outside the genre lists that harvested artists are connected to
        (teachers, students, influences, groups, members): fetch them too, one hop out."""
        targets = set()
        for a in list(self.artists.values()):
            for prop in self.CONNECTION_PROPS:
                targets.update(s["v"] for s in a["stmts"].get(prop, []))
        targets -= set(self.artists)
        targets = sorted(targets)[:self.MAX_CONNECTED]
        if not targets:
            return
        types = defaultdict(set)
        for batch in chunks(targets):
            self._run(f"""SELECT ?a ?type WHERE {{ {values_clause('a', batch)} ?a wdt:P31 ?type }}""",
                      lambda r: types[val(r, "a")].add(val(r, "type")))
        kinds = self._kinds(types)       # drops organisations, academies, parties…
        new = sorted(kinds)
        for q in new:
            self._add_artist(q, kinds[q], 0)["connected_only"] = True
        log(f"  {len(targets)} connected items, {len(new)} of them people or groups")
        self.artist_details(new)

    # ---------------------------------------------------------------- organisations
    @staticmethod
    def _new_org(t):
        return {"type": t, "names": set(), "stmts": defaultdict(list), "dates": {}, "lat": None,
                "lon": None, "ids": defaultdict(set), "detailed": False}

    def _classify_and_add_orgs(self, qids, fallback=None):
        """Keep the items whose classes make them one of the organisation types."""
        classes = defaultdict(set)
        for batch in chunks(qids):
            self._run(f"""SELECT ?o ?cl WHERE {{ {values_clause('o', batch)}
                          ?o wdt:P31 ?c . ?c rdfs:label ?cl FILTER(LANG(?cl) = "en") }}""",
                      lambda r: classes[val(r, "o")].add(val(r, "cl")))
        unmatched = [q for q in qids if not classify_org(classes[q])]
        for batch in chunks(unmatched):
            self._run(f"""SELECT ?o ?cl WHERE {{ {values_clause('o', batch)}
                          ?o wdt:P31/wdt:P279 ?c . ?c rdfs:label ?cl FILTER(LANG(?cl) = "en") }}""",
                      lambda r: classes[val(r, "o")].add(val(r, "cl")))
        added = Counter()
        for q in qids:
            t = classify_org(classes[q]) or fallback
            if t and q not in self.orgs:
                self.orgs[q] = self._new_org(t)
                added[t] += 1
        return added

    def organisations(self):
        """Organisations the harvested artists are affiliated with."""
        cand = set()
        for a in self.artists.values():
            for p in self.AFFIL_PROPS:
                cand.update(s["v"] for s in a["stmts"].get(p, []))
        cand = sorted(cand - set(self.artists) - set(self.orgs))
        added = self._classify_and_add_orgs(cand)
        log(f"  {len(cand)} affiliation targets; kept {dict(added)}")
        self.org_details([q for q, o in self.orgs.items() if not o["detailed"]])

    def discover_organisations(self, cfg, max_people=3000):
        """Every escola de samba / gharana in Wikidata, and the people linked to them."""
        for oc in cfg:
            if not oc.get("discover_all"):
                continue
            variants = {v for l in oc["class_labels"] for v in (l, l.lower(), l[:1].upper() + l[1:])}
            labs = " ".join(json.dumps(l) + "@en" for l in sorted(variants))
            rows = []
            self._run(f"""SELECT DISTINCT ?o WHERE {{ VALUES ?l {{ {labs} }} ?c rdfs:label ?l .
                          ?o wdt:P31/wdt:P279* ?c . }}""", rows.append)
            for r in rows:
                self.orgs.setdefault(val(r, "o"), self._new_org(oc["type"]))
            found = len(rows)
            # Name search for items not typed with the class (e.g. most gharanas): keep those
            # whose English label matches the pattern, and that are not people.
            if oc.get("search"):
                hits = []
                try:
                    hits = self.net.wd_search(oc["search"])
                except Exception as e:
                    self.errors.append(f"search {oc['search']!r}: {e}")
                hits = sorted(set(hits) - set(self.orgs))
                rx = re.compile(oc.get("label_pattern", "."), re.I)
                for batch in chunks(hits):
                    self._run(f"""SELECT ?o ?l WHERE {{ {values_clause('o', batch)}
                        ?o rdfs:label ?l FILTER(LANG(?l) = "en")
                        FILTER NOT EXISTS {{ VALUES ?no {{ wd:Q5 wd:Q11424 wd:Q5398426 wd:Q4167836 wd:Q4167410 wd:Q13406463 }} ?o wdt:P31 ?no }} }}""",
                              lambda r: rx.search(val(r, "l") or "") and
                              self.orgs.setdefault(val(r, "o"), self._new_org(oc["type"])))
                found = sum(1 for o in self.orgs.values() if o["type"] == oc["type"])
            log(f"  {oc['type']}: {len(rows)} typed in Wikidata, {found} including name search")
        targets = sorted(q for q, o in self.orgs.items() if o["type"] in {c["type"] for c in cfg})
        people = set()
        for batch in chunks(targets):
            self._run(f"""SELECT DISTINCT ?a WHERE {{ {values_clause('o', batch)}
                {{ VALUES ?p {{ wdt:P463 wdt:P1416 wdt:P135 wdt:P69 wdt:P108 }} ?a ?p ?o . }}
                UNION {{ VALUES ?p2 {{ wdt:P527 wdt:P3342 wdt:P112 }} ?o ?p2 ?a . }}
                ?a wdt:P31 wd:Q5 . }}""", lambda r: people.add(val(r, "a")))
        new = sorted(people - set(self.artists))[:max_people]
        for q in new:
            self._add_artist(q, "person", 0)["connected_only"] = True
        log(f"  {len(people)} people linked to them ({len(new)} new)")
        self.artist_details(new)

    def org_details(self, qids):
        langs = ",".join(json.dumps(l) for l in NAME_LANGS)
        pairs = " ".join(f"(p:{p} ps:{p} \"{p}\")" for p in self.ORG_PROPS)
        for i, batch in enumerate(chunks(qids)):
            log(f"  organisation batch {i + 1}/{(len(qids) + BATCH - 1) // BATCH}")
            vc = values_clause("o", batch)
            self._run(f"""SELECT ?o ?l ?t WHERE {{ {vc}
                {{ ?o rdfs:label ?l BIND("label" AS ?t) }} UNION {{ ?o skos:altLabel ?l BIND("alias" AS ?t) }}
                FILTER(LANG(?l) IN ({langs})) }}""",
                      lambda r: self.orgs[val(r, "o")]["names"].add((val(r, "l"), lang_of(r, "l"), val(r, "t"))))
            self._run(f"""SELECT ?o ?prop ?v ?start ?end ?pit WHERE {{ {vc}
                VALUES (?p ?ps ?prop) {{ {pairs} }}
                ?o ?p ?st . ?st ?ps ?v .
                FILTER NOT EXISTS {{ ?st wikibase:rank wikibase:DeprecatedRank }}
                OPTIONAL {{ ?st pq:P580 ?start }} OPTIONAL {{ ?st pq:P582 ?end }} OPTIONAL {{ ?st pq:P585 ?pit }}
                }}""", self._org_stmt)
            self._run(f"""SELECT ?o ?prop ?t ?prec WHERE {{ {vc}
                {{ ?o p:P571/psv:P571 ?n . ?n wikibase:timeValue ?t ; wikibase:timePrecision ?prec . BIND("P571" AS ?prop) }}
                UNION {{ ?o p:P576/psv:P576 ?n . ?n wikibase:timeValue ?t ; wikibase:timePrecision ?prec . BIND("P576" AS ?prop) }}
                }}""", self._org_date)
            self._run(f"""SELECT ?o ?lat ?lon WHERE {{ {vc}
                ?o p:P625/psv:P625 ?c . ?c wikibase:geoLatitude ?lat ; wikibase:geoLongitude ?lon }}""", self._org_coord)
            self._run(f"""SELECT ?o ?prop ?v WHERE {{ {vc}
                VALUES (?p ?prop) {{ (wdt:P856 "website") (wdt:P18 "commons_image") (wdt:P154 "commons_logo") }}
                ?o ?p ?v . }}""", lambda r: self.orgs[val(r, "o")]["ids"][val(r, "prop")].add(val(r, "v")))
            for q in batch:
                self.orgs[q]["detailed"] = True

    def _org_stmt(self, r):
        v = val(r, "v")
        if v and re.fullmatch(r"Q\d+", v):
            self.orgs[val(r, "o")]["stmts"][val(r, "prop")].append(
                {"v": v, "start": val(r, "start"), "end": val(r, "end"), "pit": val(r, "pit")})

    def _org_date(self, r):
        d = edtf.from_wikidata(val(r, "t"), int(val(r, "prec") or 0))
        o = self.orgs[val(r, "o")]
        if d and (val(r, "prop") not in o["dates"] or _width(d) < _width(o["dates"][val(r, "prop")])):
            o["dates"][val(r, "prop")] = d

    def _org_coord(self, r):
        o = self.orgs[val(r, "o")]
        if o["lat"] is None:
            o["lat"], o["lon"] = float(val(r, "lat")), float(val(r, "lon"))

    # ---------------------------------------------------------------- Wikipedia
    ORG_KEYS = re.compile(r"^escola-(madrinha|m[ãa]e)$")
    LOCATION_KEYS = re.compile(r"bairro|sede|quadra|local|cidade|munic|endere|estado|zona|comunidade|"
                               r"origem|origin|morro|regi|pa[ií]s|country|city|town|location|headquarters")

    def wikipedia(self, qids, lang, prefixes=("Info/", "Info ", "Infobox"), keep_lead=False,
                  city_category=None, title_town=None):
        """Wikipedia article for each item: revision, infobox parameters, categories,
        optionally the lead; then resolve the places the infobox links to (or names)."""
        titles = {}
        for batch in chunks(sorted(qids)):
            self._run(f"""SELECT ?o ?t WHERE {{ {values_clause('o', batch)}
                ?a schema:about ?o ; schema:isPartOf <https://{lang}.wikipedia.org/> ; schema:name ?t }}""",
                      lambda r: titles.__setitem__(val(r, "t"), val(r, "o")))
        log(f"  {len(titles)} of {len(qids)} have a {lang}.wikipedia article")
        for batch in chunks(sorted(titles), 50):
            pages, cont = {}, {}
            while True:
                try:
                    res = self.net.wiki(lang, action="query", prop="revisions|categories", rvprop="ids|content",
                                        rvslots="main", clshow="!hidden", cllimit="max", redirects=1,
                                        titles="|".join(batch), **cont)
                except Exception as e:
                    self.errors.append(f"{lang}.wikipedia: {e}")
                    break
                back = _title_map(res, batch)
                for p in res.get("query", {}).get("pages", []):
                    asked = back.get(p.get("title")) or [p.get("title")]
                    q = next((titles[a] for a in asked if a in titles), None)
                    if not q:
                        continue
                    e = pages.setdefault(q, {"lang": lang, "title": p["title"], "categories": []})
                    if p.get("revisions"):
                        rev = p["revisions"][0]
                        e["revid"] = rev["revid"]
                        e["text"] = rev["slots"]["main"]["content"]
                    e["categories"] += [c["title"].split(":", 1)[-1] for c in p.get("categories", [])]
                if "continue" not in res:
                    break
                cont = {k: v for k, v in res["continue"].items()}
            for q, e in pages.items():
                text = e.pop("text", "")
                box = wikitext.infobox(text, prefixes) if text else None
                e["template"], e["params"] = (box[0], box[1]) if box else (None, {})
                if keep_lead:
                    e["lead"] = wikitext.lead(text)
                e["cities"] = sorted({re.sub(r"^cidade (?:de|do|da) ", "", m.group(1)) for c in e["categories"]
                                      for m in [re.match(city_category, c) if city_category else None] if m})
                e["candidates"] = self._location_candidates(e, title_town)
                self.wiki[q] = e
        # resolve candidate titles to Wikidata items
        wanted = sorted({t for e in self.wiki.values() if e["lang"] == lang
                         for ts in e["candidates"].values() for t in ts} - {k.split(":", 1)[1] for k in self.wiki_titles})
        for batch in chunks(wanted, 50):
            try:
                res = self.net.wiki(lang, action="query", prop="pageprops", ppprop="wikibase_item|disambiguation",
                                    redirects=1, titles="|".join(batch))
            except Exception as e:
                self.errors.append(f"{lang}.wikipedia links: {e}")
                continue
            back = _title_map(res, batch)
            for p in res.get("query", {}).get("pages", []):
                item = (p.get("pageprops") or {}).get("wikibase_item")
                if item and "disambiguation" not in (p.get("pageprops") or {}):
                    for a in back.get(p["title"]) or [p["title"]]:
                        self.wiki_titles[f"{lang}:{a}"] = item
        resolved = {self.wiki_titles[f"{lang}:{t}"] for e in self.wiki.values() if e["lang"] == lang
                    for k, ts in e["candidates"].items() if not self.ORG_KEYS.match(k)
                    for t in ts if f"{lang}:{t}" in self.wiki_titles}
        self.extra_places |= resolved
        with_box = sum(1 for e in self.wiki.values() if e["lang"] == lang and e["params"])
        log(f"  {with_box} with an infobox; {len(resolved)} linked places resolved")

    def artist_articles(self, langs, qids=None, max_per_lang=2000):
        """Statements about birthplaces, residences, teachers and collaborators in artists'
        Wikipedia articles (one per language), with the pages they link to resolved."""
        qids = sorted(qids if qids is not None else
                      [q for q, a in self.artists.items() if a["genres"]])[:max_per_lang]
        for lang in langs:
            titles = {}
            for batch in chunks(qids):
                self._run(f"""SELECT ?o ?t WHERE {{ {values_clause('o', batch)}
                    ?a schema:about ?o ; schema:isPartOf <https://{lang}.wikipedia.org/> ; schema:name ?t }}""",
                          lambda r: titles.__setitem__(val(r, "t"), val(r, "o")))
            n_sent = 0
            for batch in chunks(sorted(titles), 50):
                try:
                    res = self.net.wiki(lang, action="query", prop="revisions", rvprop="ids|content",
                                        rvslots="main", redirects=1, titles="|".join(batch))
                except Exception as e:
                    self.errors.append(f"{lang}.wikipedia articles: {e}")
                    continue
                back = _title_map(res, batch)
                for p in res.get("query", {}).get("pages", []):
                    asked = back.get(p.get("title")) or [p.get("title")]
                    q = next((titles[a] for a in asked if a in titles), None)
                    if not q or not p.get("revisions"):
                        continue
                    rev = p["revisions"][0]
                    found = extract.extract(rev["slots"]["main"]["content"], lang)
                    if found:
                        self.articles.setdefault(q, {})[lang] = {"title": p["title"], "revid": rev["revid"],
                                                                 "sentences": found}
                        n_sent += len(found)
            # resolve the linked pages
            wanted = sorted({lk["title"] for a in self.articles.values() if lang in a
                             for s_ in a[lang]["sentences"] for lk in s_["links"]}
                            - {k.split(":", 1)[1] for k in self.wiki_titles if k.startswith(lang + ":")})
            for batch in chunks(wanted, 50):
                try:
                    res = self.net.wiki(lang, action="query", prop="pageprops", ppprop="wikibase_item|disambiguation",
                                        redirects=1, titles="|".join(batch))
                except Exception as e:
                    self.errors.append(f"{lang}.wikipedia links: {e}")
                    continue
                back = _title_map(res, batch)
                for p in res.get("query", {}).get("pages", []):
                    props = p.get("pageprops") or {}
                    if props.get("wikibase_item") and "disambiguation" not in props:
                        for a in back.get(p["title"]) or [p["title"]]:
                            self.wiki_titles[f"{lang}:{a}"] = props["wikibase_item"]
            places = {self.wiki_titles[f"{lang}:{lk['title']}"] for a in self.articles.values() if lang in a
                      for s_ in a[lang]["sentences"] for lk in s_["links"]
                      if lk["kind"] in extract.PLACE_KINDS and f"{lang}:{lk['title']}" in self.wiki_titles}
            self.extra_places |= places - set(self.artists) - set(self.orgs)
            log(f"  {lang}: {len(titles)} articles, {n_sent} statements, {len(places)} linked places")

    # ---------------------------------------------------------------- seed musicians
    MUSIC_OCCUPATIONS = "wd:Q822146 wd:Q639669 wd:Q177220 wd:Q36834 wd:Q753110 wd:Q488205 wd:Q158852 wd:Q130857 wd:Q183945 wd:Q2252262"

    @staticmethod
    def _norm(s):
        import unicodedata
        s = unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode().lower()
        s = re.sub(r"^the\s+", "", s)
        return re.sub(r"[^a-z0-9]+", "", s)

    def seed_musicians(self, rows):
        """Resolve seed names to Wikidata items (or take the confirmed id), then fetch them.
        Status: confirmed (id given), ok, ambiguous (another musical item matching the name equally
        well is at least half as well known), inexact (no exact name match), unverified (exact name,
        but not recorded as a musician), unresolved. An item whose label is the name outranks one
        that only has it as an alias.
        Pass 1 searches English (and 'mul') labels; names left without a musical candidate get
        pass 2: other-language label search, full-text search and an exact label/alias lookup."""
        cands = defaultdict(list)
        info = {}

        def add(name, hits):
            for h in hits:
                if re.fullmatch(r"Q\d+", h.get("id", "")):
                    cands[name].append(h)          # the same item may come from several searches

        def describe(ids):
            ids = sorted(set(ids) - set(info))
            for batch in chunks(ids, 150):
                self._run(f"""SELECT ?c ?l ?d ?sl ?human ?mus ?grp WHERE {{ {values_clause('c', batch)}
                    OPTIONAL {{ ?c rdfs:label ?le FILTER(LANG(?le) = "en") }}
                    OPTIONAL {{ ?c rdfs:label ?lm FILTER(LANG(?lm) = "mul") }}
                    BIND(COALESCE(?le, ?lm) AS ?l)
                    OPTIONAL {{ ?c schema:description ?d FILTER(LANG(?d) = "en") }}
                    OPTIONAL {{ ?c wikibase:sitelinks ?sl }}
                    BIND(EXISTS {{ ?c wdt:P31 wd:Q5 }} AS ?human)
                    BIND((EXISTS {{ VALUES ?o {{ {self.MUSIC_OCCUPATIONS} }} ?c wdt:P106/wdt:P279* ?o }}
                          || EXISTS {{ ?c wdt:P1303 [] }} || EXISTS {{ ?c wdt:P412 [] }} || EXISTS {{ ?c wdt:P264 [] }}) AS ?mus)
                    BIND(EXISTS {{ VALUES ?g {{ wd:Q215380 wd:Q2088357 }} ?c wdt:P31/wdt:P279* ?g }} AS ?grp)
                  }}""", lambda r: info.setdefault(val(r, "c"), {
                    "label": val(r, "l"), "description": val(r, "d"), "sitelinks": int(val(r, "sl") or 0),
                    "human": val(r, "human") == "true", "music": val(r, "mus") == "true",
                    "group": val(r, "grp") == "true"}))

        def tier(name, h, i):
            """2: the name is the item's label; 1: one of its aliases; 0: neither (a looser match)."""
            same = lambda t: bool(t) and self._norm(t) == self._norm(name)
            m = h.get("match") or {}
            t = h.get("tier", 0)
            if same(m.get("text")):
                t = max(t, 2 if m.get("type") == "label" else 1)
            if same(h.get("label")) or same(i["label"]):
                t = max(t, 2)
            if any(same(a) for a in h.get("aliases") or []):
                t = max(t, 1)
            return t

        def ranked(name, test):
            best = {}
            for h in cands.get(name, []):
                i = info.get(h["id"])
                if i and test(i):
                    t = tier(name, h, i)
                    if t >= best.get(h["id"], (-1,))[0]:
                        best[h["id"]] = (t, i["sitelinks"], h["id"], i)
            return sorted(best.values(), key=lambda m: (-m[0], -m[1]))

        def musical(name):
            return ranked(name, lambda i: (i["human"] and i["music"]) or i["group"])

        todo = [r["name"] for r in rows if not r.get("wikidata")]
        for name in todo:                                            # pass 1
            try:
                add(name, self.net.wd_entities(name))
            except Exception as e:
                self.errors.append(f"seed search {name!r}: {e}")
        describe(h["id"] for hs in cands.values() for h in hs)
        retry = [n for n in todo if not musical(n)]
        for name in retry:                                           # pass 2
            for lang in ("pt", "es", "fr", "de", "it"):
                try:
                    add(name, self.net.wd_entities(name, lang=lang))
                except Exception as e:
                    self.errors.append(f"seed search {name!r} ({lang}): {e}")
            try:
                add(name, [{"id": q} for q in self.net.wd_search(name, limit=20)])
            except Exception as e:
                self.errors.append(f"seed full-text search {name!r}: {e}")
        for batch in chunks(retry, 40):                              # exact label or alias, any harvested language
            vals = " ".join(f"{json.dumps(n)}@{l}" for n in batch for l in NAME_LANGS)
            self._run(f"""SELECT ?c ?n ?t WHERE {{ VALUES ?n {{ {vals} }}
                            {{ ?c rdfs:label ?n BIND(2 AS ?t) }} UNION {{ ?c skos:altLabel ?n BIND(1 AS ?t) }} }} LIMIT 4000""",
                      lambda r: add(val(r, "n"), [{"id": val(r, "c"), "tier": int(val(r, "t"))}]))
        describe(h["id"] for n in retry for h in cands[n])
        if retry:
            log(f"  second pass for {len(retry)} names: {sum(1 for n in retry if musical(n))} now have a candidate")
        chosen = {}
        for r in rows:
            name = r["name"]
            if r.get("wikidata"):
                q = r["wikidata"][3:]
                self.seed[name] = {"genres": r["genres"], "qid": q, "status": "confirmed"}
                chosen[q] = None
                continue
            ms = musical(name)
            unverified = False
            if not ms:
                # a person with exactly this name whom Wikidata doesn't record as a musician (e.g. a lyricist
                # recorded only as a poet): proposed, but flagged for review
                ms = [m for m in ranked(name, lambda i: i["human"]) if m[0] >= 1]
                unverified = bool(ms)
            if not ms:
                self.seed[name] = {"genres": r["genres"], "qid": None, "status": "unresolved",
                                   "alternatives": sorted({h.get("id") for h in cands.get(name, [])})[:5]}
                continue
            t, sl, q, i = ms[0]
            rivals = [m for m in ms[1:] if m[0] == t and m[1] >= 0.5 * max(sl, 1)]
            status = ("unverified" if unverified else "ok" if t >= 1 and not rivals
                      else "ambiguous" if t >= 1 else "inexact")
            self.seed[name] = {"genres": r["genres"], "qid": q, "status": status, "label": i["label"],
                               "description": i["description"], "sitelinks": sl,
                               "alternatives": [f"{m[2]} {m[3]['label'] or ''} ({m[3]['description'] or ''}, {m[1]})"
                                                for m in ms[1:4]]}
            chosen[q] = "group" if (i["group"] and not i["human"]) else "person"
        # fetch everything about the chosen items
        need_kind = [q for q, k in chosen.items() if k is None and q not in self.artists]
        types = defaultdict(set)
        for batch in chunks(need_kind):
            self._run(f"""SELECT ?a ?type WHERE {{ {values_clause('a', batch)} ?a wdt:P31 ?type }}""",
                      lambda r: types[val(r, "a")].add(val(r, "type")))
        kinds = self._kinds(types)
        new = []
        for q, k in sorted(chosen.items()):
            if q not in self.artists:
                self._add_artist(q, k or kinds.get(q, "other"), 0)
                new.append(q)
        st = Counter(e["status"] for e in self.seed.values())
        log(f"  {len(rows)} seed names: {dict(st)}; {len(new)} artists to fetch")
        self.artist_details(new)

    def fame(self, qids):
        """All-time human page views of each item's Wikipedia articles, every language edition.
        Per-article counts exist from July 2015; the window ends with the last complete month."""
        import datetime as dt
        today = dt.date.today()
        end = today.replace(day=1) - dt.timedelta(days=1)
        start = dt.date(2015, 7, 1)
        self.pageview_window = (start.isoformat(), end.isoformat())
        arts = defaultdict(list)
        for batch in chunks(sorted(qids)):
            self._run(f"""SELECT ?o ?site ?t WHERE {{ {values_clause('o', batch)}
                ?a schema:about ?o ; schema:isPartOf ?site ; schema:name ?t .
                FILTER(STRENDS(STR(?site), ".wikipedia.org/")) }}""",
                      lambda r: arts[val(r, "o")].append((re.sub(r"^https://|\.org/$", "", val(r, "site")), val(r, "t"))))
        from concurrent.futures import ThreadPoolExecutor
        jobs = [(q, project, title) for q in sorted(arts) for project, title in sorted(set(arts[q]))]
        a, b = start.strftime("%Y%m%d"), end.strftime("%Y%m%d")

        deadline = float(os.environ.get("HARVEST_DEADLINE", "0")) or None    # epoch seconds

        def one(job):
            q, project, title = job
            if deadline and time.time() > deadline:
                return job, None                         # out of time: left for the next run
            try:
                return job, self.net.pageviews(project, title, a, b)
            except Exception as e:
                return job, e
        got, unfinished = defaultdict(dict), set()
        with ThreadPoolExecutor(8) as pool:
            for (q, project, title), v in pool.map(one, jobs):
                if v is None:
                    unfinished.add(q)
                elif isinstance(v, Exception):
                    self.errors.append(f"pageviews {project}/{title}: {v}")
                else:
                    got[q][project] = [title, v]
        for q, pv in got.items():
            if q not in unfinished:                      # only complete counts are stored
                self.pageviews[q] = pv
                self.pageview_windows[q] = list(self.pageview_window)
        for q in qids:                                   # no Wikipedia article at all: measured, zero
            if q not in arts:
                self.pageviews[q] = {}
                self.pageview_windows[q] = list(self.pageview_window)
        if unfinished:
            log(f"  ran out of time: page views for {len(unfinished)} items left for the next run")
        log(f"  page views for {len(arts)} items, {len(jobs)} articles, {self.pageview_window[0]}..{self.pageview_window[1]}")

    def _location_candidates(self, e, title_town=None):
        """Titles that may name the places in location-like infobox fields: links first;
        for plain text, 'Name (City)' for the article's city categories, then 'Name'."""
        out = {}
        for k, v in e["params"].items():
            if self.ORG_KEYS.match(k):
                ts = wikitext.links(v)
                if ts:
                    out[k] = ts
                continue
            if not self.LOCATION_KEYS.search(k):
                continue
            ts = wikitext.links(v)
            if not ts:
                name = wikitext.plain(v).split(",")[0].strip()
                if name and len(name) < 60:
                    ts = [f"{name} ({c})" for c in e["cities"]] + [name]
            if ts:
                out[k] = ts
        if title_town:
            m = re.match(title_town, e["title"])
            if m:
                out["_title_town"] = [m.group(1).strip()]
        return out

    def artist_details(self, qids=None):
        qids = list(self.artists) if qids is None else list(qids)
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
        d = edtf.from_wikidata(val(r, "t"), int(val(r, "prec") or 0))
        if not d:
            return
        dates = self.artists[val(r, "item")]["dates"]
        cur = dates.get(val(r, "prop"))
        if not cur or _width(d) < _width(cur):      # keep the most precise value
            dates[val(r, "prop")] = d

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
                                "parents": set(), "parent_links": set(), "classes": set(),
                                "mb_area": (pl.get("area") or {}).get("id")})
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
        wanted.update(self.extra_places)
        for o in self.orgs.values():
            for prop in ("P159", "P740", "P131", "P17", "P495"):
                wanted.update(s["v"] for s in o["stmts"].get(prop, []))
        depth = 0
        while wanted and depth < 6:
            new = [q for q in wanted if q not in self.places]
            log(f"  places round {depth + 1}: {len(new)} to fetch")
            parents = set()
            for batch in chunks(new):
                for q in batch:
                    self.places[q] = {"label": None, "lat": None, "lon": None, "country": None,
                                      "parents": set(), "parent_links": set(), "classes": set(),
                                      "superclasses": set(), "inception": None, "dissolved": None,
                                      "names": set()}
                vc = values_clause("p", batch)
                self._run(f"""
                  SELECT ?p ?label ?lat ?lon ?inc ?dis WHERE {{ {vc}
                    OPTIONAL {{ ?p rdfs:label ?label FILTER(LANG(?label) = "en") }}
                    OPTIONAL {{ ?p p:P625/psv:P625 ?c . ?c wikibase:geoLatitude ?lat ; wikibase:geoLongitude ?lon }}
                    OPTIONAL {{ ?p wdt:P571 ?inc }} OPTIONAL {{ ?p wdt:P576 ?dis }}
                  }}""", self._place_row)
                self._run(f"""
                  SELECT ?p ?rel ?parent ?start ?end WHERE {{ {vc}
                    VALUES (?pp ?ps ?rel) {{ (p:P131 ps:P131 "admin") (p:P17 ps:P17 "country") }}
                    ?p ?pp ?st . ?st ?ps ?parent .
                    FILTER NOT EXISTS {{ ?st wikibase:rank wikibase:DeprecatedRank }}
                    OPTIONAL {{ ?st pq:P580 ?start }} OPTIONAL {{ ?st pq:P582 ?end }}
                  }}""", self._place_parent)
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
        # items linked from "born in"/"lived in" sentences can be people: they are not places
        for k in [k for k, p in self.places.items() if "human" in p.get("classes", ())]:
            del self.places[k]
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
                    "parent_links": set(), "classes": set(), "precision": MB_AREA_LEVEL.get(ar.get("type"), "unknown"),
                    "precision_fixed": True, "class_used": "MusicBrainz area: " + (ar.get("type") or "?")})
        for key, p in self.places.items():   # MB places: parent = their MB area's Wikidata place
            if key.startswith("mb:place:") and p.get("mb_area"):
                ar = self.mb_areas.get(p["mb_area"], {})
                par = ar["wikidata"] if ar.get("wikidata") else "mb:area:" + p["mb_area"]
                p["parents"] = {par}
                p["parent_links"] = {(par, "admin", None)}

    def _place_row(self, r):
        p = self.places[val(r, "p")]
        p["label"] = p["label"] or val(r, "label")
        if p["lat"] is None and val(r, "lat"):
            p["lat"], p["lon"] = float(val(r, "lat")), float(val(r, "lon"))
        p["inception"] = p["inception"] or _year(val(r, "inc"))
        p["dissolved"] = p["dissolved"] or _year(val(r, "dis"))

    def _place_parent(self, r):
        p = self.places[val(r, "p")]
        par, rel, start, end = val(r, "parent"), val(r, "rel"), val(r, "start"), val(r, "end")
        if not (par and re.fullmatch(r"Q\d+", par)):
            return
        p["parent_links"].add((par, rel, edtf.year_interval(start, end)))
        if rel == "admin":
            p["parents"].add(par)
        elif not end or not p["country"]:       # prefer a country link that has not ended
            p["country"] = par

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



def _width(e: str) -> float:
    lo, hi = edtf.bounds(e)
    if not lo or not hi:
        return float("inf")
    return (datetime.fromisoformat(hi) - datetime.fromisoformat(lo)).days


def _year(t):
    m = re.match(r"\+?(\d{4})-", t or "")     # four-digit CE years only
    return m.group(1) if m else None


def _f(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


# =====================================================================  stage entry point
def _title_map(res, asked):
    """Final page title -> list of the titles we asked for that lead to it (through
    normalisation and redirects; several asked titles can redirect to one page)."""
    q = res.get("query", {})
    step = {}
    for n in q.get("normalized", []):
        step[n["from"]] = n["to"]
    for r in q.get("redirects", []):
        step[r["from"]] = r["to"]
    out = defaultdict(list)
    for t in asked:
        final, seen = t, set()
        while final in step and final not in seen:
            seen.add(final)
            final = step[final]
        out[final].append(t)
    return out


# Harvests are saved as deterministic gzip JSON ("snapshots"): readable, independent of
# Python versions and of this code's classes, and identical bytes for identical data,
# so stored snapshots only change when Wikidata does.
SNAPSHOT_FORMAT = 1


def _enc(o):
    if isinstance(o, set):
        items = [_enc(x) for x in o]
        return {"__set__": sorted(items, key=lambda v: json.dumps(v, sort_keys=True, ensure_ascii=False))}
    if isinstance(o, tuple):
        return {"__tuple__": [_enc(x) for x in o]}
    if isinstance(o, dict):
        return {str(k): _enc(v) for k, v in sorted(o.items(), key=lambda kv: str(kv[0]))}
    if isinstance(o, list):
        return [_enc(x) for x in o]
    return o


def _dec(o):
    if isinstance(o, dict):
        if "__set__" in o:
            return {_dec(x) for x in o["__set__"]}
        if "__tuple__" in o:
            return tuple(_dec(x) for x in o["__tuple__"])
        return {k: _dec(v) for k, v in o.items()}
    if isinstance(o, list):
        return [_dec(x) for x in o]
    return o


def save_snapshot(h: Harvest, path):
    data = {"format": SNAPSHOT_FORMAT,
            "harvest": _enc({k: v for k, v in h.__dict__.items() if k != "net"})}
    raw = json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    with open(path + ".tmp", "wb") as fh:
        with gzip.GzipFile(fileobj=fh, mode="wb", mtime=0, filename="") as gz:
            gz.write(raw)
    os.replace(path + ".tmp", path)


def load_snapshot(path) -> Harvest:
    if path.endswith(".pkl"):                 # legacy format
        import __main__
        __main__.Harvest = getattr(__main__, "Harvest", Harvest)
        with open(path, "rb") as fh:
            return pickle.load(fh)
    with gzip.open(path, "rb") as fh:
        data = json.loads(fh.read())
    if data.get("format") != SNAPSHOT_FORMAT:
        raise ValueError(f"{path}: unsupported snapshot format {data.get('format')}")
    h = Harvest(None, [])
    h.__dict__.update(_dec(data["harvest"]))
    for coll in (h.artists, h.orgs):
        for x in coll.values():
            x["stmts"] = defaultdict(list, x.get("stmts", {}))
            x["ids"] = defaultdict(set, x.get("ids", {}))
    return h


def checkpoint(h: Harvest, path):
    save_snapshot(h, path)


def run(net: Net | None = None, genre_keys: list[str] | None = None, curation_dir: str | None = None) -> Harvest:
    """Harvest the given genres (or '@curation' / '@organisations'); write output/harvest_<tag>.json.gz."""
    os.makedirs(OUT, exist_ok=True)
    with open(os.path.join(HERE, "genres.json"), encoding="utf-8") as fh:
        cfg = json.load(fh)
    keys = genre_keys if genre_keys is not None else \
        [s.strip() for s in os.environ.get("PILOT_GENRES", "").split(",") if s.strip()]
    seed_shard = re.fullmatch(r"@seed(?::(\d+)/(\d+)(:fill)?|:(new))?", keys[0]) if len(keys) == 1 else None
    curated_only = keys == ["@curation"]
    orgs_only = keys == ["@organisations"]
    if keys and not (curated_only or orgs_only or seed_shard):
        cfg = [g for g in cfg if g["key"] in keys]
    h = Harvest(net or Net(), [] if (curated_only or orgs_only or seed_shard) else cfg)
    # lambdas, so they act on whichever harvest object `h` is when they run (@seed:new swaps it)
    tail = [("MusicBrainz sample", lambda: h.musicbrainz(int(os.environ.get("MB_PER_GENRE", "0")))),
            ("Places", lambda: h.harvest_places()),
            ("Vocabulary labels", lambda: h.vocab_labels())]
    if curated_only:
        import curation
        cur = curation.load(curation_dir or curation.DEFAULT_DIR)
        artists, places, orgs = cur.wikidata_refs()
        h.extra_places = places
        tag = "curation"
        typed = {k[3:]: o.get("type") for k, o in cur.organisations.items() if k.startswith("wd:")}

        def curated_orgs():
            for q in sorted(orgs):
                if typed.get(q):
                    h.orgs.setdefault(q, h._new_org(typed[q]))
            h._classify_and_add_orgs(sorted(set(orgs) - set(h.orgs)), fallback="other")
            h.org_details([q for q, o in h.orgs.items() if not o["detailed"]])
        stages = [("Curated artists", lambda: h.collect_listed(sorted(artists))),
                  ("Artist details", h.artist_details),
                  ("Curated organisations", curated_orgs)] + tail
    elif seed_shard:
        import curation
        cur = curation.load(curation_dir or curation.DEFAULT_DIR)
        k, n = int(seed_shard.group(1) or 0), int(seed_shard.group(2) or 1)
        prev_file = os.path.join(os.environ.get("PREVIOUS_HARVEST", ""), f"harvest_seed_{k}_of_{n}.json.gz")
        if seed_shard.group(3) and os.path.exists(prev_file):
            # finish a stored shard: page views for its artists that an earlier run didn't measure
            h = load_snapshot(prev_file)
            h.net = net or Net()
            todo = sorted({e["qid"] for e in h.seed.values() if e.get("qid")} - set(h.pageviews))
            log(f"  {len(todo)} artists in shard {k}/{n} without page views")
            tag = f"seed_{k}_of_{n}"
            stages = [("Page views", lambda: h.fame(todo))]
        elif seed_shard.group(4):
            # Only names not in the stored seed snapshots (or whose confirmed id changed). The result
            # accumulates in harvest_seed_added until the next full refresh re-measures everything.
            prev_dir = os.environ.get("PREVIOUS_HARVEST", "")
            known, added = {}, None
            for f in sorted(glob.glob(os.path.join(prev_dir, "harvest_seed_*.json.gz"))) if prev_dir else []:
                p = load_snapshot(f)
                known.update({nm: e.get("qid") for nm, e in p.seed.items()})
                if os.path.basename(f) == "harvest_seed_added.json.gz":
                    added = p
            if added is not None:
                added.net = h.net
                h = added
            # new names, names whose confirmed id changed, and names still unresolved (matching may improve)
            rows = [r for r in cur.seed if known.get(r["name"]) is None
                    or (r.get("wikidata") and r["wikidata"][3:] != known[r["name"]])]
            # also artists added earlier whose page views weren't finished (shards are finished by :fill)
            unmeasured = {e["qid"] for e in h.seed.values() if e.get("qid")} - set(h.pageviews) if added else set()
            log(f"  {len(rows)} seed names to look up (new, changed or unresolved); {len(unmeasured)} artists without page views")
            tag = "seed_added"
        else:
            rows = [r for i, r in enumerate(cur.seed) if i % n == k]
            tag = f"seed_{k}_of_{n}"
            unmeasured = set()
        if not (seed_shard.group(3) and os.path.exists(prev_file)):
            new_names = {r["name"] for r in rows}
            stages = [("Seed musicians", lambda: h.seed_musicians(rows))] + (tail if rows else []) + [
                ("Page views", lambda: h.fame(sorted(unmeasured - set(h.pageviews) | {
                    e["qid"] for nm, e in h.seed.items() if e.get("qid") and nm in new_names})))]
    elif orgs_only:
        with open(os.path.join(HERE, "organisations.json"), encoding="utf-8") as fh:
            ocfg = json.load(fh)
        tag = "organisations"
        stages = [("Discover organisations", lambda: h.discover_organisations(ocfg)),
                  ("Connected artists", h.connected_artists),
                  ("Organisations", h.organisations),
                  ("Wikipedia: escolas de samba (pt)", lambda: h.wikipedia(
                      [q for q, o in h.orgs.items() if o["type"] == "samba_school"], "pt",
                      city_category=r"Escolas de samba (?:de|do|da|dos|das) (.+)$")),
                  ("Wikipedia: gharanas (en)", lambda: h.wikipedia(
                      [q for q, o in h.orgs.items() if o["type"] == "gharana"], "en",
                      keep_lead=True, title_town=r"^(.+?)\s+gharana$"))] + tail
    else:
        tag = "_".join(g["key"] for g in cfg) if len(cfg) <= 3 else "all"
        stages = [("Resolving genres", h.resolve_genres),
                  ("Collecting artists", lambda: h.collect_artists(int(os.environ.get("MAX_ARTISTS_PER_GENRE", "1500")))),
                  ("Artist details", h.artist_details),
                  ("Connected artists", h.connected_artists),
                  ("Organisations", h.organisations),
                  ("Wikipedia articles", lambda: h.artist_articles(
                      sorted({l for g in cfg for l in g.get("wiki", ["en"])})))] + tail
    path = os.path.join(OUT, f"harvest_{tag}.json.gz")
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
    log(f"wrote {path}")
    return h


if __name__ == "__main__":
    run()
