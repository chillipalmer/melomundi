"""Identify the places and people in output/core_facts.jsonl and merge them into one list per musician.

  python3 pipeline/core_identify.py      (core_read.py runs it at the end; needs the internet)

For each fact:
- a name that is a link in the sentence: the link's Wikipedia article gives its Wikidata item;
- otherwise Wikidata's search, in the sentence's language then in English; the first result of the
  right kind is taken (a place has coordinates; a person is a human; a band is a group), and the
  fact is marked "searched" so the check page can show it was a guess;
- no match, but the same article ties the musician to someone of that name: that person ("same name");
- no match: kept with its name as written, marked "unidentified".

Then the checks that need the identity:
- a place must have coordinates (a person, an event or an organisation without a site is dropped);
- "member of" needs a group on one side (a parent or a teacher is not a band);
- people links need a person or a group.

Writes output/core_identified.json: per musician, each distinct fact once (merged across sentences
and language editions), with every sentence it came from, whether both models found it there, and
the identified item's label and coordinates.
"""
import collections
import math
import glob
import json
import re
import os
import sys
import time
import tomllib
import urllib.parse

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import core_read as C  # noqa: E402

CACHE = os.path.join(C.OUT, "core_identify_cache.json")
GROUP_CLASSES = {"Q215380", "Q2088357", "Q5741069", "Q281643", "Q9212979", "Q1344",  # band, ensemble, rock band, choir, orchestra…
                 "Q16887380"}
HUMAN = "Q5"
# an occupation is a musician's when Wikidata files it under one of these (subclass of, P279)
MUSIC_ROOTS = {"Q639669", "Q36834", "Q177220", "Q158852", "Q183945"}   # musician, composer, singer, conductor, producer
MUSICIAN = set()                                  # filled by musical_occupations()
BURIAL = {"Q39614", "Q1056719", "Q381885", "Q1569779", "Q2066414"}
NOT_PLACE = {"Q34770", "Q1288568", "Q33742", "Q231002", "Q41710", "Q33384"}   # languages, dialects, nationalities, peoples      # cemetery, mausoleum… a burial place is not a place of death
ROLE_ORDER = ["born", "died", "studied", "active", "lived", "recorded", "performed", "composed", "formed", "based"]
ALL = "--all" in sys.argv


def load_cache():
    c = json.load(open(CACHE, encoding="utf-8")) if os.path.exists(CACHE) else {"titles": {}, "search": {}, "items": {}}
    side = CACHE.replace(".json", ".publish.json")    # lookups of a site update that was stopped part-way
    if os.path.exists(side):
        try:
            for k, v in json.load(open(side, encoding="utf-8")).items():
                if isinstance(v, dict):
                    c.setdefault(k, {}).update({x: y for x, y in v.items() if x not in c[k]})
        except ValueError:
            pass
    return c


STREET = re.compile(r"(?i)\b(rua|rue|calle|avenida|avda|av\.|street|st\.|avenue|ave\.|road|rd\.|lane|square|terrace|"
                    r"straße|strasse|str\.|gasse|allee|platz|utca|út|tér|via|viale|piazza|corso|praça|praca|travessa|"
                    r"plaza|paseo|boulevard|bd|bld|place|quai|impasse|chaussée|ulica|ul\.)\b|(strasse|straße|gasse|platz|"
                    r"utca|tér)\b")


def geocode(cache, address, near):
    """An address (street, house number) with OpenStreetMap, inside the place it is near (a city's
    Wikidata item); returns (lat, lon, OSM id) or None. One request a second, as OpenStreetMap asks."""
    city = cache["items"].get(near, {})
    k = f"v4|{address}|{near}"   # v3: bounded to the city, nearest of five
    geo = cache.setdefault("geo", {})
    if k not in geo:
        q = f"{address}, {city.get('labels', {}).get('en') or city.get('label', '')}"
        la, lo = (city.get("coord") or [0, 0])
        time.sleep(1.1)
        try:                                      # only inside a box of about 20 km around the city
            r = C.get_json("https://nominatim.openstreetmap.org/search?" + urllib.parse.urlencode(
                {"q": q, "format": "jsonv2", "limit": 5, "addressdetails": 0, "bounded": 1,
                 "viewbox": f"{lo - 0.2},{la + 0.2},{lo + 0.2},{la - 0.2}"}), tries=3)
        except Exception:
            r = []
        if isinstance(r, list) and r:             # many towns have a calle Tucumán: the one nearest the city
            r.sort(key=lambda x: (float(x["lat"]) - la) ** 2 + (float(x["lon"]) - lo) ** 2)
            geo[k] = [float(r[0]["lat"]), float(r[0]["lon"]), f"osm:{r[0]['osm_type']}:{r[0]['osm_id']}"]
        else:
            geo[k] = None
        if geo[k] and city.get("coord"):          # far from the city it should be in: not this address
            la, lo = geo[k][0] - city["coord"][0], geo[k][1] - city["coord"][1]
            if (la * la + lo * lo) ** 0.5 > 0.15:
                geo[k] = None
    return geo[k]


def save(cache):
    """The lookups to disk, whole or not at all: a copy taken meanwhile never sees half a file."""
    with open(CACHE + ".tmp", "w", encoding="utf-8") as fh:
        json.dump(cache, fh, ensure_ascii=False)
    os.replace(CACHE + ".tmp", CACHE)


def title_batches(titles, most=50, room=6000):
    """Titles in batches of at most 50 that also fit in a web address: a Thai or Tamil letter takes nine
    characters there, and Wikipedia refuses addresses over about 8,000 (HTTP 414)."""
    batch, size = [], 0
    for t in titles:
        n = len(urllib.parse.quote_plus(t)) + 3
        if batch and (len(batch) == most or size + n > room):
            yield batch
            batch, size = [], 0
        batch.append(t)
        size += n
    if batch:
        yield batch


def titles_to_items(cache, lang, titles):
    todo = [t for t in titles if f"{lang}:{t}" not in cache["titles"]]
    for batch in title_batches(todo):
        r = C.get_json(f"https://{lang}.wikipedia.org/w/api.php?" + urllib.parse.urlencode(
            {"action": "query", "prop": "pageprops", "ppprop": "wikibase_item", "redirects": 1,
             "titles": "|".join(batch), "format": "json", "formatversion": 2}))["query"]
        norm = {n["from"]: n["to"] for n in r.get("normalized", [])}
        redir = {n["from"]: n["to"] for n in r.get("redirects", [])}
        found = {p["title"]: (p.get("pageprops") or {}).get("wikibase_item") for p in r.get("pages", [])}
        for t in batch:
            t2 = redir.get(norm.get(t, t), norm.get(t, t))
            cache["titles"][f"{lang}:{t}"] = found.get(t2)


def search(cache, lang, name):
    """Candidate Wikidata items for a name: the top results of that language's Wikipedia search,
    one request (Wikidata's own search is throttled for long runs)."""
    k = f"{lang}:{name}"
    if k not in cache["search"]:
        r = C.get_json(f"https://{lang}.wikipedia.org/w/api.php?" + urllib.parse.urlencode(
            {"action": "query", "generator": "search", "gsrsearch": name, "gsrlimit": 5, "gsrnamespace": 0,
             "prop": "pageprops", "ppprop": "wikibase_item", "format": "json", "formatversion": 2}))
        pages = sorted((r.get("query") or {}).get("pages", []), key=lambda p: p.get("index", 99))
        cache["search"][k] = [p["pageprops"]["wikibase_item"] for p in pages if (p.get("pageprops") or {}).get("wikibase_item")]
    return cache["search"][k]


