#!/usr/bin/env python3
"""Melomundi build stage: harvested data + curated files -> SQLite database + report.

    python pipeline/build.py

Environment variables
  PILOT_IN      folder(s), comma-separated, searched for harvest_*.json.gz snapshots
                (default ./output); for the same harvest, a later folder wins
  PREVIOUS_DB   previous build's database, to write changes.md (optional)
  PREVIOUS_LOG  previous build's builds.log, to append to (optional)
  HARVEST_REF   label of the snapshot used, recorded in manifest.json (optional)
  PILOT_OUT     output folder (default ./output)
  CURATION_DIR  curated layer (default ./curation)

The build is deterministic: the same harvest and curation files give the same ids,
so anything that refers to an artist, place or fact keeps working after a rebuild.
"""
from __future__ import annotations

import csv
import hashlib
import json
import math
import os
import re
import sqlite3
import time
import unicodedata
import urllib.parse
from collections import Counter, defaultdict
from datetime import datetime, timezone

import curation
import edtf
import extract
import readings
import wikitext
import harvest as hv
from harvest import Harvest, classify_places, log

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
SCHEMA = os.path.join(REPO, "schema", "melomundi.sql")
TODAY = datetime.now(timezone.utc).date().isoformat()

PRECISIONS = ["site", "neighbourhood", "locality", "region", "country", "unknown"]
# texts that are not Wikipedia articles, read by the rules of their language: Casa do Choro's biographies
TEXT_LANG = {"cc": "pt"}

RANK = {p: i for i, p in enumerate(PRECISIONS)}
DEFAULT_RADIUS_M = {"site": 100, "neighbourhood": 1500, "locality": 8000, "region": 150000,
                    "country": 800000, "unknown": None}
SINGLE_VALUED = ("born", "died", "formed", "dissolved")
WD_ROLE = {"P19": "born", "P20": "died", "P740": "formed", "P551": "lived", "P937": "active",
           "P27": "citizenship", "P495": "origin"}


# =====================================================================  merge harvests
def merge(harvests: list[Harvest]) -> Harvest:
    m = Harvest(None, [])
    statuses = []
    seed_harvested, other_harvested = set(), set()
    for h in harvests:
        (seed_harvested if getattr(h, "seed", None) else other_harvested).update(h.artists)
        m.genres.update(h.genres)
        for k, a in h.artists.items():
            if k in m.artists:
                m.artists[k]["genres"] |= a["genres"]
                if not a.get("connected_only"):
                    m.artists[k].pop("connected_only", None)
                if m.artists[k]["kind"] == "other":
                    m.artists[k]["kind"] = a["kind"]
            else:
                m.artists[k] = a
        for k, p in h.places.items():
            if k in m.places:
                for f in ("parents", "parent_links", "classes", "superclasses", "names"):
                    if f in p:
                        m.places[k].setdefault(f, set()).update(p[f])
                if m.places[k].get("lat") is None and p.get("lat") is not None:     # coordinates found by one run
                    m.places[k].update(lat=p["lat"], lon=p["lon"], coord_source=p.get("coord_source"))
            else:
                m.places[k] = p
        m.labels.update(h.labels)
        m.works.extend(h.works)
        m.work_counts.update(h.work_counts)
        m.mb.update(h.mb)
        m.wiki.update(getattr(h, "wiki", {}))
        m.seed.update(getattr(h, "seed", {}))
        for attr in ("seed_evidence", "seed_info", "seed_articles", "genre_evidence", "genre_info", "near_matches",
                     "address_matches", "casadochoro", "cc_towns"):
            getattr(m, attr).update(getattr(h, attr, {}))
        m.mm_genres.update(getattr(h, "mm_genres", {}))
        for q, langs in getattr(h, "genre_articles", {}).items():
            m.genre_articles.setdefault(q, {}).update(langs)
        m.song_places.extend(getattr(h, "song_places", []))
        for k, ev in getattr(h, "events", {}).items():
            cur_ = m.events.setdefault(k, ev)
            if cur_ is not ev:
                cur_["performers"] |= ev["performers"]
                cur_["locations"] |= ev["locations"]
        for q, langs in getattr(h, "articles", {}).items():
            m.articles.setdefault(q, {}).update(langs)
        m.wiki_titles.update(getattr(h, "wiki_titles", {}))
        for k, o in getattr(h, "orgs", {}).items():
            if k not in m.orgs or (o["detailed"] and not m.orgs[k]["detailed"]):
                m.orgs[k] = o
        for k, ar in h.mb_areas.items():
            if k not in m.mb_areas or ar.get("resolved"):
                m.mb_areas[k] = ar
        m.errors.extend(h.errors)
        statuses.append(f"{','.join(h.genres) or 'curation'}: {h.mb_status}")
    seen = set()
    m.works = [w for w in m.works if not ((k := (w["artist"], w["work"], w["role"], w["place"])) in seen or seen.add(k))]
    m.mb_status = "; ".join(statuses)
    m.seed_only = seed_harvested - other_harvested     # artists harvested only because of the seed list
    return m


def harvest_files(src: str) -> list[str]:
    """Snapshot files under one or more comma-separated folders (json.gz, or legacy pkl).
    A tag found in several folders is taken from the last folder listed."""
    by_tag = {}
    for d in [x for x in src.split(",") if x]:
        for root, _, fs in os.walk(d):
            for f in sorted(fs):
                if f.startswith("harvest_") and (f.endswith(".json.gz") or f.endswith(".pkl")):
                    by_tag[f.split(".")[0]] = os.path.join(root, f)
    return [by_tag[k] for k in sorted(by_tag)]


def load_harvests(src: str) -> Harvest:
    files = harvest_files(src)
    log(f"Merging {len(files)} harvest files")
    return merge([hv.load_snapshot(f) for f in files])


# =====================================================================  database
def re_sentences(text):
    return re.split(r"(?<=[.!?])\s+", text or "")


def slug(name):
    s = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", "-", s).strip("-") or "item"


def stmts(d, prop):
    """Statements for a property in a stable order (Wikidata returns them in any order)."""
    return sorted(d.get(prop, []), key=lambda s: (s["v"], s.get("start") or "", s.get("end") or "", s.get("pit") or ""))


def fact_id(kind, sid, role, place, date):
    key = f"{kind}|{sid}|{role}|{place or ''}|{date or ''}"
    return "f:" + hashlib.sha1(key.encode()).hexdigest()[:16]


class EdgeStore:
    """Claims that link two entities: connections (artist-artist), affiliations
    (artist-organisation) and organisation links. Same mechanics as facts: hashed stable
    ids, many sources, accepted/disputed/rejected. A claim merges into a compatible one
    (same type and ends; place and date equal, or missing on one side and then filled)."""

    def __init__(self, prefix, symmetric=()):
        self.prefix, self.symmetric = prefix, set(symmetric)
        self.items, self.sources, self.by_key = {}, {}, defaultdict(list)

    def order(self, t, frm, to):
        return (to, frm) if t in self.symmetric and to < frm else (frm, to)

    def add(self, t, frm, to, place, date, origin, source, locator="", quote=None,
            stance="supports", status=None, note=None):
        frm, to = self.order(t, frm, to)
        if date and not edtf.valid(date):
            date = None
        c = None
        for x in self.by_key.get((t, frm, to), ()):
            if x["status"] == "rejected" and stance == "supports":
                continue
            if (not place or not x["place"] or place == x["place"]) and \
               (not date or not x["date"] or date == x["date"]):
                c = x
                break
        if c is None:
            key = f"{t}|{frm}|{to}" if not self.by_key.get((t, frm, to)) else f"{t}|{frm}|{to}|{place or ''}|{date or ''}"
            cid = self.prefix + hashlib.sha1(key.encode()).hexdigest()[:16]
            c = self.items[cid] = {"id": cid, "type": t, "from": frm, "to": to, "place": None, "date": None,
                                   "status": "accepted", "origin": origin, "notes": []}
            self.by_key[(t, frm, to)].append(c)
        elif c["origin"] != origin:
            c["origin"] = "both"
        c["place"] = c["place"] or place
        c["date"] = c["date"] or date
        if status:
            c["status"] = status
        if note:
            c["notes"].append(note)
        self.sources[(c["id"], source, locator or "")] = (quote, stance)
        return c

    def reject(self, t, frm, to, reason, refuting, fallback_source):
        """refuting: list of (source_id, locator, quote)."""
        frm, to = self.order(t, frm, to)
        matched = list(self.by_key.get((t, frm, to), ()))
        if not matched:   # record the circulating claim anyway, as rejected
            sid, loc, _ = refuting[0] if refuting else (fallback_source, "", None)
            matched = [self.add(t, frm, to, None, None, "curated", sid, loc, stance="refutes")]
        for c in matched:
            c["status"] = "rejected"
            c["notes"].append("Rejected: " + reason)
            for sid, loc, quote in refuting:
                self.sources[(c["id"], sid, loc or "")] = (quote, "refutes")

    def write(self, db, table, places, warnings):
        for c in self.items.values():
            if c["place"] and c["place"] not in places:
                warnings.append(f"{table} {c['id']} refers to unknown place {c['place']}; place dropped")
                c["place"] = None
            lo, hi = edtf.bounds(c["date"]) if c["date"] else (None, None)
            db.execute(f"INSERT INTO {table} VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                       (c["id"], c["type"], c["from"], c["to"], c["place"], c["date"], lo, hi, c["status"],
                        c["origin"], "; ".join(c["notes"]) or None))
        for (cid, sid, loc), (quote, stance) in self.sources.items():
            db.execute(f"INSERT OR REPLACE INTO {table}_source VALUES (?,?,?,?,?)", (cid, sid, loc, quote, stance))


def _latin(s):
    return all(not c.isalpha() or ord(c) < 0x250 for c in s)


def display_name(q, names, h, listed=None):
    """English label; else the 'mul' (all-languages) label; else the name in seed_musicians.csv;
    else a Latin-script label (in NAME_LANGS order); else any label; else the QID."""
    labels = {}
    for n, lang, kind in names:
        if kind == "label":
            labels.setdefault(lang, n)
    if "en" in labels:
        return labels["en"]
    if "mul" in labels:
        return labels["mul"]
    if listed:                                   # the name as given in seed_musicians.csv
        return listed
    order = {l: i for i, l in enumerate(hv.NAME_LANGS)}
    for lang in sorted(labels, key=lambda l: (order.get(l, 99), l)):
        if _latin(labels[lang]):
            return labels[lang]
    # no Latin-script name: the name in the artist's own language (its Wikipedia articles), not a third
    # one ("ヒロコ・アガタ"'s own Japanese name rather than a Russian transcription)
    own = [l for l in sorted((getattr(h, "articles", {}) or {}).get(q, {})) if l in labels]
    if own:
        return labels[own[0]]
    return next(iter(sorted(labels.values())), q)


