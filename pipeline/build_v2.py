"""Build the Melomundi database from Claude's readings only (from 23 Dec 2026).

    python pipeline/build_v2.py [out dir]      (default: output)

Reads output/core_identified.json (written by pipeline/core_claude.py: every musician read so far,
their facts matched to Wikidata, with the sentences), output/core_identify_cache.json (the Wikidata
lookups) and curation/. Writes <out>/melomundi.sqlite with the usual schema, so export_app.py and the
web app work unchanged.

What goes in:
- every musician read, and the people and places their facts name (people without a Wikidata item
  are kept by name: mm:<name>);
- each fact's sentences as its sources (the exact Wikipedia revision read);
- curation: for a musician read, their curated facts and links are added and their rejections
  applied; genres come from curation/genres.toml with their checked origins.

Nothing comes from the old rule-based harvest any more; the harvests stay on branch harvests.
"""
import hashlib
import json
import os
import re
import sqlite3
import sys
import unicodedata

sys.path.insert(0, os.path.dirname(__file__))
import core_read as C            # noqa: E402
import core_identify as I        # noqa: E402
import curation as CU            # noqa: E402
import edtf as ED                 # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TYPES = dict(CU.CONNECTION_TYPES, family=("related", "sym"))
# "toured Europe" says too little to put on the map (26 Dec 2026): Europe, North America, South America, Asia, the
# Americas, Africa, Oceania, Eurasia, the Australian continent. A genre can still originate in one. Antarctica
# stays: it has no country or town to name instead.
CONTINENTS = {"Q46", "Q49", "Q18", "Q48", "Q828", "Q15", "Q55643", "Q5401", "Q3960"}
# regions of several countries, with the countries in them: a musician's fact there goes when the same musician has a
# more precise place inside it in the same role (Scandinavia and Oslo), and stays when it is all there is of it
# ("toured Scandinavia", and a concert in London). Ireland, Korea and Palestine are not vague.
REGIONS = {k: set(v.split()) for k, v in {
    "Q12585":  # Latin America
        "Q414 Q298 Q739 Q77 Q419 Q750 Q736 Q733 Q717 Q96 Q241 Q786 Q1183 Q800 Q804 Q774 Q811 Q783 Q792 Q155 "
        "Q790",
    "Q653884":  # Hispanic America
        "Q414 Q298 Q739 Q77 Q419 Q750 Q736 Q733 Q717 Q96 Q241 Q786 Q1183 Q800 Q804 Q774 Q811 Q783 Q792",
    "Q27611":  # Central America
        "Q800 Q804 Q774 Q811 Q783 Q792 Q242",
    "Q664609":  # the Caribbean
        "Q766 Q241 Q786 Q790 Q754 Q244 Q778 Q769 Q757 Q760 Q784 Q781 Q763 Q1183 Q17054 Q17012 Q25279 Q21203 "
        "Q5785",
    "Q166131":  # the Antilles
        "Q766 Q241 Q786 Q790 Q754 Q244 Q778 Q769 Q757 Q760 Q784 Q781 Q763 Q1183 Q17054 Q17012 Q25279 Q21203 "
        "Q5785",
    "Q21195":  # Scandinavia
        "Q34 Q20 Q35",
    "Q52062":  # the Nordic countries
        "Q34 Q20 Q35 Q33 Q189 Q223 Q4628",
    "Q39731":  # the Baltic states
        "Q191 Q211 Q37",
    "Q805727":  # the Baltics
        "Q191 Q211 Q37",
    "Q23522":  # the Balkans
        "Q403 Q225 Q224 Q219 Q41 Q221 Q222 Q1246 Q236 Q215 Q218",
    "Q18869":  # the Caucasus
        "Q399 Q227 Q230",
    "Q466039":  # continental Europe
        "Q142 Q31 Q55 Q32 Q183 Q40 Q39 Q347 Q235 Q28 Q36 Q213 Q214 Q215 Q218 Q219 Q212 Q184 Q217 Q159 Q191 "
        "Q211 Q37 Q38 Q29 Q45 Q41 Q233 Q229 Q228 Q238 Q237 Q222 Q221 Q236 Q403 Q225 Q224 Q1246 Q34 Q20 Q35 "
        "Q33",
    "Q27468":  # Eastern Europe
        "Q36 Q213 Q214 Q28 Q218 Q219 Q212 Q184 Q217 Q159 Q191 Q211 Q37",
    "Q27496":  # Western Europe
        "Q142 Q31 Q55 Q32 Q183 Q40 Q39 Q347 Q235 Q145 Q27",
    "Q27509":  # Central Europe
        "Q183 Q40 Q39 Q347 Q28 Q36 Q213 Q214 Q215",
    "Q27479":  # Northern Europe
        "Q34 Q20 Q35 Q33 Q189 Q223 Q4628 Q191 Q211 Q37 Q145 Q27",
    "Q27449":  # Southern Europe
        "Q38 Q29 Q45 Q41 Q233 Q229 Q228 Q238 Q237 Q222 Q221 Q236 Q403 Q225 Q224 Q1246 Q215 Q219",
    "Q7204":  # the Middle East
        "Q79 Q801 Q822 Q858 Q810 Q219060 Q796 Q794 Q43 Q851 Q878 Q817 Q846 Q398 Q842 Q805 Q229",
    "Q48214":  # the Near East
        "Q79 Q801 Q822 Q858 Q810 Q219060 Q796 Q794 Q43 Q851 Q878 Q817 Q846 Q398 Q842 Q805 Q229",
    "Q143487":  # the Arab world
        "Q79 Q822 Q858 Q810 Q219060 Q796 Q851 Q878 Q817 Q846 Q398 Q842 Q805 Q1028 Q262 Q948 Q1016 Q1049 "
        "Q40362",
    "Q27381":  # North Africa
        "Q1028 Q262 Q948 Q1016 Q79 Q1049 Q40362",
    "Q4412":  # West Africa
        "Q1033 Q117 Q1041 Q1008 Q1014 Q1006 Q1032 Q912 Q945 Q962 Q965 Q1005 Q1011 Q1007 Q1044 Q1025",
    "Q27407":  # East Africa
        "Q114 Q924 Q1036 Q1037 Q967 Q115 Q986 Q977 Q1045 Q958 Q1020 Q1019 Q1027 Q1042 Q970 Q1029 Q953 Q954",
    "Q27394":  # Southern Africa
        "Q258 Q1013 Q1030 Q1050 Q963 Q954 Q953 Q1029 Q916 Q1020",
    "Q27433":  # Central Africa
        "Q974 Q971 Q1000 Q1009 Q983 Q929 Q657 Q1039 Q916",
    "Q132959":  # sub-Saharan Africa
        "Q1033 Q117 Q1041 Q1008 Q1014 Q1006 Q1032 Q912 Q945 Q962 Q965 Q1005 Q1011 Q1007 Q1044 Q1025 Q114 Q924 "
        "Q1036 Q1037 Q967 Q115 Q986 Q977 Q1045 Q958 Q1020 Q1019 Q1027 Q1042 Q970 Q1029 Q953 Q954 Q258 Q1013 "
        "Q1030 Q1050 Q963 Q916 Q974 Q971 Q1000 Q1009 Q983 Q929 Q657 Q1039 Q1049",
    "Q11708":  # Southeast Asia
        "Q252 Q928 Q869 Q833 Q334 Q836 Q574 Q819 Q881 Q424 Q921",
    "Q27231":  # East Asia
        "Q17 Q148 Q884 Q423 Q865 Q711 Q8646 Q14773",
    "Q27275":  # Central Asia
        "Q232 Q265 Q813 Q874 Q863",
    "Q771405":  # South Asia
        "Q668 Q843 Q902 Q854 Q837 Q917 Q826 Q889",
    "Q45256":  # Australasia
        "Q408 Q664 Q691",
    "Q35942":  # Polynesia
        "Q664 Q683 Q672 Q678 Q30971 Q782",
    "Q98":  # the Pacific
        "Q664 Q683 Q672 Q678 Q30971 Q782 Q691 Q685 Q686 Q712 Q695 Q710",
}.items()}
GROUP = {"Q215380", "Q2088357", "Q5741069", "Q9212979", "Q281643"}