def exact(cache, lang, names):
    """Names that are an article title (or a redirect to one) in that language: 50 per request, far cheaper
    than a search, which Wikipedia throttles. A hit is stored as that name's search result."""
    todo = [n for n in names if f"{lang}:{n}" not in cache["search"] and f"{lang}:{n}" not in cache.setdefault("exact", {})]
    for batch in title_batches(todo):
        r = C.get_json(f"https://{lang}.wikipedia.org/w/api.php?" + urllib.parse.urlencode(
            {"action": "query", "titles": "|".join(batch), "redirects": 1, "prop": "pageprops",
             "ppprop": "wikibase_item|disambiguation", "format": "json", "formatversion": 2}))
        q = r.get("query") or {}
        to = {}
        for m in (q.get("normalized") or []) + (q.get("redirects") or []):
            to[m["from"]] = m["to"]
        page = {p["title"]: p for p in q.get("pages", [])}
        for n in batch:
            t = n
            for _ in range(3):
                t = to.get(t, t)
            pp = (page.get(t) or {}).get("pageprops") or {}
            hit = pp.get("wikibase_item") if "disambiguation" not in pp else None
            cache["exact"][f"{lang}:{n}"] = hit
            if hit:
                cache["search"][f"{lang}:{n}"] = [hit]
        check_flags(cache)
        time.sleep(0.5)


# English first, then the multilingual name Wikidata now keeps for people, then Latin-script languages
LABEL_ORDER = ["en", "mul", "fr", "de", "es", "pt", "it", "hu", "ga", "yo", "ja", "ar", "hi", "bn"]


def items(cache, qids):
    todo = sorted({q for q in qids if q and "life" not in cache["items"].get(q, {})})
    for i in range(0, len(todo), 50):
        r = C.get_json("https://www.wikidata.org/w/api.php?" + urllib.parse.urlencode(
            {"action": "wbgetentities", "ids": "|".join(todo[i:i + 50]), "props": "labels|claims",
             "languages": "|".join(LABEL_ORDER), "format": "json"}))
        for q, e in r.get("entities", {}).items():
            claims = e.get("claims") or {}
            coord = None
            for c in claims.get("P625", []):
                v = ((c.get("mainsnak") or {}).get("datavalue") or {}).get("value")
                if v:
                    coord = [round(v["latitude"], 5), round(v["longitude"], 5)]
                    break
            ids = lambda p: [x for x in (((c.get("mainsnak") or {}).get("datavalue") or {}).get("value", {}).get("id")
                                         for c in claims.get(p, [])) if x]
            labels = e.get("labels") or {}
            labels = {k: v["value"] for k, v in labels.items()}

            def year(p):                          # earliest year given for birth (P569) or death (P570)
                ys = [int(m.group(1)) * (-1 if m.group(0).startswith("-") else 1) for c in claims.get(p, [])
                      for m in [re.match(r"[+-](\d{1,4})-", str((((c.get("mainsnak") or {}).get("datavalue") or {})
                                                             .get("value") or {}).get("time", "")))] if m]
                return min(ys) if ys else None
            cache["items"][q] = {"label": next((labels[k] for k in LABEL_ORDER if k in labels), q), "labels": labels,
                                 "coord": coord, "p31": ids("P31"), "up": ids("P131") + ids("P17"),
                                 "p106": ids("P106"), "p279": ids("P279"),
                                 "p19": ids("P19"), "p20": ids("P20"), "p27": ids("P27"), "life": [year("P569"), year("P570")],
                                 "kin": ids("P22") + ids("P25") + ids("P26") + ids("P40") + ids("P3373") + ids("P1038")}


# Wikidata classes of states and divisions that no longer exist: London also "lies in" the Kingdom of Wessex
FORMER = {"Q3024240", "Q99541706", "Q48349", "Q1790360", "Q28171280", "Q11514315", "Q1620908", "Q19953632",
          "Q26830017", "Q47530375", "Q18867465", "Q2560551", "Q67376938"}


def town_coordinates(cache, facts):
    """A place put right by hand or by review may have no coordinates of its own (a school): it takes those of
    the town it is in, and "borrowed" records which. An entry that shares its coordinates with a place it lies
    in, with no record of why, is asked of Wikidata again, never guessed at: London has the coordinates of the
    old United Kingdom, was taken for a country's middle, and was given those of Wessex (26 Dec 2026). So is an
    entry with none: the same step took theirs from the United States, the United Kingdom, France, Germany and four
    more countries, each being its own country, and every fact naming them was dropped."""
    its = cache["items"]
    fixed = [f for f in facts if f["kind"] == "place" and f.get("wd_fix")]
    again = sorted({q for q in (f["wd_fix"] for f in fixed) if its.get(q)
                    and "asked" not in its[q] and "borrowed" not in its[q]
                    and (not its[q].get("coord") or
                         any(u != q and its.get(u, {}).get("coord") == its[q]["coord"] for u in its[q].get("up", [])))})
    old = {q: its.pop(q) for q in again}
    try:
        items(cache, again)
    finally:                                      # Wikidata did not answer: what was there stays, to ask next time
        for q in again:
            its.setdefault(q, old[q])
    for q in again:
        if its[q] is not old[q]:
            its[q]["asked"] = True
    for f in fixed:
        it = its.get(f["wd_fix"], {})
        if not it or it.get("coord"):
            continue
        up = [f["wd_town"]] if f.get("wd_town") else list(it.get("up", []))
        for _ in range(3):
            items(cache, up)
            up = [u for u in up if not FORMER & set(its.get(u, {}).get("p31", []))]
            # a town's coordinates, never a country's middle (P17 lists a country as its own)
            u = next((u for u in up if its.get(u, {}).get("coord") and u not in its[u].get("up", [])), None)
            if u:
                it["coord"], it["borrowed"] = its[u]["coord"], u
                break
            up = [x for u in up for x in its.get(u, {}).get("up", []) if x not in its.get(x, {}).get("up", [x])]


def musical_occupations(cache, occs, depth=5, roots=MUSIC_ROOTS):
    """The occupations (or classes) among occs that Wikidata files under one of roots, following subclass of."""
    known = {}
    frontier = set(occs)
    for _ in range(depth):
        for q in frontier:
            if q in cache["items"] and "p279" not in cache["items"][q]:
                cache["items"].pop(q)
        items(cache, [q for q in frontier if q not in cache["items"]])
        frontier = {u for q in frontier for u in cache["items"].get(q, {}).get("p279", [])} - set(cache["items"])
        if not frontier:
            break
    def up(q, seen):
        if q in roots:
            return True
        if q in seen:
            return False
        seen.add(q)
        return any(up(u, seen) for u in cache["items"].get(q, {}).get("p279", []))
    return {q for q in occs if up(q, set())}


# who is read in full: musicians, groups, and lyricists or songwriters who write words with musicians.
# A poet whose poems others set to music is not, nor is he a link (text_only_writers)
READ_ROOTS = MUSIC_ROOTS | {"Q822146", "Q753110"}       # lyricist, songwriter


