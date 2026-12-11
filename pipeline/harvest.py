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
import seedmatch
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


def _km(a, b):
    import math
    la1, lo1, la2, lo2 = map(math.radians, (*a, *b))
    return 6371 * 2 * math.asin(math.sqrt(math.sin((la2 - la1) / 2) ** 2 +
                                          math.cos(la1) * math.cos(la2) * math.sin((lo2 - lo1) / 2) ** 2))


def chunks(seq, n=BATCH):
    seq = list(seq)
    for i in range(0, len(seq), n):
        yield seq[i:i + n]


# =====================================================================  network
class Net:
    """HTTP access with polite rate limiting and retry/backoff. Tests subclass this."""

    def __init__(self):
        self.last = {"wd": 0.0, "mb": 0.0, "wiki": 0.0, "wdapi": 0.0, "osm": 0.0, "cc": 0.0}
        # OpenStreetMap's public geocoder allows 1 request/s in total; up to six harvest jobs run at once
        self.interval = {"wd": 1.0, "mb": 1.15, "wiki": 0.5, "wdapi": 0.25, "osm": 6.0, "cc": 1.5}
        self.lock = threading.Lock()

    # acervo.casadochoro.com.br serves its certificate without the intermediate one. Browsers fetch
    # the missing intermediate from the address the certificate itself names (Authority
    # Information Access); this does the same, for this site only. Verification stays fully on:
    # the intermediate is only usable if it chains to a root this machine already trusts.
    CHAIN_COMPLETION_HOSTS = {"acervo.casadochoro.com.br"}
    _ssl_ctx = {}

    @classmethod
    def completed_chain(cls, hostname):
        import ssl
        import tempfile
        if hostname not in cls.CHAIN_COMPLETION_HOSTS:
            return None
        if hostname in cls._ssl_ctx:
            return cls._ssl_ctx[hostname]
        ctx = ssl.create_default_context()
        try:
            leaf = ssl.get_server_certificate((hostname, 443))
            with tempfile.NamedTemporaryFile("w", suffix=".pem", delete=False) as fh:
                fh.write(leaf)
            info = ssl._ssl._test_decode_cert(fh.name)
            os.unlink(fh.name)
            for issuer_url in info.get("caIssuers", ()):
                if issuer_url.startswith("http"):
                    with urllib.request.urlopen(issuer_url, timeout=30) as r:
                        der = r.read()
                    pem = der.decode() if der.startswith(b"-----") else ssl.DER_cert_to_PEM_cert(der)
                    ctx.load_verify_locations(cadata=pem)
        except Exception as e:
            log(f"  could not complete the certificate chain of {hostname}: {e!r}")
        cls._ssl_ctx[hostname] = ctx
        return ctx

    def page(self, host, url) -> str | None:
        """An HTML page (rate-limited like the JSON calls); None if it does not exist."""
        return self._get_json(host, url, parse=lambda r: r.read().decode("utf-8", "replace"))

    def _get_json(self, host, url, data=None, headers=None, tries=6, parse=json.load):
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
                ctx = self.completed_chain(urllib.parse.urlparse(url).hostname) if host == "cc" else None
                with urllib.request.urlopen(req, timeout=90, context=ctx) as r:
                    out = parse(r)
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

    def wd_api(self, **params) -> dict:
        """The Wikidata action API (wbgetentities and friends)."""
        params.update(format="json")
        url = "https://www.wikidata.org/w/api.php?" + urllib.parse.urlencode(params)
        return self._get_json("wdapi", url, headers={"Accept": "application/json"}) or {}

    def osm_search(self, **params) -> list:
        """OpenStreetMap Nominatim search (ODbL data; usage policy: ≤1 request/s, identifying user agent)."""
        params.update(format="jsonv2", namedetails=1, addressdetails=1)
        url = "https://nominatim.openstreetmap.org/search?" + urllib.parse.urlencode(params)
        return self._get_json("osm", url) or []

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
     r"terreiro|quilombo|ranch|hacienda|engenho|sugar mill|skyscraper|tower|arena|rink|field|"
     r"cultural cent(er|re)|swimming facility|amphitheat(er|re)|library|logradouro|beach|"
     r"festival|festival occurrence|festival edition)\b", "site"),
    (r"\burban district of (bavaria|north rhine|baden|hesse|lower saxony|saxony|thuringia|"
     r"rhineland|schleswig|brandenburg|mecklenburg|saarland|germany)", "locality"),   # kreisfreie Stadt
    # divisions named after, and standing for, their seat town; settlements filed under an odd class
    # (inside a city they are parts of it: see SEAT_DIVISION in classify_places)
    (r"\b(local government area of nigeria|district of turkey|amphoe|district of thailand|kecamatan|"
     r"district of indonesia|district of cambodia|district of mongolia|sum of mongolia|"
     r"district of costa rica|municipal unit of greece|urban okrug|unincorporated community|"
     r"urban district (of|in) (baden|bavaria|brandenburg|hesse|lower saxony|mecklenburg|north rhine|rhineland|saarland|"
     r"saxony|schleswig|thuringia|hamburg|bremen|berlin))", "locality"),   # a German kreisfreie Stadt: Leipzig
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
     r"island group|parish of louisiana|comarca|concelho|land|bundesland|peninsula|mountain|"
     r"mountain range|summit|hill|river delta|delta|sea|adjacent sea|drainage basin|desert|valley|"
     r"geographical feature|plateau|lake|bay|gulf)\b", "region"),
    (r"\b(district|parish|freguesia|zone|area|subdivision|sector|civil parish|"
     r"administrative territorial entity|census tract|ward)\b", "ambiguous"),
]
SEAT_DIVISION = re.compile(RULES[2][0])
RULES = [(re.compile(rx), lvl) for rx, lvl in RULES]


# classes of things linked as if they were places but are not: a fact placed at one is dropped
NOT_PLACE = re.compile(r"\b(record label|record company|business|enterprise|company|organi[sz]ation|"
                       r"agency|language|family name|given name|ethnic group|human population|people|nationality|"
                       r"painting|wine|ship|trademark|talent agency|book vendor|postal service|"
                       r"historiographical concept|toponym|police)\b")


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
            if re.search(r"\bstudios?\b|スタジオ|\bAssociated Independent Recording\b", p.get("label") or ""):
                p["precision"], p["class_used"] = "site", "studio (by name)"   # a studio filed as a business
            elif p.get("classes") and all(NOT_PLACE.search(c.lower()) for c in p["classes"]):
                p["not_place"] = True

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
        if p["precision"] == "locality" and SEAT_DIVISION.search((p.get("class_used") or "").lower()):
            if any(places[a]["precision"] in ("locality", "neighbourhood") for a, _ in ancestors(key)):
                p["precision"] = "neighbourhood"          # a kecamatan of Jakarta is a part of the city
                p["class_used"] += " [inside a locality]"
            continue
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
STREET_WORDS = re.compile(r"\b(street|st|road|rd|avenue|ave|av|lane|boulevard|blvd|drive|place|square|terrace|crescent|"
                          r"way|row|rua|rue|calle|avenida|travessa|ladeira|largo|praça|plaza|paseo|jirón|pasaje|"
                          r"strasse|straße|via|viale|calzada|camino|estrada|beco|alameda|"
                          r"de|da|do|das|dos|del|la|le|el|the|of)\b\.?", re.I)


def _norm_name(s):
    import unicodedata
    s = unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", "", s)