class Builder:
    def __init__(self, path):
        if os.path.exists(path):
            os.remove(path)
        self.db = sqlite3.connect(path)
        with open(SCHEMA, encoding="utf-8") as fh:
            self.db.executescript(fh.read())
        self.db.executescript("""
          CREATE TABLE pilot_genre (key TEXT PRIMARY KEY, genre_id TEXT, label TEXT, home TEXT,
                                    artists_found INTEGER, artists_kept INTEGER);
          CREATE TABLE pilot_genre_artist (genre_key TEXT, artist_id TEXT, PRIMARY KEY (genre_key, artist_id));
          CREATE TABLE pilot_counts (artist_id TEXT PRIMARY KEY, wd_works_composed INTEGER, wd_works_performed INTEGER);""")
        self.sources = set()
        self.places = {}       # id -> row dict
        self.parents = {}      # (place, parent, relation) -> (edtf, source)
        self.artists = {}      # id -> row dict
        self.facts = {}        # id -> dict
        self.fact_sources = {} # (fact, source, locator) -> (quote, stance)
        self.conn = EdgeStore("c:", ("played_with", "collaborated", "related"))
        self.affil = EdgeStore("a:")
        self.orglinks = EdgeStore("l:")
        self.orgs = {}         # id -> row dict
        self.warnings = []

    # ---------------------------------------------------------------- helpers
    def source(self, sid, kind, citation, note=None):
        if sid not in self.sources:
            self.db.execute("INSERT INTO source VALUES (?,?,?,?,?)", (sid, kind, citation, TODAY, note))
            self.sources.add(sid)
        return sid

    def wd_source(self, q):
        return self.source("wd:" + q, "wikidata", "https://www.wikidata.org/wiki/" + q)

    def add_fact(self, kind, sid, role, place, date, origin, source, locator="", quote=None,
                 stance="supports", status=None, note=None):
        """Add a claim, or attach the source to an existing compatible claim."""
        if place and origin != "curated" and (self.places.get(place) or {}).get("not_place"):
            self.not_place_dropped = getattr(self, "not_place_dropped", 0) + 1
            return {"notes": []}              # a record label or a language linked as if it were a place
        if date and not edtf.valid(date):
            self.warnings.append(f"{sid} {role}: unusable date {date!r} dropped")
            date = None
            if not place:
                return {"notes": []}
        fid = fact_id(kind, sid, role, place, date)
        if fid not in self.facts:
            # a claim missing its date (or place) joins an existing claim that has it
            for f in self.facts_by_subject.get((kind, sid, role), ()):
                if f["status"] == "rejected":
                    continue
                if (not date and f["place"] == place and place) or (not place and f["date"] == date and date):
                    fid = f["id"]
                    break
        f = self.facts.get(fid)
        if f is None:
            lo, hi = edtf.bounds(date) if date else (None, None)
            f = self.facts[fid] = {"id": fid, "kind": kind, "sid": sid, "role": role, "place": place,
                                   "date": date, "lo": lo, "hi": hi, "status": "accepted",
                                   "origin": origin, "notes": []}
            self.facts_by_subject[(kind, sid, role)].append(f)
        elif f["origin"] != origin:
            f["origin"] = "both"
        if status:
            f["status"] = status
        if note:
            f["notes"].append(note)
        self.fact_sources[(fid, source, locator or "")] = (quote, stance)
        return f

    # ---------------------------------------------------------------- build
    WD_CONNECTION = {  # property -> (type, direction): out = item -> value, in = value -> item
        "P527": ("member_of", "in"), "P463": ("member_of", "out"),
        "P1066": ("taught", "in"), "P802": ("taught", "out"), "P737": ("influenced", "in"),
    }

    def _connections(self, cur):
        for aid, a in sorted(self.artists.items()):
            if not a["q"]:
                continue
            for prop, (ctype, direction) in sorted(self.WD_CONNECTION.items()):
                for s in stmts(a["stmts"], prop):
                    other = "wd:" + s["v"]
                    if other not in self.artists or other == aid:
                        continue
                    frm, to = (aid, other) if direction == "out" else (other, aid)
                    self.conn.add(ctype, frm, to, None, edtf.year_interval(s["start"] or s["pit"], s["end"]),
                                  "harvest", self.wd_source(a["q"]), prop)
        for aid, ca in sorted(cur.artists.items()):
            for cn in ca.get("connection", []):
                ctype, direction = curation.CONNECTION_TYPES[cn["type"]]
                other = cn["artist"]
                if other not in self.artists:
                    self.warnings.append(f"{ca['_file']}: connection to {other}, which was not harvested; skipped")
                    continue
                frm, to = (aid, other) if direction in ("out", "sym") else (other, aid)
                for i, ref in enumerate(cn["sources"]):
                    self.conn.add(ctype, frm, to, cn.get("place"), cn.get("date"), "curated",
                                  self._curated_source(ref), ref.get("locator", ""), ref.get("quote"),
                                  status="disputed" if cn.get("status") == "disputed" else None,
                                  note=cn.get("note") if i == 0 else None)
            for r in ca.get("reject_connection", []):
                ctype, direction = curation.CONNECTION_TYPES[r["type"]]
                if r["artist"] not in self.artists:
                    continue
                frm, to = (aid, r["artist"]) if direction in ("out", "sym") else (r["artist"], aid)
                self.conn.reject(ctype, frm, to, r["reason"], self._refuting(r), self._manual())

    def _refuting(self, r):
        return [(self._curated_source(ref), ref.get("locator", ""), ref.get("quote")) for ref in r.get("sources") or []]

    def _manual(self):
        return self.source("manual", "manual", "Melomundi curation")

    # ---------------------------------------------------------------- organisations
    def _organisations(self, h, cur):
        for q, o in h.orgs.items():
            oid = "wd:" + q
            names = sorted(o["names"], key=lambda n: (n[2] != "label", n[1] != "en", n[0] or ""))
            name = next((n[0] for n in names if n[2] == "label" and n[1] == "en"),
                        next((n[0] for n in names if n[2] == "label"), q))
            src = self.wd_source(q)
            self.orgs[oid] = {"id": oid, "type": o["type"], "name": name, "note": None, "q": q,
                              "names": {(n, l, None, src) for n, l, _ in names},
                              "ids": {(auth, v) for auth, vs in o["ids"].items() for v in vs}}
            # the organisation's own site (quadra, studio, campus) when Wikidata gives coordinates
            if o["lat"] is not None and oid not in self.places:
                self.places[oid] = {"id": oid, "name": name, "precision": "site", "origin": "source",
                                    "class": "organisation site", "lat": o["lat"], "lon": o["lon"],
                                    "radius": DEFAULT_RADIUS_M["site"], "exists": None, "src": src, "names": set()}
                for s_ in stmts(o["stmts"], "P131"):
                    self.parents[(oid, "wd:" + s_["v"], "admin")] = (None, src)
                for s_ in stmts(o["stmts"], "P17"):
                    self.parents[(oid, "wd:" + s_["v"], "country")] = (None, src)
        for oid, co in sorted(cur.organisations.items()):
            row = self.orgs.get(oid)
            if row is None:
                if oid.startswith("wd:"):
                    self.warnings.append(f"{co['_file']}: {oid} was not harvested; created from the file alone")
                row = self.orgs[oid] = {"id": oid, "type": co.get("type", "other"), "name": co.get("name") or oid,
                                        "note": None, "q": None, "names": set(), "ids": set()}
            for k in ("type", "name", "note"):
                if co.get(k):
                    row[k] = co[k]
            for n in co.get("names", []):
                row["names"].add((n["name"], n.get("lang"), n.get("date"), None))
            for auth, v in (co.get("ids") or {}).items():
                row["ids"].add((auth, str(v)))

    # ---------------------------------------------------------------- Wikipedia infoboxes
    def wiki_source(self, e):
        url = f"https://{e['lang']}.wikipedia.org/w/index.php?oldid={e['revid']}"
        return self.source(f"wp:{e['lang']}:{e['revid']}", "wikipedia", f"{e['title']} — {url}")

    def _resolved(self, h, e, key):
        """Wikidata place for an infobox field: links, or 'Name (City)', are trusted; a bare
        name only if it lands on a neighbourhood or locality."""
        for t in e["candidates"].get(key, []):
            q = h.wiki_titles.get(f"{e['lang']}:{t}")
            pid = self.place_ref(q) if q else None
            if not pid:
                continue
            if not self._usable_place(pid, t):
                continue
            bare = not wikitext.links(e["params"].get(key, "")) and "(" not in t
            if bare and self.places[pid]["precision"] not in ("neighbourhood", "locality"):
                continue
            return pid
        return None

    def _usable_place(self, pid, title):
        """A linked item is used as a place only if it is one: not a list article, and it has
        coordinates or sits somewhere in the hierarchy (concepts like 'royal manor' have neither)."""
        p = self.places[pid]
        listy = re.compile(r"^(lista?|bairros|neighbou?rhoods)\b.*\b(de|of|in)\b", re.I)
        if listy.match(title) or listy.match(p["name"] or ""):
            return False
        return p["lat"] is not None or any(k[0] == pid for k in self.parents)

    def _wikipedia(self, h):
        self.candidates = []
        for q, e in sorted(h.wiki.items()):
            oid = "wd:" + q
            if oid not in self.orgs or not e.get("revid"):
                continue
            src = self.wiki_source(e)
            p = e["params"]
            if self.orgs[oid]["type"] == "samba_school":
                d = wikitext.date(p.get("fundação", ""))
                if d:
                    self.add_fact("organisation", oid, "formed", None, d, "harvest", src, "fundação")
                for key in ("bairro", "cidade"):
                    if key in p:
                        pids = []
                        if wikitext.links(p[key]):      # every linked place (an escola can span two bairros)
                            for t in e["candidates"][key]:
                                pid = self.place_ref(h.wiki_titles.get(f"{e['lang']}:{t}")) if h.wiki_titles.get(f"{e['lang']}:{t}") else None
                                if pid and self._usable_place(pid, t):
                                    pids.append(pid)
                        else:
                            pid = self._resolved(h, e, key)
                            pids = [pid] if pid else []
                        for pid in pids:
                            self.add_fact("organisation", oid, "based", pid, None, "harvest", src, key)
                for key, t_ in (("escola-madrinha", "godchild_of"), ("escola-mãe", "offshoot_of"), ("escola-mae", "offshoot_of")):
                    for t in e["candidates"].get(key, []):
                        other = h.wiki_titles.get(f"{e['lang']}:{t}")
                        if other and "wd:" + other in self.orgs and "wd:" + other != oid:
                            self.orglinks.add(t_, oid, "wd:" + other, None, None, "harvest", src, key)
            elif self.orgs[oid]["type"] == "gharana":
                town = (e["candidates"].get("_title_town") or [None])[0]
                tq = h.wiki_titles.get(f"{e['lang']}:{town}") if town else None
                pid = self.place_ref(tq) if tq else None
                if pid and self.places[pid]["precision"] in ("locality", "neighbourhood", "region"):
                    plain_lead = wikitext.plain(e.get("lead", ""))
                    names = {town, self.places[pid]["name"]}
                    # a sentence that names the town other than as part of the gharana's own name
                    quote = next((s_.strip() for s_ in re_sentences(plain_lead)
                                  if any(n and n in re.sub(rf"{re.escape(town)}[- ]?(senia )?gharana", "", s_, flags=re.I)
                                         for n in names)), None)
                    self.candidates.append({
                        "file": f"curation/organisations/{slug(self.orgs[oid]['name'])}.toml",
                        "organisation": oid, "name": self.orgs[oid]["name"], "role": "formed",
                        "place": pid, "place_name": self.places[pid]["name"],
                        "url": f"https://{e['lang']}.wikipedia.org/w/index.php?oldid={e['revid']}",
                        "quote": quote, "why": f"town in the gharana's name ({town})"})

    # ---------------------------------------------------------------- article statements -> candidates
    CONTAINER_GAP = re.compile(r"\s*,?\s*(de|do|da|dos|das|del|de la|in|in the|of|en|em|no|na|en el|en la)\s*", re.I)
    KIN_DEATH = re.compile(r"\b(father|mother|husband|wife|son|daughter|brother|sister|parents|partner|"
                           r"pai|mãe|marido|esposa|mulher|filh[oa]|irm[ãa]o?|pais|companheir[oa]|"
                           r"padre|madre|espos[oa]|hij[oa]|herman[oa]|novi[oa])\b", re.I)
    BURIAL = re.compile(r"\b(buried|interred|enterrad[oa]|sepultad[oa]|velad[oa]|cemit[ée]rio|cementerio|cemetery)\b", re.I)
    HOME_SITE = re.compile(r"street|road|avenue|house|building|tenement|hospital|maternity|favela|farm|"
                           r"plantation|engenho|square|plaza|residence|apartment|estate|village|hamlet|\\bhotel\\b|boarding house|"
                           r"pensão|pensión|dormitor", re.I)
    RANGE = re.compile(r"\b(de|from|entre|between|desde|von)\s+(\d{4})\s+(a|to|até|and|e|hasta|y|bis|al)\s+(\d{4})\b", re.I)

    def _sentence_date(self, s_):
        ys = s_.get("years", [])
        m = self.RANGE.search(s_["text"])
        if m and len(ys) == 2:
            return f"{m.group(2)}/{m.group(4)}"
        return ys[0] if len(ys) == 1 else None

    def _article_candidates(self, h, mode="people"):
        """Statements from artists' articles that would add something: a place finer than the
        known birthplace (and inside it), a birthplace where none is known, a residence, or a
        teacher/student/collaborator who is already in the database.
        mode "places": birth/formation/residence places go straight into the database, marked as from
        article text (run before disputes are worked out). mode "people": links to other artists
        become suggestions for review (candidates.md and candidates/)."""
        self._rejected_links = set()
        if not hasattr(self, "text_parents"):
            self.text_parents = []
        if mode == "places":
            self.article_places = []
            self._index_parents()
        else:
            self.article_candidates = {}
        known_pairs = set()
        if mode == "people":
            # a link already there isn't suggested again; a rejected one blocks only the same statement
            # ("X studied with Y" rejected still allows "X taught Y")
            known_pairs = {(c["from"], c["to"]) for c in self.conn.items.values() if c["status"] != "rejected"}
            known_pairs |= {(b_, a_) for a_, b_ in known_pairs}
            flip = {"student_of": "teacher_of", "teacher_of": "student_of", "member_of": "has_member",
                    "has_member": "member_of", "influenced_by": "influenced", "influenced": "influenced_by"}
            self._rejected_links = set()
            for c in self.conn.items.values():
                if c["status"] == "rejected":
                    self._rejected_links |= {(c["from"], c["type"], c["to"]),
                                             (c["to"], flip.get(c["type"], c["type"]), c["from"])}
        people, seen_people = {}, set()
        if mode == "people":
            self.llm_candidates = {}               # sentences for the language models (llm_read.py)
            self.readings = readings.load()
            self.readings_used = {"accepted": 0, "disputed": 0, "no link": 0, "blocked": 0}
        for q, langs in sorted(h.articles.items()):
            aid = "wd:" + q
            if aid not in self.artists:
                continue
            facts = lambda role: [f for f in self.facts_by_subject.get(("artist", aid, role), ()) if f["status"] != "rejected"]
            born_places = {f["place"] for f in facts("born") + facts("formed") if f["place"]}
            died_places = {f["place"] for f in facts("died") if f["place"]}
            all_places = {f["place"] for (k, s, r), fs in self.facts_by_subject.items() if k == "artist" and s == aid
                          for f in fs if f["place"] and f["status"] != "rejected"}
            out, seen, pending, street_doubt = [], set(), [], {}
            for lang in sorted(langs, key=lambda l: (l == "en", l)):          # home language first
                art = langs[lang]
                url = art.get("url") or f"https://{lang}.wikipedia.org/w/index.php?oldid={art['revid']}"
                for s_ in art["sentences"]:
                    if mode == "people" and "spans" in s_:
                        src = (lambda: self.source(*art["source"], url)) if art.get("source") else (
                            lambda: self.source(f"wp:{lang}:{art['revid']}", "wikipedia",
                                                f"{lang}.wikipedia, {art.get('title') or q} (revision {art['revid']})", url))
                        self._sentence_people(h, aid, lang, url, s_, known_pairs, people, seen_people, src)
                        continue
                    subject_names = [self.artists[aid]["name"]] + [n[0] for n in self.artists[aid]["names"]]
                    proposals = []
                    plain_places = {l["title"] for l in s_["links"] if l["kind"] in extract.PLACE_KINDS and not l.get("near")}
                    # "Hotel Theresa de Harlem", "Rua Ceará, Tijuca": the second place only says where the first is
                    def concept(l):           # "the New York City borough of Manhattan", "a favela": a kind of place
                        tq_ = h.wiki_titles.get(f"{lang}:{l['title']}")
                        pr = self.places.get("wd:" + tq_, {}) if tq_ else {}
                        return bool(pr) and (pr.get("name") or "A")[:1].islower() and pr.get("lat") is None
                    pl = sorted((l for l in s_["links"] if l["kind"] in extract.PLACE_KINDS and "pos" in l
                                 and not concept(l)), key=lambda l: l["pos"])
                    containers = {b["title"]: a_["title"] for a_, b in zip(pl, pl[1:])
                                  if self.CONTAINER_GAP.fullmatch(s_["text"][a_["end"]:b["pos"]])}
                    title_of = {}
                    for lk in s_["links"]:
                        tq = h.wiki_titles.get(f"{lang}:{lk['title']}")
                        if not tq:
                            continue
                        kind = lk["kind"]
                        if kind in extract.PLACE_KINDS and concept(lk):
                            continue
                        if kind in extract.PLACE_KINDS and mode == "places" and "ppos" in lk and not extract.about_subject(
                                s_["text"], lk["ppos"], TEXT_LANG.get(lang, lang), subject_names, kind):
                            continue              # someone else's birth or home ("Moon grew up in Wembley")
                        if kind == "died" and mode == "places" and "ppos" in lk and (
                                self.KIN_DEATH.search(s_["text"][:lk["ppos"]]) or
                                self.BURIAL.search(s_["text"][:lk["ppos"]][-80:])):
                            continue              # a relative's death ("her husband… died"), or the grave ("buried in the Bronx")
                        near = None
                        if lk.get("near") and mode == "places":
                            # "Afissos, a fishing village near Volos": Volos is only a reference point
                            if kind == "born" and any(l["kind"] == "born" and not l.get("near")
                                                      for l in s_["links"] if l["kind"] in extract.PLACE_KINDS):
                                continue                  # the birthplace is named; this is only what it was near
                            x = (lk.get("near_of") or "").lower()
                            if x and any(t.lower().startswith(x) or x.startswith(t.lower().split(",")[0])
                                         for t in plain_places):
                                continue                  # the sentence links the place itself ("[[Leith]], … near Edinburgh")
                            found = (getattr(h, "near_matches", {}) or {}).get(f"{lang}|{lk.get('near_of')}|{tq}")
                            if found:
                                tq = found                # the place named before "near", found on Wikidata
                            else:
                                near = lk.get("near_of") or "?"
                        if (kind in extract.PLACE_KINDS) != (mode == "places"):
                            continue
                        if kind in extract.PLACE_KINDS:
                            pid = self.place_ref(tq)
                            if not pid or not self._usable_place(pid, lk["title"]):
                                continue
                            prec = self.places[pid]["precision"]
                            if prec == "site" and not self.HOME_SITE.search(self.places[pid]["class"] or "") and not (
                                    kind in ("born", "died") and re.search(r"hospital|clinic|maternity|sanatori",
                                                                          self.places[pid]["class"] or "", re.I)):
                                continue          # clubs, stadiums, schools, studios are not where someone lived
                            role = kind
                            if self.artists[aid]["kind"] == "group":
                                # a band isn't born and doesn't live anywhere: "born in" in a band's article is
                                # about a member ("Dama was born in Marolambo"); "the band moved to" is its base
                                if kind in ("born", "died", "studied"):
                                    continue
                                if kind == "lived":
                                    role = "based"
                            if role in ("born", "formed", "died"):
                                known = died_places if role == "died" else born_places
                                if pid in known:
                                    continue
                                if prec in ("site", "neighbourhood"):
                                    if known and not any(b_ in self._ancestors(pid) for b_ in known):
                                        continue          # finer place, but not inside the known birth/death place
                                elif not (prec == "locality" and not known):
                                    continue
                                proposals.append(("fact", role, pid, None, near))
                                title_of[pid] = lk["title"]
                            else:
                                if prec not in ("site", "neighbourhood", "locality") or pid in all_places:
                                    continue
                                proposals.append(("fact", role if role == "based" else "lived", pid,
                                                  self._sentence_date(s_), near))
                                title_of[pid] = lk["title"]
                        else:
                            other = "wd:" + tq
                            if other not in self.artists or other == aid or (aid, other) in known_pairs:
                                continue
                            ctype = kind          # playing with a band is not membership ("played with the Grateful Dead at …")
                            if (aid, ctype, other) in self._rejected_links:
                                continue
                            proposals.append(("connection", ctype, other, self._sentence_date(s_)))
                    # within one sentence, keep the finest place: drop a town when its bairro is also named
                    # "Hotel Theresa de Harlem": Harlem only locates the hotel, when the hotel itself is kept
                    kept_titles = {title_of.get(p[2]) for p in proposals if p[0] == "fact"}
                    pid_of = {t: pid for pid, t in title_of.items()}
                    def located_by_previous(p):
                        a_ = containers.get(title_of.get(p[2]))
                        if a_ not in kept_titles - {None}:
                            return False
                        # unless Wikidata puts it inside the first one ("Portland, in the neighborhood of Lents")
                        return pid_of.get(a_) not in self._ancestors(p[2])
                    kept = []
                    for p in proposals:
                        if p[0] == "fact" and mode == "places" and located_by_previous(p):
                            # not a second statement about the artist but one about the place: "Avenida
                            # Atlântica, em Copacabana" says the street is in Copacabana
                            self._text_parent(pid_of[containers[title_of[p[2]]]], p[2], lang, art, url, s_["text"], q)
                            continue
                        if p[0] == "fact" and located_by_previous(p):
                            continue
                        kept.append(p)
                    proposals = kept
                    placed = {p[2] for p in proposals if p[0] == "fact"}
                    for entry in proposals:
                        if entry[0] == "fact" and any(entry[2] in self._ancestors(o) for o in placed if o != entry[2]):
                            continue
                        key = entry[:3]
                        if key in seen:
                            continue
                        seen.add(key)
                        if mode == "places":
                            date = entry[3] if entry[3] and edtf.valid(entry[3]) else None
                            src = self.source(*art["source"], url) if art.get("source") else self.source(
                                f"wp:{lang}:{art['revid']}", "wikipedia",
                                f"{lang}.wikipedia, {art.get('title') or q} (revision {art['revid']})", url)
                            near = entry[4] if len(entry) > 4 else None
                            note = "From Wikipedia article text" + (
                                f"; near this place, not in it (the article: {near}, near …)" if near else "")
                            pid = entry[2]
                            lk_ = next((l for l in s_["links"] if l["title"] == title_of.get(pid)), None)
                            if lk_ and self._street_name_link(s_["text"], lk_):
                                street_doubt[(s_["text"], pid)] = self._street_name_link(s_["text"], lk_)
                            adr = next((a_ for a_ in s_.get("addresses", [])
                                        if a_.get("near_place") == title_of.get(pid)), None)
                            if adr and entry[1] in ("born", "lived", "based"):
                                akey = f"{lang}|{adr['street']}|{pid[3:]}"
                                looked = akey in (getattr(h, "address_matches", {}) or {})
                                hit = hv.choose_street(adr["street"], h.address_matches.get(akey)) if looked else None
                                if hit:
                                    # the street, as it is on today's map, inside the article's place
                                    spid = self._osm_place(hit, pid, lang, art, url, s_["text"], q)
                                    note += (f"; address as written: {adr['text']} (placed on the present-day "
                                             f"street on OpenStreetMap; numbering may have changed)")
                                    pid = spid
                                elif looked:
                                    note += f"; address as written: {adr['text']} (not found on today's map)"
                                else:
                                    note += f"; address as written: {adr['text']}"
                            pending.append((entry[1], pid, date, src, url, s_["text"], note, near, lang))
                            if entry[1] in ("born", "formed"):
                                born_places.add(entry[2])
                            if entry[1] == "died":
                                died_places.add(entry[2])
                            all_places.add(entry[2])
                            continue
                        out.append({"kind": entry[0], "role": entry[1], "target": entry[2], "date": entry[3],
                                    "url": url, "quote": s_["text"], "lang": TEXT_LANG.get(lang, lang)})
            # across all of an artist's sentences and languages, a place another kept place lies inside
            # adds nothing: "Avenida Atlântica, em Copacabana" (pt) and "in the Copacabana district" (en)
            lived = [(p_, d_) for r_, p_, d_, *_ in pending if r_ in ("lived", "based")]
            for role, pid, date, src, url_, text, note, near, lang_ in pending:
                if role in ("lived", "based") and not near and any(
                        o != pid and pid in self._ancestors(o) and (not date or date == od) for o, od in lived):
                    continue                      # (a dated city stays: "moved to New York City in 1978")
                doubt = street_doubt.get((text, pid))
                if doubt:
                    note += f"; {doubt}"
                self.add_fact("artist", aid, role, pid, date, "harvest", src, url_, text, note=note,
                              status="disputed" if doubt else None)
                adr_note = re.search(r"address as written: ([^;]+)", note or "")
                self.article_places.append({"artist": aid, "role": role, "place": pid, "near": near, "doubt": doubt,
                                            "address": adr_note.group(1) if adr_note else None,
                                            "date": date, "url": url_, "quote": text, "lang": TEXT_LANG.get(lang_, lang_)})
            if out:
                self.article_candidates.setdefault(aid, []).extend(out)
        for frm, items in people.items():
            self.article_candidates.setdefault(frm, []).extend(items)

    # read "disciple of" as studying with someone where the tradition uses the word that way
    DISCIPLE_TRADITION = re.compile(r"hindustani|carnatic|indian classical|qawwal|ghazal|thumri|khyal|dhrupad|"
                                    r"raga|sufi|maqam|arab|persian|dastgah|makam|ottoman|gamelan|kirtan|bhajan", re.I)

    @staticmethod
    def _died_before_born(h, teacher, student):
        """The teacher died before the student was five: they can't have studied together."""
        def year(q, p):
            d = ((h.artists.get(q[3:]) or {}).get("dates") or {}).get(p)
            lo, hi = edtf.bounds(d) if d else (None, None)
            return int(lo[:4]) if p == "P569" and lo else int(hi[:4]) if p == "P570" and hi else None
        died, born = year(teacher, "P570"), year(student, "P569")
        return died is not None and born is not None and died < born + 5

    def _sentence_people(self, h, aid, lang, url, s_, known_pairs, people, seen, src=None):
        """Teacher/student/collaborator statements in one sentence, worked out by extract.relations:
        who acts can be the article's subject or someone else it names ("Meira, later the teacher of
        Baden Powell"), so a suggestion can belong to another artist than the article's."""
        def artist(title):
            tq = h.wiki_titles.get(f"{lang}:{title}")
            return "wd:" + tq if tq and "wd:" + tq in self.artists else None
        names = [self.artists[aid]["name"]] + [n[0] for n in self.artists[aid]["names"]]
        rels = extract.relations(s_, TEXT_LANG.get(lang, lang), names)
        # every pair the language models should read: the article's artist with each artist linked
        # in the sentence, and any pair the rules find a statement about ("Meira, later the teacher of
        # Baden Powell")
        pairs = []
        for sp in s_.get("spans") or []:
            x = artist(sp["title"])
            if x and x != aid:
                pairs.append((aid, x, None))
        for r in rels:
            frm, to = (aid if r["agent"] is None else artist(r["agent"])), artist(r["target"])
            if frm and to:
                pairs.append((frm, to, r["kind"]))
        read = set()                              # unordered pairs settled by a reading in this sentence
        for a_, b_, rule in pairs:
            if a_ == b_ or (a_, b_) in known_pairs:
                continue
            cid = readings.candidate_id(a_, b_, s_["text"])
            c = self.llm_candidates.get(cid)
            if c is None:
                native = lambda x: next((n[0] for n in self.artists[x]["names"] if n[1] == TEXT_LANG.get(lang, lang)
                                         and n[0] != self.artists[x]["name"]), None)
                c = self.llm_candidates[cid] = {
                    "id": cid, "a": a_, "a_name": self.artists[a_]["name"], "a_native": native(a_),
                    "b": b_, "b_name": self.artists[b_]["name"], "b_native": native(b_),
                    "lang": TEXT_LANG.get(lang, lang), "quote": s_["text"], "url": url,
                    "via": aid if aid not in (a_, b_) else None, "rule": rule}
                r_ = self.readings.get(cid)
                if r_:
                    self._apply_reading(r_, c, src, s_)
            elif rule and not c["rule"]:
                c["rule"] = rule
            if cid in self.readings:
                read.add(frozenset((a_, b_)))
        for r in rels:
            frm = aid if r["agent"] is None else artist(r["agent"])
            to = artist(r["target"])
            if not frm or not to or frm == to or (frm, to) in known_pairs:
                continue
            if frozenset((frm, to)) in read:
                continue                          # the models have read this sentence: no card
            kind = r["kind"]
            if kind == "member_of" and (self.artists[to]["kind"] != "group" or self.artists[frm]["kind"] == "group"):
                continue                          # a person joins a group; in a band's article it's someone else
            if kind == "disciple":
                genres = " ".join(h.labels.get(g["v"], "") for x in (frm, to)
                                  for g in (self.artists[x].get("stmts") or {}).get("P136", []))
                kind = "student_of" if (extract.TEACH_CUE.search(s_["text"]) or lang in ("es", "pt")
                                        or self.DISCIPLE_TRADITION.search(genres)) else "influenced_by"
                disciple = True
            else:
                disciple = False
            if kind in ("student_of", "teacher_of"):
                if self.artists[to]["kind"] == "group" or self.artists[frm]["kind"] == "group":
                    continue                      # a teacher and a student are people ("the father of … the Kamkars")
                student, teacher = (frm, to) if kind == "student_of" else (to, frm)
                if self._died_before_born(h, teacher, student):
                    if not disciple:
                        continue                  # no one studies with the dead
                    kind = "influenced_by"        # "a disciple of Wagner": influence
            if (frm, kind, to) in seen or (frm, kind, to) in self._rejected_links:
                continue
            seen.add((frm, kind, to))
            people.setdefault(frm, []).append({"kind": "connection", "role": kind, "target": to,
                                               "date": self._sentence_date(s_), "url": url,
                                               "quote": s_["text"], "lang": TEXT_LANG.get(lang, lang),
                                               "via": aid if frm != aid else None})

    def _apply_reading(self, r, c, src, s_):
        """A sentence the language models have read: store the link they settled on."""
        link = readings.as_link(r)
        if not link:
            self.readings_used["no link"] += 1
            return
        ctype, frm, to, status = link
        groups = [x for x in (frm, to) if self.artists[x]["kind"] == "group"]
        if (ctype == "taught" and groups) or (frm, ctype, to) in self._rejected_links \
                or (ctype in self.conn.symmetric and (to, ctype, frm) in self._rejected_links):
            self.readings_used["blocked"] += 1   # a band can't teach; curation rejected this link
            return
        votes = ", ".join(f"{m}: {v}" for m, v in (r.get("votes") or {}).items())
        note = ("Read from Wikipedia text by language models" + (f" ({votes})" if votes else "") +
                ("; the models disagree" if status == "disputed" else ""))
        self.conn.add(ctype, frm, to, None, self._sentence_date(s_), "harvest", src() if src else self._manual(),
                      "article text", s_["text"], status=status, note=note)
        self.readings_used["disputed" if status else "accepted"] += 1

    AFFIL_ROLE = {"P69": "studied_at", "P108": "employee", "P264": "signed_to"}

    def _affiliation_role(self, prop, otype):
        if prop == "P108" and otype == "academy":
            return "taught_at"
        if prop in self.AFFIL_ROLE:
            return self.AFFIL_ROLE[prop]
        return "belongs_to" if otype == "gharana" else "member"

    def _organisation_claims(self, h, cur):
        # facts about organisations
        for oid, row in sorted(self.orgs.items()):
            q = row["q"]
            if not q:
                continue
            o = h.orgs[q]
            src = self.wd_source(q)
            formed = [s_["v"] for s_ in stmts(o["stmts"], "P740")]
            if not formed and o["type"] == "gharana":            # a gharana is located in its town of origin
                formed = [s_["v"] for s_ in stmts(o["stmts"], "P131")]
            for v in formed:
                pid = self.place_ref(v)
                if pid:
                    self.add_fact("organisation", oid, "formed", pid, o["dates"].get("P571"), "harvest", src, "P740")
            if o["dates"].get("P571") and not formed:
                self.add_fact("organisation", oid, "formed", None, o["dates"]["P571"], "harvest", src, "P571")
            if o["dates"].get("P576"):
                self.add_fact("organisation", oid, "dissolved", None, o["dates"]["P576"], "harvest", src, "P576")
            based = [(s_["v"], edtf.year_interval(s_["start"] or s_["pit"], s_["end"]), "P159")
                     for s_ in stmts(o["stmts"], "P159")]
            if oid in self.places:
                based.append((oid, None, "P625"))
            if not based and o["type"] != "gharana":
                based = [(s_["v"], None, "P131") for s_ in stmts(o["stmts"], "P131")]
            for v, d, prop in based:
                pid = self.place_ref(v)
                if pid:
                    self.add_fact("organisation", oid, "based", pid, d, "harvest", src, prop)
            # people the organisation names (founders, members, significant people)
            for prop, role in (("P112", "founder"), ("P527", None), ("P3342", "associated")):
                for s_ in stmts(o["stmts"], prop):
                    aid = "wd:" + s_["v"]
                    if aid in self.artists:
                        self.affil.add(role or self._affiliation_role(prop, row["type"]), aid, oid, None,
                                       edtf.year_interval(s_["start"] or s_["pit"], s_["end"]), "harvest", src, prop)
            for prop, t in (("P749", "part_of"), ("P1365", "successor_of")):
                for s_ in stmts(o["stmts"], prop):
                    other = "wd:" + s_["v"]
                    if other in self.orgs and other != oid:
                        self.orglinks.add(t, oid, other, None,
                                          edtf.year_interval(s_["start"] or s_["pit"], s_["end"]), "harvest", src, prop)
        # artists' own statements
        for aid, a in sorted(self.artists.items()):
            if not a["q"]:
                continue
            for prop in ("P108", "P1416", "P135", "P264", "P463", "P69"):
                for s_ in stmts(a["stmts"], prop):
                    oid = "wd:" + s_["v"]
                    if oid not in self.orgs:
                        continue
                    self.affil.add(self._affiliation_role(prop, self.orgs[oid]["type"]), aid, oid, None,
                                   edtf.year_interval(s_["start"] or s_["pit"], s_["end"]),
                                   "harvest", self.wd_source(a["q"]), prop)
        # curation
        for oid, co in sorted(cur.organisations.items()):
            for f in co.get("fact", []):
                for ref in f["sources"]:
                    self.add_fact("organisation", oid, f["role"], f.get("place"), f.get("date"), "curated",
                                  self._curated_source(ref), ref.get("locator", ""), ref.get("quote"))
            for ln in co.get("link", []):
                if ln["organisation"] not in self.orgs:
                    self.warnings.append(f"{co['_file']}: link to {ln['organisation']}, which was not harvested; skipped")
                    continue
                for ref in ln["sources"]:
                    self.orglinks.add(ln["type"], oid, ln["organisation"], None, ln.get("date"), "curated",
                                      self._curated_source(ref), ref.get("locator", ""), ref.get("quote"))
        for aid, ca in sorted(cur.artists.items()):
            for af in ca.get("affiliation", []):
                if af["organisation"] not in self.orgs:
                    self.warnings.append(f"{ca['_file']}: affiliation with {af['organisation']}, which was not harvested; skipped")
                    continue
                for i, ref in enumerate(af["sources"]):
                    self.affil.add(af["role"], aid, af["organisation"], af.get("place"), af.get("date"), "curated",
                                   self._curated_source(ref), ref.get("locator", ""), ref.get("quote"),
                                   status="disputed" if af.get("status") == "disputed" else None,
                                   note=af.get("note") if i == 0 else None)
            for r in ca.get("reject_affiliation", []):
                if r["organisation"] in self.orgs:
                    self.affil.reject(r["role"], aid, r["organisation"], r["reason"], self._refuting(r), self._manual())

    def build(self, h: Harvest, cur: curation.Curation):
        self.cur = cur
        self.h = h
        self.pilot_mm = set()
        self.facts_by_subject = defaultdict(list)
        self._places(h, cur)
        self._vocab_and_artists(h, cur)
        self._organisations(h, cur)
        self._harvest_facts(h)
        self._curated(cur)
        self._genres(h, cur)
        self._organisation_claims(h, cur)
        self._wikipedia(h)
        self._casadochoro(h)
        self._web_lookups(cur)
        self._article_careers(h)
        self._article_candidates(h, "places")
        self._infobox_places(h)
        self._dispute()
        self._settle_from_articles()
        self._songs(h)
        self._events(h)
        self._setlistfm(getattr(h, "setlistfm", None))
        self._connections(cur)
        self._article_candidates(h)
        self._write()
        self.db.commit()
        return self.db

    def _places(self, h, cur):
        for key, p in h.places.items():
            pid = key if key.startswith("mb:") else "wd:" + key
            prec = p["precision"] if p["precision"] in PRECISIONS else "unknown"
            src = self.wd_source(key) if not key.startswith("mb:") else \
                self.source(key, "musicbrainz", "https://musicbrainz.org/" + "/".join(key.split(":")[1:]))
            exists = None
            if p.get("inception") or p.get("dissolved"):
                exists = f"{p.get('inception') or ''}/{p.get('dissolved') or '..'}"
                if not edtf.valid(exists):
                    exists = None
            self.places[pid] = {"id": pid, "name": p.get("label") or key, "precision": prec,
                                "origin": "source" if p.get("precision_fixed") else "auto",
                                "class": p.get("class_used"), "lat": p.get("lat"), "lon": p.get("lon"),
                                "radius": DEFAULT_RADIUS_M[prec], "exists": exists, "src": src,
                                "names": {(n, l, None, src) for n, l in p.get("names", ())},
                                "not_place": bool(p.get("not_place"))}
            if p.get("coord_source") and p.get("lat") is not None:
                self.places[pid]["note"] = "Coordinates from " + p["coord_source"]
            for par, rel, dates in sorted(p.get("parent_links", ()), key=lambda x: (x[0], x[1], x[2] or "")):
                parid = par if par.startswith("mb:") else "wd:" + par
                self.parents.setdefault((pid, parid, rel), (dates, src))   # one row per pair: first in order
        # MB areas that resolved to Wikidata are represented by the Wikidata place
        self.mb_area_to_wd = {"mb:area:" + a: "wd:" + ar["wikidata"] for a, ar in h.mb_areas.items() if ar.get("wikidata")}
        # curated places: create mm:, override wd:
        for pid, cp in cur.places.items():
            row = self.places.get(pid)
            if row is None:
                if not pid.startswith(("mm:", "osm:")):
                    self.warnings.append(f"{cp['_file']}: {pid} was not harvested; created from the file alone")
                row = self.places[pid] = {"id": pid, "name": cp.get("name") or pid, "precision": "unknown",
                                          "origin": "curated", "class": None, "lat": None, "lon": None,
                                          "radius": None, "exists": None, "src": None, "names": set()}
            src = self._curated_source((cp.get("sources") or [{}])[0]) if cp.get("sources") else None
            if cp.get("name"):
                row["name"] = cp["name"]
            if cp.get("precision"):
                row["precision"], row["origin"] = cp["precision"], "curated"
                row["class"] = "curated"
                row["radius"] = DEFAULT_RADIUS_M[cp["precision"]]
            if "lat" in cp:
                row["lat"], row["lon"] = cp["lat"], cp["lon"]
                row["src"] = src or row["src"]
            if cp.get("radius_m"):
                row["radius"] = cp["radius_m"]
            if cp.get("exists"):
                row["exists"] = cp["exists"]
            if cp.get("note"):
                row["note"] = cp["note"]
            for n in cp.get("names", []):
                row["names"].add((n["name"], n.get("lang"), n.get("date"), src))
            for par in cp.get("parent", []):
                psrc = self._curated_source(par["sources"][0]) if par.get("sources") else src
                self.parents[(pid, par["place"], par.get("relation", "admin"))] = (par.get("date"), psrc)

    def place_ref(self, key):
        """Harvest key ('Q123', 'mb:place:…', 'mb:area:…') -> place id, or None."""
        if not key:
            return None
        pid = key if key.startswith(("mb:", "wd:", "mm:")) else "wd:" + key
        pid = self.mb_area_to_wd.get(pid, pid)
        return pid if pid in self.places else None

    def _genres(self, h, cur):
        """Where and when each Melomundi genre began: Wikidata's location of formation and country of
        origin for each of its items (dated by that item's inception), plus the places curated in
        genres.toml."""
        self._mm_genres, self._genre_info = h.mm_genres, getattr(h, "genre_info", {})
        self._index_parents()
        arts = getattr(h, "genre_articles", {}) or {}
        for key, e in sorted(h.mm_genres.items()):
            if key not in cur.genres:
                continue
            items = e.get("items") or ({e["qid"]: {"places": e.get("places") or {}, "inception": e.get("inception")}}
                                       if e.get("qid") else {})          # older snapshots: one item
            # (place, date, source, locator, quote) from Wikidata and from the genre's own articles
            props = []
            for q, it in sorted(items.items()):
                date = edtf.from_wikidata(*it["inception"]) if it.get("inception") else None
                src = self.wd_source(q)
                for prop in ("P740", "P495"):
                    for v in (it.get("places") or {}).get(prop, []):
                        if "wd:" + v in self.places:
                            props.append(("wd:" + v, date, src, prop, None, 4))
                for lang, art in sorted((arts.get(q) or {}).items()):
                    src = self.wiki_source({"lang": lang, "revid": art["revid"], "title": art["title"]})
                    for st in art.get("origins") or []:
                        here = {}
                        for lk in st["links"]:
                            pid = self.place_ref(h.wiki_titles.get(f"{lang}:{lk['title']}"))
                            pl = self.places.get(pid) if pid else None
                            # a place has coordinates, and a genre is not born in a building or a company
                            # ("Latin", "African Americans", "NHK", "Billboard" are linked from such sentences too)
                            if not pl or pid in here or pl.get("lat") is None or pl.get("precision") == "site" \
                                    or not self._usable_place(pid, lk["title"]):
                                continue
                            d_ = lk.get("date", st.get("date"))
                            here[pid] = d_ if d_ and edtf.valid(d_) else None
                        rank = (0 if lang == "en" else 1) + (0 if st["where"] == "infobox" else 2)
                        for pid, date in here.items():
                            if any(pid in self._ancestors(o) for o in here if o != pid):
                                continue          # "Lagos, Nigeria": Nigeria only locates Lagos
                            props.append((pid, date, src, f"{lang} {st['where']}", st["text"], rank))
            # several places are several origins; a place that only contains another one named for the
            # same genre (Brazil, when Rio de Janeiro is named) is not kept as a separate origin
            # one claim per place, dated by its best source (English infobox, other infoboxes, article
            # text, Wikidata); the other sources support it, their own times stay in their quotes
            named = {p[0] for p in props}
            best = {}
            for p in sorted(props, key=lambda p: (p[5], p[1] is None)):
                best.setdefault(p[0], p[1])
            for pid, date, src, loc, quote, _rank in props:
                if any(pid in self._ancestors(o) for o in named if o != pid):
                    continue
                self.add_fact("genre", "mm:" + key, "originated", pid, best[pid], "harvest", src, locator=loc,
                              quote=quote)
        for key, g in sorted(cur.genres.items()):
            for f in g.get("fact", []):
                for i, ref in enumerate(f.get("sources") or []):
                    fact = self.add_fact("genre", "mm:" + key, f["role"], f["place"], f.get("date"), "curated",
                                         self._curated_source(ref), ref.get("locator", ""), ref.get("quote"),
                                         note=f.get("note") if i == 0 else None)
                    fact["curated_accepted"] = True
            for r in g.get("reject", []):      # [[<key>.reject]]: same matching as an artist's [[reject]]
                ex = bool(r.get("exact"))
                for f in self.facts_by_subject.get(("genre", "mm:" + key, r["role"]), ()):
                    if ((f["place"] == r.get("place")) if ex else (not r.get("place") or f["place"] == r["place"])) and \
                            ((not f["date"]) if ex and not r.get("date") else
                             (not r.get("date") or f["date"] == r["date"] or (f["lo"], f["hi"]) == edtf.bounds(r["date"]))):
                        f["status"] = "rejected"
                        f["notes"].append("Rejected: " + r["reason"])

    def _curated_source(self, ref):
        if ref.get("url"):
            url = ref["url"]
            kind = "wikipedia" if ".wikipedia.org/" in url else "web"
            return self.source("url:" + url, kind, url)
        key = ref["ref"]
        s = self.cur.sources[key]
        return self.source("src:" + key, s["kind"], s["citation"], s.get("note"))

    def _vocab_and_artists(self, h, cur):
        db = self.db
        self.vocab = set()

        def vocab(table, q):
            vid = "wd:" + q
            if (table, vid) not in self.vocab:
                db.execute(f"INSERT OR IGNORE INTO {table}(id, name) VALUES (?,?)", (vid, h.labels.get(q) or q))
                self.vocab.add((table, vid))
            return vid
        self._vocab = vocab
        for gk, g in h.genres.items():
            gid = vocab("genre", g["qid"])
            db.execute("INSERT INTO pilot_genre VALUES (?,?,?,?,?,?)",
                       (gk, gid, g["label"], g.get("home"), g.get("artists_found", 0), len(g["artists"])))
        # a name removed from seed_musicians.csv takes its artist out of the database, unless the
        # artist is also there for another reason (a pilot genre, curation, a connection)
        listed = {h.seed[r["name"]]["qid"] for r in self.cur.seed if (h.seed.get(r["name"]) or {}).get("qid")}
        listed |= {r["wikidata"][3:] for r in self.cur.seed if r.get("wikidata")}
        dropped = set(getattr(h, "seed_only", set())) - listed
        seed_name = {}
        for r in self.cur.seed:
            e = h.seed.get(r["name"]) or {}
            if e.get("qid"):
                seed_name.setdefault(e["qid"], r["name"])
        for q, a in h.artists.items():
            if q in dropped:
                continue
            aid = "wd:" + q
            names = sorted(a["names"], key=lambda n: (n[2] != "label", n[1] != "en", n[0]))
            display = display_name(q, names, h, seed_name.get(q))
            self.artists[aid] = {"id": aid, "kind": a["kind"] if a["kind"] in ("person", "group") else "other",
                                 "name": display, "note": None,
                                 "names": [(n, l, ("primary" if t == "label" and n == display else
                                                   "alias" if t in ("label", "alias") else t), None, self.wd_source(q))
                                           for n, l, t in names],
                                 "ids": {(auth, v) for auth, vs in a["ids"].items() for v in vs},
                                 "genres": a["genres"], "q": q, "stmts": a["stmts"],
                                 "connected_only": bool(a.get("connected_only"))}
        for aid, ca in sorted(cur.artists.items()):
            row = self.artists.get(aid)
            if row is None:
                if aid.startswith("wd:"):
                    self.warnings.append(f"{ca['_file']}: {aid} was not harvested; created from the file alone")
                row = self.artists[aid] = {"id": aid, "kind": ca.get("kind", "other"), "name": ca.get("name") or aid,
                                           "note": None, "names": [], "ids": set(), "genres": set(),
                                           "q": None, "stmts": {}}
            if ca.get("name"):
                row["name"] = ca["name"]
            if ca.get("kind"):
                row["kind"] = ca["kind"]
            if ca.get("note"):
                row["note"] = ca["note"]
            for n in ca.get("names", []):
                row["names"].append((n["name"], n.get("lang"), n.get("type", "alias"), n.get("date"), None))
            for auth, v in (ca.get("ids") or {}).items():
                row["ids"].add((auth, str(v)))

    def _harvest_facts(self, h):
        for aid, a in sorted(self.artists.items()):
            q = a["q"]
            if not q:
                continue
            ha = h.artists[q]
            dates = ha["dates"]
            for prop, role in WD_ROLE.items():
                if a["kind"] == "group":
                    if role in ("born", "died", "studied"):
                        continue                  # a band has no birthplace; P19 on a band item is a mistake
                    if role == "lived":
                        role = "based"
                for s in stmts(ha["stmts"], prop):
                    pid = self.place_ref(s["v"])
                    if not pid:
                        continue
                    date = None
                    if role == "born":
                        date = dates.get("P569")
                    elif role == "formed":
                        date = dates.get("P571")
                    elif role == "died":
                        date = dates.get("P570")
                    elif role in ("lived", "active"):
                        date = edtf.year_interval(s["start"] or s["pit"], s["end"])
                    self.add_fact("artist", aid, role, pid, date, "harvest", self.wd_source(q), prop)
            # dates without a place statement
            for prop, role in (("P569", "born"), ("P571", "formed"), ("P570", "died"), ("P576", "dissolved")):
                if a["kind"] == "group" and role in ("born", "died"):
                    continue                      # a band forms and dissolves; birth and death dates are members'
                if dates.get(prop) and not any(f["date"] == dates[prop]
                                               for f in self.facts_by_subject.get(("artist", aid, role), ())):
                    self.add_fact("artist", aid, role, None, dates[prop], "harvest", self.wd_source(q), prop)
        # works and recordings with Wikidata locations
        self.works, self.recordings, self.credits = {}, {}, set()
        for w in sorted(h.works, key=lambda w: (w["artist"], w["work"], w["role"], w["place"] or "")):
            pid = self.place_ref(w["place"])
            aid = "wd:" + w["artist"]
            if not pid or aid not in self.artists:
                continue
            kind = "work" if w["role"] == "composed" else "recording"
            wid = "wd:" + w["work"]
            (self.works if kind == "work" else self.recordings)[wid] = w["title"]
            src = self.wd_source(w["work"])
            self.credits.add((kind, wid, aid, "composer" if kind == "work" else "performer", src))
            self.add_fact(kind, wid, w["role"], pid, None, "harvest", src, "P1071" if kind == "work" else "P483")
        # MusicBrainz sample
        for q, m in sorted(h.mb.items()):
            aid = "wd:" + q
            src = self.source("mb:artist:" + m["mbid"], "musicbrainz", "https://musicbrainz.org/artist/" + m["mbid"])
            for name, locale, typ in m["aliases"]:
                if name:
                    self.artists[aid]["names"].append(
                        (name, locale, "legal" if typ == "Legal name" else "alias", None, src))
            ba = m["areas"].get("begin-area")
            pid = self.place_ref("mb:area:" + ba) if ba else None
            if pid:
                role = "formed" if (m.get("type") or "").lower() in ("group", "orchestra", "choir") else "born"
                self.add_fact("artist", aid, role, pid, None, "harvest", src, "begin-area")
            for loc in m["located"]:
                pid = self.place_ref(loc["place"])
                if not pid:
                    continue
                rid = f"mb:{loc['kind']}:{loc['id']}"
                self.recordings[rid] = loc["title"] or rid
                rsrc = self.source(rid, "musicbrainz", f"https://musicbrainz.org/{loc['kind']}/{loc['id']}")
                self.credits.add(("recording", rid, aid, "performer", rsrc))
                date = loc["date"] if loc.get("date") and edtf.valid(loc["date"]) else None
                self.add_fact("recording", rid, "recorded", pid, date, "harvest", rsrc)
        self.work_counts = h.work_counts

    def _curated(self, cur):
        for aid, ca in sorted(cur.artists.items()):
            for f in ca.get("fact", []):
                srcs = f["sources"]
                for i, ref in enumerate(srcs):
                    fact = self.add_fact("artist", aid, f["role"], f.get("place"), f.get("date"), "curated",
                                         self._curated_source(ref), ref.get("locator", ""), ref.get("quote"),
                                         status="disputed" if f.get("status") == "disputed" else None,
                                         note=f.get("note") if i == 0 else None)
                    if f.get("status", "accepted") == "accepted":
                        fact["curated_accepted"] = True     # curated, accepted claims are authoritative
            for r in ca.get("reject", []):
                # exact = true: this claim only. A place without a date then means the undated claim
                # ("active in Leipzig", not "active in Leipzig 1723-1750"), and a date without a place the placeless one.
                ex = bool(r.get("exact"))
                matched = [f for f in self.facts_by_subject.get(("artist", aid, r["role"]), ())
                           if ((f["place"] == r.get("place")) if ex else (not r.get("place") or f["place"] == r["place"]))
                           and ((not f["date"]) if ex and not r.get("date") else
                                (not r.get("date") or f["date"] == r["date"]
                                 or (f["lo"], f["hi"]) == edtf.bounds(r["date"])))]
                if not matched:   # record the circulating claim anyway, as rejected
                    srcs = r.get("sources") or []
                    sid = self._curated_source(srcs[0]) if srcs else self.source("manual", "manual", "Melomundi curation")
                    matched = [self.add_fact("artist", aid, r["role"], r.get("place"), r.get("date"), "curated",
                                             sid, (srcs[0].get("locator", "") if srcs else ""), stance="refutes")]
                for f in matched:
                    f["status"] = "rejected"
                    f["notes"].append("Rejected: " + r["reason"])
                    # Rejecting only the date (or only the place) of a claim keeps the other half:
                    # its sources still support it, as a separate claim.
                    keep = None if ex else \
                           {"place": f["place"], "date": None} if not r.get("place") and f["place"] else \
                           {"place": None, "date": f["date"]} if not r.get("date") and f["date"] else None
                    if keep:
                        for (fid, src, loc), (quote, stance) in list(self.fact_sources.items()):
                            if fid == f["id"] and stance == "supports":
                                self.add_fact(f["kind"], f["sid"], f["role"], keep["place"], keep["date"],
                                              "harvest" if f["origin"] != "curated" else "curated", src, loc, quote)
                    for ref in r.get("sources") or []:
                        self.fact_sources[(f["id"], self._curated_source(ref), ref.get("locator", ""))] = \
                            (ref.get("quote"), "refutes")

    PREC_RANK = {"site": 0, "neighbourhood": 1, "locality": 2, "region": 3, "country": 4}

    def _country(self, pid):
        for a in [pid] + sorted(self._ancestors(pid)):
            if self.places.get(a, {}).get("precision") == "country":
                return a
        return None

    STREET_AFTER = re.compile(r"^\s*(Street|St\.|Road|Rd\.|Avenue|Ave\.|Lane|Boulevard|Drive|Square|Place)\b")
    STREET_BEFORE = re.compile(r"\b(Rua|Rue|Calle|Avenida|Av\.|Travessa|Plaza|Praça|Paseo|Jirón|Via|Viale)\s+"
                               r"(d[aeo]s?\s+|del\s+|de\s+la\s+|de\s+)?$", re.I)

    def _street_name_link(self, text, lk):
        """'280 [[Talcahuano]] Street': the link is part of a street's name (a street named after the place),
        so it does not say the person was there. Returns the reason, or None."""
        if "pos" not in lk:
            return None
        if self.STREET_AFTER.match(text[lk["end"]:lk["end"] + 12]) or self.STREET_BEFORE.search(text[max(0, lk["pos"] - 25):lk["pos"]]):
            return "doubtful: the linked name is part of a street name, not the place itself (possibly a wrong link)"
        return None

    def _osm_place(self, hit, parent, lang, art, url, text, title):
        """A street from OpenStreetMap as a place (osm:way:123), inside the place the article names."""
        pid = "osm:" + hit["osm"].replace("/", ":")
        if pid not in self.places:
            src = self.source("osm:" + hit["osm"], "openstreetmap",
                              f"OpenStreetMap {hit['osm']} ({hit['name']}), present-day street",
                              f"https://www.openstreetmap.org/{hit['osm']}")
            self.places[pid] = {"id": pid, "name": hit["name"], "precision": "site", "origin": "source",
                                "class": "street", "lat": hit["lat"], "lon": hit["lon"],
                                "radius": DEFAULT_RADIUS_M["site"], "exists": None, "src": src, "names": set()}
        if parent not in self._ancestors(pid):
            self._text_parent(pid, parent, lang, art, url, text, title)
        return pid

    def _text_parent(self, child, parent, lang, art, url, text, title):
        """Record from article text that one place lies in another, when Wikidata doesn't already say so
        and the second is the larger (a street in a neighbourhood, a neighbourhood in a city)."""
        if child == parent or parent in self._ancestors(child) or child in self._ancestors(parent):
            return
        if any((self.places.get(x, {}).get("name") or "A")[:1].islower() and self.places.get(x, {}).get("lat") is None
               for x in (child, parent)):
            return                        # a kind of place, not a place: "the New York City borough of Manhattan"
        rc = self.PREC_RANK.get(self.places.get(child, {}).get("precision"))
        rp = self.PREC_RANK.get(self.places.get(parent, {}).get("precision"))
        if rc is None or rp is None or rp < rc or rp == rc == 0:
            return                        # never a larger place in a smaller one, nor a building in a building
        src = self.source(*art["source"], url) if art.get("source") else self.source(
            f"wp:{lang}:{art['revid']}", "wikipedia", f"{lang}.wikipedia, {art.get('title') or title} (revision {art['revid']})", url)
        key = (child, parent, "admin")
        self.parents[key] = (None, src)
        self._parent_index[child].append(key)
        self.text_parents.append({"place": child, "parent": parent, "quote": text, "url": url})

    def _ancestors(self, pid, seen=None):
        seen = seen if seen is not None else set()
        for (p, par, rel) in self._parent_index.get(pid, ()):
            if par not in seen:
                seen.add(par)
                self._ancestors(par, seen)
        return seen

    TIES = ("born", "formed", "lived", "active", "based", "studied")

    @staticmethod
    def _wd_day(t):
        """A Wikidata timestamp as EDTF; 1 January at midnight is usually a year-only value."""
        if not t:
            return None
        d = t.lstrip("+")[:10]
        return d[:4] if d.endswith("-01-01") else d

    def _events(self, h):
        """Concerts, tours and festivals with their performers. A concert or festival with its own
        Wikipedia article goes on the landmark gigs list. Each performer gets a 'performed' fact at
        the venue, so concerts sit on the map and the timeline like everything else."""
        self.events_out = {}
        for q, ev in sorted(h.events.items()):
            performers = sorted(a for a in ("wd:" + p for p in ev["performers"]) if a in self.artists)
            if not performers:
                continue
            venue = next((self.place_ref(l) for l in sorted(ev["locations"]) if self.place_ref(l)), None)
            date = self._wd_day(ev["date"]) or edtf.year_interval(ev["start"], ev["end"]) or self._wd_day(ev["start"])
            if date and not edtf.valid(date):
                date = None
            src = self.wd_source(q)
            landmark = ev["kind"] in ("concert", "festival") and ev["sitelinks"] > 0
            self.events_out["wd:" + q] = {
                "kind": ev["kind"], "title": ev["title"] or q, "venue": venue, "date": date,
                "part_of": "wd:" + ev["part_of"] if ev["part_of"] else None, "landmark": landmark,
                "reason": "has a Wikipedia article" if landmark else None, "source": src, "performers": performers}
            if ev["kind"] != "tour" and (venue or date):
                for aid in performers:
                    self.add_fact("artist", aid, "performed", venue, date, "harvest", src, "P175",
                                  note=ev["title"])

    def _setlistfm(self, archive):
        """Concerts from setlist.fm: date and venue only. Cities become places with their
        coordinates; venues become sites inside their city."""
        if not archive:
            return
        mb_to_artist = {}
        for aid, a in self.artists.items():
            for auth, v in a.get("ids", ()):
                if auth == "musicbrainz":
                    mb_to_artist.setdefault(v, aid)
        src = self.source("setlistfm", "web", "setlist.fm (concert dates and venues), via its API", "https://www.setlist.fm")
        self.setlistfm_count = 0
        for sid, c in sorted(archive.get("concerts", {}).items()):
            aid = mb_to_artist.get(c["mbid"])
            city, venue = c.get("city") or {}, c.get("venue") or {}
            if not aid or not city.get("id"):
                continue
            cpid = "sfm:city:" + city["id"]
            if cpid not in self.places:
                name = ", ".join(x for x in (city.get("name"), city.get("state"), city.get("country")) if x)
                self.places[cpid] = {"id": cpid, "name": name, "precision": "locality", "origin": "source",
                                     "class": "setlist.fm city", "lat": city.get("lat"), "lon": city.get("lon"),
                                     "radius": DEFAULT_RADIUS_M["locality"], "exists": None, "src": src,
                                     "names": set()}
            pid = cpid
            if venue.get("id"):
                pid = "sfm:venue:" + venue["id"]
                if pid not in self.places:
                    self.places[pid] = {"id": pid, "name": venue.get("name") or pid, "precision": "site",
                                        "origin": "source", "class": "setlist.fm venue", "lat": None, "lon": None,
                                        "radius": DEFAULT_RADIUS_M["site"], "exists": None, "src": src, "names": set()}
                    self.parents[(pid, cpid, "admin")] = (None, src)
            date = c.get("date") if c.get("date") and edtf.valid(c["date"]) else None
            eid = "sfm:" + sid
            self.events_out[eid] = {"kind": "concert", "title": venue.get("name") or city.get("name"),
                                    "venue": pid, "date": date, "part_of": None, "landmark": False, "reason": None,
                                    "source": src, "performers": [aid], "tour": c.get("tour")}
            self.add_fact("artist", aid, "performed", pid, date, "harvest", src,
                          "https://www.setlist.fm/setlist/" + sid)
            self.setlistfm_count += 1

    def _locality(self, pid):
        """The town or city a place is in (itself, if it is one)."""
        if (self.places.get(pid) or {}).get("precision") == "locality":
            return pid
        for a in sorted(self._ancestors(pid)):
            if (self.places.get(a) or {}).get("precision") == "locality":
                return a
        return None

    def _songs(self, h):
        """Songs set in, about or named after a place, kept only when a composer or lyricist has a tie
        to it: born, lived, worked, based or studied in that place, inside it, or in the same town."""
        self.song_counts = Counter()
        by_work = defaultdict(lambda: {"title": None, "creators": set(), "places": set()})
        for x in sorted(h.song_places, key=lambda x: (x["work"], x["artist"], x["place"], x["rel"])):
            if not x.get("musical"):
                self.song_counts["not a musical work (or harvested before the check)"] += 1
                continue                  # films and TV series scored by a composer are not songs
            w = by_work[x["work"]]
            w["title"] = w["title"] or x["title"]
            if "wd:" + x["artist"] in self.artists:
                w["creators"].add(("wd:" + x["artist"], x["credit"]))
            w["places"].add((x["place"], x["rel"]))
        for q, w in sorted(by_work.items()):
            for place, rel in sorted(w["places"]):
                pid = self.place_ref(place)
                if not pid:
                    continue
                loc = self._locality(pid)
                tie = None
                for aid, credit in sorted(w["creators"]):
                    for role in self.TIES:
                        for f in self.facts_by_subject.get(("artist", aid, role), ()):
                            fp = f["place"]
                            if not fp or f["status"] == "rejected":
                                continue
                            if fp == pid or pid in self._ancestors(fp) or (loc and self._locality(fp) == loc):
                                tie = (aid, credit, role, fp)
                                break
                        if tie:
                            break
                    if tie:
                        break
                if not tie:
                    self.song_counts["no tie"] += 1
                    continue
                self.song_counts["kept"] += 1
                wid = "wd:" + q
                src = self.wd_source(q)
                self.works[wid] = w["title"]
                for aid, credit in sorted(w["creators"]):
                    self.credits.add(("work", wid, aid, credit, src))
                aname = self.artists[tie[0]].get("name") or tie[0]
                fname = (self.places.get(tie[3]) or {}).get("name") or tie[3]
                self.add_fact("work", wid, "about", pid, None, "harvest", src, rel,
                              note=f"Tie: {aname} ({tie[1]}) {tie[2]} in {fname}")

    def _index_parents(self):
        self._parent_index = defaultdict(list)
        for k in self.parents:
            self._parent_index[k[0]].append(k)

    def _coords(self, pid, depth=0):
        p = self.places.get(pid)
        if not p or depth > 6:
            return None
        if p.get("lat") is not None:
            return p["lat"], p["lon"]
        for (_p, q, _rel) in self._parent_index.get(pid, ()):
            c = self._coords(q, depth + 1)
            if c:
                return c
        return None

    LOOSE_KM = {"neighbourhood": 3, "locality": 20, "unknown": 20}   # how far a finer place may lie

    def _big_cities(self):
        """Cities with many places inside them (London, Paris, Havana): their suburbs and districts are
        often given as the city, and the city as its suburbs."""
        if getattr(self, "_big", None) is None:
            n = defaultdict(int)
            for child, keys in self._parent_index.items():
                for (_c, par, _r) in keys:
                    n[par] += 1
            self._big = {p for p, k in n.items() if k >= 25 and (self.places.get(p) or {}).get("precision") == "locality"}
        return self._big

    @staticmethod
    def _km(a, b):
        la1, lo1, la2, lo2 = map(math.radians, (*a, *b))
        return 6371 * 2 * math.asin(math.sqrt(math.sin((la2 - la1) / 2) ** 2 +
                                              math.cos(la1) * math.cos(la2) * math.sin((lo2 - lo1) / 2) ** 2))

    def _loosely_within(self, a, b):
        """Two places that do not contradict each other although no link says one contains the other:
        the same name (Santiago the commune and the city; El Yareyal and Yareyal; Giarre-Riposto and
        Riposto), a finer place within a city's reach (Brooklyn and New York City, Point Piper and
        Sydney), a hospital in its neighbourhood, or two overlapping neighbourhoods (Abasto, Balvanera)."""
        pa, pb = self.places.get(a), self.places.get(b)
        if not pa or not pb:
            return False
        ca, cb = self._coords(a), self._coords(b)
        d = self._km(ca, cb) if ca and cb else None
        fold = lambda n: re.sub(r"^(el|la|los|las|le|les|l'|o|a|the|il|lo)\s+", "",
                                unicodedata.normalize("NFKD", n or "").encode("ascii", "ignore").decode().lower().strip())
        na, nb = fold(pa["name"]), fold(pb["name"])
        if na and nb and (na == nb or (d is not None and d <= 20 and
                                      (re.search(rf"\b{re.escape(na)}\b", nb) or re.search(rf"\b{re.escape(nb)}\b", na)))):
            return True
        if d is None:
            return False
        ra, rb = RANK.get(pa["precision"], 5), RANK.get(pb["precision"], 5)
        big = self._big_cities()
        if (a in big or b in big) and d <= 25 and "country" not in (pa["precision"], pb["precision"]):
            return True                       # Compton and Los Angeles, Niterói and Rio, Neuilly and Paris
        if ra == rb:
            # the same town as two items (Constantinople and Istanbul), or overlapping neighbourhoods
            return d <= 3 or (pa["precision"] == "neighbourhood" and d <= 1.5)
        coarse = pb if ra < rb else pa
        km = self.LOOSE_KM.get(coarse["precision"])
        return bool(km) and d <= km

    HEDGE = re.compile(r"\b(uncertain|unclear|disputed|some sources|other sources|other evidence|believed|"
                       r"possibly|probably|incert[oa]|controvers|dúvidas?|dudas?|algunas fuentes|otras fuentes|"
                       r"según otr|segundo outr|alguns|incierto)\b|不明|諸説", re.I)
    BETWEEN = re.compile(r"\b(between|entre)\b", re.I)     # "between Itta Bena and Berclair": no single place
    LEAD_SENTENCES = 25          # "X was born in Y" is in the lead or the first lines of Early life

    def _article_statement(self, aid, role):
        """Where each Wikipedia article on the artist first says the artist was born (or died): the
        places linked from the first sentence that makes that statement about the artist, per language."""
        h = self.h
        q = aid[3:]
        a = self.artists.get(aid) or {}
        names = [a.get("name")] + [n[0] for n in a.get("names", ())]
        out = {}
        for lang, art in sorted((h.articles.get(q) or {}).items()):
            box = (art.get("infobox_places") or {}).get(role)
            places = self._infobox_finest(lang, box["titles"]) if box else []
            if places:
                out[lang] = (places, "Infobox: " + box["text"])      # Wikipedia's 'Quick facts' come first
                continue
            for s_ in sorted(art.get("sentences") or [], key=lambda x: x.get("n", 10 ** 6)):
                if s_.get("n", 10 ** 6) > self.LEAD_SENTENCES:
                    break
                found = []
                for lk in s_["links"]:
                    if lk["kind"] != role or lk.get("near"):
                        continue
                    if "ppos" in lk and not extract.about_subject(s_["text"], lk["ppos"], TEXT_LANG.get(lang, lang), names, role):
                        continue
                    pid = self.place_ref(h.wiki_titles.get(f"{lang}:{lk['title']}"))
                    if pid:
                        found.append(pid)
                if found and (self.HEDGE.search(s_["text"]) or self.BETWEEN.search(s_["text"])):
                    break                     # "his birthplace is unclear: some sources say Kraków, others Lviv"
                if found:
                    # the most precise kind of place named comes first ("Portuguese Angola's town of São
                    # Salvador do Congo" -> the town); then the first place named, at its finest ("Kumamoto, Hondo (now Amakusa)" -> Hondo): later
                    # places are where the artist grew up, or only locate it ("Tijuca, in Rio de Janeiro")
                    finest = [p for p in found if not any(p in self._ancestors(o) for o in found if o != p)]
                    best = min(RANK.get(self.places[p]["precision"], 5) for p in finest)
                    first = next(p for p in finest if RANK.get(self.places[p]["precision"], 5) == best)
                    out[lang] = ([first] + [p for p in found if p in self._ancestors(first)], s_["text"])
                    break
        return out

    @staticmethod
    def _fold_name(n):
        n = unicodedata.normalize("NFKD", n or "").encode("ascii", "ignore").decode().lower()
        return re.sub(r"[^a-z0-9]+", " ", n).strip()

    def _web_lookups(self, cur):
        """Answers found by searching the web for the open questions in lookups.csv: claims like the
        harvested ones, each with the sentence it was read from and its address."""
        n = 0
        self.web_said = defaultdict(dict)     # (artist, role) -> {site: (place, quote)}: votes in conflicts
        for x in cur.web_lookups:
            if x.get("answer") in ("none", "conflicting", "unplaced") or x["artist"] not in self.artists:
                continue
            place = x.get("place")
            if place and place not in self.places:
                self.warnings.append(f"web lookup {x['artist']} {x['role']}: place {place} not harvested yet")
                place = None
                if not x.get("date"):
                    continue
            url = x["url"]
            site = urllib.parse.urlsplit(url).netloc.removeprefix("www.")
            src = self.source("web:" + hashlib.sha1(url.encode()).hexdigest()[:12], "web", f"{site}: {url}",
                              f"web lookup {x['searched']}")
            self.add_fact("artist", x["artist"], x["role"], place, x.get("date"), "harvest", src,
                          url, x["quote"][:300])
            if place:
                self.web_said[(x["artist"], x["role"])].setdefault(site, (place, x["quote"][:200]))
            n += 1
        log(f"Claims from web lookups: {n}")

    CAREER_ROLE = {"active": "active", "lived": "lived", "studied": "studied", "performed": "performed"}

    def _article_careers(self, h):
        """Places and years from the whole English article (extract.careers): posts, moves, studies,
        premieres. Each claim carries its sentence or section heading. A title that is not a town is
        tried for a town inside it ("the Moscow Conservatory" -> Moscow)."""
        n = 0
        for q, langs in h.articles.items():
            art = langs.get("en") or {}
            aid = "wd:" + q
            if not art.get("careers") or aid not in self.artists:
                continue
            url = art.get("url") or f"https://en.wikipedia.org/w/index.php?oldid={art['revid']}"
            src = self.source(f"wp:en:{art['revid']}", "wikipedia",
                              f"en.wikipedia, {art.get('title') or q} (revision {art['revid']})", url)
            for c in art["careers"]:
                pid = None
                words = re.findall(r"[A-Z][\w'’-]+(?: [A-Z][\w'’-]+)*", c["title"])
                for t in [c["title"]] + c.get("alt", []) + [w for w in words if w != c["title"]]:
                    tq = h.wiki_titles.get(f"en:{t}")
                    cand = self.place_ref(tq) if tq else None
                    if cand and self.places[cand]["precision"] in ("locality", "neighbourhood", "site") \
                            and self.places[cand].get("lat") is not None:
                        pid = cand
                        break
                if not pid or re.search(r"^Christian Church$|denomination|religious organi", self.places[pid]["class"] or ""):
                    continue              # "studying for the Catholic priesthood": a church, not a place
                date = c["date"] if c["date"] and edtf.valid(c["date"]) else None
                role = self.CAREER_ROLE[c["kind"]]
                if role == "lived" and self.places[pid]["precision"] == "site" and not self.HOME_SITE.search(
                        self.places[pid]["class"] or ""):
                    role = "active"       # "returned to the Moscow Conservatory": worked there
                self.add_fact("artist", aid, role, pid, date, "harvest", src, url, c["quote"][:300],
                              note="From the Wikipedia article's account of the career")
                n += 1
        log(f"Career places from whole articles: {n}")

    def _casadochoro(self, h):
        """Casa do Choro's 'Autores' cards (facts only): matched to an artist by name, and by birth year
        where both have one; they give the birth town, exact dates and sometimes the bairro. Cards
        that match no artist are listed for review (casadochoro_unmatched.csv)."""
        import casadochoro as cc
        cards = getattr(h, "casadochoro", {}) or {}
        self.cc_unmatched, self.cc_matched = [], 0
        if not cards:
            return
        by_name = defaultdict(set)
        for aid, a in self.artists.items():
            for n in [a["name"]] + [x[0] for x in a.get("names", ())]:
                if n:
                    by_name[self._fold_name(n)].add(aid)
        year = lambda d: int(d[:4]) if d and d[:4].isdigit() else None
        yearly = lambda d: d[:4] if d and re.fullmatch(r"\d{4}-(01-01|12-31)", d) else d   # a year written as a day
        for cid, c in sorted(cards.items(), key=lambda x: int(x[0])):
            c = {**c, "born": yearly(c.get("born")), "died": yearly(c.get("died"))}
            names = [c["name"]]
            if c.get("full_name") and "," in c["full_name"]:
                last, first = [x.strip() for x in c["full_name"].split(",", 1)]
                names.append(f"{first} {last}")
            elif c.get("full_name"):
                names.append(c["full_name"])
            cands = set().union(*(by_name.get(self._fold_name(n), set()) for n in names))
            if c.get("born"):
                cands = {aid for aid in cands
                         if not any(year(f.get("date")) and abs(year(f["date"]) - year(c["born"])) > 2
                                    for f in self.facts_by_subject.get(("artist", aid, "born"), ()))}
            if len(cands) != 1:
                self.cc_unmatched.append({**c, "id": cid, "candidates": ";".join(sorted(cands))})
                continue
            aid = next(iter(cands))
            self.cc_matched += 1
            src = self.source(f"cc:{cid}", "web", f"Casa do Choro, Enciclopédia Ilustrada do Choro: {c['name']} — {c['url']}")
            town, region = cc.split_natural(c.get("natural"))
            tq = (getattr(h, "cc_towns", {}) or {}).get(f"{town}|{region or ''}") if town else None
            pid = self.place_ref(tq)
            # the bairro, when the biography's birth sentence names one inside the birth town
            bairro = None
            sent = c.get("born_sentence") or ""
            m = re.search(r"\b(?:bairro|subúrbio|suburbio|freguesia|morro|distrito)\s+(?:de|do|da|dos|das)\s+"
                          r"([A-ZÀ-Ý][\wÀ-ÿ'’-]*(?:\s+(?:de|do|da|dos|das)?\s*[A-ZÀ-Ý][\wÀ-ÿ'’-]*){0,3})", sent)
            if m and pid:
                want = self._fold_name(m.group(1))
                hits = [p for p, pl in self.places.items() if self._fold_name(pl.get("name")) == want
                        and pid in self._ancestors(p)]
                if len(hits) == 1:
                    bairro = hits[0]
            if pid or bairro or c.get("born"):
                self.add_fact("artist", aid, "born", bairro or pid, c.get("born"), "harvest", src,
                              "Natural" if not bairro else "biography", quote=(sent[:200] if bairro else c.get("natural")))
            if c.get("died"):
                self.add_fact("artist", aid, "died", None, c["died"], "harvest", src, "Data de falecimento")
            if c.get("statements"):
                self._cc_text(h, aid, cid, c, pid)

    NAME_SPAN = re.compile(r"[A-ZÀ-Ý][\wÀ-ÿ'’.-]*(?:\s+(?:(?:de|do|da|dos|das|e|del|y)\s+)?[A-ZÀ-Ý][\wÀ-ÿ'’.-]*){0,5}")

    def _cc_gazetteer(self):
        """Names in plain Portuguese text that can be linked: artists by any of their names (a name
        two or more artists share is left out), and Brazilian bairros, towns and venues."""
        if getattr(self, "_cc_gaz", None) is not None:
            return self._cc_gaz
        people, places = defaultdict(set), defaultdict(set)
        for aid, a in self.artists.items():
            for n in {a["name"]} | {x[0] for x in a.get("names", ())}:
                if n and (" " in n.strip() or len(n) >= 8):
                    people[self._fold_name(n)].add(aid)
        for pid, pl in self.places.items():
            if pl.get("precision") in ("site", "neighbourhood", "locality") and pl.get("name") \
                    and "wd:Q155" in self._ancestors(pid) and not pl.get("not_place"):
                places[self._fold_name(pl["name"])].add(pid)
        self._cc_gaz = ({k: next(iter(v)) for k, v in people.items() if len(v) == 1}, places)
        return self._cc_gaz

    def _cc_text(self, h, aid, cid, c, town):
        """A card's statement sentences as an 'article' of the artist (key "cc", read as Portuguese):
        names are linked to artists and places first (a place inside the card's birth town wins
        over one elsewhere with the same name), then the article-text rules read them as they read
        Wikipedia."""
        people, places = self._cc_gazetteer()
        out = []
        for sent in c["statements"]:
            pieces, last = [], 0
            for m in self.NAME_SPAN.finditer(sent):
                words = m.group(0).split()
                hit = None
                for k in range(len(words), 0, -1):         # the longest known name at this point
                    cand = " ".join(words[:k])
                    key = self._fold_name(cand)
                    if key in people and people[key] != aid:
                        hit = (cand, people[key][3:])
                    elif key in places:
                        opts = places[key]
                        inside = [p for p in opts if town and (p == town or town in self._ancestors(p))]
                        pick = inside[0] if len(inside) == 1 else (next(iter(opts)) if len(opts) == 1 else None)
                        if pick:
                            hit = (cand, pick[3:])
                    if hit:
                        break
                if hit and len(hit[0]) >= 4:
                    title = f"CC§{hit[1]}"
                    h.wiki_titles[f"cc:{title}"] = hit[1]
                    pieces.append(sent[last:m.start()] + f"[[{title}|{hit[0]}]]")
                    last = m.start() + len(hit[0])
            out.append("".join(pieces) + sent[last:])
        h.articles.setdefault(aid[3:], {})["cc"] = {
            "title": c["name"], "revid": cid, "url": c["url"],
            "source": (f"cc:{cid}", "web", f"Casa do Choro, Enciclopédia Ilustrada do Choro: {c['name']} — {c['url']}"),
            "sentences": extract.extract(" ".join(out), "pt")}

    def _infobox_finest(self, lang, titles):
        """The places an infobox field links, finest first, without those that only locate it
        ("Sunnyside, Queens, New York City" -> Sunnyside)."""
        found = []
        for t in titles:
            pid = self.place_ref(self.h.wiki_titles.get(f"{lang}:{t}"))
            pl = self.places.get(pid) or {}
            if pid and pid not in found and not pl.get("not_place") and self._coords(pid) \
                    and pl.get("precision") not in ("unknown",):
                found.append(pid)
        finest = [p for p in found if not any(p in self._ancestors(o) for o in found if o != p)]
        if not finest:
            return []
        best = min(RANK.get(self.places[p]["precision"], 5) for p in finest)
        first = next(p for p in finest if RANK.get(self.places[p]["precision"], 5) == best)
        return [first] + [p for p in found if p in self._ancestors(first)]

    def _infobox_places(self, h):
        """Birth and death places from the artist's Wikipedia infoboxes ('Quick facts'), as claims with
        the article revision as source. Wikipedia is usually more detailed than Wikidata (Bix
        Beiderbecke died in Sunnyside, Queens; Wikidata says New York City and Long Island)."""
        self.infobox_claims = 0
        for q, langs in sorted(h.articles.items()):
            aid = "wd:" + q
            a = self.artists.get(aid)
            if not a or a["kind"] == "group":
                continue
            for lang, art in sorted(langs.items()):
                for role, v in (art.get("infobox_places") or {}).items():
                    places = self._infobox_finest(lang, v["titles"])
                    have = [f for f in self.facts_by_subject.get(("artist", aid, role), ())
                            if f["status"] != "rejected" and f["place"]]
                    # a known place of unknown level counts as a town
                    finest = min((min(RANK.get((self.places.get(f["place"]) or {}).get("precision"), 5), RANK["locality"]) for f in have),
                                 default=9)
                    if places and self.places[places[0]]["precision"] in ("site", "neighbourhood", "locality", "region") \
                            and RANK.get(self.places[places[0]]["precision"], 5) <= finest:
                        # a coarser place than one already known adds nothing ("Lima" when Wikidata says
                        # the Chorrillos district): only an equal or finer one is a claim of its own
                        src = self.wiki_source({"lang": lang, "revid": art["revid"], "title": art["title"]})
                        self.add_fact("artist", aid, role, places[0], None, "harvest", src, f"{lang} infobox",
                                      quote=v["text"])
                        self.infobox_claims += 1

    def _coarser_around(self, coarse, fine, km=25):
        """A coarser place close around a finer one (Havana, province or city, around Marianao)."""
        pc, pf = self.places.get(coarse) or {}, self.places.get(fine) or {}
        if RANK.get(pc.get("precision"), 5) <= RANK.get(pf.get("precision"), 5) or pc.get("precision") == "country":
            return False
        a, b_ = self._coords(coarse), self._coords(fine)
        return bool(a and b_) and self._km(a, b_) <= km

    def _settle_from_articles(self):
        self._fact_src_keys = defaultdict(list)
        for (fid, sid, loc) in self.fact_sources:
            self._fact_src_keys[fid].append((fid, sid, loc))
        """A conflict the artist's own Wikipedia article settles: every article's first statement of the
        birth (or death) place names places that agree with one side only. That side stays, the
        others are rejected with the sentence as the reason (Jobim: Tijuca, not Ipanema)."""
        self.settled = 0
        # a founding date in conflict: the Wikipedia article's (its infobox's 'fundação') wins over
        # Wikidata's, as for places
        for (kind, sid, role), facts in self.facts_by_subject.items():
            if kind != "organisation" or role != "formed":
                continue
            disputed = [f for f in facts if f["status"] == "disputed" and not f["place"]]
            wp = [f for f in disputed if any(k.startswith("wp:") for (_f, k, _l) in self._fact_src_keys.get(f["id"], ()))]
            if len(disputed) >= 2 and len({f["date"] for f in wp}) == 1 and len(wp) < len(disputed):
                for f in disputed:
                    if f in wp:
                        f["status"] = "accepted"
                        f["notes"] = [n for n in f["notes"] if not n.startswith("Conflicting")]
                        f["notes"].append("Founding date from the Wikipedia article, preferred to Wikidata's")
                    elif not any(k.startswith("wp:") for (_f, k, _l) in self._fact_src_keys.get(f["id"], ())):
                        f["status"] = "rejected"
                        f["notes"].append("The Wikipedia article gives another founding date")
                self.settled += 1
        # a date conflict (Casa do Choro: Pixinguinha died 17 February 1973; Wikidata: 7 February): the
        # infobox dates of the artist's Wikipedia articles vote, and Wikidata's claim is one vote more
        for (kind, sid, role), facts in self.facts_by_subject.items():
            if kind != "artist" or role not in ("born", "died"):
                continue
            disputed = [f for f in facts if f["status"] == "disputed" and f.get("date")]
            dates = {f["date"] for f in disputed}
            if len(dates) < 2 or any(n.startswith("Conflicting place") for f in disputed for n in f["notes"]):
                continue
            said = {l: a.get("infobox_dates", {}).get(role) for l, a in (self.h.articles.get(sid[3:]) or {}).items()}
            said = {l: d for l, d in said.items() if d}
            if not said:
                continue
            votes = Counter()
            for l, d in said.items():
                hit = {x for x in dates if d == x or d.startswith(x + "-")}
                if len(hit) != 1:
                    votes = None
                    break
                votes[next(iter(hit))] += 1
            if not votes:
                continue
            for f in disputed:
                if f["date"] in votes and any(k.startswith("wd:") for (_f, k, _l) in self._fact_src_keys.get(f["id"], ())):
                    votes[f["date"]] += 1
            ranked = votes.most_common()
            if len(ranked) > 1 and ranked[0][1] == ranked[1][1]:
                continue
            win = ranked[0][0]
            for f in disputed:
                if f["date"] == win:
                    f["status"] = "accepted"
                    f["notes"] = [n for n in f["notes"] if not n.startswith("Conflicting")]
                    f["notes"].append(f"Date settled by the Wikipedia infobox ({', '.join(sorted(said))})")
                elif not win.startswith(f["date"]):
                    f["status"] = "rejected"
                    f["notes"].append(f"The Wikipedia infobox gives {win}")
                else:
                    f["status"] = "accepted"              # a coarser date that agrees ('1897' with 1897-04-23)
            self.settled += 1
        for (kind, sid, role), facts in self.facts_by_subject.items():
            if kind != "artist" or role not in ("born", "died"):
                continue
            disputed = [f for f in facts if f["status"] == "disputed" and f["place"]]
            if len(disputed) < 2:
                continue
            said = self._article_statement(sid, role) or {}
            # each site a web lookup read is a vote too (one per site, so a page copied twice counts once)
            web = {f"web:{site}": ([pl], q) for site, (pl, q) in getattr(self, "web_said", {}).get((sid, role), {}).items()
                   if not any(site.endswith(f"{l}.wikipedia.org") and l in said for l in list(said))}
            if not said and not web:
                continue
            # judged against the place the sentence names first: "born in Berclair, in Leflore County" does
            # not support Itta Bena, although Itta Bena is in Leflore County too
            def fits(f, places):
                p0, fp = places[0], f["place"]
                return (fp == p0 or fp in self._ancestors(p0) or p0 in self._ancestors(fp)
                        or self._loosely_within(fp, p0) or self._coarser_around(fp, p0) or self._coarser_around(p0, fp))
            # only a town or finer settles anything: "Kingdom of Bulgaria" or "Gujarat" does not say which town
            said = {l: v for l, v in said.items()
                    if (self.places.get(v[0][0]) or {}).get("precision") in ("site", "neighbourhood", "locality")}
            said.update({l: v for l, v in web.items()        # a village a web page names may be unclassified
                         if (self.places.get(v[0][0]) or {}).get("precision") in ("site", "neighbourhood", "locality", "unknown")})
            if not said:
                continue
            def strict(f, places):
                p0, fp = places[0], f["place"]
                return fp == p0 or fp in self._ancestors(p0) or p0 in self._ancestors(fp)
            verdicts = {lang: frozenset(f["id"] for f in disputed if fits(f, places)) for lang, (places, _) in said.items()}
            for lang, (places, _) in said.items():    # a web page's village sits in one of the claims, near the other
                if lang.startswith("web:"):
                    inside = frozenset(f["id"] for f in disputed if strict(f, places))
                    if inside:
                        verdicts[lang] = inside
            if any(not v for v in verdicts.values()):
                continue                      # an article names a place that matches no claim: ask
            # each article is a vote; Wikidata's own claim is one more. A side needs more votes than any
            # other (Sílvio Caldas: Atibaia in Wikidata and pt.wikipedia, São Paulo in en.wikipedia)
            votes = Counter(verdicts.values())
            for side in list(votes):
                if any(f["id"] in side and any(k.startswith("wd:") for (fid, k, _l) in self._fact_src_keys.get(f["id"], ()))
                       for f in disputed):
                    votes[side] += 1
            ranked = votes.most_common()
            if len(ranked) > 1 and ranked[0][1] == ranked[1][1]:
                continue                      # a tie: ask
            keep = ranked[0][0]
            if len(keep) == len(disputed):
                continue
            lang, (places, text) = next((l, v) for l, v in said.items() if verdicts[l] == keep)
            for f in disputed:
                if f["id"] in keep:
                    f["status"] = "accepted"
                    f["notes"] = [n for n in f["notes"] if not n.startswith("Conflicting")]
                    f["notes"].append(f"Settled by {lang if lang.startswith('web:') else f'the {lang} Wikipedia article'}: {text[:200]}")
                elif any(self._loosely_within(f["place"], k["place"]) or self._coarser_around(f["place"], k["place"])
                         for k in disputed if k["id"] in keep):
                    f["status"] = "accepted"          # Havana, when the article says Marianao
                    f["notes"] = [n for n in f["notes"] if not n.startswith("Conflicting")]
                else:
                    f["status"] = "rejected"
                    f["notes"].append(f"{lang if lang.startswith('web:') else f'The {lang} Wikipedia article'} says otherwise: {text[:200]}")
                    self._keep_date(f, [k for k in disputed if k["id"] in keep])
            self.settled += 1

    def _keep_date(self, loser, winners):
        """A claim rejected for its place keeps its date: Wikidata's 'born 1957-06-07 in Villa Juana'
        loses the place to the article's Santo Domingo, not the date."""
        if not loser["date"] or any(w["date"] for w in winners):
            return
        for (fid, src, loc), (quote, stance) in list(self.fact_sources.items()):
            if fid == loser["id"]:
                self.add_fact(loser["kind"], loser["sid"], loser["role"], None, loser["date"], loser["origin"],
                              src, loc, quote, stance)

    def _dispute(self):
        """Mark conflicting claims about single-valued roles as disputed."""
        self._index_parents()
        self.conflicts = 0
        for (kind, sid, role), facts in self.facts_by_subject.items():
            if role not in SINGLE_VALUED:
                continue
            live = [f for f in facts if f["status"] != "rejected"]
            for i, a in enumerate(live):
                for b in live[i + 1:]:
                    date_clash = a["lo"] and b["lo"] and a["hi"] and b["hi"] and (a["hi"] < b["lo"] or b["hi"] < a["lo"])
                    place_clash = a["place"] and b["place"] and a["place"] != b["place"] \
                        and a["place"] not in self._ancestors(b["place"]) and b["place"] not in self._ancestors(a["place"]) \
                        and not self._loosely_within(a["place"], b["place"])
                    if not (date_clash or place_clash):
                        continue
                    if a.get("curated_accepted") and b.get("curated_accepted") and not date_clash:
                        continue              # both confirmed by review: one places the other (Nova Sintra, on Brava)
                    self.conflicts += 1
                    what = "date" if date_clash else "place"
                    for x, y in ((a, b), (b, a)):
                        if x.get("curated_accepted") and not y.get("curated_accepted"):
                            continue          # a curated, accepted claim outranks the harvest
                        x["status"] = "disputed"
                        x["notes"].append(f"Conflicting {what} with {y['id']}")

    def _write_seed(self):
        """Melomundi genres, and seed musicians with their genres."""
        db, h, cur = self.db, self.h, self.cur
        for key, g in sorted(cur.genres.items()):
            m = h.mm_genres.get(key) or {}
            qids = m.get("qids") or ([m["qid"]] if m.get("qid") else [])
            db.execute("INSERT INTO genre(id, name, scheme, region, origin, wikidata, match_status) VALUES (?,?,?,?,?,?,?)",
                       ("mm:" + key, g["name"], "melomundi", g.get("region"), g.get("origin"),
                        ";".join(qids) or None, m.get("status", "pending")))
        src = self.source("src:melomundi-genres", "manual", "Melomundi genre list (curation/genres.toml, seed_musicians.csv)")
        psrc = self.source("src:melomundi-pilot", "manual",
                           "Melomundi genre from a pilot genre (artist found through its Wikidata genre)")
        for aid, key in sorted(self.pilot_mm):
            if key in cur.genres:
                db.execute("INSERT OR IGNORE INTO artist_genre VALUES (?,?,?)", (aid, "mm:" + key, psrc))
        self.seed_merges = defaultdict(list)
        # genres come from the current list, so editing them needs no new harvest;
        # the harvest only supplies which Wikidata item each name is
        for row in sorted(cur.seed, key=lambda r: r["name"]):
            name, e = row["name"], h.seed.get(row["name"]) or {}
            if row.get("wikidata") and e.get("qid") != row["wikidata"][3:]:
                e = {}                                   # confirmed id changed since the harvest
            elif row.get("article") and e.get("status") not in ("confirmed", "unresolved"):
                e = {}                                   # newly pinned to an article: not looked up yet
            aid = "wd:" + e["qid"] if e.get("qid") else None
            if aid and aid not in self.artists:
                aid = None
            if aid:
                self.seed_merges[aid].append(name)
                for g in row["genres"]:
                    db.execute("INSERT OR IGNORE INTO artist_genre VALUES (?,?,?)", (aid, "mm:" + g, src))
            status = e.get("status", "pending") if aid or e.get("status") in (None, "unresolved") else "unresolved"
            db.execute("INSERT INTO seed_musician VALUES (?,?,?,?,?,?,?,?)",
                       (name, ";".join(row["genres"]), aid, status,
                        e.get("label"), e.get("description"), e.get("sitelinks"), "; ".join(e.get("alternatives") or [])))

    def _write(self):
        db = self.db
        for p in self.places.values():
            lo, hi = edtf.bounds(p["exists"]) if p["exists"] else (None, None)
            db.execute("""INSERT INTO place(id, name, precision, precision_origin, place_class, lat, lon, radius_m,
                          exists_edtf, exists_earliest, exists_latest, note) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                       (p["id"], p["name"], p["precision"], p["origin"], p["class"], p["lat"], p["lon"],
                        p["radius"], p["exists"], lo, hi, p.get("note")))
            for n, l, d, s in p["names"]:
                db.execute("INSERT OR IGNORE INTO place_name VALUES (?,?,?,?,?)", (p["id"], n, l, d, s))
            if p["id"].startswith("wd:"):
                db.execute("INSERT INTO external_id VALUES ('place',?,?,?)", (p["id"], "wikidata", p["id"][3:]))
        for (pid, par, rel), (d, s) in self.parents.items():
            if par not in self.places:
                continue
            if d and not edtf.valid(d):
                d = None
            lo, hi = edtf.bounds(d) if d else (None, None)
            db.execute("INSERT INTO place_parent VALUES (?,?,?,?,?,?,?)", (pid, par, rel, d, lo, hi, s))
        for a in self.artists.values():
            db.execute("INSERT INTO artist(id, kind, display_name, note) VALUES (?,?,?,?)",
                       (a["id"], a["kind"], a["name"], a["note"]))
            for n, l, t, d, s in a["names"]:
                db.execute("INSERT OR IGNORE INTO artist_name VALUES (?,?,?,?,?,?)", (a["id"], n, l, t, d, s))
            if a["id"].startswith("wd:"):
                db.execute("INSERT OR IGNORE INTO external_id VALUES ('artist',?,?,?)", (a["id"], "wikidata", a["id"][3:]))
            for auth, v in a["ids"]:
                if auth == "commons_image":
                    v = urllib.parse.unquote(v.rsplit("/", 1)[-1])
                db.execute("INSERT OR IGNORE INTO external_id VALUES ('artist',?,?,?)", (a["id"], auth, v))
            for gk in a["genres"]:
                db.execute("INSERT OR IGNORE INTO pilot_genre_artist VALUES (?,?)", (gk, a["id"]))
                self.pilot_mm.add((a["id"], gk.replace("_", "-")))     # same genres as listed artists
            if a["q"]:
                src = self.wd_source(a["q"])
                for prop, table in (("P136", "genre"), ("P1303", "instrument")):
                    for s in stmts(a["stmts"], prop):
                        db.execute(f"INSERT OR IGNORE INTO artist_{table} VALUES (?,?,?)",
                                   (a["id"], self._vocab(table, s["v"]), src))
                for prop, usage in (("P103", "native"), ("P1412", "unknown")):
                    for s in stmts(a["stmts"], prop):
                        db.execute("INSERT OR IGNORE INTO artist_language VALUES (?,?,?,?)",
                                   (a["id"], self._vocab("language", s["v"]), usage, src))
                wc = self.work_counts.get(a["q"], {})
                db.execute("INSERT INTO pilot_counts VALUES (?,?,?)",
                           (a["id"], wc.get("composed", 0), wc.get("performed", 0)))
        self._write_seed()
        for eid, e in sorted(getattr(self, "events_out", {}).items()):
            lo, hi = edtf.bounds(e["date"]) if e["date"] else (None, None)
            self.db.execute("INSERT INTO event VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                            (eid, e["kind"], e["title"], e["venue"], e["date"], lo, hi,
                             e["part_of"] if e["part_of"] in self.events_out else None,
                             int(e["landmark"]), e["reason"], e["source"]))
            for aid in e["performers"]:
                self.db.execute("INSERT OR IGNORE INTO event_performer VALUES (?,?,?)", (eid, aid, e["source"]))
        for wid, t in self.works.items():
            db.execute("INSERT INTO work VALUES (?,?)", (wid, t))
        for rid, t in self.recordings.items():
            db.execute("INSERT INTO recording VALUES (?,?)", (rid, t))
        for c in self.credits:
            db.execute("INSERT OR IGNORE INTO credit VALUES (?,?,?,?,?)", c)
        for f in self.facts.values():
            if f["place"] and f["place"] not in self.places:
                self.warnings.append(f"fact {f['id']} refers to unknown place {f['place']}; place dropped")
                f["place"] = None
            db.execute("""INSERT INTO fact VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                       (f["id"], f["kind"], f["sid"], f["role"], f["place"], f["date"], f["lo"], f["hi"],
                        f["status"], f["origin"], "; ".join(f["notes"]) or None))
        for o in self.orgs.values():
            db.execute("INSERT INTO organisation VALUES (?,?,?,?)", (o["id"], o["type"], o["name"], o["note"]))
            for n, l, d, src in o["names"]:
                if n:
                    db.execute("INSERT OR IGNORE INTO organisation_name VALUES (?,?,?,?,?)", (o["id"], n, l, d, src))
            if o["q"]:
                db.execute("INSERT OR IGNORE INTO external_id VALUES ('organisation',?,?,?)", (o["id"], "wikidata", o["q"]))
            for auth, v in o["ids"]:
                if auth.startswith("commons_"):
                    v = urllib.parse.unquote(v.rsplit("/", 1)[-1])
                db.execute("INSERT OR IGNORE INTO external_id VALUES ('organisation',?,?,?)", (o["id"], auth, v))
        self.conn.write(db, "connection", self.places, self.warnings)
        self.affil.write(db, "affiliation", self.places, self.warnings)
        self.orglinks.write(db, "organisation_link", self.places, self.warnings)
        for (fid, sid, loc), (quote, stance) in self.fact_sources.items():
            db.execute("INSERT OR REPLACE INTO fact_source VALUES (?,?,?,?,?)", (fid, sid, loc, quote, stance))