def left_out():
    """curation/not_musicians.json: people judged by hand, since Wikidata calls Meryl Streep a singer and a
    lyricist a poet. people and names: no part of the map; article_only: not read, but links to them stay."""
    p = os.path.join(C.ROOT, "curation", "not_musicians.json")
    d = json.load(open(p, encoding="utf-8")) if os.path.exists(p) else {}
    return {"people": d.get("people", {}), "article_only": d.get("article_only", {}),
            "names": {C.fold(n) for n in d.get("names", {})},
            "worked": set(d.get("worked_with_musicians", {}).get("people", {})),
            "worked_names": {C.fold(n) for n in d.get("worked_with_musicians", {}).get("names", {})}}


def leave_out(facts, out):
    """Drop every fact of, and every link to, someone who is not a musician. Returns how many."""
    n = 0
    for f in facts:
        if f["_s"] in out["people"] or f["_s"] in out["article_only"]:
            why = "the article is not about a musician"
        elif f["kind"] == "person" and (f["qid"] in out["people"] if f["qid"] else C.fold(f["name"]) in out["names"]):
            why = "a link to someone who is not a musician"
        else:
            continue
        n += not f.get("drop")
        f["drop"] = why
    return n


# links that do not show a writer working with a musician: their words set, sung or admired
SET_ONLY = {"set_text_by", "text_set_by", "performed_work_by", "work_performed_by", "influenced", "influenced_by"}


def text_only_writers(facts, cache, out):
    """Drop every link to a poet or writer whose words were only set to music, without them taking part
    (Shakespeare, Rilke): Noah, 26 Dec 2026, replacing the rule of 24 Dec that kept them as links. One who
    worked with any musician in their lifetime stays: a collaboration in any article read, a musical
    occupation in Wikidata, or worked_with_musicians in curation/not_musicians.json. Returns how many."""
    who = {}
    for f in facts:
        if f["kind"] == "person" and not f.get("drop"):
            who.setdefault(f["qid"] or "name:" + C.fold(f["name"]), []).append(f)
    subjects = {f["_s"] for f in facts if not f.get("drop")}
    found = {k: fs for k, fs in who.items() if k not in subjects and any(f["role"] in ("set_text_by", "performed_work_by") for f in fs)
             and all(f["role"] in SET_ONLY for f in fs) and k not in out.get("worked", ())
             and not (k.startswith("name:") and k[5:] in out.get("worked_names", ()))}
    items(cache, sorted(k for k in found if not k.startswith("name:")))
    occ = {k: set(cache["items"].get(k, {}).get("p106", [])) for k in found}
    music = musical_occupations(cache, set().union(*occ.values()), roots=READ_ROOTS) if occ else set()
    n = 0
    for k, fs in found.items():
        it = cache["items"].get(k, {})
        if occ[k] & music or (it.get("p31") and HUMAN not in it["p31"]):
            continue                             # a musician or a group
        if not any(f["role"] == "set_text_by" for f in fs) and "Q49757" not in occ[k]:
            continue                             # only sung: a poet goes (Noah, 2 Jan 2027), a songwriter Wikidata doesn't know as one stays
        for f in fs:
            f["drop"] = "a writer whose words were set to music without them"
            n += 1
    return n


def hand_picked():
    """Queue entries marked seed: chosen by hand as musicians, so Wikidata's occupations don't decide."""
    p = os.path.join(C.ROOT, "curation", "reading_queue.json")
    return {m["qid"] for m in (json.load(open(p, encoding="utf-8")) if os.path.exists(p) else {"queue": []})["queue"]
            if m.get("seed")}


def not_musician(cache, qid):
    """Why the queue's Wikidata item is not someone to read, or None: a namesake item for a surname
    ("Schumann" Q65558563), a poet, an actor."""
    out = left_out()
    hand = out["people"].get(qid) or out["article_only"].get(qid)
    if hand:
        return "left out by hand: " + hand["why"]
    if qid in hand_picked():                      # Ibrahim Awad, only an "artist" to Wikidata, was skipped once
        return None
    items(cache, [qid])
    it = cache["items"].get(qid)
    if not it:
        return "no Wikidata item"
    p31, occ = set(it.get("p31", [])), set(it.get("p106", []))
    if p31 & GROUP_CLASSES or musical_occupations(cache, p31, roots={"Q2088357", "Q215380"}):
        return None
    if HUMAN not in p31:
        return "not a person or group"
    if not occ:
        return "no occupation in Wikidata"
    if not musical_occupations(cache, occ, roots=READ_ROOTS):
        return "not a musician (" + ", ".join(cache["items"].get(o, {}).get("label", o) for o in sorted(occ)[:3]) + ")"
    return None


def check_flags(cache):
    for flag in ("STOP", "RESTART"):
        if os.path.exists(os.path.join(C.OUT, flag)):
            json.dump(cache, open(CACHE, "w", encoding="utf-8"), ensure_ascii=False)
            sys.exit(f"{flag} file found: stopping (lookups so far are kept).")


def all_ancestors(cache, qids, depth=6):
    """qid -> every place it lies in (administrative unit, country), fetched level by level in batches."""
    for q in qids:                                # items cached before "up" was recorded are fetched again
        if q in cache["items"] and "up" not in cache["items"][q]:
            cache["items"].pop(q)
    frontier = set(qids)
    for _ in range(depth):
        check_flags(cache)
        items(cache, [q for q in frontier if q not in cache["items"]])
        frontier = {u for q in frontier for u in cache["items"].get(q, {}).get("up", [])} - set(cache["items"])
        if not frontier:
            break
    items(cache, list(frontier))
    out = {}
    for q in qids:
        seen, todo = set(), [q]
        while todo:
            for u in cache["items"].get(todo.pop(), {}).get("up", []):
                if u not in seen:
                    seen.add(u)
                    todo.append(u)
        out[q] = seen
    return out


def km(a, b):
    """Great-circle distance in km between two [lat, lon] points."""
    p = math.pi / 180
    x = math.sin((b[0] - a[0]) * p / 2) ** 2 + math.cos(a[0] * p) * math.cos(b[0] * p) * math.sin((b[1] - a[1]) * p / 2) ** 2
    return 12742 * math.asin(math.sqrt(min(1.0, x)))


# a building or institution rather than a town: many share a name ("St Michael's School", "Teatro Ópera",
# "Symphony Hall"), so one found by search must lie where the article puts the musician
VENUE = re.compile(r"church|iglesia|igreja|kirche|église|eglise|chiesa|cathedral|catedral|kathedrale|\bdom\b|abbey|"
                   r"abbaye|kloster|school|escuela|escola|schule|école|ecole|gymnasium|colegio|college|collège|lycée|"
                   r"universi|conservato|konservator|academ|akadem|theat|teatr|théâtre|\bcine|kino|cabaret|club|\bhall\b|"
                   r"saal|palac|palais|palazzo|opera|\boper\b|casino|hotel|museum|museo|stadium|estadio|arena|studio|"
                   r"教会|学校|大学|劇場|ホール|كنيسة|مدرسة|جامعة|مسرح", re.I)