def street_core(name):
    """'Talcahuano Street' and 'Calle Talcahuano' -> 'talcahuano': the street's own name, not its type."""
    return _norm_name(STREET_WORDS.sub(" ", name or ""))


def choose_street(street, entry):
    """The OpenStreetMap street an address names, from the stored search results: same name (or a former
    name) as written beats the same bare name ('Rua do Acre' over a way called 'acre'); then the one closest
    to the place the sentence gives. Names written all in lowercase on OSM are not trusted."""
    import math
    if not entry or "results" not in entry:
        return entry or None                      # older snapshots stored the chosen street itself
    full, core = _norm_name(street), street_core(street)
    y_lat, y_lon = entry["y"]
    best = None
    for r in entry["results"]:
        if r.get("category") not in ("highway", "place") and r.get("type") not in ("square", "pedestrian"):
            continue
        names = r.get("namedetails") or {}
        for field in ["name"] + sorted(k for k in names if k.startswith("name:")) + ["old_name", "alt_name"]:
            n = names.get(field)
            if not n or n == n.lower():
                continue
            exact = _norm_name(n) == full
            if not exact and street_core(n) != core:
                continue
            lat, lon = float(r["lat"]), float(r["lon"])
            km = 6371 * math.hypot(math.radians(lon - y_lon) * math.cos(math.radians(lat)), math.radians(lat - y_lat))
            rank = (not exact, round(km, 1))
            if best is None or rank < best[0]:
                best = (rank, {"osm": f"{r['osm_type']}/{r['osm_id']}", "lat": lat, "lon": lon,
                               "name": names.get("name") or n, "matched_on": field})
            break
    return best[1] if best else None