def hid(*parts):
    return hashlib.sha1("|".join(str(p) for p in parts).encode()).hexdigest()[:16]


def vague(d, anc):
    """Drop a musician's fact in one of REGIONS when a fact in the same role names a place inside that region. As in
    redundant(), a fact confirmed in curation stays, and a rejected precise one counts for nothing."""
    facts = {}
    for fid, sub, role, pid, status, origin in d.x("SELECT id, subject_id, role, place_id, status, origin FROM fact "
                                                   "WHERE subject_kind = 'artist' AND place_id IS NOT NULL"):
        facts.setdefault((sub, role), []).append((fid, pid[3:] if pid.startswith("wd:") else pid, status, origin))
    drop = []
    for fs in facts.values():
        wide = [(fid, q) for fid, q, _, origin in fs if q in REGIONS and origin == "harvest"]
        if wide:
            inside = set()                        # every precise place, with all it lies in
            for _, q, status, _ in fs:
                if q not in REGIONS and status != "rejected":
                    inside |= {q} | set(anc.get(q, ()))
            drop += [fid for fid, q in wide if REGIONS[q] & inside]
    for fid in drop:
        d.x("DELETE FROM fact_source WHERE fact_id = ?", fid)
        d.x("DELETE FROM fact WHERE id = ?", fid)
    return len(drop)