# =====================================================================  report
def pct(n, d):
    n = n or 0
    return f"{100 * n / d:.0f}%" if d else "–"


def report(db, h: Harvest, b: Builder, cur: curation.Curation, started) -> str:
    q = lambda s, *a: db.execute(s, a).fetchall()
    gen = q("SELECT key, label, genre_id, home, artists_found, artists_kept FROM pilot_genre ORDER BY key")
    tot = dict(q("SELECT genre_key, COUNT(*) FROM pilot_genre_artist GROUP BY 1"))

    def best(roles, source_kind=None):
        rows = q(f"""
            SELECT g.genre_key, f.subject_id, MIN(CASE p.precision WHEN 'site' THEN 0 WHEN 'neighbourhood' THEN 1
                   WHEN 'locality' THEN 2 WHEN 'region' THEN 3 WHEN 'country' THEN 4 ELSE 5 END)
              FROM fact f JOIN place p ON p.id = f.place_id
              JOIN pilot_genre_artist g ON g.artist_id = f.subject_id
             WHERE f.subject_kind = 'artist' AND f.status != 'rejected'
               AND f.role IN ({','.join('?' * len(roles))})
               {"AND EXISTS (SELECT 1 FROM fact_source fs JOIN source s ON s.id = fs.source_id WHERE fs.fact_id = f.id AND s.kind = ?)" if source_kind else ""}
             GROUP BY 1, 2""", *roles, *([source_kind] if source_kind else []))
        out = defaultdict(Counter)
        for g, _, r in rows:
            out[g][PRECISIONS[r]] += 1
        return out

    def per_genre(sql):
        return dict(q(sql))

    def dist(c, n):
        return pct(sum(c.values()), n), pct(c["site"] + c["neighbourhood"], n), \
            " / ".join(str(c[k]) for k in PRECISIONS)

    born, lived, active = best(["born", "formed"], "wikidata"), best(["lived"]), best(["active"])
    life = per_genre("""SELECT g.genre_key, SUM(l.start_edtf IS NOT NULL) FROM pilot_genre_artist g
                        JOIN artist_life l ON l.artist_id = g.artist_id GROUP BY 1""")
    day = per_genre("""SELECT g.genre_key, SUM(length(l.start_edtf) = 10) FROM pilot_genre_artist g
                       JOIN artist_life l ON l.artist_id = g.artist_id GROUP BY 1""")

    def has(table):
        return per_genre(f"""SELECT g.genre_key, COUNT(DISTINCT g.artist_id) FROM pilot_genre_artist g
                             JOIN {table} t ON t.artist_id = g.artist_id GROUP BY 1""")

    def ext(auth):
        return per_genre(f"""SELECT g.genre_key, COUNT(DISTINCT g.artist_id) FROM pilot_genre_artist g
                             JOIN external_id e ON e.entity_kind='artist' AND e.entity_id=g.artist_id
                             WHERE e.authority='{auth}' GROUP BY 1""")
    composed = per_genre("""SELECT g.genre_key, SUM(c.wd_works_composed > 0) FROM pilot_genre_artist g
                            JOIN pilot_counts c ON c.artist_id = g.artist_id GROUP BY 1""")
    loc_of = lambda kind: per_genre(f"""SELECT g.genre_key, COUNT(DISTINCT cr.artist_id) FROM pilot_genre_artist g
        JOIN credit cr ON cr.artist_id = g.artist_id AND cr.subject_kind = '{kind}'
        JOIN fact f ON f.subject_kind = '{kind}' AND f.subject_id = cr.subject_id GROUP BY 1""")
    composed_loc, recorded_loc = loc_of("work"), loc_of("recording")
    names = per_genre("""SELECT genre_key, ROUND(AVG(n), 1) FROM (SELECT g.genre_key,
                           (SELECT COUNT(DISTINCT name) FROM artist_name n WHERE n.artist_id = g.artist_id) n
                         FROM pilot_genre_artist g) GROUP BY 1""")

    L = ["# Melomundi coverage report\n",
         f"Generated {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')} in {(time.time() - started):.0f} s. "
         f"Harvest: Wikidata; MusicBrainz {h.mb_status if 'ok' in h.mb_status else 'not used'}. "
         f"Curation: {cur.files} files.\n",
         "Precision buckets: site / neighbourhood / locality / region / country / unknown. "
         "\"Sub-city\" = site or neighbourhood. Each artist is counted once, at the most precise "
         "non-rejected place any claim gives.\n"]

    # curation and data quality
    st = Counter(r[0] for r in q("SELECT status FROM fact"))
    org = Counter(r[0] for r in q("SELECT origin FROM fact"))
    dated_parents = q("SELECT COUNT(*) FROM place_parent WHERE date_edtf IS NOT NULL")[0][0]
    multi_parent = q("""SELECT COUNT(*) FROM (SELECT place_id FROM place_parent WHERE relation='admin'
                        GROUP BY place_id HAVING COUNT(*) > 1)""")[0][0]
    multi_src = q("SELECT COUNT(*) FROM (SELECT fact_id FROM fact_source GROUP BY 1 HAVING COUNT(*) > 1)")[0][0]
    L += ["## Claims\n", "| | count |", "|---|---:|",
          f"| facts | {sum(st.values())} |", f"| accepted | {st['accepted']} |",
          f"| disputed (conflicting claims) | {st['disputed']} |", f"| rejected by curation | {st['rejected']} |",
          f"| from curation (alone or confirming the harvest) | {org['curated'] + org['both']} |",
          f"| with more than one source | {multi_src} |",
          f"| dated place-hierarchy links | {dated_parents} |",
          f"| places with more than one administrative parent over time | {multi_parent} |", ""]

    L += ["## Genres\n", "| genre | Wikidata item | home | artists found | kept |", "|---|---|---|---:|---:|"]
    for key, label, gid, home, found, kept in gen:
        L.append(f"| {key} | {label} ({gid}) | {home} | {found} | {kept} |")
    L += ["\n## Birth / formation place (Wikidata)\n",
          "| genre | n | any place | sub-city | site/nbhd/loc/reg/ctry/unk | start date | exact day |",
          "|---|---:|---:|---:|---|---:|---:|"]
    for key, *_ in gen:
        n = tot.get(key, 0)
        a, f, d = dist(born[key], n)
        L.append(f"| {key} | {n} | {a} | {f} | {d} | {pct(life.get(key), n)} | {pct(day.get(key), n)} |")
    L += ["\n## Residence, activity, works\n",
          "| genre | n | lived | lived sub-city | active | composer of ≥1 WD work | with composition place | with recording place |",
          "|---|---:|---:|---:|---:|---:|---:|---:|"]
    for key, *_ in gen:
        n = tot.get(key, 0)
        a, f, _ = dist(lived[key], n)
        a2, _, _ = dist(active[key], n)
        L.append(f"| {key} | {n} | {a} | {f} | {a2} | {composed.get(key, 0)} | {composed_loc.get(key, 0)} | "
                 f"{recorded_loc.get(key, 0)} |")
    E = {k: ext(k) for k in ("commons_image", "musicbrainz", "discogs", "spotify", "apple_music", "youtube")}
    instr, langs = has("artist_instrument"), has("artist_language")
    L += ["\n## Other fields\n",
          "| genre | n | instruments | languages | photo | MusicBrainz | Discogs | Spotify | Apple Music | YouTube | avg names |",
          "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for key, *_ in gen:
        n = tot.get(key, 0)
        L.append(f"| {key} | {n} | {pct(instr.get(key), n)} | {pct(langs.get(key), n)} | "
                 + " | ".join(pct(E[k].get(key), n) for k in E) + f" | {names.get(key, '–')} |")
    pc = Counter(r[0] for r in q("SELECT precision FROM place"))
    nc = Counter(r[0] for r in q("SELECT precision FROM place WHERE lat IS NULL"))
    L += ["\n## Places\n", "| precision | places | without own coordinates |", "|---|---:|---:|"]
    L += [f"| {k} | {pc[k]} | {nc[k]} |" for k in PRECISIONS]

    disputed = q("""SELECT a.display_name, f.role, COALESCE(p.name, ''), COALESCE(f.date_edtf, ''), f.note
                    FROM fact f JOIN artist a ON a.id = f.subject_id LEFT JOIN place p ON p.id = f.place_id
                    WHERE f.status = 'disputed' AND f.subject_kind = 'artist'
                    ORDER BY a.display_name, f.role LIMIT 30""")
    if disputed:
        L += ["\n## Disputed claims (first 30)\n", "| artist | role | place | date | note |", "|---|---|---|---|---|"]
        L += ["| " + " | ".join(str(x or "") for x in r) + " |" for r in disputed]
    rows = q("""SELECT a.display_name, f.role, p.name, p.precision, pp.name, f.origin
                FROM fact f JOIN artist a ON a.id = f.subject_id AND f.subject_kind = 'artist'
                JOIN place p ON p.id = f.place_id
                LEFT JOIN place_current_parent cp ON cp.place_id = p.id LEFT JOIN place pp ON pp.id = cp.parent_id
                WHERE p.precision IN ('site','neighbourhood') AND f.status != 'rejected'
                ORDER BY f.id LIMIT 30""")
    L += ["\n## Sample of sub-city facts\n", "| artist | role | place | precision | within | origin |",
          "|---|---|---|---|---|---|"]
    L += ["| " + " | ".join(str(x or "") for x in r) + " |" for r in rows]
    ct = q("""SELECT type, SUM(status='accepted'), SUM(status='disputed'), SUM(status='rejected'),
                     SUM(origin != 'harvest'), SUM(date_edtf IS NOT NULL), SUM(place_id IS NOT NULL)
              FROM connection GROUP BY type ORDER BY 2 DESC""")
    if ct:
        drawable = q("""SELECT COUNT(*) FROM connection_map WHERE place_lat IS NOT NULL
                        OR (from_lat IS NOT NULL AND to_lat IS NOT NULL)""")[0][0]
        linked = per_genre("""SELECT g.genre_key, COUNT(DISTINCT g.artist_id) FROM pilot_genre_artist g
                              JOIN connection c ON (c.from_id = g.artist_id OR c.to_id = g.artist_id)
                              AND c.status != 'rejected' GROUP BY 1""")
        extra = sum(1 for a in b.artists.values() if a.get("connected_only"))
        L += ["\n## Connections between artists\n",
              f"{extra} artists were added because a genre artist is connected to them (one hop out). "
              f"{drawable} connections can be drawn (a place of their own, or both artists have a birthplace).\n",
              "| type | accepted | disputed | rejected | from curation | dated | with a place |",
              "|---|---:|---:|---:|---:|---:|---:|"]
        L += ["| " + " | ".join(str(x or 0) for x in r) + " |" for r in ct]
        L += ["", "| genre | n | with ≥1 connection |", "|---|---:|---:|"]
        L += [f"| {key} | {tot.get(key, 0)} | {pct(linked.get(key), tot.get(key, 0))} |" for key, *_ in gen]
        sample = q("""SELECT from_name, type, to_name, COALESCE(date_edtf, '') FROM connection_map
                      WHERE type = 'taught' ORDER BY id LIMIT 15""")
        if sample:
            L += ["", "Sample (taught):", "", "| from | type | to | date |", "|---|---|---|---|"]
            L += ["| " + " | ".join(r) + " |" for r in sample]
    ot = q("""SELECT o.type, COUNT(*),
                     SUM(EXISTS (SELECT 1 FROM organisation_anchor a WHERE a.organisation_id = o.id)),
                     SUM(EXISTS (SELECT 1 FROM organisation_anchor a WHERE a.organisation_id = o.id
                                 AND a.precision IN ('site','neighbourhood'))),
                     SUM(EXISTS (SELECT 1 FROM fact f WHERE f.subject_kind='organisation' AND f.subject_id=o.id
                                 AND f.role='formed' AND f.date_edtf IS NOT NULL)),
                     (SELECT COUNT(*) FROM affiliation af JOIN organisation o2 ON o2.id = af.organisation_id
                       WHERE o2.type = o.type AND af.status != 'rejected'),
                     (SELECT COUNT(DISTINCT af.artist_id) FROM affiliation af JOIN organisation o2 ON o2.id = af.organisation_id
                       WHERE o2.type = o.type AND af.status != 'rejected')
              FROM organisation o GROUP BY o.type ORDER BY 2 DESC""")
    if ot:
        L += ["\n## Organisations\n",
              "| type | organisations | with a map point | point at site/neighbourhood | founding date | affiliations | artists affiliated |",
              "|---|---:|---:|---:|---:|---:|---:|"]
        L += ["| " + " | ".join(str(x or 0) for x in r) + " |" for r in ot]
        roles = q("SELECT role, COUNT(*) FROM affiliation WHERE status != 'rejected' GROUP BY 1 ORDER BY 2 DESC")
        L += ["", "Affiliation roles: " + ", ".join(f"{r} {n}" for r, n in roles) + "."]
        aff = per_genre("""SELECT g.genre_key, COUNT(DISTINCT g.artist_id) FROM pilot_genre_artist g
                           JOIN affiliation af ON af.artist_id = g.artist_id AND af.status != 'rejected' GROUP BY 1""")
        L += ["", "| genre | n | with ≥1 affiliation |", "|---|---:|---:|"]
        L += [f"| {key} | {tot.get(key, 0)} | {pct(aff.get(key), tot.get(key, 0))} |" for key, *_ in gen]
        for t, title in (("samba_school", "Escolas de samba"), ("gharana", "Gharanas")):
            rows = q("""SELECT o.name, COALESCE(a.place_name, ''), COALESCE(a.precision, ''),
                               COALESCE((SELECT date_edtf FROM fact WHERE subject_kind='organisation' AND subject_id=o.id
                                         AND role='formed' AND date_edtf IS NOT NULL LIMIT 1), ''),
                               (SELECT COUNT(DISTINCT artist_id) FROM affiliation WHERE organisation_id=o.id AND status!='rejected') n
                        FROM organisation o LEFT JOIN organisation_anchor a ON a.organisation_id = o.id
                        WHERE o.type = ? ORDER BY n DESC, o.name LIMIT 20""", t)
            if rows:
                L += ["", f"{title} (top 20 by linked artists):", "",
                      "| name | map point | precision | founded | artists |", "|---|---|---|---|---:|"]
                L += ["| " + " | ".join(str(x) for x in r) + " |" for r in rows]
    rt = q("""SELECT n, COUNT(*) FROM (SELECT artist_id, COUNT(DISTINCT place_id) AS n FROM artist_route
              WHERE seq IS NOT NULL GROUP BY artist_id) GROUP BY CASE WHEN n >= 4 THEN 4 ELSE n END ORDER BY n""")
    if rt:
        und = q("SELECT COUNT(DISTINCT artist_id) FROM artist_route WHERE seq IS NULL")[0][0]
        L += ["\n## Migration routes\n",
              "Artists by number of places in their dated route (birth, dated residences/work/studies, death): "
              + ", ".join(f"{'4+' if n >= 4 else n} places {c}" for n, c in rt)
              + f". {und} artists also have places without a date, which can't be put in order. "
              "Map layer: `routes.geojson`.\n"]
    ap = getattr(b, "article_places", [])
    ac = getattr(b, "article_candidates", {})
    if ap or ac:
        by_role = Counter(x["role"] for x in ap)
        by_type = Counter(c["role"] for cs in ac.values() for c in cs if c["kind"] == "connection")
        L += ["\n## From article text\n",
              f"Places included straight away (marked \"From Wikipedia article text\"): {len(ap)} "
              f"for {len({x['artist'] for x in ap})} artists ("
              + ", ".join(f"{r} {n}" for r, n in by_role.most_common()) + "). List: `article_places.csv`.\n",
              f"People links waiting for review: {sum(by_type.values())} for {len(ac)} artists ("
              + ", ".join(f"{r} {n}" for r, n in by_type.most_common()) + "). See `candidates.md`.\n"]
    ev = q("SELECT kind, COUNT(*), SUM(landmark), SUM(venue_place_id IS NOT NULL) FROM event GROUP BY 1")
    if ev:
        L += ["\n## Concerts, tours, festivals\n",
              ", ".join(f"{k} {n} ({v} with a venue)" for k, n, _, v in ev)
              + f". Of these, {getattr(b, 'setlistfm_count', 0)} concerts come from setlist.fm (date and venue only), "
              "the rest from Wikidata. "
              f"Landmark gigs (own Wikipedia article): {sum(lm or 0 for _, _, lm, _ in ev)}; view `landmark_gigs`.\n"]
    if getattr(b, "song_counts", None):
        L += ["\n## Songs about places\n",
              f"{b.song_counts['kept']} song–place links kept, where a composer or lyricist was born, lived, "
              f"worked, was based or studied in that place, inside it, or in the same town; "
              f"{b.song_counts['no tie']} dropped for lack of such a tie. Sources: Wikidata narrative location (P840), "
              "main subject (P921), named after (P138).\n"]
    gm = q("SELECT match_status, COUNT(*) FROM genre WHERE scheme = 'melomundi' GROUP BY 1 ORDER BY 2 DESC")
    if gm:
        n = sum(c for _, c in gm)
        by_prec = q("""SELECT best, COUNT(*) FROM (SELECT genre_id, MIN(CASE precision WHEN 'site' THEN 1
                         WHEN 'neighbourhood' THEN 2 WHEN 'locality' THEN 3 WHEN 'region' THEN 4 WHEN 'country' THEN 5
                         ELSE 6 END) AS best FROM genre_map WHERE role = 'originated' GROUP BY genre_id) GROUP BY best""")
        names = {1: "site", 2: "neighbourhood", 3: "town/city", 4: "region", 5: "country", 6: "unknown"}
        placed = sum(c for _, c in by_prec)
        L += ["\n## Where genres were born\n",
              f"{n} Melomundi genres; matched to Wikidata: " + ", ".join(f"{s} {c}" for s, c in gm) + ". "
              f"{placed} have a place of origin; finest level: "
              + ", ".join(f"{names[b_]} {c}" for b_, c in sorted(by_prec)) + ". "
              "Curated places go in `curation/genres.toml` ([[<genre>.fact]], role originated or scene). "
              "Map layer: `genres.geojson`.\n"]
    seed = q("SELECT status, COUNT(*) FROM seed_musician GROUP BY 1 ORDER BY 2 DESC")
    if seed:
        n_art = q("SELECT COUNT(DISTINCT artist_id) FROM seed_musician WHERE artist_id IS NOT NULL")[0][0]
        merged = sum(1 for v in b.seed_merges.values() if len(v) > 1)
        L += ["\n## Seed musicians\n",
              f"{sum(n for _, n in seed)} names in `curation/seed_musicians.csv` → {n_art} artists "
              f"({merged} matched by more than one name). Name matching: "
              + ", ".join(f"{s} {n}" for s, n in seed) + ". Names needing a look are in `seed_review.csv`.\n"]
    if b.warnings or h.errors:
        L.append("\n## Warnings and errors\n")
        L += [f"- {w}" for w in (b.warnings + h.errors)[:60]]
    return "\n".join(L) + "\n"


def _toml(s):
    return json.dumps(s, ensure_ascii=False)


def write_llm_candidates(b, out):
    """llm_candidates.jsonl: every sentence the language models should read (pipeline/llm_read.py
    reads the ones it hasn't read yet)."""
    cands = getattr(b, "llm_candidates", {})
    with open(os.path.join(out, "llm_candidates.jsonl"), "w", encoding="utf-8") as fh:
        for c in sorted(cands.values(), key=lambda c: c["id"]):
            fh.write(json.dumps(c, ensure_ascii=False) + "\n")
    have = sum(1 for cid in cands if cid in b.readings)
    log(f"Sentences for the language models: {len(cands)} ({have} read, {len(cands) - have} not yet); "
        "readings used: " + ", ".join(f"{k} {v}" for k, v in b.readings_used.items()))


def write_review_links(b, out):
    """review_links.json: the suggested links between artists, for the link review page. An id is
    a hash of from|type|to, so a decision stays attached to its link across builds."""
    rows = []
    order = {"student_of": 0, "teacher_of": 0, "influenced_by": 1, "member_of": 2, "played_with": 3, "collaborated": 4}
    for aid, items in b.article_candidates.items():
        for c in items:
            if c["kind"] != "connection":
                continue
            key = f"{aid}|{c['role']}|{c['target']}"
            a, o = b.artists[aid], b.artists[c["target"]]
            # each name also as written in the sentence's language, so it can be matched to the quote
            native = lambda x: next((n[0] for n in x["names"] if n[1] == c["lang"] and n[0] != x["name"]), None)
            rows.append({"fromNative": native(a), "toNative": native(o),"id": hashlib.sha1(key.encode()).hexdigest()[:16], "key": key, "from": aid,
                         "fromName": a["name"], "type": c["role"], "to": c["target"], "toName": o["name"],
                         "toKind": o["kind"], "date": c["date"], "quote": c["quote"], "url": c["url"],
                         "lang": c["lang"], "via": b.artists[c["via"]]["name"] if c.get("via") else None})
    # places taken from article text: already in the database, listed for spot-checking; a place
    # confirmed or rejected in curation is not listed again
    curated = {(f["sid"], f["role"], f["place"]) for fs in b.facts_by_subject.values() for f in fs
               if f.get("place") and f.get("origin") in ("curated", "both")} if hasattr(b, "facts_by_subject") else set()
    rejected = {(f["sid"], f["role"], f["place"]) for fs in b.facts_by_subject.values() for f in fs
                if f.get("place") and f.get("status") == "rejected"} if hasattr(b, "facts_by_subject") else set()
    for x in getattr(b, "article_places", []):
        k3 = (x["artist"], x["role"], x["place"])
        if k3 in curated or k3 in rejected:
            continue
        key = f"{x['artist']}|{x['role']}|{x['place']}"
        pl = b.places.get(x["place"]) or {}
        rows.append({"id": hashlib.sha1(key.encode()).hexdigest()[:16], "key": key, "from": x["artist"],
                     "fromName": b.artists[x["artist"]]["name"], "fromNative": None, "type": x["role"],
                     "to": x["place"], "toName": pl.get("name") or x["place"], "toNative": None, "toKind": "place",
                     "toLat": pl.get("lat"), "toLon": pl.get("lon"),
                     "toParent": next((par for (c_, par, rel) in b.parents if c_ == x["place"] and rel == "admin"), None),
                     "place": x["place"], "near": x.get("near"), "doubt": x.get("doubt"), "address": x.get("address"),
                     "date": x["date"],
                     "quote": x["quote"], "url": x["url"],
                     "lang": x["lang"], "via": None})
    # every Melomundi genre with where it originated (or nothing yet), for review: one card per genre
    fsrc = defaultdict(list)
    for (fid, sid, loc), (q, _stance) in sorted(b.fact_sources.items()):
        fsrc[fid].append((sid, loc, q))

    def _review_source(sid, loc, quote):
        if sid.startswith("wp:"):
            _, lang, rev = sid.split(":", 2)
            return {"kind": "wikipedia", "lang": lang, "where": (loc or "").split(" ")[-1],
                    "url": f"https://{lang}.wikipedia.org/w/index.php?oldid={rev}", "quote": quote or ""}
        if sid.startswith("wd:"):
            return {"kind": "wikidata", "where": {"P740": "location of formation", "P495": "country of origin",
                                                  "P19": "place of birth", "P20": "place of death"}.get(loc, loc),
                    "url": "https://www.wikidata.org/wiki/" + sid[3:]}
        return {"kind": "curated", "where": loc or ""}
    for key, g in sorted(b.cur.genres.items()):
        gid = "mm:" + key
        e = (getattr(b, "_mm_genres", {}) or {}).get(key) or {}
        facts = [f for f in b.facts_by_subject.get(("genre", gid, "originated"), []) if f.get("status") != "rejected"]
        places = [{"place": f["place"], "name": (b.places.get(f["place"]) or {}).get("name") or f["place"],
                   "precision": (b.places.get(f["place"]) or {}).get("precision"), "date": f.get("date"),
                   "curated": f.get("origin") in ("curated", "both"),
                   "sources": [_review_source(sid, loc, q) for (sid, loc, q) in fsrc.get(f["id"], [])]}
                  for f in facts if f.get("place")]
        items = [{"qid": q, "label": ((getattr(b, "_genre_info", {}) or {}).get(q) or {}).get("label") or q}
                 for q in e.get("qids", [])]
        sig = "|".join(sorted(f"{p['place']}@{p['date'] or ''}" for p in places))
        key_ = f"{gid}|originated|{sig}"
        rows.append({"id": hashlib.sha1(key_.encode()).hexdigest()[:16], "key": key_, "from": gid,
                     "fromName": g["name"], "fromNative": None, "type": "genre_origin", "to": None,
                     "toName": ", ".join(p["name"] for p in places) or "(no place of origin yet)", "toNative": None,
                     "toKind": "genre", "region": g.get("region"), "origin": g.get("origin"), "items": items,
                     "match": e.get("status"), "places": places, "date": None, "quote": "", "url": None,
                     "lang": "en", "via": None})
    # conflicting claims: one card per subject and role, with every live claim to choose from
    n_disp = 0
    for (kind, sid, role), facts in sorted(b.facts_by_subject.items()):
        live = [f for f in facts if f["status"] != "rejected"]
        if kind == "genre" or not any(f["status"] == "disputed" for f in live):
            continue
        if any(o.get("role") == role for o in (b.cur.artists.get(sid) or {}).get("open", [])):
            continue                  # an open question: the sources genuinely disagree
        subj = b.artists.get(sid) or b.orgs.get(sid) or {}
        opts = []
        # only the claims in conflict are choices; one that agrees with every side (Rio de Janeiro, when
        # Tijuca and Ipanema disagree) is shown as context
        also = [(b.places.get(f["place"]) or {}).get("name") or f["place"] for f in live
                if f["status"] != "disputed" and f["place"]]
        for f in [f for f in live if f["status"] == "disputed"]:
            pl = b.places.get(f["place"]) or {}
            par = [b.places.get(k[1], {}).get("name") for k in b._parent_index.get(f["place"], ())][:1] if f["place"] else []
            opts.append({"fact": f["id"], "place": f["place"], "name": pl.get("name") or f["place"] or "(no place)",
                         "precision": pl.get("precision"), "within": par[0] if par else None, "date": f.get("date"),
                         "lat": pl.get("lat"), "lon": pl.get("lon"), "disputed": f["status"] == "disputed",
                         "curated": f.get("origin") in ("curated", "both"),
                         "sources": [_review_source(s_, loc, q) for (s_, loc, q) in fsrc.get(f["id"], [])]})
        if len(opts) < 2:
            continue                  # in conflict only with a curated claim, which wins anyway
        sig = "|".join(sorted(f"{o['place']}@{o['date'] or ''}" for o in opts))
        key_ = f"{sid}|{role}|{sig}"
        rows.append({"id": hashlib.sha1(key_.encode()).hexdigest()[:16], "key": key_, "from": sid,
                     "fromName": subj.get("name") or sid, "fromNative": None, "type": "dispute", "role": role,
                     "to": None, "toName": " / ".join(o["name"] for o in opts), "toNative": None, "toKind": "place",
                     "places": opts, "also": also, "date": None, "quote": "", "url": None, "lang": "en", "via": None})
        n_disp += 1
    log(f"Casa do Choro cards matched to artists: {getattr(b, 'cc_matched', 0)}; unmatched: {len(getattr(b, 'cc_unmatched', []))}")
    if getattr(b, "cc_unmatched", None):
        with open(os.path.join(out, "casadochoro_unmatched.csv"), "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(["card", "name", "full_name", "natural", "born", "died", "roles", "candidates", "url"])
            for c in b.cc_unmatched:
                w.writerow([c["id"], c["name"], c.get("full_name"), c.get("natural"), c.get("born"), c.get("died"),
                            "; ".join(c.get("roles") or []), c.get("candidates"), c.get("url")])
    log(f"Birth/death places from Wikipedia infoboxes: {getattr(b, 'infobox_claims', 0)}; conflicts settled by "
        f"the artist's own Wikipedia article: {getattr(b, 'settled', 0)}")
    log(f"Conflicting claims for review: {n_disp} cards; claims at things that are not places dropped: {getattr(b, 'not_place_dropped', 0)}")
    rows.sort(key=lambda r: (order.get(r["type"], 9), r["fromName"], r["toName"]))
    log(f"Places located by article text (X in Y): {len(getattr(b, 'text_parents', []))}")
    with open(os.path.join(out, "review_links.json"), "w", encoding="utf-8") as fh:
        json.dump(rows, fh, ensure_ascii=False, indent=0)


def write_candidates(b, out):
    """Suggestions that need a human decision: one curation-ready TOML file per artist under
    candidates/artists/, gharana origins, and a summary in candidates.md."""
    cdir = os.path.join(out, "candidates", "artists")
    os.makedirs(cdir, exist_ok=True)
    counts = Counter()
    examples = []
    for aid, items in sorted(b.article_candidates.items()):
        a = b.artists[aid]
        L = [f"# Candidates for {a['name']} ({aid}), from Wikipedia articles.",
             "# Review each block against its quote; delete the wrong ones. Then move this file to",
             "# curation/artists/ (or copy the blocks into an existing file there) and push.", "",
             f"artist = {_toml(aid)}", ""]
        for c in items:
            counts[(c["kind"], c["role"])] += 1
            if c["kind"] == "fact":
                p = b.places[c["target"]]
                L += ["[[fact]]", f"role = {_toml(c['role'])}",
                      f"place = {_toml(c['target'])}   # {p['name']} ({p['precision']})"]
                label = f"{c['role']} · {p['name']} ({p['precision']})"
            else:
                o = b.artists[c["target"]]
                L += ["[[connection]]", f"type = {_toml(c['role'])}",
                      f"artist = {_toml(c['target'])}   # {o['name']}"]
                label = f"{c['role']} · {o['name']}"
            if c["date"]:
                L.append(f"date = {_toml(c['date'])}")
            L += [f"sources = [{{ url = {_toml(c['url'])}, quote = {_toml(c['quote'])} }}]", ""]
            if len(examples) < 80:
                examples.append(f"- **{a['name']}** — {label}{' · ' + c['date'] if c['date'] else ''} — “{c['quote'][:160]}” ({c['lang']})")
        with open(os.path.join(cdir, f"{slug(a['name'])}--{aid[3:]}.toml"), "w", encoding="utf-8") as fh:
            fh.write("\n".join(L))
    L = ["# Candidates for review\n",
         "Nothing here is in the database. Each suggestion is ready to paste into `curation/` and shows "
         "the source sentence; accept what is right, ignore the rest.\n",
         "## From artists' Wikipedia articles\n",
         f"{len(b.article_candidates)} artists have suggestions, one file each in `candidates/artists/`: "
         "move a reviewed file into `curation/artists/` (or copy its blocks into an existing file there).\n",
         "| suggestion | count |", "|---|---:|"]
    L += [f"| {k} {r} | {n} |" for (k, r), n in sorted(counts.items(), key=lambda x: -x[1])]
    L += ["", "First examples:", ""] + examples + [""]
    L += ["## Gharana origins\n", "Paste a block into the file named above it (create the file if needed), then push.\n"]
    for c in b.candidates:
        L += [f"### {c['name']} — {c['role']} at {c['place_name']}\n",
              f"Why: {c['why']}." + (f" Article: “{c['quote']}”" if c.get("quote") else
                                    " No sentence in the article's introduction names the town outside the gharana's name — check before accepting."),
              "", f"`{c['file']}`", "", "```toml",
              f'organisation = "{c["organisation"]}"', "",
              "[[fact]]", f'role = "{c["role"]}"', f'place = "{c["place"]}"   # {c["place_name"]}',
              "sources = [{ url = " + _toml(c["url"]) + (", quote = " + _toml(c["quote"]) if c.get("quote") else "") + " }]",
              "```", ""]
    with open(os.path.join(out, "candidates.md"), "w", encoding="utf-8") as fh:
        fh.write("\n".join(L) + "\n")


def write_seed_outputs(db, b, out):
    """seed_review.csv: seed names whose match needs a look, or that matched the same item as another name."""
    rows = db.execute("SELECT name, genres, status, artist_id, label, description, sitelinks, alternatives "
                      "FROM seed_musician ORDER BY status, name").fetchall()
    if not rows:
        return
    merged = {aid: names for aid, names in b.seed_merges.items() if len(names) > 1}
    with open(os.path.join(out, "seed_review.csv"), "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["name", "genres", "status", "wikidata", "matched label", "matched description",
                    "sitelinks", "other candidates", "merged with"])
        for name, genres, status, aid, label, desc, sl, alts in rows:
            others = [n for n in merged.get(aid, []) if n != name]
            if status in ("ok", "confirmed") and not others:
                continue
            w.writerow([name, genres, status, (aid or "")[3:], label, desc, sl, alts, "; ".join(others)])


def write_article_places(b, out):
    """Every place taken from article text, with its sentence, for spot-checking."""
    with open(os.path.join(out, "article_places.csv"), "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["artist", "artist_id", "role", "place", "place_id", "date", "language", "quote", "source"])
        for x in sorted(getattr(b, "article_places", []), key=lambda x: (x["artist"], x["role"], x["place"])):
            w.writerow([b.artists[x["artist"]]["name"], x["artist"], x["role"],
                        (b.places.get(x["place"]) or {}).get("name"), x["place"], x["date"], x["lang"],
                        x["quote"], x["url"]])


LOOKUP_FINE = {"site", "neighbourhood", "locality"}


def write_lookups(db, out, cur=None):
    """Open questions about the artists in the database (seed list and genre members), for a web lookup:
    one row per artist, listing what is missing or unsettled. died is asked only when something about a
    death is already known (a date or a place), since a missing death may mean the person is alive."""
    core = {r[0] for r in db.execute("SELECT artist_id FROM seed_musician WHERE artist_id IS NOT NULL "
                                      "UNION SELECT artist_id FROM pilot_genre_artist")}
    artists = {r[0]: r[1:] for r in db.execute("SELECT id, kind, display_name FROM artist")}
    prec = {r[0]: r[1:] for r in db.execute("SELECT id, precision, name FROM place")}
    genres = defaultdict(set)
    for g, a in db.execute("SELECT genre_key, artist_id FROM pilot_genre_artist"):
        genres[a].add(g)
    facts = defaultdict(list)
    settled = set()           # a decision already made: a curated claim, or 'sources genuinely disagree'
    for sid, role, pid, d, st, orig in db.execute(
            "SELECT subject_id, role, place_id, date_edtf, status, origin FROM fact WHERE subject_kind='artist' "
            "AND role IN ('born','died','formed') AND status != 'rejected'"):
        facts[(sid, role)].append((pid, d, st))
        if orig in ("curated", "both") and st == "accepted":
            settled.add((sid, role))
    for aid, a in (cur.artists.items() if cur else ()):
        for o in a.get("open", []):
            settled.add((aid, o.get("role")))
    searched = {x["artist"] for x in (cur.web_lookups if cur else [])}   # asked once; answers or not
    rows, counts = [], Counter()
    for a in sorted(core):
        if a not in artists or a in searched:
            continue
        kind, name = artists[a]
        asks, known = [], []
        for role in (("born", "died") if kind == "person" else ("formed",)):
            fs = facts.get((a, role), [])
            places = sorted({prec[p][1] for p, _, _ in fs if p in prec})
            dates = sorted({d for _, d, _ in fs if d})
            if places or dates:
                known.append(f"{role}: " + "; ".join(places + dates))
            if (a, role) in settled:
                ask = None
            elif any(st == "disputed" for _, _, st in fs):
                ask = f"{role} conflict"
            elif role == "died" and not fs:
                continue
            elif not places:
                ask = f"{role} place"
            elif not any(prec[p][0] in LOOKUP_FINE for p, _, _ in fs if p in prec):
                ask = f"{role} place (more precise)"
            else:
                ask = None
            if ask:
                asks.append(ask)
            if role != "died" and not dates and not ask == f"{role} conflict":
                asks.append(f"{role} date")
        for x in asks:
            counts[x] += 1
        if asks:
            rows.append([a, name, kind, "; ".join(sorted(genres.get(a, ()))), "; ".join(asks), " | ".join(known)])
    # findable first: a Wikipedia article read for the artist, then how many catalogues know them
    wiki = {r[0] for r in db.execute("SELECT DISTINCT f.subject_id FROM fact f JOIN fact_source s ON s.fact_id = f.id "
                                     "JOIN source so ON so.id = s.source_id WHERE so.kind = 'wikipedia'")}
    ids = dict(db.execute("SELECT entity_id, COUNT(DISTINCT authority) FROM external_id "
                          "WHERE entity_kind = 'artist' GROUP BY entity_id"))
    rows = [[("wikipedia" if r[0] in wiki else "") , ids.get(r[0], 0)] + r for r in rows]
    rows.sort(key=lambda r: (r[0] != "wikipedia", -r[1], r[3]))
    with open(os.path.join(out, "lookups.csv"), "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["article", "catalogues", "artist_id", "name", "kind", "genres", "ask", "known"])
        w.writerows(rows)
    log(f"Open questions for web lookup: {len(rows)} artists, {sum(counts.values())} questions ("
        + ", ".join(f"{k} {n}" for k, n in sorted(counts.items())) + ")")


def write_extras(db, out):
    with open(os.path.join(out, "place_classes.csv"), "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["precision", "precision_origin", "class_used", "places"])
        for r in db.execute("SELECT precision, precision_origin, place_class, COUNT(*) FROM place GROUP BY 1,2,3 ORDER BY 1, 4 DESC"):
            w.writerow(r)
    feats = []
    for r in db.execute("""
        SELECT fm.id, fm.subject_kind, fm.subject_id, fm.role, fm.place_id, fm.place_name, fm.precision,
               fm.lat, fm.lon, fm.radius_m, fm.coord_from_ancestor, fm.date_edtf, fm.date_earliest,
               fm.date_latest, fm.status,
               CASE fm.subject_kind WHEN 'artist' THEN (SELECT display_name FROM artist WHERE id = fm.subject_id)
                    WHEN 'work' THEN (SELECT title FROM work WHERE id = fm.subject_id)
                    ELSE (SELECT title FROM recording WHERE id = fm.subject_id) END
        FROM fact_map fm WHERE fm.lat IS NOT NULL
         AND NOT (fm.role = 'performed' AND fm.place_id LIKE 'sfm:%')   -- setlist.fm concerts: too many for this file
        ORDER BY fm.id"""):
        (fid, kind, sid, role, pid, place, prec, lat, lon, rad, borrowed, d, lo, hi, status, name) = r
        feats.append({"type": "Feature", "geometry": {"type": "Point", "coordinates": [lon, lat]},
                      "properties": {"fact": fid, "subject": name, "subject_id": sid, "kind": kind, "role": role,
                                     "place": place, "place_id": pid, "precision": prec, "radius_m": rad,
                                     "point_from_parent": bool(borrowed), "date": d, "earliest": lo,
                                     "latest": hi, "status": status}})
    lines = []
    for r in db.execute("""SELECT id, type, from_id, from_name, to_id, to_name, date_edtf, date_earliest,
                                  date_latest, status, place_name, place_lat, place_lon,
                                  from_lat, from_lon, to_lat, to_lon FROM connection_map ORDER BY id"""):
        (cid, t, fid, fn, tid, tn, d, lo, hi, st, pn, plat, plon, flat, flon, tlat, tlon) = r
        if plat is not None:
            geom = {"type": "Point", "coordinates": [plon, plat]}
        elif flat is not None and tlat is not None:
            geom = {"type": "LineString", "coordinates": [[flon, flat], [tlon, tlat]]}
        else:
            continue
        lines.append({"type": "Feature", "geometry": geom,
                      "properties": {"connection": cid, "type": t, "from": fn, "from_id": fid, "to": tn,
                                     "to_id": tid, "place": pn, "date": d, "earliest": lo, "latest": hi,
                                     "status": st}})
    with open(os.path.join(out, "connections.geojson"), "w", encoding="utf-8") as fh:
        json.dump({"type": "FeatureCollection", "features": lines}, fh, ensure_ascii=False)
    orgs = []
    for r in db.execute("""SELECT o.id, o.type, o.name, a.role, a.place_name, a.precision, a.lat, a.lon
                           FROM organisation o JOIN organisation_anchor a ON a.organisation_id = o.id ORDER BY o.id"""):
        oid, t, name, role, pn, prec, lat, lon = r
        orgs.append({"type": "Feature", "geometry": {"type": "Point", "coordinates": [lon, lat]},
                     "properties": {"organisation": oid, "name": name, "org_type": t, "point_is": role,
                                    "place": pn, "precision": prec}})
    for r in db.execute("""SELECT id, role, artist_id, artist_name, organisation_id, organisation_name,
                                  organisation_type, date_edtf, status, place_lat, place_lon,
                                  artist_lat, artist_lon, org_lat, org_lon FROM affiliation_map ORDER BY id"""):
        (aid_, role, a, an, o, on, ot_, d, st, plat, plon, alat, alon, olat, olon) = r
        if plat is not None:
            geom = {"type": "Point", "coordinates": [plon, plat]}
        elif alat is not None and olat is not None:
            geom = {"type": "LineString", "coordinates": [[alon, alat], [olon, olat]]}
        else:
            continue
        orgs.append({"type": "Feature", "geometry": geom,
                     "properties": {"affiliation": aid_, "role": role, "artist": an, "artist_id": a,
                                    "organisation": on, "organisation_id": o, "org_type": ot_,
                                    "date": d, "status": st}})
    with open(os.path.join(out, "organisations.geojson"), "w", encoding="utf-8") as fh:
        json.dump({"type": "FeatureCollection", "features": orgs}, fh, ensure_ascii=False)
    genres = []
    for r in db.execute("""SELECT genre_id, genre, role, place_id, place_name, precision, lat, lon, radius_m,
                                  date_edtf, status, origin FROM genre_map WHERE lat IS NOT NULL
                           ORDER BY genre_id, role, place_id"""):
        genres.append({"type": "Feature", "geometry": {"type": "Point", "coordinates": [r[7], r[6]]},
                       "properties": {"genre_id": r[0], "genre": r[1], "role": r[2], "place_id": r[3],
                                      "place": r[4], "precision": r[5], "radius_m": r[8], "date": r[9],
                                      "status": r[10], "origin": r[11]}})
    routes, stops = [], defaultdict(list)
    for r in db.execute("""SELECT r.artist_id, a.display_name, r.role, r.place_id, r.place_name, r.lat, r.lon,
                                  r.date_edtf, r.seq, r.status, r.origin
                           FROM artist_route r JOIN artist a ON a.id = r.artist_id
                           ORDER BY r.artist_id, r.seq IS NULL, r.seq, r.place_id"""):
        stops[(r[0], r[1])].append(r[2:])
    for (aid, name), ss in sorted(stops.items()):
        ordered = [s for s in ss if s[6] is not None]
        path = []
        for s in ordered:                         # consecutive stops in the same place are one point
            if not path or path[-1][1] != s[1]:
                path.append(s)
        if len({s[1] for s in path}) < 2:
            continue
        routes.append({"type": "Feature",
                       "geometry": {"type": "LineString", "coordinates": [[s[4], s[3]] for s in path]},
                       "properties": {"artist_id": aid, "artist": name,
                                      "stops": [{"role": s[0], "place_id": s[1], "place": s[2], "date": s[5],
                                                 "status": s[7], "origin": s[8]} for s in path],
                                      "undated": [{"role": s[0], "place_id": s[1], "place": s[2]}
                                                  for s in ss if s[6] is None]}})
    with open(os.path.join(out, "routes.geojson"), "w", encoding="utf-8") as fh:
        json.dump({"type": "FeatureCollection", "features": routes}, fh, ensure_ascii=False)
    with open(os.path.join(out, "genres.geojson"), "w", encoding="utf-8") as fh:
        json.dump({"type": "FeatureCollection", "features": genres}, fh, ensure_ascii=False, indent=1)
    with open(os.path.join(out, "located_facts.geojson"), "w", encoding="utf-8") as fh:
        json.dump({"type": "FeatureCollection", "features": feats}, fh, ensure_ascii=False)


# =====================================================================  build record
TRACKED = ("artist", "organisation", "place", "fact", "connection", "affiliation", "organisation_link")


def _describe(db, table, row_id):
    """One readable line for a row of a tracked table."""
    q = lambda s, *a: db.execute(s, a).fetchone()
    if table == "fact":
        r = q("""SELECT f.subject_kind, f.subject_id, f.role, COALESCE(p.name, ''), COALESCE(f.date_edtf, ''), f.status
                 FROM fact f LEFT JOIN place p ON p.id = f.place_id WHERE f.id = ?""", row_id)
        if not r:
            return row_id
        name = q(f"SELECT {'display_name' if r[0] == 'artist' else 'name' if r[0] in ('organisation', 'genre') else 'title'} "
                 f"FROM {r[0]} WHERE id = ?", r[1])
        return f"{name[0] if name else r[1]} · {r[2]} · {r[3] or '—'} · {r[4] or '—'} ({r[5]})"
    if table in ("connection", "affiliation", "organisation_link"):
        cols = {"connection": ("type", "from_id", "to_id", "artist", "artist"),
                "affiliation": ("role", "artist_id", "organisation_id", "artist", "organisation"),
                "organisation_link": ("type", "from_id", "to_id", "organisation", "organisation")}[table]
        r = q(f"SELECT {cols[0]}, {cols[1]}, {cols[2]}, COALESCE(date_edtf, ''), status FROM {table} WHERE id = ?", row_id)
        if not r:
            return row_id
        nm = lambda t, i: (q(f"SELECT {'display_name' if t == 'artist' else 'name'} FROM {t} WHERE id = ?", i) or [i])[0]
        return f"{nm(cols[3], r[1])} · {r[0]} · {nm(cols[4], r[2])} · {r[3] or '—'} ({r[4]})"
    col = "display_name" if table == "artist" else "name"
    r = q(f"SELECT {col} FROM {table} WHERE id = ?", row_id)
    return f"{r[0]} ({row_id})" if r else row_id


def compare(prev_path, db):
    """What changed since the previous build: added, removed and status-changed rows."""
    prev = sqlite3.connect(prev_path)
    out = {}
    for t in TRACKED:
        has_status = t in ("fact", "connection", "affiliation", "organisation_link")
        cols = "id, status" if has_status else "id, NULL"
        try:
            old = dict(prev.execute(f"SELECT {cols} FROM {t}"))
        except sqlite3.Error:
            old = {}
        new = dict(db.execute(f"SELECT {cols} FROM {t}"))
        added = sorted(set(new) - set(old))
        removed = sorted(set(old) - set(new))
        restatus = sorted(i for i in set(new) & set(old) if old[i] != new[i])
        out[t] = {"added": [(i, _describe(db, t, i)) for i in added],
                  "removed": [(i, _describe(prev, t, i)) for i in removed],
                  "status": [(i, f"{_describe(db, t, i)} — was {old[i]}") for i in restatus]}
    return out


def changes_markdown(ch, manifest):
    L = ["# Changes since the previous build\n",
         f"Built {manifest['built_at']} from code {manifest['code_commit'][:7] or '?'}, "
         f"harvest snapshot {manifest['harvest_snapshot'] or 'local'}.\n"]
    if ch is None:
        return "\n".join(L + ["No previous build to compare with.\n"])
    L += ["| table | added | removed | status changed |", "|---|---:|---:|---:|"]
    L += [f"| {t} | {len(c['added'])} | {len(c['removed'])} | {len(c['status'])} |" for t, c in ch.items()]
    for t, c in ch.items():
        for kind, title in (("added", "Added"), ("removed", "Removed"), ("status", "Status changed")):
            if c[kind]:
                L += [f"\n### {title}: {t} ({len(c[kind])})\n"]
                L += [f"- {d}" for _, d in c[kind][:40]]
                if len(c[kind]) > 40:
                    L.append(f"- … and {len(c[kind]) - 40} more")
    return "\n".join(L) + "\n"


def write_record(db, out, harvest_dir, cur, started):
    files = harvest_files(harvest_dir)
    manifest = {
        "built_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%MZ"),
        "code_commit": os.environ.get("GITHUB_SHA", ""),
        "harvest_snapshot": os.environ.get("HARVEST_REF", ""),
        "harvest_files": {os.path.basename(f): hashlib.sha256(open(f, "rb").read()).hexdigest()[:16] for f in files},
        "curation_files": cur.files,
        "counts": {t: db.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in TRACKED},
        "seconds": round(time.time() - started),
    }
    prev = os.environ.get("PREVIOUS_DB")
    ch = compare(prev, db) if prev and os.path.exists(prev) else None
    with open(os.path.join(out, "manifest.json"), "w", encoding="utf-8") as fh:
        json.dump(manifest, fh, indent=2)
    with open(os.path.join(out, "changes.md"), "w", encoding="utf-8") as fh:
        fh.write(changes_markdown(ch, manifest))
    line = (f"{manifest['built_at']}  code {manifest['code_commit'][:7] or 'local'}  "
            f"harvest {manifest['harvest_snapshot'] or 'local'}  "
            + "  ".join(f"{t} {n}" + (f" (+{len(ch[t]['added'])} -{len(ch[t]['removed'])} ~{len(ch[t]['status'])})" if ch else "")
                        for t, n in manifest["counts"].items()))
    prev_log = os.environ.get("PREVIOUS_LOG")
    history = open(prev_log, encoding="utf-8").read() if prev_log and os.path.exists(prev_log) else ""
    with open(os.path.join(out, "builds.log"), "w", encoding="utf-8") as fh:
        fh.write(history + line + "\n")
    return manifest, ch


# =====================================================================  main
# Artists whose whole English article is read for their career (posts, moves, studies, premieres with
# years): the reading is new, so it runs for a checked list first. MELOMUNDI_CAREERS=all reads everyone.
CAREER_ARTISTS = {
    "wd:Q254", "wd:Q255", "wd:Q1339", "wd:Q1268", "wd:Q7315",       # Mozart, Beethoven, Bach, Chopin, Tchaikovsky
    "wd:Q1340", "wd:Q7314", "wd:Q7302", "wd:Q7294", "wd:Q4700",     # Vivaldi, Stravinsky, Handel, Brahms, Debussy
}
CAREER_ALL = os.environ.get("MELOMUNDI_CAREERS") == "all"


def read_documents(h, harvest_dir):
    """Run the article extraction over the stored full texts. Snapshots from before full texts
    were kept carry their sentences already and are left as they are."""
    import docstore
    dirs = [x for x in harvest_dir.split(",") if x][::-1]          # later folders (fresh downloads) first
    store = docstore.DocStore(read_roots=docstore.roots_from(dirs))
    n = missing = 0
    for q, langs in h.articles.items():
        for lang, art in langs.items():
            if "sentences" in art or not art.get("doc"):
                continue
            d = store.get(art["doc"])
            if d is None:
                missing += 1
                art["sentences"] = []
                continue
            art["sentences"] = extract.extract(d["text"], lang)
            if lang == "en" and (CAREER_ALL or "wd:" + q in CAREER_ARTISTS):
                art["careers"] = extract.careers(d["text"], art.get("title") or "", lang)
            art["infobox_places"] = extract.infobox_places(d["text"])
            art["infobox_dates"] = extract.infobox_dates(d["text"])
            n += 1
    log(f"Article text: {n} documents read" + (f", {missing} missing from the document store" if missing else ""))
    if missing:
        h.errors.append(f"{missing} article documents missing from the document store")


def read_genre_documents(h, harvest_dir):
    """Origin statements from the stored articles of the genres' Wikidata items."""
    import docstore
    store = docstore.DocStore(read_roots=docstore.roots_from([x for x in harvest_dir.split(",") if x][::-1]))
    n = st = 0
    for q, langs in (getattr(h, "genre_articles", {}) or {}).items():
        for lang, art in langs.items():
            d = store.get(art["doc"]) if art.get("doc") else None
            art["origins"] = extract.genre_origins(d["text"], lang) if d else []
            n += d is not None
            st += len(art["origins"])
    if n:
        log(f"Genre articles: {n} documents read, {st} origin statements")


def rematch_seed(h, cur):
    """Match the musicians list to Wikidata again from the stored search results, with the
    current rules (seedmatch.choose). A newly chosen item that was never downloaded is reported;
    the next refresh fetches it."""
    import seedmatch
    if not h.seed_evidence and not h.seed_articles:
        return
    entries, _ = seedmatch.choose(cur.seed, h.seed_evidence, h.seed_info, h.seed_articles)
    missing = sorted({e["qid"] for e in entries.values() if e.get("qid") and e["qid"] not in h.artists})
    changed = sum(1 for n, e in entries.items() if (h.seed.get(n) or {}).get("qid") != e.get("qid"))
    h.seed.update(entries)
    log(f"Musicians list matched from stored search results: {len(entries)} names, {changed} differ from the harvest"
        + (f", {len(missing)} chosen items not downloaded yet" if missing else ""))
    if missing:
        h.errors.append(f"{len(missing)} matched items not downloaded yet (next refresh): {' '.join(missing[:20])}")


def rematch_genres(h, cur, harvest_dir):
    """Match the Melomundi genres to Wikidata again from the stored search results, and read where
    and when each began from the stored full items."""
    import docstore
    import entities
    import seedmatch
    if not h.genre_evidence:
        return
    store = docstore.DocStore(read_roots=docstore.roots_from([x for x in harvest_dir.split(",") if x][::-1]))
    entries = seedmatch.choose_genres(cur.genres, h.genre_evidence, h.genre_info)
    missing = set()
    for key, e in entries.items():
        old = (h.mm_genres.get(key) or {}).get("items", {})
        e["items"] = {}
        for q in e["qids"]:
            d = store.get("wd:" + q)
            if d and d.get("data"):
                st = entities.statements(d["data"])
                inc = entities.time_value(d["data"], "P571")
                e["items"][q] = {"places": {p: sorted({x["v"] for x in st.get(p, [])})
                                            for p in hv.Harvest.GENRE_PLACE_PROPS if st.get(p)},
                                 "inception": inc}
            elif q in old:
                e["items"][q] = old[q]
            else:
                e["items"][q] = {"places": {}, "inception": None}
                missing.add(q)
    h.mm_genres.update(entries)
    log(f"Melomundi genres matched from stored search results: {len(entries)}"
        + (f"; {len(missing)} chosen items not downloaded yet" if missing else ""))


# Wikidata classes of settlements, for places the harvest holds no class labels for
SETTLEMENT_CLASSES = {"Q486972", "Q3257686", "Q532", "Q3957", "Q515", "Q1549591", "Q5119", "Q7930989",
                      "Q17343829", "Q15127012", "Q1637706", "Q1093829"}


def classify_from_items(h, harvest_dir):
    """A place with no class labels (fetched for a curated or infobox claim) is a town when its stored
    Wikidata item says it is a settlement."""
    import docstore
    import entities
    store = docstore.DocStore(read_roots=docstore.roots_from([x for x in harvest_dir.split(",") if x][::-1]))
    n = 0
    for q, p in h.places.items():
        if p.get("precision") != "unknown" or p.get("classes"):
            continue
        d = store.get("wd:" + q)
        if not d or not d.get("data"):
            continue
        cls = set(entities.values(entities.compact(d["data"]), "P31"))
        if cls & SETTLEMENT_CLASSES:
            p["precision"], p["class_used"] = "locality", "settlement (from the stored item)"
            n += 1
    log(f"Places classified from their stored items: {n}")


def read_entities(h, harvest_dir):
    """Where a full Wikidata item is stored, read the artist's or organisation's names, statements
    (every item-valued property, not only those the harvest asked for), dates and identifiers
    from it. Items without a stored copy keep what the harvest queries returned."""
    import docstore
    import entities
    from collections import defaultdict
    store = docstore.DocStore(read_roots=docstore.roots_from([x for x in harvest_dir.split(",") if x][::-1]))
    n = 0
    for q, a in h.artists.items():
        d = store.get("wd:" + q)
        if not d or not d.get("data"):
            continue
        e = entities.compact(d["data"])
        a["stmts"] = defaultdict(list, entities.statements(e))
        a["names"] = entities.names(e)
        a["dates"] = entities.dates(e, hv._width)
        for p, name in hv.Harvest.ID_PROPS.items():
            vs = {v for v in entities.values(e, p) if isinstance(v, str)}
            if vs:
                a["ids"][name] = set(a["ids"].get(name, set())) | vs
        n += 1
    m = 0
    for q, o in h.orgs.items():
        d = store.get("wd:" + q)
        if not d or not d.get("data"):
            continue
        e = entities.compact(d["data"])
        o["stmts"] = defaultdict(list, entities.statements(e))
        o["names"] = entities.names(e, extra=False)
        o["dates"] = {k: v for k, v in entities.dates(e, hv._width).items() if k in ("P571", "P576")}
        coords = entities.values(e, "P625")
        if o.get("lat") is None and coords:
            o["lat"], o["lon"] = coords[0]
        m += 1
    k = 0
    for q, pl in h.places.items():
        d = store.get("wd:" + q) if q[:1] == "Q" else None
        if not d or not d.get("data"):
            continue
        e = entities.compact(d["data"])
        pl["label"] = e["labels"].get("en") or e["labels"].get("mul") or pl.get("label")
        coords = entities.values(e, "P625")
        if coords:
            pl["lat"], pl["lon"] = coords[0]
        pl["inception"] = hv._year(next(iter(entities.values(e, "P571")), None)) or pl.get("inception")
        pl["dissolved"] = hv._year(next(iter(entities.values(e, "P576")), None)) or pl.get("dissolved")
        pl["names"] = {(v, l) for l, v in e["labels"].items() if l != "en"}
        st = entities.statements(e)
        links, parents, country = set(), set(), None
        for prop, rel in (("P131", "admin"), ("P17", "country")):
            for x in st.get(prop, []):
                links.add((x["v"], rel, edtf.year_interval(x["start"], x["end"])))
                if rel == "admin":
                    parents.add(x["v"])
                elif not x["end"] or not country:
                    country = x["v"]
        if links:
            pl["parent_links"], pl["parents"], pl["country"] = links, parents, country
        k += 1
    if n or m or k:
        log(f"Full Wikidata items: {n} artists, {m} organisations, {k} places read from the document store")


def main(harvest_dir=None, out=None, curation_dir=None):
    started = time.time()
    out = out or os.environ.get("PILOT_OUT", hv.OUT)
    harvest_dir = harvest_dir or os.environ.get("PILOT_IN", out)
    curation_dir = curation_dir or os.environ.get("CURATION_DIR", curation.DEFAULT_DIR)
    os.makedirs(out, exist_ok=True)
    cur = curation.load(curation_dir)
    if cur.errors:
        for e in cur.errors:
            log("CURATION ERROR", e)
        raise SystemExit(f"{len(cur.errors)} curation errors; fix them (python pipeline/curation.py check)")
    h = load_harvests(harvest_dir)
    h.setlistfm = None
    for d in [x for x in harvest_dir.split(",") if x]:           # concert archive, if any (later folder wins)
        p = os.path.join(d, "concerts_setlistfm.json.gz")
        if os.path.exists(p):
            import concerts
            h.setlistfm = concerts.load_archive(p)
    read_documents(h, harvest_dir)
    read_entities(h, harvest_dir)
    rematch_seed(h, cur)
    rematch_genres(h, cur, harvest_dir)
    read_genre_documents(h, harvest_dir)
    log("Classifying places")
    classify_places(h.places)
    classify_from_items(h, harvest_dir)
    log("Building database")
    b = Builder(os.path.join(out, "melomundi.sqlite"))
    db = b.build(h, cur)
    md = report(db, h, b, cur, started)
    with open(os.path.join(out, "coverage.md"), "w", encoding="utf-8") as fh:
        fh.write(md)
    write_extras(db, out)
    write_candidates(b, out)
    write_review_links(b, out)
    write_llm_candidates(b, out)
    write_seed_outputs(db, b, out)
    write_article_places(b, out)
    write_lookups(db, out, cur)
    _, ch = write_record(db, out, harvest_dir, cur, started)
    print(md)
    if ch:
        log("changes: " + ", ".join(f"{t} +{len(c['added'])} -{len(c['removed'])} ~{len(c['status'])}" for t, c in ch.items()))
    log("done")
    return db


if __name__ == "__main__":
    main()