def name_ok(fact, it):
    """A search hit must carry the name: a person's name within one of its labels ("Czerny" in
    "Carl Czerny"); a place's name and a label nearly the same words ("Escuela Superior de Música de
    Colonia" fits "Escuela Superior de Música y Danza de Colonia"; "National Conservatory" does not fit
    the one in New York, nor "Rua Conde de Bonfim" a metro station)."""
    words = set(C.fold(fact["name"]).split())
    if not words:
        return False
    for label in (it.get("labels") or {"x": it.get("label", "")}).values():
        lw = set(C.fold(label).split())
        if fact["kind"] == "person" and words <= lw:
            return True
        if fact["kind"] == "place" and lw and len(words & lw) / len(words | lw) >= 0.6:
            return True
    return False


def kind_ok(fact, it, searched=False):
    if fact["kind"] == "place":
        return bool(it.get("coord"))
    human, group = HUMAN in it["p31"], bool(GROUP_CLASSES & set(it["p31"]))
    if searched and fact["role"] not in ("student_of", "teacher_of", "influenced_by", "influenced", "set_text_by", "text_set_by"):
        # a name found by search must be a musician (or a group): De Dannan's Brian McGrath is not the
        # army officer, Hedningarna's Tollin not the film director, Savall's Diego Ortiz not the historian
        return group if fact["role"] == "member_of" else \
            (group or (human and bool(MUSICIAN & set(it.get("p106", [])))))
    if fact["role"] == "member_of":              # S was in a band: the other is the group
        return group
    if fact["role"] == "has_member":             # S is the band: the other is a person (or a group within it)
        return human or group
    if fact["role"] in ("influenced_by", "influenced", "played_with", "family"):     # performing for a pope is not
        # playing with him; a relative belongs here only as a musician
        return group or (human and bool(MUSICIAN & set(it.get("p106", []))))
    return human or group


def judged_wrong():
    """(musician, role, item) of every link whose match Claude's review found to be the wrong person."""
    p = os.path.join(C.ROOT, "curation", "core_claude", "reviews.json")
    out = set()
    for k, v in (json.load(open(p, encoding="utf-8")) if os.path.exists(p) else {}).items():
        s, kind, role, target = k.split("|")[:4]
        if kind == "link" and v.get("verdict") == "wrong_match":
            out.add((s, {"related": "family"}.get(role, role), target.replace("wd:", "")))
    return out


def wrong_places():
    """(musician, role, item) of every place marked wrong in curation/artists."""
    out = set()
    for p in glob.glob(os.path.join(C.ROOT, "curation", "artists", "*--Q*.toml")):
        with open(p, "rb") as fh:
            for r in tomllib.load(fh).get("reject", []):
                out.add((p.rsplit("--", 1)[1][:-5], r.get("role"), str(r.get("place", "")).replace("wd:", "")))
    return out


def infobox_gaps(facts, cache, wrong):
    """The infobox fills a gap, no more: a birthplace for a person, an origin for a group, when nothing from the
    text stands (a place marked wrong does not). The first place it names that is matched is kept; one with no
    link must be where Wikidata has them born, or it may be a namesake."""
    good = [f for f in facts if f["kind"] == "place" and f["qid"] and not f.get("drop") and
            (f["_s"], "place", f["role"], f["qid"]) not in wrong]
    has = {(f["_s"], "born" if f["role"] == "born" else "formed") for f in good
           if "box" not in f and f["role"] in ("born", "formed", "based")}
    best = {}
    for f in good:
        if "box" not in f:
            continue
        it = cache["items"].get(f["_s"], {})
        person = "Q5" in it.get("p31", [])
        sure = f["how"] in ("link", "correction") or (f["role"] == "born" and it.get("p19"))
        if (f["role"] == "born") == person and sure and (f["_s"], f["role"]) not in has and \
                cache["items"].get(f["qid"], {}).get("coord"):
            k = (f["_s"], f["role"])
            best[k] = min(best.get(k, f), f, key=lambda x: x["box"])
    keep = {id(f) for f in best.values()}
    for f in facts:
        if "box" in f and id(f) not in keep and not f.get("drop"):
            f["drop"] = "the infobox only fills gaps"
    print(f"{len(keep)} birthplaces and origins from infoboxes, where the text gives none", flush=True)


def put_right():
    """(musician, role, item) of every place that Claude's review found to be the right one."""
    p = os.path.join(C.ROOT, "curation", "core_claude", "reviews.json")
    return {(*k.split("|")[0:3:2], v["right_item"])
            for k, v in (json.load(open(p, encoding="utf-8")) if os.path.exists(p) else {}).items()
            if k.split("|")[1] == "fact" and v.get("verdict") == "wrong_match" and v.get("right_item")}


def same_name(facts, cache, wrong=frozenset()):
    """A name that found nothing is whoever the same article already ties to the musician under that name:
    J Dilla linked in one sentence of Bilal's article and only named in another is one person, not a second
    entry mm:j-dilla. The search misses them when the plain name is another article's title (Nirvana, the
    belief), or when the person is no musician (Mina's guest Javier Zanetti). Names count both ways: someone
    only named here, whose own article links this musician, is that person too. Two people of one name (Violeta
    Parra's son and grandson, both Angel Parra) are left as they are, and a match judged wrong (judged_wrong)
    says nothing: "collaborated" with a racing cyclist, marked wrong, must not come back as "played with" her.
    Returns how many facts it matched."""
    known = {}                                    # musician -> {folded name: items}

    def names(q, sure, *read):
        it = cache["items"].get(q, {})
        own = {C.fold(x) for x in [it.get("label") or "", *(it.get("labels") or {}).values()] if x and x != q}
        if not sure:                              # itself a search result: only by its full name ("Stan",
            return {n for n in own if " " in n}   # Carl Perkins' son, is not MC Stan)
        # a name as read counts only if the item carries it: links can lead elsewhere (a drummer to his band)
        return own | {C.fold(n) for n in read if n and name_ok({"kind": "person", "name": n}, it)}

    def add(s, q, ns):
        for n in ns - {""}:
            known.setdefault(s, {}).setdefault(n, set()).add(q)

    subject = {f["_s"]: f["subject"] for f in facts}
    for f in facts:
        if f["kind"] == "person" and f["qid"] and not f.get("drop") and f["qid"] != f["_s"] \
                and (f["_s"], f["role"], f["qid"]) not in wrong:
            sure = f["how"] != "searched"
            add(f["_s"], f["qid"], names(f["qid"], sure, f["name"], f.get("latin")))
            if f["qid"] in subject:
                add(f["qid"], f["_s"], names(f["_s"], sure, subject[f["_s"]]))
    n = 0
    for f in facts:
        if f["kind"] != "person" or f["qid"] or f["how"] != "unidentified" or f.get("drop") or f.get("by_name"):
            continue
        k = known.get(f["_s"], {})
        hits = k.get(C.fold(f["name"]), set()) | (k.get(C.fold(f["latin"]), set()) if f.get("latin") else set())
        if len(hits) != 1:
            continue
        q = next(iter(hits))
        if f["role"] == "family" and q not in cache["items"].get(f["_s"], {}).get("kin", []):
            continue                              # relatives share names: Nana Caymmi's son João Gilberto is
            # not the singer she performed with; only a relative Wikidata records
        f["qid"], f["how"] = q, "same name"
        n += 1
    return n