def misplaced(db, known, km=50):
    """Places drawn more than km from where the harvest has them (curation/place_coords.json, Wikidata's own
    coordinates on 22 Dec 2026): [(distance, id, name, facts)], furthest first."""
    out = []
    for pid, name, lat, lon, n in db.execute(
            "SELECT p.id, p.name, p.lat, p.lon, (SELECT COUNT(*) FROM fact f WHERE f.place_id = p.id) FROM place p"):
        k = known.get(pid[3:]) if pid.startswith("wd:") else None
        if k and lat is not None and I.km((lat, lon), k) > km:
            out.append((round(I.km((lat, lon), k)), pid, name, n))
    return sorted(out, reverse=True)


def slug(s):
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", "-", s).strip("-")[:60] or hid(s)[:8]


def years(dates):
    """(edtf, earliest, latest) from the dates the readings gave ('1922', 'from 1946 to 1949', 'c. 1850')."""
    ys = sorted({int(y) for d in dates for y in re.findall(r"\b(1[0-9]{3}|20[0-9]{2})\b", d or "")})
    if not ys:
        return None, None, None
    if ys[0] == ys[-1]:
        return str(ys[0]), f"{ys[0]}-01-01", f"{ys[0]}-12-31"
    return f"{ys[0]}/{ys[-1]}", f"{ys[0]}-01-01", f"{ys[-1]}-12-31"


class DB:
    def __init__(self, path):
        if os.path.exists(path):
            os.remove(path)
        self.db = sqlite3.connect(path)
        self.db.executescript(open(os.path.join(ROOT, "schema", "melomundi.sql"), encoding="utf-8").read())
        self.places, self.artists, self.sources = set(), set(), set()

    def x(self, sql, *a):
        return self.db.execute(sql, a)

    def source(self, url, kind="wikipedia"):
        sid = "src:" + hid(url)
        if sid not in self.sources:
            self.sources.add(sid)
            self.x("INSERT INTO source (id, kind, citation) VALUES (?,?,?)", sid, kind, url)
        return sid


ONCE = {"born", "died", "formed", "dissolved"}     # one place each: a wider place is the same fact