class Harvest(seedmatch.SeedMatching):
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
        self.articles = {}               # artist qid -> {lang: {title, revid, doc}}; text in the document store
        self.unresolved = {}             # lang -> link titles that are no Wikidata item (not asked again)
        self.docs = None                 # document store (not part of the snapshot)
        self.docs_reused = 0
        self._sentences = {}             # (qid, lang) -> extracted sentences, this run only
        self.seed = {}                   # seed name -> how it was resolved to a Wikidata item
        self.seed_evidence = {}          # seed name -> every search hit (the build re-runs the choice)
        self.seed_info = {}              # candidate qid -> label, description, sitelinks, human, music, group
        self.seed_articles = {}          # pinned Wikipedia title -> qid
        self.genre_evidence = {}         # "genre key|part" -> search hits (the build re-runs the choice)
        self.genre_info = {}             # candidate qid -> label, description, sitelinks, genre
        self.genre_articles = {}         # genre item -> lang -> {title, revid, doc}: where the genre began
        self.casadochoro = {}            # Casa do Choro card id -> facts (casadochoro.py)
        self.cc_towns = {}               # (town, state or country) -> Wikidata item
        self.near_matches = {}           # "lang|name|reference qid" -> qid of the place named before "near", or None
        self.address_matches = {}        # "lang|street|place qid" -> OpenStreetMap street {osm, lat, lon, name}, or None
        self.mm_genres = {}              # Melomundi genre key -> its Wikidata item and where/when it began
        self.song_places = []            # works by our composers/lyricists that are set in, about or named after a place
        self.events = {}                 # concerts, tours, festivals (Wikidata items) our artists performed at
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
            if a.get("connected_only"):
                continue                          # one step out from main artists, never two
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
        pages = {}
        for t, d in self.fetch_docs(lang, titles).items():
            q = titles.get(t)
            if q:
                pages[q] = {"lang": lang, "title": d["title"], "categories": list(d["meta"].get("categories", [])),
                            "revid": d["version"], "doc": d["id"], "text": d["text"]}
        if True:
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

    # ---------------------------------------------------------------- full documents
    def fetch_docs(self, lang, titles):
        """Full Wikipedia pages for these titles, as documents ({asked title: doc}). A page whose
        current revision is already in the document store is not downloaded again."""
        out = {}
        if self.docs is None:
            import docstore
            self.docs = docstore.DocStore()
        for batch in chunks(sorted(titles), 50):
            try:
                res = self.net.wiki(lang, action="query", prop="info", redirects=1, titles="|".join(batch))
            except Exception as e:
                self.errors.append(f"{lang}.wikipedia page info: {e}")
                continue
            back = _title_map(res, batch)
            need = {}
            for p in res.get("query", {}).get("pages", []):
                if p.get("missing") is not None or not p.get("pageid"):
                    continue
                asked = back.get(p["title"]) or [p["title"]]
                d = self.docs.get(f"wp:{lang}:{p['pageid']}")
                if d and d.get("version") == p.get("lastrevid"):
                    self.docs_reused += 1
                    for a in asked:
                        out[a] = d
                else:
                    need[p["title"]] = asked
            if not need:
                continue
            pages, cont = {}, {}
            while True:
                try:
                    res = self.net.wiki(lang, action="query", prop="revisions|categories", rvprop="ids|content",
                                        rvslots="main", clshow="!hidden", cllimit="max",
                                        titles="|".join(sorted(need)), **cont)
                except Exception as e:
                    self.errors.append(f"{lang}.wikipedia pages: {e}")
                    break
                for p in res.get("query", {}).get("pages", []):
                    e = pages.setdefault(p["title"], {"pageid": p.get("pageid"), "categories": []})
                    if p.get("revisions"):
                        rev = p["revisions"][0]
                        e["revid"] = rev["revid"]
                        e["text"] = rev["slots"]["main"]["content"]
                    e["categories"] += [c["title"].split(":", 1)[-1] for c in p.get("categories", [])]
                if "continue" not in res:
                    break
                cont = dict(res["continue"])
            for t, e in pages.items():
                if "text" not in e or not e.get("pageid"):
                    continue
                d = self.docs.put({
                    "id": f"wp:{lang}:{e['pageid']}", "source": "wikipedia", "lang": lang, "title": t,
                    "url": f"https://{lang}.wikipedia.org/w/index.php?oldid={e['revid']}",
                    "version": e["revid"], "format": "wikitext", "license": "CC BY-SA 4.0",
                    "text": e["text"], "meta": {"pageid": e["pageid"], "categories": sorted(set(e["categories"]))}})
                for a in need.get(t, [t]):
                    out[a] = d
        return out

    def resolve_links(self, lang, docs):
        """Which Wikidata item every link in these documents points to (kept in wiki_titles), so
        the build can read any statement in them without asking Wikipedia again."""
        wanted = set()
        for d in docs:
            for m in wikitext.LINK.finditer(d["text"]):
                t = m.group(1).strip().replace("_", " ")
                if t and ":" not in t:
                    wanted.add(t[:1].upper() + t[1:])
        wanted = sorted(wanted - {k.split(":", 1)[1] for k in self.wiki_titles if k.startswith(lang + ":")}
                        - self.unresolved.get(lang, set()))
        for batch in chunks(wanted, 50):
            try:
                res = self.net.wiki(lang, action="query", prop="pageprops", ppprop="wikibase_item|disambiguation",
                                    redirects=1, titles="|".join(batch))
            except Exception as e:
                self.errors.append(f"{lang}.wikipedia links: {e}")
                continue
            back = _title_map(res, batch)
            found = set()
            for p in res.get("query", {}).get("pages", []):
                props = p.get("pageprops") or {}
                if props.get("wikibase_item") and "disambiguation" not in props:
                    for a in back.get(p["title"]) or [p["title"]]:
                        self.wiki_titles[f"{lang}:{a}"] = props["wikibase_item"]
                        found.add(a)
            self.unresolved.setdefault(lang, set()).update(set(batch) - found)
        return len(wanted)

    def store_entities(self, qids=None):
        """Every item this harvest holds (artists, organisations, places, genres, events, works),
        whole, in the document store as "wd:Q…". Items not edited since the stored copy are not
        downloaded again."""
        import entities
        if qids is None:
            qids = set(self.artists) | set(self.orgs) | set(self.places) | set(getattr(self, "events", {}))
            qids |= {g["qid"] for g in self.genres.values() if g.get("qid")}
            qids |= {i for g in getattr(self, "mm_genres", {}).values() for i in g.get("qids", [])}
            qids |= {w["work"] for w in getattr(self, "song_places", [])}
        qids = sorted(q for q in qids if isinstance(q, str) and q[:1] == "Q" and q[1:].isdigit())
        fetched = reused = 0
        for batch in chunks(qids, 50):
            try:
                info = self.net.wd_api(action="wbgetentities", ids="|".join(batch), props="info")
            except Exception as e:
                self.errors.append(f"wikidata items (info): {e}")
                continue
            need = []
            for q in batch:
                e = (info.get("entities") or {}).get(q) or {}
                if "missing" in e or not e.get("lastrevid"):
                    continue
                d = self.docs.get(f"wd:{q}")
                if d and d.get("version") == e["lastrevid"]:
                    reused += 1
                    if d.get("format") != entities.FORMAT:          # stored in Wikidata's own format: re-encode
                        d["data"], d["format"] = entities.compact(d["data"]), entities.FORMAT
                        self.docs.put(d)
                else:
                    need.append(q)
            if not need:
                continue
            try:
                res = self.net.wd_api(action="wbgetentities", ids="|".join(need),
                                      props="info|labels|aliases|descriptions|claims|sitelinks")
            except Exception as e:
                self.errors.append(f"wikidata items: {e}")
                continue
            for q, e in sorted((res.get("entities") or {}).items()):
                if "missing" in e or "claims" not in e:
                    continue
                t = entities.compact(entities.trim(e))
                self.docs.put({"id": f"wd:{q}", "source": "wikidata", "lang": "mul",
                               "title": t["labels"].get("en") or t["labels"].get("mul") or q,
                               "url": f"https://www.wikidata.org/wiki/{q}?oldid={e.get('lastrevid')}",
                               "version": e.get("lastrevid"), "format": entities.FORMAT, "license": "CC0 1.0",
                               "text": "", "data": t})
                fetched += 1
        log(f"  {len(qids)} items: {fetched} downloaded, {reused} unchanged since the stored copy")

    # ---------------------------------------------------------------- one process for every artist
    def enrich(self, qids):
        """What every main artist goes through, however it entered the harvest (a pilot genre or
        seed_musicians.csv): the people it's connected to, its organisations, and the text of its
        Wikipedia articles in its languages (see article_languages). Details are already fetched."""
        self.connected_artists()
        self.organisations()
        qids = sorted(set(qids) | set(self.band_members(qids)))
        self._read_articles(qids)
        extra = self.infobox_members(qids)            # members named only in a band's infobox
        if extra:
            self._read_articles(extra)
            qids = sorted(set(qids) | set(extra))
        self.article_people()
        self.near_places()
        self.place_addresses()
        self.songs_about_places(qids)
        self.wikidata_events(qids)

    def _read_articles(self, qids):
        by_lang = defaultdict(list)
        for q, langs in sorted(self.article_languages(qids).items()):
            for lang in langs:
                if lang not in (self.articles.get(q) or {}):
                    by_lang[lang].append(q)
        for lang in sorted(by_lang):
            self.artist_articles([lang], by_lang[lang], max_per_lang=len(by_lang[lang]))

    def _promote(self, qids, why):
        """Make people full artists: their articles are read like any listed artist's."""
        for q in qids:
            a = self.artists.get(q)
            if a is not None and a.get("connected_only"):
                a["connected_only"] = False
                a["member_of_listed"] = why
        return [q for q in qids if q in self.artists]

    def band_members(self, qids):
        """Members of the bands being processed: biographical facts belong to them, not the band.
        From the band's 'has part' (P527) and members' 'member of' (P463) on Wikidata."""
        groups = [q for q in qids if (self.artists.get(q) or {}).get("kind") == "group"]
        members = {s["v"] for q in groups for s in self.artists[q]["stmts"].get("P527", [])}
        for batch in chunks(groups, 100):
            self._run(f"""SELECT DISTINCT ?m WHERE {{ {values_clause('g', batch)} ?m wdt:P463 ?g . ?m wdt:P31 wd:Q5 }}""",
                      lambda r: members.add(val(r, "m")))
        new = sorted(members - set(self.artists))
        if new:
            types = defaultdict(set)
            for batch in chunks(new):
                self._run(f"""SELECT ?a ?type WHERE {{ {values_clause('a', batch)} ?a wdt:P31 ?type }}""",
                          lambda r: types[val(r, "a")].add(val(r, "type")))
            kinds = self._kinds(types)
            for q in sorted(kinds):
                self._add_artist(q, kinds[q], 0)
            self.artist_details(sorted(kinds))
        out = self._promote(sorted(members), "wikidata")
        log(f"  band members: {len(out)} people from {len(groups)} bands ({len(new)} new)")
        return out

    INFOBOX_MEMBERS = re.compile(r"^\s*\|\s*(current[ _]members|past[ _]members|former[ _]members|members|"
                                 r"integrantes|ex[- ]?integrantes|membros|ex[- ]?membros|miembros|ex[- ]?miembros|"
                                 r"componentes|membres|anciens[ _]membres|メンバー|旧メンバー|μέλη)\s*=(.*?)(?=^\s*\||^\}\})",
                                 re.M | re.S | re.I)

    def infobox_members(self, qids):
        """Members named in a band's Wikipedia infobox when Wikidata lists none."""
        found = set()
        for q in qids:
            a = self.artists.get(q) or {}
            if a.get("kind") != "group" or a["stmts"].get("P527"):
                continue
            for lang, art in (self.articles.get(q) or {}).items():
                d = self.docs.get(art["doc"]) if self.docs else None
                if not d:
                    continue
                for m in self.INFOBOX_MEMBERS.finditer(d["text"]):
                    for lk in wikitext.LINK.finditer(m.group(2)):
                        t = lk.group(1).strip().replace("_", " ")
                        tq = self.wiki_titles.get(f"{lang}:{t[:1].upper() + t[1:]}")
                        if tq and tq != q:
                            found.add(tq)
        new = sorted(found - set(self.artists))
        if new:
            types = defaultdict(set)
            for batch in chunks(new):
                self._run(f"""SELECT ?a ?type WHERE {{ {values_clause('a', batch)} ?a wdt:P31 ?type }}""",
                          lambda r: types[val(r, "a")].add(val(r, "type")))
            kinds = {k: v for k, v in self._kinds(types).items() if v == "person"}
            for k in sorted(kinds):
                self._add_artist(k, "person", 0)
            self.artist_details(sorted(kinds))
        people = [x for x in sorted(found) if (self.artists.get(x) or {}).get("kind") == "person"]
        out = [x for x in self._promote(people, "infobox") if not self.articles.get(x)]
        log(f"  members named in band infoboxes: {len(people)} ({len(new)} new)")
        return out

    STREET_WORDS = re.compile(r"\b(street|st|road|rd|avenue|ave|av|lane|boulevard|blvd|drive|place|square|terrace|crescent|"
                              r"way|row|rua|rue|calle|avenida|travessa|ladeira|largo|praça|plaza|paseo|jirón|pasaje|"
                              r"strasse|straße|via|viale|calzada|camino|estrada|beco|alameda|"
                              r"de|da|do|das|dos|del|la|le|el|the|of)\b\.?", re.I)

    def _street_core(self, name):
        return street_core(name)

    COORD_LANGS = ("pt", "es", "en", "fr", "it", "de", "ja")

    def place_coordinates(self):
        """Places without coordinates on Wikidata often have them in their Wikipedia article
        ({{coord}}, read through the GeoData API, 50 pages a request). The first language in
        COORD_LANGS that has them wins; the article is kept as the source."""
        want = sorted(q for q, p in self.places.items()
                      if q[:1] == "Q" and p.get("lat") is None and not p.get("coord_checked"))
        if not want:
            return
        titles = defaultdict(dict)                       # lang -> title -> qid
        for batch in chunks(want, 200):
            self._run(f"""SELECT ?o ?t ?w WHERE {{ {values_clause('o', batch)}
                ?a schema:about ?o ; schema:isPartOf ?w ; schema:name ?t .
                ?w wikibase:wikiGroup "wikipedia" }}""",
                      lambda r: titles[urllib.parse.urlparse(val(r, "w") or "").netloc.split(".")[0]]
                      .__setitem__(val(r, "t"), val(r, "o")))
        found = {}
        langs = [l for l in self.COORD_LANGS if l in titles] + sorted(l for l in titles if l not in self.COORD_LANGS)
        for lang in langs:
            todo = {t: q for t, q in titles[lang].items() if q not in found}
            for batch in chunks(sorted(todo), 50):
                try:
                    r = self.net.wiki(lang, action="query", prop="coordinates", titles="|".join(batch),
                                      coprimary="primary", colimit="max", redirects=1)
                except Exception as e:
                    self.errors.append(f"Wikipedia coordinates ({lang}): {e}")
                    break
                back = {t: t for t in batch}
                for k in ("normalized", "redirects"):
                    for m in (r.get("query") or {}).get(k, []):
                        back[m["to"]] = back.get(m["from"], m["from"])
                for pg in (r.get("query") or {}).get("pages", []):
                    c = (pg.get("coordinates") or [None])[0]
                    q = todo.get(back.get(pg.get("title"), pg.get("title")))
                    if c and q and q not in found and c.get("globe", "earth") == "earth":
                        found[q] = (c["lat"], c["lon"], f"https://{lang}.wikipedia.org/wiki/" +
                                    urllib.parse.quote(pg["title"].replace(" ", "_")))
        for q in want:
            p = self.places[q]
            p["coord_checked"] = True
            if q in found:
                p["lat"], p["lon"], p["coord_source"] = found[q]
        log(f"  places without Wikidata coordinates: {len(want)}; {len(found)} placed from Wikipedia articles")

    OSM_KINDS = {"neighbourhood": {"suburb", "neighbourhood", "quarter", "city_block", "borough", "residential",
                                   "administrative", "hamlet", "village", "isolated_dwelling", "locality"},
                 "locality": {"city", "town", "village", "hamlet", "administrative", "municipality", "locality"},
                 "site": None}                     # any building, amenity, venue
    CITY_IN_DESC = re.compile(r"\b(?:bairro|neighbou?rhood|district|distrito|barrio|quartier|suburb|favela|"
                              r"subdistrict|localidade|locality|village|aldeia|povoado|studio|venue)\b.*?\b"
                              r"(?:of|in|de|do|da|em|en|na|no|à|a)\s+([A-ZÀ-Ý][^,;()]+)")

    def place_osm_coordinates(self):
        """Places that neither Wikidata nor Wikipedia locate (most Brazilian bairros, many studios):
        searched on OpenStreetMap by name inside the city their Wikidata description or parent
        names ('bairro de Belém'). A result must be the right kind of place and lie within 30 km of
        the city when the city is known. The OpenStreetMap object is kept as the source."""
        classify_places(self.places)
        want = sorted(q for q, p in self.places.items()
                      if q[:1] == "Q" and p.get("lat") is None and not p.get("osm_checked")
                      and p.get("precision") in ("site", "neighbourhood", "locality") and p.get("label"))
        if not want:
            return
        desc = {}
        for batch in chunks(want, 200):
            self._run(f"""SELECT ?o ?d WHERE {{ {values_clause('o', batch)}
                ?o schema:description ?d . FILTER(LANG(?d) IN ("pt", "en", "es")) }}""",
                      lambda r: desc.setdefault(val(r, "o"), []).append(val(r, "d")))
        found = 0
        for q in want:
            p = self.places[q]
            p["osm_checked"] = True
            city, cxy = None, None
            for d in desc.get(q, []):
                m = self.CITY_IN_DESC.search(d or "")
                if m:
                    city = m.group(1).strip()
                    break
            for par in sorted(p.get("parents", ())):
                pp = self.places.get(par) or {}
                if pp.get("precision") == "locality" and pp.get("lat") is not None:
                    city = city or pp.get("label")
                    cxy = (pp["lat"], pp["lon"])
                    break
            paren = re.search(r"\(([^)]+)\)\s*$", p["label"])
            name = re.sub(r"\s*\([^)]*\)\s*$", "", p["label"])
            city = city or (paren.group(1) if paren else None)
            if not city and p["precision"] != "locality":
                continue                          # a bare bairro name could be anywhere
            try:
                res = self.net.osm_search(q=f"{name}, {city}" if city else name, limit=5)
            except Exception as e:
                self.errors.append(f"OpenStreetMap search {name!r}: {e}")
                continue
            kinds = self.OSM_KINDS.get(p["precision"])
            for r in res:
                if kinds is not None and r.get("type") not in kinds and r.get("addresstype") not in kinds:
                    continue
                lat, lon = float(r["lat"]), float(r["lon"])
                if cxy and _km((lat, lon), cxy) > 30:
                    continue
                p["lat"], p["lon"] = lat, lon
                p["coord_source"] = f"https://www.openstreetmap.org/{r.get('osm_type')}/{r.get('osm_id')}"
                found += 1
                break
        log(f"  places still without coordinates: {len(want)}; {found} placed from OpenStreetMap")

    def casadochoro_cards(self, previous=None):
        """Every 'Autores' card of Casa do Choro's collection: facts only (see casadochoro.py). Cards
        already in the previous snapshot are reused; only new ones are fetched."""
        import casadochoro as cc
        prev = previous or {}
        index = {}
        for letter in "ABCDEFGHIJKLMNOPQRSTUVWXYZ":
            first = self.net.page("cc", f"{cc.BASE}/Cards/index?letra={letter}") or ""
            pages = [first] + [self.net.page("cc", f"{cc.BASE}/Cards/index/page:{n}?letra={letter}") or ""
                               for n in range(2, cc.last_page(first, letter) + 1)]
            for pg in pages:
                for row in cc.parse_index(pg):
                    index[row["id"]] = row
        log(f"  Casa do Choro: {len(index)} cards listed")
        new, started = 0, time.time()
        budget = float(os.environ.get("CC_MINUTES", "110")) * 60     # the job may run 150 minutes in all
        for cid in sorted(index):
            if time.time() - started > budget:
                log(f"  Casa do Choro: time budget reached; the remaining cards are fetched next time")
                break
            if str(cid) in prev and ("statements" in prev[str(cid)] or not prev[str(cid)].get("has_bio")):
                self.casadochoro[str(cid)] = prev[str(cid)]
                continue                  # (cards read before statements were kept are read again)
            try:
                card = cc.parse_card(self.net.page("cc", f"{cc.BASE}/cards/view/{cid}") or "")
            except Exception as e:
                self.errors.append(f"Casa do Choro card {cid}: {e}")
                continue
            if card:
                card["url"] = f"{cc.BASE}/cards/view/{cid}"
                self.casadochoro[str(cid)] = card
                new += 1
        # birth towns: Brazilian municipalities by name and state; others by name and country
        towns = {}
        for c in self.casadochoro.values():
            town, region = cc.split_natural(c.get("natural"))
            if town and f"{town}|{region or ''}" not in self.cc_towns:
                towns[(town, region)] = None
        for (town, region) in sorted(towns, key=lambda t: (t[0], t[1] or "")):
            if region in cc.UF:
                qs = []
                self._run(f"""SELECT DISTINCT ?c WHERE {{ ?c rdfs:label "{town.replace('"', '')}"@pt ;
                    wdt:P31/wdt:P279* wd:Q3184121 ; wdt:P131+ ?s . ?s wdt:P300 "BR-{region}" }} LIMIT 3""",
                          lambda r: qs.append(val(r, "c")))
            else:
                hits = self.net.wd_entities(town, "pt", 5)
                qs = [x["id"] for x in hits if region is None or region.lower() in (x.get("description") or "").lower()][:1]
            self.cc_towns[f"{town}|{region or ''}"] = qs[0] if len(qs) == 1 else None
        placed = [q for q in self.cc_towns.values() if q]
        self.extra_places |= set(placed)
        log(f"  Casa do Choro: {new} new cards ({len(self.casadochoro)} in all); birth towns {len(placed)} of "
            f"{len(self.cc_towns)} matched to Wikidata")

    def place_addresses(self):
        """Street addresses named in article sentences ('171 Bunnerong Road, Maroubra'), placed on
        OpenStreetMap's present-day street of that name, or a former name (old_name), inside the place the
        sentence attaches it to. Only the street is placed; house numbers stay as written. A street not
        found there stays unplaced: renamed or demolished streets are not guessed."""
        wanted = {}
        for (q, lang), ss in self._sentences.items():
            for s_ in ss:
                for a in s_.get("addresses", []):
                    yq = self.wiki_titles.get(f"{lang}:{a['near_place']}") if a.get("near_place") else None
                    if yq:
                        key = f"{lang}|{a['street']}|{yq}"
                        if key not in self.address_matches:
                            wanted[key] = (a["street"], yq)
        if not wanted:
            return
        coords = {}
        for batch in chunks(sorted({yq for _, yq in wanted.values()}), 200):
            self._run(f"""SELECT ?i ?c WHERE {{ {values_clause('i', batch)} ?i wdt:P625 ?c }}""",
                      lambda r: coords.setdefault(val(r, "i"), val(r, "c")))
        found = 0
        for key, (street, yq) in sorted(wanted.items()):
            m = re.match(r"Point\(([-\d.]+) ([-\d.]+)\)", coords.get(yq) or "")
            if not m:
                continue
            lon, lat = float(m.group(1)), float(m.group(2))
            box = f"{lon - 0.15},{lat + 0.15},{lon + 0.15},{lat - 0.15}"      # about 15 km around the place
            core = self._street_core(street)
            results = []
            for query in dict.fromkeys([street, core]):
                if not query:
                    continue
                try:
                    res = self.net.osm_search(q=query, viewbox=box, bounded=1, limit=10)
                except Exception as e:
                    self.errors.append(f"OpenStreetMap search {query!r}: {e}")
                    break
                results += [{k: r.get(k) for k in ("osm_type", "osm_id", "lat", "lon", "category", "type", "namedetails")}
                            for r in res]
            entry = {"y": [lat, lon], "results": results}
            hit = choose_street(street, entry)
            self.address_matches[key] = entry        # all candidates: the build chooses (choose_street)
            found += bool(hit)
        log(f"  street addresses in article text: {len(wanted)}, {found} placed on OpenStreetMap")

    def near_places(self):
        """"Afissos, a fishing village near Volos": when the article links only the reference point, look
        the named place up on Wikidata and keep a match within 30 km of it (near_matches), so the build
        can place the statement at Afissos rather than near Volos."""
        import math
        wanted = {}
        for (q, lang), ss in self._sentences.items():
            for s_ in ss:
                for lk in s_["links"]:
                    yq = self.wiki_titles.get(f"{lang}:{lk['title']}")
                    if lk.get("near") and lk.get("near_of") and yq:
                        key = f"{lang}|{lk['near_of']}|{yq}"
                        if key not in self.near_matches:
                            wanted[key] = (lang, lk["near_of"], yq)
        if not wanted:
            return
        cands = defaultdict(set)
        for key, (lang, name, yq) in sorted(wanted.items()):
            for l in dict.fromkeys([lang, "en"]):
                try:
                    for h in self.net.wd_entities(name, lang=l):
                        if self._norm(h.get("label") or (h.get("match") or {}).get("text") or "") == self._norm(name):
                            cands[key].add(h["id"])
                except Exception as e:
                    self.errors.append(f"near place search {name!r}: {e}")
        coords = {}
        ids = sorted({q for qs in cands.values() for q in qs} | {yq for _, _, yq in wanted.values()})
        for batch in chunks(ids, 200):
            self._run(f"""SELECT ?i ?c WHERE {{ {values_clause('i', batch)} ?i wdt:P625 ?c }}""",
                      lambda r: coords.setdefault(val(r, "i"), val(r, "c")))
        def latlon(c):
            m = re.match(r"Point\(([-\d.]+) ([-\d.]+)\)", c or "")
            return (float(m.group(2)), float(m.group(1))) if m else None
        def km(a, b):
            (la1, lo1), (la2, lo2) = a, b
            x = math.radians(lo2 - lo1) * math.cos(math.radians((la1 + la2) / 2))
            return 6371 * math.hypot(x, math.radians(la2 - la1))
        found = 0
        for key, (lang, name, yq) in sorted(wanted.items()):
            y = latlon(coords.get(yq))
            best = sorted((km(latlon(coords[c]), y), c) for c in cands.get(key, ())
                          if y and latlon(coords.get(c)) and c != yq)
            self.near_matches[key] = best[0][1] if best and best[0][0] <= 30 else None
            if self.near_matches[key]:
                self.extra_places.add(self.near_matches[key])
                found += 1
        log(f"  places named before 'near': {len(wanted)}, {found} found on Wikidata within 30 km")

    def article_people(self):
        """People that article sentences name as someone's teacher or student but who aren't in
        the harvest yet ("Meira, later the teacher of Baden Powell and Raphael Rabello"): fetch them
        like connected artists, so those links can be suggested. One step out, never more."""
        found = set()
        for (q, lang), ss in sorted(self._sentences.items()):
            a = self.artists.get(q)
            if not a or a.get("connected_only"):
                continue
            if True:
                for s_ in ss:
                    for r in extract.relations(s_, lang):
                        if r["kind"] not in ("student_of", "teacher_of", "disciple"):
                            continue
                        for t in (r["agent"], r["target"]):
                            tq = t and self.wiki_titles.get(f"{lang}:{t}")
                            if tq and tq not in self.artists:
                                found.add(tq)
        targets = sorted(found)[:self.MAX_CONNECTED]
        if not targets:
            return
        types = defaultdict(set)
        for batch in chunks(targets):
            self._run(f"""SELECT ?a ?type WHERE {{ {values_clause('a', batch)} ?a wdt:P31 ?type }}""",
                      lambda r: types[val(r, "a")].add(val(r, "type")))
        kinds = self._kinds(types)
        new = sorted(kinds)
        for q in new:
            self._add_artist(q, kinds[q], 0)["connected_only"] = True
        log(f"  {len(targets)} teachers/students named in article text, {len(new)} of them people or groups")
        self.artist_details(new)

    EVENT_CLASSES = {"Q182832": "concert", "Q1573906": "tour", "Q868557": "festival", "Q132241": "festival"}

    def wikidata_events(self, qids):
        """Concerts, concert tours and festivals that Wikidata lists these artists as performers at
        (P175, or P710 participant), with venue/location, dates, the tour a concert belongs to,
        and how many Wikipedia articles each has (used to pick landmark gigs)."""
        n0 = len(self.events)
        cls = " ".join(f"wd:{c}" for c in self.EVENT_CLASSES)
        found = defaultdict(set)
        for batch in chunks(sorted(qids)):
            self._run(f"""SELECT DISTINCT ?item ?e ?c WHERE {{ {values_clause('item', batch)}
                            {{ ?e wdt:P175 ?item }} UNION {{ ?e wdt:P710 ?item }}
                            VALUES ?c {{ {cls} }} ?e wdt:P31/wdt:P279* ?c }}""",
                      lambda r: found[val(r, "e")].add((val(r, "item"), val(r, "c"))))
        ids = sorted(found)
        for e in ids:
            ev = self.events.setdefault(e, {"kind": None, "title": None, "performers": set(), "venue": None,
                                            "locations": set(), "date": None, "start": None, "end": None,
                                            "part_of": None, "sitelinks": 0})
            for item, c in found[e]:
                ev["performers"].add(item)
                ev["kind"] = ev["kind"] or self.EVENT_CLASSES[c]
        for batch in chunks(ids):
            vc = values_clause("e", batch)
            self._run(f"""SELECT ?e ?l ?sl ?loc ?pit ?start ?end ?part WHERE {{ {vc}
                            OPTIONAL {{ ?e rdfs:label ?le FILTER(LANG(?le) = "en") }}
                            OPTIONAL {{ ?e rdfs:label ?lm FILTER(LANG(?lm) = "mul") }}
                            BIND(COALESCE(?le, ?lm) AS ?l)
                            OPTIONAL {{ ?e wikibase:sitelinks ?sl }}
                            OPTIONAL {{ ?e wdt:P276 ?loc }}
                            OPTIONAL {{ ?e wdt:P585 ?pit }} OPTIONAL {{ ?e wdt:P580 ?start }} OPTIONAL {{ ?e wdt:P582 ?end }}
                            OPTIONAL {{ ?e wdt:P361 ?part }} }}""", self._event_row)
        for ev in self.events.values():
            self.extra_places.update(ev["locations"])
        log(f"  {len(self.events) - n0} concerts, tours and festivals from Wikidata")

    def _event_row(self, r):
        ev = self.events.get(val(r, "e"))
        if ev is None:
            return
        ev["title"] = ev["title"] or val(r, "l")
        ev["sitelinks"] = max(ev["sitelinks"], int(val(r, "sl") or 0))
        if val(r, "loc"):
            ev["locations"].add(val(r, "loc"))
        for k, v in (("date", "pit"), ("start", "start"), ("end", "end"), ("part_of", "part")):
            ev[k] = ev[k] or val(r, v)

    def songs_about_places(self, qids):
        """Works whose composer or lyricist is one of these artists and that Wikidata says are set in
        (narrative location), about (main subject) or named after a place with coordinates. Whether
        the creator has a real tie to that place is decided in the build."""
        seen = {(x["artist"], x["work"], x["place"], x["rel"]) for x in self.song_places}
        # three light lookups instead of one join, which timed out: works by these creators; which of
        # those works have a place; titles of the ones that do
        credits = defaultdict(set)                       # work -> {(artist, composer|lyricist)}
        for batch in chunks(sorted(qids), 50):
            self._run(f"""SELECT ?item ?w ?crole WHERE {{ {values_clause('item', batch)}
                {{ ?w wdt:P86 ?item BIND("composer" AS ?crole) }} UNION {{ ?w wdt:P676 ?item BIND("lyricist" AS ?crole) }} }}""",
                      lambda r: credits[val(r, "w")].add((val(r, "item"), val(r, "crole"))))
        # only musical works (Q2188189 and its subclasses: songs, compositions, operas, ballets): Wikidata's
        # composer (P86) also credits film and TV scores, which were 9 in 10 of the works found
        placed = defaultdict(set)                        # work -> {(place, property)}
        for batch in chunks(sorted(credits), 200):
            self._run(f"""SELECT ?w ?rel ?place WHERE {{ {values_clause('w', batch)}
                VALUES (?pp ?rel) {{ (wdt:P840 "P840") (wdt:P921 "P921") (wdt:P138 "P138") }}
                ?w ?pp ?place . ?place wdt:P625 []
                FILTER EXISTS {{ ?w wdt:P31/wdt:P279* wd:Q2188189 }} }}""",
                      lambda r: placed[val(r, "w")].add((val(r, "place"), val(r, "rel"))))
        titles = {}
        for batch in chunks(sorted(placed), 200):
            self._run(f"""SELECT ?w ?wl WHERE {{ {values_clause('w', batch)}
                OPTIONAL {{ ?w rdfs:label ?le FILTER(LANG(?le) = "en") }} OPTIONAL {{ ?w rdfs:label ?lm FILTER(LANG(?lm) = "mul") }}
                BIND(COALESCE(?le, ?lm) AS ?wl) }}""", lambda r: titles.__setitem__(val(r, "w"), val(r, "wl")))
        n = 0
        for w in sorted(placed):
            for place, rel in sorted(placed[w]):
                for artist, crole in sorted(credits[w]):
                    key = (artist, w, place, rel)
                    if key in seen:
                        continue
                    seen.add(key)
                    self.song_places.append({"artist": artist, "work": w, "place": place, "rel": rel,
                                             "credit": crole, "title": titles.get(w) or w, "musical": True})
                    self.extra_places.add(place)
                    n += 1
        log(f"  {n} work–place links (songs set in, about or named after a place)")

    def article_languages(self, qids):
        """English, the artist's own languages (spoken, sung, native) and the official languages of
        its countries (citizenship, origin), limited to the languages the extractor reads."""
        wanted = defaultdict(set)          # language or country item -> artists
        for q in qids:
            a = self.artists.get(q) or {}
            for p in ("P1412", "P103", "P27", "P495"):
                for st in (a.get("stmts") or {}).get(p, []):
                    wanted[st["v"]].add(q)
        codes = defaultdict(set)
        items = sorted(wanted)
        for batch in chunks(items):
            self._run(f"""SELECT ?x ?code WHERE {{ {values_clause('x', batch)}
                            {{ ?x wdt:P424 ?code }} UNION {{ ?x wdt:P37 ?l . ?l wdt:P424 ?code }} }}""",
                      lambda r: codes[val(r, "x")].add(val(r, "code")))
        out = {q: {"en"} for q in qids}
        for x, qs in wanted.items():
            for q in qs:
                out[q] |= codes.get(x, set())
        readable = set(extract.PATTERNS)
        return {q: sorted(ls & readable) for q, ls in out.items()}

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
            docs = self.fetch_docs(lang, titles)
            n_sent, box_titles = 0, set()
            for t, d in docs.items():
                q = titles.get(t)
                if not q:
                    continue
                self.articles.setdefault(q, {})[lang] = {"title": d["title"], "revid": d["version"], "doc": d["id"]}
                found = extract.extract(d["text"], lang)          # used here only to decide what to fetch
                # the infobox's birth and death places are fetched as places too (Bix Beiderbecke: Sunnyside)
                box_titles |= {t for v in extract.infobox_places(d["text"]).values() for t in v["titles"]}
                self._sentences[(q, lang)] = found
                n_sent += len(found)
            n_links = self.resolve_links(lang, docs.values())
            places = {self.wiki_titles[f"{lang}:{lk['title']}"] for (q, l), ss in self._sentences.items() if l == lang
                      for s_ in ss for lk in s_["links"]
                      if lk["kind"] in extract.PLACE_KINDS and f"{lang}:{lk['title']}" in self.wiki_titles}
            places |= {self.wiki_titles[f"{lang}:{t}"] for t in box_titles if f"{lang}:{t}" in self.wiki_titles}
            self.extra_places |= places - set(self.artists) - set(self.orgs)
            log(f"  {lang}: {len(titles)} articles ({self.docs_reused} unchanged so far), "
                f"{n_sent} statements, {n_links} new link titles, {len(places)} linked places")

    # ---------------------------------------------------------------- Melomundi genres
    GENRE_PLACE_PROPS = {"P740": "location of formation", "P495": "country of origin"}

    @staticmethod
    def genre_parts(name):
        import seedmatch
        return seedmatch.genre_parts(name)

    def melomundi_genres(self, genres):
        """Match each genre in genres.toml to its Wikidata item(s) (or take the pinned ones) and fetch
        where (location of formation, country of origin) and when (inception) each began. A combined
        genre ("Calypso & soca") is matched part by part and keeps every item found."""
        norm = self._norm
        cands = defaultdict(list)                       # (key, part) -> search hits
        pinned = {}
        for key, g in sorted(genres.items()):
            pin = g.get("wikidata")
            if pin:
                pinned[key] = [pin] if isinstance(pin, str) else list(pin)
                continue
            for part in self.genre_parts(g["name"]):
                for term in (part, part + " music"):
                    try:
                        cands[(key, part)] += self.net.wd_entities(term)
                    except Exception as e:
                        self.errors.append(f"genre search {term!r}: {e}")
        ids = sorted({h["id"] for hs in cands.values() for h in hs} | {q for qs in pinned.values() for q in qs})
        info = {}
        for batch in chunks(ids, 100):
            self._run(f"""SELECT ?c ?l ?d ?sl ?genre WHERE {{ {values_clause('c', batch)}
                OPTIONAL {{ ?c rdfs:label ?le FILTER(LANG(?le) = "en") }}
                OPTIONAL {{ ?c rdfs:label ?lm FILTER(LANG(?lm) = "mul") }}
                BIND(COALESCE(?le, ?lm) AS ?l)
                OPTIONAL {{ ?c schema:description ?d FILTER(LANG(?d) = "en") }}
                OPTIONAL {{ ?c wikibase:sitelinks ?sl }}
                BIND((EXISTS {{ ?c wdt:P31/wdt:P279* wd:Q188451 }} || EXISTS {{ ?x wdt:P136 ?c }}) AS ?genre)
              }}""", lambda r: info.setdefault(val(r, "c"), {
                "label": val(r, "l"), "description": val(r, "d"), "sitelinks": int(val(r, "sl") or 0),
                "genre": val(r, "genre") == "true"}))
        # keep the evidence, so the build can choose again when the matching rules change
        import seedmatch
        for (key, part), hs in cands.items():
            self.genre_evidence[f"{key}|{part}"] = [{k: h[k] for k in ("id", "match", "label", "aliases") if k in h}
                                                     for h in hs]
        self.genre_info.update(info)
        self.mm_genres.update(seedmatch.choose_genres(genres, self.genre_evidence, self.genre_info))
        chosen = sorted({q for e in self.mm_genres.values() for q in e["qids"]})
        facts = defaultdict(lambda: {"places": defaultdict(list), "inception": None})
        pairs = " ".join(f"(p:{p} ps:{p} \"{p}\")" for p in self.GENRE_PLACE_PROPS)
        for batch in chunks(chosen):
            vc = values_clause("g", batch)
            self._run(f"""SELECT ?g ?prop ?v WHERE {{ {vc} VALUES (?p ?ps ?prop) {{ {pairs} }}
                            ?g ?p ?st . ?st ?ps ?v . FILTER NOT EXISTS {{ ?st wikibase:rank wikibase:DeprecatedRank }} }}""",
                      lambda r: facts[val(r, "g")]["places"][val(r, "prop")].append(val(r, "v")))
            self._run(f"""SELECT ?g ?t ?prec WHERE {{ {vc}
                            ?g p:P571/psv:P571 ?n . ?n wikibase:timeValue ?t ; wikibase:timePrecision ?prec }}""",
                      lambda r: facts[val(r, "g")].__setitem__("inception", [val(r, "t"), int(val(r, "prec"))]))
        for key, e in self.mm_genres.items():
            e["items"] = {}
            for q in e["qids"]:
                f = facts.get(q) or {"places": {}, "inception": None}
                e["items"][q] = {"places": {p: sorted(set(v)) for p, v in f["places"].items()},
                                 "inception": f["inception"]}
                for v in e["items"][q]["places"].values():
                    self.extra_places.update(v)
        st = Counter(e["status"] for e in self.mm_genres.values())
        placed = sum(1 for e in self.mm_genres.values() if any(i["places"] for i in e["items"].values()))
        log(f"  {len(genres)} Melomundi genres: {dict(st)}; {placed} with a place of origin")

    GENRE_LANGS = ("en", "pt", "es", "fr", "ja")

    def genre_articles_read(self, qids=None):
        """The Wikipedia articles of the genres' items (English and the other languages the origin
        reader knows), stored whole; the places their origin statements link to are fetched as places."""
        qids = sorted(qids if qids is not None else {q for e in self.mm_genres.values() for q in e.get("qids", [])})
        n_docs = n_places = 0
        for lang in self.GENRE_LANGS:
            titles = {}
            for batch in chunks(qids):
                self._run(f"""SELECT ?o ?t WHERE {{ {values_clause('o', batch)}
                    ?a schema:about ?o ; schema:isPartOf <https://{lang}.wikipedia.org/> ; schema:name ?t }}""",
                          lambda r: titles.__setitem__(val(r, "t"), val(r, "o")))
            if not titles:
                continue
            docs = self.fetch_docs(lang, titles)
            for t, d in docs.items():
                q = titles.get(t)
                if q:
                    self.genre_articles.setdefault(q, {})[lang] = {"title": d["title"], "revid": d["version"],
                                                                   "doc": d["id"]}
                    n_docs += 1
            self.resolve_links(lang, docs.values())
            for d in docs.values():
                for st in extract.genre_origins(d["text"], lang):
                    for lk in st["links"]:
                        q = self.wiki_titles.get(f"{lang}:{lk['title']}")
                        if q and q not in self.artists and q not in self.orgs:
                            self.extra_places.add(q)
                            n_places += 1
        log(f"  genre articles: {n_docs} documents; {n_places} links in origin statements")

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
        asked = getattr(self, "labels_asked", set())
        need = sorted(need - set(self.labels) - asked)      # labels already known (or asked for) aren't asked again
        self.labels_asked = asked | set(need)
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