def main(path=None, prefix="core"):
    """prefix names the outputs: <prefix>_identified.json and <prefix>_dropped.jsonl (books: "book")."""
    path = path or os.path.join(C.OUT, "core_facts.jsonl")
    facts = [json.loads(line) for line in open(path, encoding="utf-8")]
    for f in facts:
        f["_s"] = f.pop("qid")                    # the musician; "qid" becomes the place or person found
    cache = load_cache()
    print(f"Identifying {len(facts)} facts…", flush=True)
    for f in facts:                               # "Mt. Lambert" is found as "Mount Lambert"
        if f["kind"] == "place" and not f.get("latin") and re.search(r"\b(Mt|Ft|Pt)\.", f["name"]):
            f["latin"] = re.sub(r"\bMt\.\s*", "Mount ", re.sub(r"\bFt\.\s*", "Fort ", re.sub(r"\bPt\.\s*", "Point ", f["name"])))
    # corrections by hand: "<musician>|<name as read>" -> "<lang>:<Wikipedia title>", "wd:<item>",
    # "name:<full name>" (a real person with no Wikidata item: kept by name), or null (not a place or
    # person to keep). "<musician>|<name as read>|<role>" is for facts of that role only, and goes first:
    # a "London" that is Abbey Road where they recorded is still London where they were born
    corr_path = os.path.join(C.ROOT, "curation", "corrections.json")
    corr = json.load(open(corr_path, encoding="utf-8")).get("items", {}) if os.path.exists(corr_path) else {}
    for f in facts:
        k = f"{f['_s']}|{f['name']}"
        k = f"{k}|{f['role']}" if f"{k}|{f['role']}" in corr else k
        if k in corr:
            if corr[k] is None:
                f["drop"] = "corrected by hand: not kept"
            elif corr[k].startswith("wd:"):         # a Wikidata item, found by Claude's review of a Wrong mark
                f["wd_fix"], f["corrected"] = corr[k][3:].split("@")[0], True
                if "@" in corr[k]:                  # and the town it is in, for one without coordinates
                    f["wd_town"] = corr[k].split("@")[1]
            elif corr[k].startswith("name:"):       # never looked up again: a search finds only namesakes
                f["name"], f["link"], f["latin"], f["by_name"] = corr[k][5:], None, None, True
            else:
                f["link_lang"], f["link"] = corr[k].split(":", 1)
                f["corrected"] = True
    by_lang = {}
    for f in facts:
        if f.get("link"):
            by_lang.setdefault(f.get("link_lang", f["lang"]), set()).add(f["link"])
    for lang, ts in by_lang.items():
        titles_to_items(cache, lang, sorted(ts))
    json.dump(cache, open(CACHE, "w", encoding="utf-8"), ensure_ascii=False)

    # linked names first; then a search for the rest (a fact's first fitting search result)
    for f in facts:
        f["qid"] = f.get("wd_fix") or (cache["titles"].get(f"{f.get('link_lang', f['lang'])}:{f['link']}") if f.get("link") else None)
        f["how"] = ("correction" if f.get("corrected") else "link") if f["qid"] else "unidentified" if f.get("by_name") else None
    for f in facts:                                 # people cached before occupations were recorded
        if f["kind"] == "person" and f["qid"] and "p106" not in cache["items"].get(f["qid"], {"p106": 0}):
            cache["items"].pop(f["qid"], None)
    items(cache, [f["qid"] for f in facts])
    town_coordinates(cache, facts)
    # family from Wikidata (parents, spouses, children, siblings, relatives): the models never say so
    subjects = sorted({f["_s"] for f in facts})
    for q in subjects:
        if q in cache["items"] and "p20" not in cache["items"][q]:
            cache["items"].pop(q)
    for q in subjects:                            # musicians cached before citizenship (P27) was kept
        if q in cache["items"] and "p27" not in cache["items"][q]:
            cache["items"].pop(q)
    items(cache, subjects)
    # only musicians (and groups, and lyricists) are read in full: an actor, a poet or a namesake item in
    # the queue gives no facts (curation/core_claude/skipped.json lists them)
    core = set(json.load(open(os.path.join(C.ROOT, "curation", "core.json"), encoding="utf-8")))
    notm = {q: w for q in subjects if q not in core for w in [not_musician(cache, q)] if w}
    # a poet who wrote words with musicians is a lyricist, whatever Wikidata calls them (Ahmed Rami with
    # Umm Kulthum): a credited collaboration with a linked musician keeps the article
    MUSICIAN.update(musical_occupations(cache, {o for f in facts if f["_s"] in notm and f["qid"]
                                                for o in cache["items"].get(f["qid"], {}).get("p106", [])}))
    for q in list(notm):
        partners = {f["qid"] for f in facts if f["_s"] == q and f["role"] == "collaborated" and f["qid"] and
                    MUSICIAN & set(cache["items"].get(f["qid"], {}).get("p106", []))}
        if partners:
            notm.pop(q)
    keep = os.path.join(C.ROOT, "curation", "core_claude", "keep_subjects.json")   # Noah's calls
    for q in (json.load(open(keep, encoding="utf-8")).get("keep", {}) if os.path.exists(keep) else {}):
        notm.pop(q, None)
    if notm:
        skp = os.path.join(C.ROOT, "curation", "core_claude", "skipped.json")
        sk = json.load(open(skp, encoding="utf-8")) if os.path.exists(skp) else {}
        for q, w in notm.items():
            sk.setdefault(q, {"label": cache["items"].get(q, {}).get("label", q), "why": w})
        json.dump(sk, open(skp, "w", encoding="utf-8"), ensure_ascii=False, indent=1, sort_keys=True)
        print(f"{len(notm)} read but not musicians: their facts are not kept", flush=True)
    for f in facts:
        if f["_s"] in notm:
            f["drop"] = "the article is not about a musician"
    kin = {q: set(cache["items"].get(q, {}).get("kin", [])) for q in subjects}
    for f in facts:
        if f["kind"] == "person" and f["qid"] and f["qid"] in kin.get(f["_s"], ()):
            f["role"] = "family"
            f.pop("drop", None)

    GROUP_CLASSES.update(musical_occupations(cache, {c for f in facts if f["kind"] == "person" and f["qid"]
                                                     for c in cache["items"].get(f["qid"], {}).get("p31", [])},
                                             roots={"Q2088357", "Q215380"}))   # orchestras, choirs, bands of every kind
    MUSICIAN.update(musical_occupations(cache, {o for f in facts if f["kind"] == "person" and f["qid"]
                                                 for o in cache["items"].get(f["qid"], {}).get("p106", [])}))
    # a surname alone is the person the same article names in full ("Mulligan" -> "Gerry Mulligan",
    # "Czerny" -> "Carl Czerny"), when only one full name fits; it is looked up as that full name
    full = {}
    for f in facts:
        if f["kind"] == "person" and len(C.fold(f["name"]).split()) > 1:
            full.setdefault((f["_s"], C.fold(f["name"]).split()[-1]), set()).add(f["name"])
    for f in facts:
        w = C.fold(f["name"]).split()
        if f["kind"] == "person" and len(w) == 1 and not f["qid"]:
            cand = full.get((f["_s"], w[0]), set())
            if len(cand) == 1:
                f["name"] = next(iter(cand))
    need = [f for f in facts if not f.get("by_name") and not (f["qid"] and kind_ok(f, cache["items"].get(f["qid"], {"p31": []})))]
    for f in need:
        if f["how"] == "link":                   # the name sits inside a link to something else (an album
            f["qid"], f["how"] = None, None      # titled after two artists): look the name itself up instead
    if not ALL:                                   # facts only one model found wait for a later pass (--all)
        for f in need:
            if f["status"] != "settled":
                f["how"] = "not looked up"
        need = [f for f in need if f["status"] == "settled"]
    wrong = {(m, r, t) for m, r, t in wrong_places()}     # an infobox place is searched only where there is a gap
    filled = {(f["_s"], "born" if f["role"] == "born" else "formed") for f in facts if f["kind"] == "place" and
              "box" not in f and f["role"] in ("born", "formed", "based") and f["qid"] and (f["_s"], f["role"], f["qid"]) not in wrong}
    need = [f for f in need if "box" not in f or (f["_s"], f["role"]) not in filled]
    # every distinct name searched once, in the sentence's language and in English
    keys = list(dict.fromkeys([(lang, f["name"]) for f in need for lang in dict.fromkeys([f["lang"], "en"])] +
                              [("en", f["latin"]) for f in need if f.get("latin")]))   # 美空ひばり -> Hibari Misora
    for lang in sorted({k[0] for k in keys}):
        exact(cache, lang, [k[1] for k in keys if k[0] == lang])
    json.dump(cache, open(CACHE, "w", encoding="utf-8"), ensure_ascii=False)
    hits = {k[1] for k in keys if cache["exact"].get(f"{k[0]}:{k[1]}")}
    keys = [k for k in keys if f"{k[0]}:{k[1]}" in cache["search"] or k[1] not in hits]   # a title found: no search
    # the sentence's own language first; English only for a name that search found nothing for there
    keys.sort(key=lambda k: k[0] == "en")
    latin = {f["latin"] for f in need if f.get("latin")}
    other = {}
    for k in keys:
        if k[0] != "en":
            other.setdefault(k[1], []).append(k[0])
    print(f"Searching Wikidata for {len(keys)} names…", flush=True)
    saved, saved_at = len(cache["search"]), time.time()
    for n, (lang, name) in enumerate(keys, 1):
        if lang == "en" and name not in latin and any(cache["search"].get(f"{o}:{name}") for o in other.get(name, [])):
            continue                              # found in the sentence's language: no second search
        if f"{lang}:{name}" not in cache["search"]:
            time.sleep(1.5)                       # a steady pace: bursts get throttled for a minute at a time
        try:
            search(cache, lang, name)
        except OSError:
            cache["search"][f"{lang}:{name}"] = []
        check_flags(cache)
        if n % 50 == 0:
            print(f"  {n}/{len(keys)}", flush=True)
            # the file is large: saved only when something is new, at most every two minutes
            if len(cache["search"]) != saved and time.time() - saved_at > 120:
                save(cache)
                saved, saved_at = len(cache["search"]), time.time()
    cand_ids = {q for k in keys for q in cache["search"].get(f"{k[0]}:{k[1]}", [])}
    for q in cand_ids:                            # cached before occupations were recorded
        if q in cache["items"] and "p106" not in cache["items"][q]:
            cache["items"].pop(q)
    items(cache, list(cand_ids))
    GROUP_CLASSES.update(musical_occupations(cache, {c for q in cand_ids for c in cache["items"].get(q, {}).get("p31", [])},
                                             roots={"Q2088357", "Q215380"}))
    MUSICIAN.update(musical_occupations(cache, {o for q in cand_ids for o in cache["items"].get(q, {}).get("p106", [])}))
    json.dump(cache, open(CACHE, "w", encoding="utf-8"), ensure_ascii=False)
    linked = {}                                   # per musician: items its sentences identify by link
    for f in facts:
        if f["how"] == "link" and f["qid"] and "box" not in f:
            linked.setdefault(f["_s"], set()).add(f["qid"])
    anchors = {}                                  # per musician: where its linked places are
    for f in facts:
        c = cache["items"].get(f["qid"] or "", {}).get("coord") if f["kind"] == "place" and f["how"] == "link" and "box" not in f else None
        if c:
            anchors.setdefault(f["_s"], []).append(c)

    def far(s, q):                                # km from the musician's nearest linked place
        c, a = cache["items"].get(q, {}).get("coord"), anchors.get(s)
        return min(km(c, x) for x in a) if c and a else None

    for f in need:
        cands = []
        for lang in dict.fromkeys([f["lang"], "en"]):
            cands += [q for q in cache["search"].get(f"{lang}:{f['name']}", []) if q not in cands and q != f["_s"]]
        if f.get("latin"):
            cands += [q for q in cache["search"].get(f"en:{f['latin']}", []) if q not in cands and q != f["_s"]]
        relative = next((q for q in cands if q in kin.get(f["_s"], ())), None) if f["kind"] == "person" else None
        if relative:                              # a relative of the musician, whatever link the models chose
            f["qid"], f["how"], f["role"] = relative, "searched", "family"
            continue
        if f["role"] == "family":                 # most relatives have no item: a namesake found by search is
            f["qid"], f["how"] = None, "unidentified"     # someone else (Piaf's cousin Cécile Bernier)
            continue
        fits = [q for q in cands if kind_ok(f, cache["items"].get(q, {"p31": []}), searched=True) and
                (cache.get("exact", {}).get(f"{f['lang']}:{f['name']}") == q or
                 cache.get("exact", {}).get(f"en:{f['name']}") == q or name_ok(f, cache["items"].get(q, {})) or
                 (f.get("latin") and (cache.get("exact", {}).get(f"en:{f['latin']}") == q or
                                      name_ok(dict(f, name=f["latin"]), cache["items"].get(q, {})))))]
        hit = next((q for q in fits if q in linked.get(f["_s"], ())), None) or (fits[0] if fits else None)
        if f["kind"] == "place" and hit and hit not in linked.get(f["_s"], ()) and (far(f["_s"], hit) or 0) > 300:
            near = [q for q in fits[:6] if (far(f["_s"], q) if far(f["_s"], q) is not None else 1e9) <= 300]
            if near:                              # several namesakes: the one near the musician's other places
                hit = min(near, key=lambda q: far(f["_s"], q))
        f["qid"], f["how"] = (hit, "searched") if hit else (None, "unidentified")
        if f["kind"] == "place" and hit:
            f["_fits"] = [q for q in fits[:6] if q not in linked.get(f["_s"], ())]

    for f in facts:                                # the musician linked to themselves
        if f["kind"] == "person" and f["qid"] == f["_s"]:
            f["drop"] = "the musician themselves"

    for f in facts:
        p31 = set(cache["items"].get(f["qid"], {}).get("p31", [])) if f["qid"] else set()
        if f["kind"] == "place" and f["role"] in ("died", "lived") and BURIAL & p31:
            f["drop"] = "a burial place"
        if f["kind"] == "place" and NOT_PLACE & p31:
            f["drop"] = "a language or people, not a place"
    for f in facts:                                # items cached with no English label: fetch other languages
        if f["qid"] and cache["items"].get(f["qid"], {}).get("label") == f["qid"]:
            cache["items"].pop(f["qid"])
    items(cache, [f["qid"] for f in facts if f["qid"]])

    # born and died: only the musician's own places, as Wikidata records them (the models attach a
    # father's or a friend's death to the musician). A place inside or containing that place stays.
    own = {"born": "p19", "died": "p20"}
    pl = sorted({f["qid"] for f in facts if f["kind"] == "place" and f["role"] in own and f["qid"]} |
                {p for q in subjects for k in own.values() for p in cache["items"].get(q, {}).get(k, [])})
    anc0 = all_ancestors(cache, pl)
    elsewhere, agreed = [], set()
    for f in facts:
        if f["kind"] == "place" and f["role"] in own and f["qid"] and not f.get("drop"):
            ref = cache["items"].get(f["_s"], {}).get(own[f["role"]], [])
            if ref and not any(f["qid"] == r or r in anc0.get(f["qid"], ()) or f["qid"] in anc0.get(r, ()) for r in ref):
                elsewhere.append(f)
            elif "box" not in f:
                agreed.add((f["_s"], f["role"]))
    found = put_right()
    def beside(f):                                # an infobox birthplace is the musician's own: its link stands, and so
        c = cache["items"].get(f["qid"], {}).get("coord")    # does a town by Wikidata's (Skepta: London, not just England)
        refs = [cache["items"].get(r, {}).get("coord") for r in cache["items"].get(f["_s"], {}).get(own[f["role"]], [])]
        return f["how"] == "link" or any(c and r and km(c, r) <= 50 for r in refs)
    elsewhere = [f for f in elsewhere if not ("box" in f and beside(f))]
    for f in elsewhere:                           # the place Claude's review found for this birth or death stands when
        # it is all there is: Wikidata often leaves the city out above a suburb (Wizkid's Ojuelegba, Lagos)
        if (f["_s"], f["role"], f["qid"]) not in found or (f["_s"], f["role"]) in agreed:
            f["drop"] = f"not where Wikidata says they were {f['role']}"

    # street addresses ("Rua Conde de Bonfim, 634", "105 rue Orfila") have no Wikidata item: OpenStreetMap
    # finds them inside a city the sentence names, or else the city of the musician's other facts there
    cities = {}
    for f in facts:
        it = cache["items"].get(f["qid"] or "", {})
        if f["kind"] == "place" and f["qid"] and not f.get("drop") and it.get("coord") and f["qid"] not in it.get("up", []) and "box" not in f:
            cities.setdefault(f["_s"], collections.Counter())[f["qid"]] += 1      # (not countries)
    for f in facts:
        if f["kind"] != "place" or f["qid"] or f.get("drop") or not STREET.search(f["name"]):
            continue
        same = [o["qid"] for o in facts if o is not f and o["kind"] == "place" and o["qid"] and o["_s"] == f["_s"]
                and o["lang"] == f["lang"] and o["n"] == f["n"]]
        near = [q for q in same if q not in cache["items"].get(q, {}).get("up", [])] or \
            [q for q, _ in cities.get(f["_s"], collections.Counter()).most_common(3)]
        for q in near:
            g = geocode(cache, f["name"], q)
            if g:
                cache["items"][g[2]] = {"label": f["name"], "labels": {}, "coord": [g[0], g[1]], "p31": [],
                                        "up": [q], "p106": [], "p279": [], "life": [None, None]}
                f["qid"], f["how"] = g[2], "address"
                break

    # working or playing together, or teaching, needs both alive at the same time: Tsunku setting Hibari
    # Misora's words in 2002, thirteen years after her death, is not a collaboration; nobody studies with
    # a teacher who died before they were five
    TOGETHER = {"collaborated", "played_with", "teacher_of", "student_of", "member_of", "has_member"}
    items(cache, sorted({f["_s"] for f in facts} | {f["qid"] for f in facts if f["qid"] and f["kind"] == "person"}))

    def apart(f):                                 # never alive at the same time, or not at the fact's date
        if f["kind"] != "person" or f["role"] not in TOGETHER or not f["qid"] or f.get("drop"):
            return False
        b1, d1 = (cache["items"].get(f["_s"], {}).get("life") or [None, None])
        b2, d2 = (cache["items"].get(f["qid"], {}).get("life") or [None, None])
        y = re.search(r"\b(1[0-9]{3}|20[0-9]{2})\b", f.get("date") or "")
        y = int(y.group(1)) if y else None
        return bool((d1 and b2 and b2 > d1 - (5 if f["role"] == "teacher_of" else 0)) or
                    (d2 and b1 and b1 > d2 - (5 if f["role"] == "student_of" else 0)) or
                    (y and ((d1 and y > d1) or (d2 and y > d2))))

    for f in facts:
        if apart(f):
            if f["how"] == "searched":           # the person is real, the match is not (Shankar's teacher
                f["qid"], f["how"] = None, "unidentified"   # "Khan" is not Genghis Khan): keep the name
            else:
                f["drop"] = "not alive at the same time"
    # after that check, so that only facts that stand say who a name is, and nobody loses their last link
    n = same_name(facts, cache, judged_wrong())
    print(f"{n} names are people the same musician is already tied to", flush=True)
    for f in facts:
        if f["how"] == "same name" and apart(f):
            f["drop"] = "not alive at the same time"

    print(f"{leave_out(facts, left_out())} facts left out: not about musicians", flush=True)
    print(f"{text_only_writers(facts, cache, left_out())} links left out: writers whose words were only set to music", flush=True)

    # "X in Y": a searched place followed closely by another place of the sentence, with no comma or
    # "and" between ("à l'ABC à Paris", "the German Pavilion at Expo '70 in Osaka"), must lie in it; the ABC
    # in Paris is not the American Broadcasting Company. Lists ("Dresden, Zürich", "Carnegie Hall, São Paulo,
    # London") name unrelated places and are not checked.
    placed = [f for f in facts if f["kind"] == "place" and f["qid"] and not f.get("drop")]
    anc = all_ancestors(cache, sorted({f["qid"] for f in placed}))
    by_sent = {}
    for f in placed:
        by_sent.setdefault((f["_s"], f["lang"], f["n"]), []).append(f)
    BREAK = re.compile(r"[,;:()\[\]、・，]|\b(and|et|y|e|und|en|og|och|ve|és|و|to|towards|nach|vers|para|hacia|naar|till|"
                       r"before|after|during|until)\b|ও|এবং|और", re.I)     # "back to Geneva before settling in the US"

    def countries(q):                             # a country is its own country (P17 points to itself)
        return {a for a in anc.get(q, set()) | {q} if a in cache["items"].get(a, {}).get("up", [])}

    # a town of a common name found by search, in none of the musician's countries (citizenship, birth and
    # death places, linked places), gives way to a namesake that is: Roaring Lion's San Fernando is in
    # Trinidad, not California
    home = {}
    for q in {f["_s"] for f in placed}:
        it = cache["items"].get(q, {})
        home[q] = set(it.get("p27", []))
    births = sorted({b for q in home for b in cache["items"].get(q, {}).get("p19", []) + cache["items"].get(q, {}).get("p20", [])})
    anc.update(all_ancestors(cache, births))
    for q in home:
        it = cache["items"].get(q, {})
        for b in it.get("p19", []) + it.get("p20", []):
            home[q] |= countries(b)
    for f in placed:
        if f["how"] == "link":
            home[f["_s"]] |= countries(f["qid"])
    alts = sorted({a for f in placed if f["how"] == "searched" and len(f.get("_fits", [])) > 1 for a in f["_fits"]})
    anc.update(all_ancestors(cache, alts))
    for f in placed:
        h = home.get(f["_s"])
        if f["how"] != "searched" or not h or countries(f["qid"]) & h or f["qid"] in h:
            continue
        better = next((a for a in f.get("_fits", []) if a != f["qid"] and countries(a) & h and
                       cache["items"].get(a, {}).get("coord")), None)
        if better:
            f["qid"] = better

    for f in placed:
        if f["how"] != "searched" or f["qid"] in countries(f["qid"]):
            continue                              # a country is never "in" a city
        s = f.get("sentence", "")
        i = s.find(f["name"])
        if i < 0:
            continue
        after = s[i + len(f["name"]): i + len(f["name"]) + 60]
        venue = bool(VENUE.search(f["name"]))
        if venue:                                 # "iglesia de San Blas (Divi-Blasii-Kirche) de Mühlhausen"
            after = re.sub(r"\([^)]*\)", "", after)
        for o in by_sent[(f["_s"], f["lang"], f["n"])]:
            if o is f or o["qid"] == f["qid"]:
                continue
            j = after.find(o["name"])
            if j < 0 or BREAK.search(after[:j]) or len(after[:j].split()) > 6:   # "Frome the band embarked on … France"
                continue
            cf, co = countries(f["qid"]), countries(o["qid"])
            a, b = cache["items"].get(f["qid"], {}).get("coord"), cache["items"].get(o["qid"], {}).get("coord")
            if cf and co and not (cf & co):       # another country altogether: a namesake
                f["drop"] = f"not in {o['name']}, which the sentence places it in"
            elif venue and o["qid"] not in co and a and b and km(a, b) > 50:
                f["drop"] = f"not in {o['name']}, which the sentence places it in"   # a building elsewhere
            break

    # a building or school found by search, far (over 1,500 km) from every place the musician's article
    # links and with no place of its own sentence near it, is a namesake: Bach's St Michael's School is in
    # Lüneburg, not Toronto
    for f in placed:
        if f["how"] != "searched" or f.get("drop") or not VENUE.search(f["name"]) or (far(f["_s"], f["qid"]) or 0) <= 1500:
            continue
        a = cache["items"].get(f["qid"], {}).get("coord")
        others = [cache["items"].get(o["qid"], {}).get("coord") for o in by_sent[(f["_s"], f["lang"], f["n"])] if o is not f]
        if not any(b and km(a, b) <= 300 for b in others):
            f["drop"] = "a building or school of that name far from the musician's places"

    # worked at and performed at the same place in one sentence: performed (Expo '70). Other pairs
    # (lived and performed in Paris, studied and later taught at a conservatory) are both kept.
    perf = {(f["_s"], f["lang"], f["n"], f["qid"]) for f in facts
            if f["kind"] == "place" and f["qid"] and not f.get("drop") and f["role"] == "performed"}
    for f in facts:
        if f["kind"] == "place" and f["role"] == "active" and not f.get("drop") and (f["_s"], f["lang"], f["n"], f["qid"]) in perf:
            f["drop"] = "performed there in the same sentence"

    # facts Noah marked wrong are never kept (curation/core_claude/rejections.json)
    rej_path = os.path.join(C.ROOT, "curation", "core_claude", "rejections.json")
    rejected = {(r["musician"], r["kind"], r["role"], r["target"]) for r in
                (json.load(open(rej_path, encoding="utf-8"))["rejected"] if os.path.exists(rej_path) else [])}
    infobox_gaps(facts, cache, rejected | {(m, "place", r, t) for m, r, t in wrong_places()})
    # one entry per distinct fact and musician
    out = {}
    for f in facts:
        if f.get("drop") or (f["kind"] == "place" and not f["qid"]):
            continue                             # a place we can't put on a map is no place fact
        if f["kind"] == "person" and f["role"] in ("member_of", "has_member") and not f["qid"]:
            continue
        if f["role"] == "family" and (not kind_ok(f, cache["items"].get(f["qid"], {"p31": []})) if f["qid"]
                                      else not f.get("musician")):
            continue                             # Melomundi is about musicians: a relative only if a musician
            # (an unmatched one only if the reader says the article calls them one)
        target = f["qid"] or "name:" + C.fold(f.get("latin") or f["name"])
        if (f["_s"], f["kind"], f["role"], target) in rejected:
            f["drop"] = "marked wrong by hand"
            continue
        key = f"{f['kind']}|{f['role']}|{target}"
        m = out.setdefault(f["_s"], {})
        it = cache["items"].get(f["qid"]) if f["qid"] else None
        e = m.setdefault(key, {"kind": f["kind"], "role": f["role"], "qid": f["qid"], "how": f["how"],
                               "label": f["name"] if f["kind"] == "place" and STREET.search(f["name"]) and re.search(r"\d", f["name"])
                               else it["label"] if it else (f.get("latin") or f["name"]), "coord": it["coord"] if it else None,
                               "names": [], "dates": [], "sources": [], "settled": False})
        if f["name"] not in e["names"]:
            e["names"].append(f["name"])
        if f["date"] and f["date"] not in e["dates"]:
            e["dates"].append(f["date"])
        e["sources"].append({"lang": f["lang"], "url": f["url"], "n": f["n"], "sentence": f["sentence"],
                             "status": f["status"]})
        e["settled"] = e["settled"] or f["status"] == "settled"
        if e["how"] != "link" and f["how"] == "link":
            e["how"] = "link"
    # a sentence that names a place and a place inside it, for the same role, says it once: "Houston,
    # Texas" keeps Houston. The wider place keeps the sentences that name it alone.
    print("Checking which places lie inside which…", flush=True)
    anc = all_ancestors(cache, sorted({e["qid"] for m in out.values() for e in m.values() if e["kind"] == "place" and e["qid"]}))
    for q, m in out.items():
        for role in {e["role"] for e in m.values() if e["kind"] == "place"}:
            ps = {e["qid"]: k for k, e in m.items() if e["kind"] == "place" and e["role"] == role and e["qid"]}
            for p in ps:
                inner = {(s_["lang"], s_["n"]) for o in ps if o != p and p in anc.get(o, set())
                         for s_ in m[ps[o]]["sources"]}
                if inner:
                    m[ps[p]]["sources"] = [s_ for s_ in m[ps[p]]["sources"] if (s_["lang"], s_["n"]) not in inner]
            for p in ps:
                if not m[ps[p]]["sources"]:
                    m.pop(ps[p])
    json.dump(cache, open(CACHE, "w", encoding="utf-8"), ensure_ascii=False)
    result = {q: {"subject": next(f["subject"] for f in facts if f["_s"] == q),
                  "facts": sorted(m.values(), key=lambda e: (e["kind"], e["role"], -len(e["sources"])))}
              for q, m in out.items()}
    with open(os.path.join(C.OUT, f"{prefix}_dropped.jsonl"), "w", encoding="utf-8") as fh:   # why facts went
        for f in facts:
            why = f.get("drop") or ("not identified" if (f["kind"] == "place" or f["role"] in ("member_of", "has_member")) and not f["qid"] else None)
            if why:
                fh.write(json.dumps({k: f[k] for k in ("_s", "lang", "n", "kind", "role", "name", "qid", "how")} |
                                    {"why": why}, ensure_ascii=False) + "\n")
    json.dump(result, open(os.path.join(C.OUT, f"{prefix}_identified.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    for q, r in result.items():
        s = sum(e["settled"] for e in r["facts"])
        print(f"  {r['subject']}: {len(r['facts'])} distinct facts ({s} found by both models somewhere)")
    print(f"Written to output/{prefix}_identified.json.")


if __name__ == "__main__":
    main()