def redundant(d, anc=None):
    """Drop a fact whose place contains another place of the same musician and role ("born in Muskogee,
    Oklahoma" gives Muskogee and Oklahoma). For birth, death, formation and dissolution the wider place always
    goes; for the other roles only when every sentence behind it also stands behind the narrower one, since
    "lived in Texas" in another sentence can be a different stay. A rejected narrower fact keeps the wider one."""
    up = {}
    for p, par in d.x("SELECT place_id, parent_id FROM place_parent"):
        up.setdefault(p, set()).add(par)

    def ancestors(p):
        if anc and p.startswith("wd:") and p[3:] in anc:
            return {"wd:" + q for q in anc[p[3:]]}
        seen, todo = set(), [p]
        while todo:
            for q in up.get(todo.pop(), ()):
                if q not in seen:
                    seen.add(q)
                    todo.append(q)
        return seen
    facts = {}
    for fid, sub, role, pid, status, origin in d.x("SELECT id, subject_id, role, place_id, status, origin FROM fact "
                                                   "WHERE subject_kind = 'artist' AND place_id IS NOT NULL"):
        facts.setdefault((sub, role), []).append((fid, pid, status, origin))
    src = {}
    for fid, loc in d.x("SELECT fact_id, COALESCE(locator, quote) FROM fact_source"):
        src.setdefault(fid, set()).add(loc)
    drop = []
    for (sub, role), fs in facts.items():
        if len(fs) < 2:
            continue
        for fid, pid, status, origin in fs:
            if origin != "harvest":          # a fact confirmed in curation stays
                continue
            for fid2, pid2, status2, _ in fs:
                if fid2 != fid and status2 != "rejected" and pid in ancestors(pid2) and \
                        (role in ONCE or src.get(fid, set()) <= src.get(fid2, set())):
                    drop.append(fid)
                    break
    for fid in drop:
        d.x("DELETE FROM fact_source WHERE fact_id = ?", fid)
        d.x("DELETE FROM fact WHERE id = ?", fid)
    return len(drop)


def held_back():
    """Musicians of a stage not yet released (curation/stages.json): read, but kept off the site until all
    their facts are checked."""
    st = json.load(open(os.path.join(ROOT, "curation", "stages.json"), encoding="utf-8"))
    q = json.load(open(os.path.join(ROOT, "curation", "reading_queue.json"), encoding="utf-8"))["queue"]
    out = {m["qid"] for m in q if (m.get("stage") or 0) >= st["full_check_from"] and m["stage"] not in st["released"]}
    if out:
        print(f"{len(out)} musicians held back until their stage is checked", flush=True)
    return out