TRANSIENT = {"net", "docs", "_sentences", "docs_reused"}      # not part of a snapshot


def save_snapshot(h: Harvest, path):
    data = {"format": SNAPSHOT_FORMAT,
            "harvest": _enc({k: v for k, v in h.__dict__.items() if k not in TRANSIENT})}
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
    h.docs, h._sentences, h.docs_reused = None, {}, 0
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
    seed_shard = re.fullmatch(r"@seed(?::(\d+)/(\d+)(:rematch)?|:(new))?", keys[0]) if len(keys) == 1 else None
    curated_only = keys == ["@curation"]
    orgs_only = keys == ["@organisations"]
    genres_only = keys == ["@genres"]
    cc_only = keys == ["@casadochoro"]
    if keys and not (curated_only or orgs_only or seed_shard or genres_only or cc_only):
        cfg = [g for g in cfg if g["key"] in keys]
    h = Harvest(net or Net(), [] if (curated_only or orgs_only or seed_shard or genres_only or cc_only) else cfg)
    # lambdas, so they act on whichever harvest object `h` is when they run (@seed:new swaps it)
    tail = [("MusicBrainz sample", lambda: h.musicbrainz(int(os.environ.get("MB_PER_GENRE", "0")))),
            ("Places", lambda: h.harvest_places()),
            ("Place coordinates from Wikipedia", lambda: h.place_coordinates()),
            ("Place coordinates from OpenStreetMap", lambda: h.place_osm_coordinates()),
            ("Vocabulary labels", lambda: h.vocab_labels()),
            ("Full Wikidata items", lambda: h.store_entities())]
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
        # incremental: start from the stored curation snapshot and fetch only what the curation files
        # newly refer to (a rebuild after a curation edit then asks Wikidata for nothing, or a few items)
        prev = os.path.join(os.environ.get("PREVIOUS_HARVEST", ""), "harvest_curation.json.gz")
        incremental = False
        if os.environ.get("PREVIOUS_HARVEST") and os.path.exists(prev) and not os.environ.get("CURATION_FULL"):
            old = load_snapshot(prev)
            old.net = h.net
            old.artists = {q: a for q, a in old.artists.items() if q in artists or a.get("connected_only")}
            old.orgs = {q: o for q, o in old.orgs.items() if q in orgs}
            old.errors = []
            h = old
            known = set(h.artists) | set(h.orgs) | set(h.places)
            artists, orgs = set(artists) - known, set(orgs) - known
            h.extra_places = set(places) - known
            incremental = True
            log(f"  stored curation snapshot reused; new references: {len(artists)} artists, {len(orgs)} "
                f"organisations, {len(h.extra_places)} places")
        stages = [("Curated artists", lambda: h.collect_listed(sorted(artists))),
                  ("Artist details", lambda: h.artist_details([q for q in artists if q in h.artists]
                                                              if incremental else None)),
                  ("Curated organisations", curated_orgs)] + tail
    elif cc_only:
        tag = "casadochoro"
        prev_file = os.path.join(os.environ.get("PREVIOUS_HARVEST", ""), "harvest_casadochoro.json.gz")
        previous = load_snapshot(prev_file).casadochoro if os.path.exists(prev_file) else {}
        stages = [("Casa do Choro cards", lambda: h.casadochoro_cards(previous)),
                  ("Places", lambda: h.harvest_places()),
                  ("Place coordinates from Wikipedia", lambda: h.place_coordinates()),
                  ("Place coordinates from OpenStreetMap", lambda: h.place_osm_coordinates()),
                  ("Full Wikidata items", lambda: h.store_entities())]
    elif genres_only:
        import curation
        cur = curation.load(curation_dir or curation.DEFAULT_DIR)
        tag = "melomundi_genres"
        stages = [("Melomundi genres", lambda: h.melomundi_genres(cur.genres)),
                  ("Genre articles", lambda: h.genre_articles_read()),
                  ("Places", lambda: h.harvest_places()),
                  ("Place coordinates from Wikipedia", lambda: h.place_coordinates()),
                  ("Place coordinates from OpenStreetMap", lambda: h.place_osm_coordinates()),
                  ("Full Wikidata items", lambda: h.store_entities())]
    elif seed_shard:
        import curation
        cur = curation.load(curation_dir or curation.DEFAULT_DIR)
        if seed_shard.group(4):
            # Only names not in the stored seed snapshots, whose confirmed id changed, or still unresolved.
            # The result accumulates in harvest_seed_added until the next full refresh.
            prev_dir = os.environ.get("PREVIOUS_HARVEST", "")
            known, added = {}, None
            for f in sorted(glob.glob(os.path.join(prev_dir, "harvest_seed_*.json.gz"))) if prev_dir else []:
                p = load_snapshot(f)
                known.update(p.seed)
                if os.path.basename(f) == "harvest_seed_added.json.gz":
                    added = p
            if added is not None:
                added.net = h.net
                h = added
            def stale(r):
                e = known.get(r["name"]) or {}
                if not e.get("qid"):
                    return True                                  # new, or still unresolved
                if r.get("wikidata"):
                    return r["wikidata"][3:] != e["qid"]         # pinned to a different item
                return bool(r.get("article")) and e.get("status") != "confirmed"   # newly pinned to an article
            rows = [r for r in cur.seed if stale(r)]
            log(f"  {len(rows)} seed names to look up (new, changed or unresolved)")
            tag = "seed_added"
        else:
            k, n = int(seed_shard.group(1) or 0), int(seed_shard.group(2) or 1)
            rows = [r for i, r in enumerate(cur.seed) if i % n == k]
            tag = f"seed_{k}_of_{n}"
            prev_file = os.path.join(os.environ.get("PREVIOUS_HARVEST", ""), f"harvest_{tag}.json.gz")
            if seed_shard.group(3) and os.path.exists(prev_file):
                # matching rules changed: re-match against the stored shard; details and places are
                # fetched only for items not already in it
                h = load_snapshot(prev_file)
                h.net = net or Net()
                log(f"  re-matching {len(rows)} names against the stored shard ({len(h.artists)} artists)")
        listed = lambda: sorted({e["qid"] for n, e in h.seed.items() if e.get("qid")} & set(h.artists))
        stages = [("Seed musicians", lambda: h.seed_musicians(rows)),
                  ("Connected people, organisations, Wikipedia articles", lambda: h.enrich(listed()))
                  ] + (tail if rows else [])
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
                  ("Connected people, organisations, Wikipedia articles", lambda: h.enrich(
                      sorted(q for q, a in h.artists.items() if a["genres"])))] + tail
    path = os.path.join(OUT, f"harvest_{tag}.json.gz")
    # full documents: this run writes new and changed ones; unchanged ones are read from the stored snapshot
    import docstore
    prev = os.environ.get("PREVIOUS_HARVEST", "")
    h.docs = docstore.DocStore(read_roots=[os.path.join(prev, "docs")] if prev else [],
                               write_root=os.path.join(OUT, "docs"))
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