def main(out=None):
    out = out or C.OUT
    os.makedirs(out, exist_ok=True)
    ident = json.load(open(os.path.join(C.OUT, "core_identified.json"), encoding="utf-8"))
    held = held_back()
    ident = {q: r for q, r in ident.items() if q not in held}
    cache = I.load_cache()
    cur = CU.load(os.path.join(ROOT, "curation"))
    if cur.errors:
        raise SystemExit("curation errors: " + "; ".join(cur.errors[:5]))
    d = DB(os.path.join(out, "melomundi.sqlite"))
    items = cache["items"]

    # Wikidata items that curation points at (places of curated facts, genre origins, linked artists)
    need = set()
    for aid, a in cur.artists.items():
        if aid[3:] in ident:
            need |= {f["place"][3:] for f in a.get("fact", []) if str(f.get("place", "")).startswith("wd:")}
            need |= {c["artist"][3:] for c in a.get("connection", []) if str(c.get("artist", "")).startswith("wd:")}
    for g in cur.genres.values():
        need |= {f["place"][3:] for f in g.get("fact", []) if str(f.get("place", "")).startswith("wd:")}
    for pid, p in cur.places.items():         # our own places (a demolished house) lie in Wikidata ones
        if pid.startswith("mm:"):
            need |= {x["place"][3:] for x in p.get("parent", []) if str(x.get("place", "")).startswith("wd:")}
    I.items(cache, sorted(need))
    anc = I.all_ancestors(cache, sorted({f["qid"] for r in ident.values() for f in r["facts"]
                                         if f["kind"] == "place" and f["qid"] and not f["qid"].startswith("osm:")} |
                                        {q for q in need if items.get(q, {}).get("coord")}))
    I.save_cache(cache) if hasattr(I, "save_cache") else json.dump(cache, open(I.CACHE, "w", encoding="utf-8"),
                                                                   ensure_ascii=False)

    def place(qid, label=None):
        """Add a place (and the places it lies in) once; returns its id, or None without coordinates."""
        pid = qid if qid.startswith("osm:") else "wd:" + qid
        if pid in d.places:
            return pid
        it = items.get(qid, {})
        if not it.get("coord"):
            return None
        up = it.get("up", [])
        precision = "country" if qid in up else "site" if qid.startswith("osm:") else \
            "region" if not anc.get(qid) or len(anc.get(qid, ())) <= 1 else "locality"
        d.places.add(pid)
        d.x("INSERT INTO place (id, name, precision, lat, lon) VALUES (?,?,?,?,?)",
            pid, label or it.get("label") or qid, precision, it["coord"][0], it["coord"][1])
        for p in up:
            if p != qid:
                par = place(p)
                if par:
                    d.x("INSERT OR IGNORE INTO place_parent (place_id, parent_id, relation) VALUES (?,?,?)",
                        pid, par, "country" if p in items.get(p, {}).get("up", []) else "admin")
        return pid

    def own_place(pid):
        """A place of our own, from curation/places/ (mm:…); None when it has no file or no coordinates."""
        p = cur.places.get(pid)
        if pid in d.places or not p or "lat" not in p:
            return pid if pid in d.places else None
        d.places.add(pid)
        d.x("INSERT INTO place (id, name, precision, precision_origin, lat, lon, radius_m, exists_edtf, note) "
            "VALUES (?,?,?,'curated',?,?,?,?,?)", pid, p["name"], p["precision"], p["lat"], p["lon"], p.get("radius_m"),
            p.get("exists"), p.get("note"))
        for x in p.get("parent", []):
            par = place(x["place"][3:]) if x["place"].startswith("wd:") else own_place(x["place"])
            if par:
                d.x("INSERT OR IGNORE INTO place_parent (place_id, parent_id, relation) VALUES (?,?,?)",
                    pid, par, x.get("relation", "admin"))
        return pid

    def curated_place(p):
        return place(p[3:]) if p.startswith("wd:") else own_place(p) if p.startswith("mm:") else p if p in d.places else None

    def artist(qid=None, name=None):
        aid = "wd:" + qid if qid else "mm:" + slug(name)
        if aid not in d.artists:
            it = items.get(qid, {}) if qid else {}
            kind = "group" if set(it.get("p31", [])) & (GROUP | I.GROUP_CLASSES) else "person"
            d.artists.add(aid)
            d.x("INSERT INTO artist (id, kind, display_name) VALUES (?,?,?)",
                aid, kind, (it.get("label") if qid else None) or name or qid)
        return aid

    nf = nc = ncont = 0
    for q, r in ident.items():
        me = artist(q, r["subject"])
        for f in r["facts"]:
            edtf, lo, hi = years(f.get("dates", []))
            if f["kind"] == "place":
                if f["qid"] in CONTINENTS:
                    ncont += 1
                    continue
                pid = place(f["qid"], f["label"] if f["qid"].startswith("osm:") else None) if f["qid"] else None
                if not pid:
                    continue
                fid = hid("fact", me, f["role"], pid)
                d.x("INSERT OR IGNORE INTO fact (id, subject_kind, subject_id, role, place_id, date_edtf, date_earliest, "
                    "date_latest, origin) VALUES (?,?,?,?,?,?,?,?, 'harvest')", fid, "artist", me, f["role"], pid, edtf, lo, hi)
                for s in f["sources"]:
                    d.x("INSERT OR IGNORE INTO fact_source (fact_id, source_id, locator, quote) VALUES (?,?,?,?)",
                        fid, d.source(s["url"]), f"{s['lang']}:{s['n']}", s["sentence"][:1000])
                nf += 1
            else:
                t = TYPES.get(f["role"])
                if not t:
                    continue
                other = artist(f["qid"], f["label"])
                if other == me:
                    continue
                ctype, direction = t
                a, b = (other, me) if direction == "in" else (me, other)
                if direction == "sym":
                    a, b = sorted((a, b))
                cid = hid("conn", ctype, a, b)
                d.x("INSERT OR IGNORE INTO connection (id, type, from_id, to_id, date_edtf, date_earliest, date_latest, "
                    "origin) VALUES (?,?,?,?,?,?,?, 'harvest')", cid, ctype, a, b, edtf, lo, hi)
                for s in f["sources"]:
                    d.x("INSERT OR IGNORE INTO connection_source (connection_id, source_id, locator, quote) VALUES (?,?,?,?)",
                        cid, d.source(s["url"]), f"{s['lang']}:{s['n']}", s["sentence"][:1000])
                nc += 1

    # curation for the musicians read: confirmed facts and links added, rejections applied
    ncf = ncc = nrej = 0
    for aid, a in cur.artists.items():
        if aid not in d.artists or aid[3:] not in ident:
            continue
        for f in a.get("fact", []):
            p = str(f.get("place", ""))
            if p[3:] in CONTINENTS:
                continue
            pid = curated_place(p)
            if not pid or f.get("role") not in CU.ROLES:
                continue
            fid = hid("fact", aid, f["role"], pid)
            lo, hi = ED.bounds(f.get("date")) if f.get("date") else (None, None)   # "198X" → 1980–1989
            d.x("INSERT OR IGNORE INTO fact (id, subject_kind, subject_id, role, place_id, date_edtf, date_earliest, "
                "date_latest, origin, note) VALUES (?,?,?,?,?,?,?,?, 'curated', ?)", fid, "artist", aid, f["role"], pid,
                f.get("date"), lo, hi, f.get("note"))
            d.x("UPDATE fact SET origin = 'both' WHERE id = ? AND origin = 'harvest'", fid)
            for s in f.get("sources", []):
                if s.get("url"):
                    d.x("INSERT OR IGNORE INTO fact_source (fact_id, source_id, quote) VALUES (?,?,?)",
                        fid, d.source(s["url"], "wikidata" if "wikidata.org" in s["url"] else "wikipedia"), s.get("quote"))
            ncf += 1
        for f in a.get("reject", []):
            p = str(f.get("place", ""))
            pid = p if p.startswith("osm:") else p if p in d.places else ("wd:" + p[3:] if p.startswith("wd:") else None)
            if pid:
                nrej += d.x("UPDATE fact SET status = 'rejected', note = ? WHERE subject_id = ? AND role = ? AND place_id = ?",
                            f.get("reason", "rejected in curation"), aid, f.get("role"), pid).rowcount
        for c in a.get("connection", []):
            t = CU.CONNECTION_TYPES.get(c.get("type"))
            o = str(c.get("artist", ""))
            if not t or not o.startswith("wd:"):
                continue
            other = artist(o[3:], items.get(o[3:], {}).get("label"))
            ctype, direction = t
            x, y = (other, aid) if direction == "in" else (aid, other)
            if direction == "sym":
                x, y = sorted((x, y))
            cid = hid("conn", ctype, x, y)
            d.x("INSERT OR IGNORE INTO connection (id, type, from_id, to_id, origin) VALUES (?,?,?,?, 'curated')",
                cid, ctype, x, y)
            d.x("UPDATE connection SET origin = 'both' WHERE id = ? AND origin = 'harvest'", cid)
            for s in c.get("sources", []):
                if s.get("url"):
                    d.x("INSERT OR IGNORE INTO connection_source (connection_id, source_id, quote) VALUES (?,?,?)",
                        cid, d.source(s["url"]), s.get("quote"))
            ncc += 1
        for c in a.get("reject_connection", []):
            t = CU.CONNECTION_TYPES.get(c.get("type"))
            o = str(c.get("artist", ""))
            if t:
                ctype, direction = t
                x, y = (o, aid) if direction == "in" else (aid, o)
                nrej += d.x("UPDATE connection SET status = 'rejected' WHERE type = ? AND ((from_id = ? AND to_id = ?) OR "
                            "(from_id = ? AND to_id = ? AND ? = 'sym'))", ctype, x, y, y, x, direction).rowcount

    nred = redundant(d, anc)
    nvague = vague(d, anc)

    # genres and their checked origins
    for key, g in cur.genres.items():
        gid = "mm:" + key
        d.x("INSERT INTO genre (id, name, scheme, region, origin) VALUES (?,?, 'melomundi', ?, ?)",
            gid, g.get("name", key), g.get("region"), g.get("origin"))
        for f in g.get("fact", []):
            p = str(f.get("place", ""))
            pid = curated_place(p)
            if not pid:
                continue
            edtf = f.get("date")
            fid = hid("fact", gid, f.get("role", "originated"), pid)
            lo, hi = ED.bounds(edtf) if edtf else (None, None)               # "198X" → 1980–1989
            d.x("INSERT OR IGNORE INTO fact (id, subject_kind, subject_id, role, place_id, date_edtf, date_earliest, "
                "date_latest, origin, note) VALUES (?,?,?,?,?,?,?,?, 'curated', ?)", fid, "genre", gid,
                f.get("role", "originated"), pid, edtf, lo, hi, f.get("note"))
            for s in f.get("sources", []):
                if s.get("url"):
                    d.x("INSERT OR IGNORE INTO fact_source (fact_id, source_id, quote) VALUES (?,?,?)",
                        fid, d.source(s["url"], "wikidata" if "wikidata.org" in s["url"] else "wikipedia"), s.get("quote"))
                elif s.get("ref") in cur.sources:                             # a book in curation/sources.toml
                    b = cur.sources[s["ref"]]
                    d.x("INSERT OR IGNORE INTO fact_source (fact_id, source_id, locator, quote) VALUES (?,?,?,?)",
                        fid, d.source(b["citation"], b.get("kind", "publication")), s.get("locator", ""), s.get("quote"))
    # genres of the musicians read, from the seed list (by Wikidata id or by name)
    names = {r["subject"].lower(): q for q, r in ident.items()}
    for s in cur.seed:
        q = (s.get("wikidata") or "").replace("wd:", "") or names.get((s.get("name") or "").lower())
        if q and "wd:" + q in d.artists:
            for g in s.get("genres", []):
                if g in cur.genres:
                    d.x("INSERT OR IGNORE INTO artist_genre (artist_id, genre_id) VALUES (?,?)", "wd:" + q, "mm:" + g)
    # and from Wikipedia's infoboxes and Wikidata, for everyone in the database
    more = os.path.join(ROOT, "curation", "artist_genres.json")
    for g, by in (json.load(open(more, encoding="utf-8"))["genres"] if os.path.exists(more) else {}).items():
        for q in (x for xs in by.values() for x in xs) if g in cur.genres else ():
            if "wd:" + q in d.artists:
                d.x("INSERT OR IGNORE INTO artist_genre (artist_id, genre_id) VALUES (?,?)", "wd:" + q, "mm:" + g)

    d.db.commit()
    known = json.load(open(os.path.join(ROOT, "curation", "place_coords.json"), encoding="utf-8"))["places"]
    lost = sorted(it.get("label") or q for q, it in items.items() if q in known and not it.get("coord"))
    if lost:                                     # every fact naming one is left out, and nothing else would show it
        raise SystemExit("places the harvest has, with no coordinates in the lookups: " + ", ".join(lost))
    wrong = misplaced(d.db, known)
    if wrong:                                    # nothing is published: the site keeps its last good data
        raise SystemExit("places far from where the harvest has them (if Wikidata is right now, correct "
                         "curation/place_coords.json):\n" + "\n".join(
                             f"  {name} ({pid}): {dist} km off, {n} facts" for dist, pid, name, n in wrong))
    n = lambda t: d.x(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
    print(f"database: {len(ident)} musicians read; {n('artist')} artists, {n('place')} places, {n('fact')} facts, "
          f"{n('connection')} connections ({nred} facts dropped as a wider place of another, {ncont} on whole continents, {nvague} in vague regions with a place inside them, {ncf} curated facts, {ncc} curated links, {nrej} rejected by curation)",
          flush=True)


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else None)
