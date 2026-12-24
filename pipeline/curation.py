#!/usr/bin/env python3
"""Load and validate the curated layer (curation/*.toml).

    python pipeline/curation.py check [curation_dir]

Layout
  curation/sources.toml        bibliography: one table per source key
  curation/artists/*.toml      one file per artist (Wikidata 'wd:Q…' or new 'mm:…')
  curation/places/*.toml       one file per place (new 'mm:…' place, or overrides for 'wd:Q…')
  curation/organisations/*.toml one file per organisation (escola de samba, gharana, academy…)
  curation/genres.toml         Melomundi's own genre list
  curation/web_lookups.jsonl   answers from web searches for open questions (lookups.csv), one JSON object
                               per line: {artist, role, place?, date?, quote, url, searched} or, when a search
                               found nothing, {artist, asks, searched, answer: "none"}. These are claims like
                               the harvested ones (they vote and can conflict), not editorial decisions.
  curation/seed_musicians.csv  musicians to include whatever their Wikidata genre tags:
                               name, genres (keys from genres.toml, ';'-separated),
                               wikidata (Q-id, or a Wikipedia article as <lang>wiki:<title>, once
                               confirmed; blank = look it up by name), note
Files whose name starts with '_' are templates and are ignored.
"""
from __future__ import annotations

import csv
import os
import re
import sys
import tomllib
from dataclasses import dataclass, field

import edtf

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_DIR = os.path.join(os.path.dirname(HERE), "curation")

ID_RE = re.compile(r"^(wd:Q\d+|mm:[a-z0-9][a-z0-9-]*|mb:(place|area):[0-9a-f-]{36}|osm:(node|way|relation):\d+)$")
ROLES = {"born", "died", "formed", "dissolved", "origin", "lived", "active", "based", "studied",
         "performed", "recorded", "composed", "citizenship"}
PRECISIONS = {"site", "neighbourhood", "locality", "region", "country"}
SOURCE_KINDS = {"manual", "publication", "archive", "interview", "liner_notes", "web", "recording"}
# connection type as written in an artist's file (from that artist's point of view)
#   -> (stored type, direction): 'out' = this artist -> other, 'in' = other -> this, 'sym'
CONNECTION_TYPES = {
    "teacher_of": ("taught", "out"), "student_of": ("taught", "in"),
    "influenced": ("influenced", "out"), "influenced_by": ("influenced", "in"),
    "member_of": ("member_of", "out"), "has_member": ("member_of", "in"),
    "accompanied": ("accompanied", "out"), "accompanied_by": ("accompanied", "in"),
    "performed_work_by": ("performed_work", "out"), "work_performed_by": ("performed_work", "in"),
    "arranged_work_by": ("arranged_work", "out"), "work_arranged_by": ("arranged_work", "in"),
    "set_text_by": ("text_setting", "out"), "text_set_by": ("text_setting", "in"),
    "played_with": ("played_with", "sym"), "collaborated": ("collaborated", "sym"),
    "related": ("related", "sym"),
}
ORG_TYPES = {"samba_school", "gharana", "academy", "radio_station", "record_label", "orchestra", "club", "other"}
ORG_ROLES = {"formed", "dissolved", "based"}
GENRE_ROLES = {"originated", "scene"}     # where a genre was born; later places central to it
AFFILIATION_ROLES = {"member", "founder", "director", "president", "composer", "puxador", "mestre_de_bateria",
                     "passista", "belongs_to", "studied_at", "taught_at", "employee", "performer", "signed_to",
                     "associated", "other"}
ORG_LINK_TYPES = {"part_of", "successor_of", "split_from", "godchild_of", "offshoot_of"}
NAME_TYPES = {"primary", "alias", "pseudonym", "nickname", "native", "legal", "sort"}


@dataclass
class Curation:
    sources: dict = field(default_factory=dict)     # key -> {kind, citation, note}
    artists: dict = field(default_factory=dict)     # id -> parsed file
    places: dict = field(default_factory=dict)      # id -> parsed file
    organisations: dict = field(default_factory=dict)  # id -> parsed file
    genres: dict = field(default_factory=dict)      # key -> {name, region, origin}
    seed: list = field(default_factory=list)        # [{name, genres: [keys], wikidata, note}]
    web_lookups: list = field(default_factory=list) # answers from web searches (web_lookups.jsonl)
    errors: list = field(default_factory=list)      # "path: message"
    files: int = 0

    def wikidata_refs(self) -> tuple[set, set, set]:
        """Wikidata artist, place and organisation QIDs (without 'wd:') that curation refers to."""
        artists, places, orgs = set(), set(), set()
        wd = lambda x: isinstance(x, str) and x.startswith("wd:")
        for aid, a in self.artists.items():
            if wd(aid):
                artists.add(aid[3:])
            for f in a.get("fact", []) + a.get("reject", []) + a.get("connection", []) + a.get("affiliation", []):
                if wd(f.get("place")):
                    places.add(f["place"][3:])
            for c in a.get("connection", []) + a.get("reject_connection", []):
                if wd(c.get("artist")):
                    artists.add(c["artist"][3:])
            for af in a.get("affiliation", []) + a.get("reject_affiliation", []):
                if wd(af.get("organisation")):
                    orgs.add(af["organisation"][3:])
        for g in self.genres.values():
            for f in g.get("fact", []):
                if wd(f.get("place")):
                    places.add(f["place"][3:])
        for pid, p in self.places.items():
            if wd(pid):
                places.add(pid[3:])
            for par in p.get("parent", []):
                if wd(par.get("place")):
                    places.add(par["place"][3:])
        for x in self.web_lookups:
            if wd(x.get("place")):
                places.add(x["place"][3:])
        for oid, o in self.organisations.items():
            if wd(oid):
                orgs.add(oid[3:])
            for f in o.get("fact", []):
                if wd(f.get("place")):
                    places.add(f["place"][3:])
            for ln in o.get("link", []):
                if wd(ln.get("organisation")):
                    orgs.add(ln["organisation"][3:])
        return artists, places, orgs     # seed musicians are fetched by the @seed harvest, not here


def _toml_files(d):
    if not os.path.isdir(d):
        return []
    return sorted(os.path.join(d, f) for f in os.listdir(d)
                  if f.endswith(".toml") and not f.startswith("_"))


def load(cdir: str = DEFAULT_DIR) -> Curation:
    c = Curation()
    rel = lambda p: os.path.relpath(p, os.path.dirname(cdir))
    err = lambda p, m: c.errors.append(f"{rel(p)}: {m}")

    def read(path):
        c.files += 1
        try:
            with open(path, "rb") as fh:
                return tomllib.load(fh)
        except tomllib.TOMLDecodeError as e:
            err(path, f"not valid TOML ({e})")
            return None

    spath = os.path.join(cdir, "sources.toml")
    if os.path.exists(spath):
        data = read(spath) or {}
        for key, s in data.items():
            if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", key):
                err(spath, f"source key '{key}': use lowercase letters, digits and hyphens")
            if not isinstance(s, dict) or not s.get("citation"):
                err(spath, f"source '{key}' needs a citation")
                continue
            if s.get("kind", "publication") not in SOURCE_KINDS:
                err(spath, f"source '{key}': kind must be one of {sorted(SOURCE_KINDS)}")
            c.sources[key] = {"kind": s.get("kind", "publication"), "citation": s["citation"],
                              "note": s.get("note")}

    def check_sources(path, where, refs, required=True):
        if not refs:
            if required:
                err(path, f"{where}: needs at least one source")
            return
        if not isinstance(refs, list):
            err(path, f"{where}: 'sources' must be a list of {{ ref = \"...\" }} tables")
            return
        for r in refs:
            if isinstance(r, dict) and r.get("url"):
                if not re.match(r"https?://", r["url"]):
                    err(path, f"{where}: url must start with http:// or https://")
            elif not isinstance(r, dict) or not r.get("ref"):
                err(path, f"{where}: each source needs ref = \"<key from sources.toml>\" or url = \"https://…\"")
            elif r["ref"] not in c.sources:
                err(path, f"{where}: unknown source '{r['ref']}' (add it to curation/sources.toml)")

    def check_date(path, where, d):
        if d is not None and not edtf.valid(str(d)):
            err(path, f"{where}: '{d}' is not a valid EDTF date (e.g. 1897-04-23, 1925~, 1925/1930, 189X)")

    def check_id(path, where, i):
        if not isinstance(i, str) or not ID_RE.match(i):
            err(path, f"{where}: '{i}' is not a valid id (wd:Q123, mm:my-slug, osm:way:123)")
            return False
        return True

    gpath = os.path.join(cdir, "genres.toml")
    if os.path.exists(gpath):
        for key, g in (read(gpath) or {}).items():
            if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", key):
                err(gpath, f"genre key '{key}': use lowercase letters, digits and hyphens")
            if not isinstance(g, dict) or not g.get("name"):
                err(gpath, f"genre '{key}' needs a name")
                continue
            q = g.get("wikidata")
            qs = [q] if isinstance(q, str) else q
            if q is not None and not (isinstance(qs, list) and qs and all(isinstance(x, str) and re.fullmatch(r"Q\d+", x) for x in qs)):
                err(gpath, f"genre '{key}': wikidata must be a Q-id like Q9734, or a list of them (or left out)")
                q = None
            for i, f in enumerate(g.get("fact", [])):
                w = f"genre '{key}' fact {i + 1} ({f.get('role', '?')})"
                if f.get("role") not in GENRE_ROLES:
                    err(gpath, f"{w}: role must be one of {sorted(GENRE_ROLES)}")
                if not f.get("place"):
                    err(gpath, f"{w}: needs a place")
                else:
                    check_id(gpath, w, f["place"])
                check_date(gpath, w, f.get("date"))
                check_sources(gpath, w, f.get("sources"))
            for i, r in enumerate(g.get("reject", [])):
                w = f"genre '{key}' reject {i + 1} ({r.get('role', '?')})"
                if r.get("role") not in GENRE_ROLES:
                    err(gpath, f"{w}: role must be one of {sorted(GENRE_ROLES)}")
                if not r.get("place") and not r.get("date"):
                    err(gpath, f"{w}: say which claim to reject with place and/or date")
                if r.get("place"):
                    check_id(gpath, w, r["place"])
                check_date(gpath, w, r.get("date"))
                if not r.get("reason"):
                    err(gpath, f"{w}: needs a reason")
            c.genres[key] = {"name": g["name"], "region": g.get("region"), "origin": g.get("origin"),
                             "wikidata": q, "fact": g.get("fact", []), "reject": g.get("reject", [])}
    spath = os.path.join(cdir, "seed_musicians.csv")
    if os.path.exists(spath):
        c.files += 1
        with open(spath, encoding="utf-8", newline="") as fh:
            names = set()
            for i, row in enumerate(csv.DictReader(fh), 2):
                name = (row.get("name") or "").strip()
                if not name:
                    err(spath, f"line {i}: needs a name")
                    continue
                if name in names:
                    err(spath, f"line {i}: '{name}' is listed twice (put both genres on one line)")
                names.add(name)
                gs = [g.strip() for g in (row.get("genres") or "").split(";") if g.strip()]
                for g in gs:
                    if g not in c.genres:
                        err(spath, f"line {i}: unknown genre '{g}' (add it to genres.toml)")
                q = (row.get("wikidata") or "").strip()
                art = re.fullmatch(r"([a-z][a-z_-]*)wiki:(.+)", q)
                if q and not (re.fullmatch(r"Q\d+", q) or art):
                    err(spath, f"line {i}: wikidata must be a Q-id like Q1299, a Wikipedia article like "
                               f"enwiki:Bana (singer), or blank")
                c.seed.append({"name": name, "genres": gs,
                               "wikidata": "wd:" + q if q and not art else None,
                               "article": (art.group(1), art.group(2).strip()) if art else None,
                               "note": (row.get("note") or "").strip() or None})

    for path in _toml_files(os.path.join(cdir, "places")):
        p = read(path)
        if p is None:
            continue
        pid = p.get("place")
        if not check_id(path, "place", pid):
            continue
        if pid in c.places:
            err(path, f"place {pid} is defined in two files")
        if pid.startswith("mm:"):
            for k in ("name", "precision"):
                if not p.get(k):
                    err(path, f"new place {pid} needs '{k}'")
        if p.get("precision") and p["precision"] not in PRECISIONS:
            err(path, f"precision must be one of {sorted(PRECISIONS)}")
        if ("lat" in p) != ("lon" in p):
            err(path, "give both lat and lon")
        if "lat" in p and not (-90 <= p["lat"] <= 90 and -180 <= p["lon"] <= 180):
            err(path, "lat/lon out of range")
        check_date(path, "exists", p.get("exists"))
        for i, par in enumerate(p.get("parent", [])):
            check_id(path, f"parent {i + 1}", par.get("place"))
            if par.get("relation", "admin") not in ("admin", "country"):
                err(path, f"parent {i + 1}: relation must be 'admin' or 'country'")
            check_date(path, f"parent {i + 1}", par.get("date"))
            check_sources(path, f"parent {i + 1}", par.get("sources"), required=False)
        for i, n in enumerate(p.get("names", [])):
            if not n.get("name"):
                err(path, f"names {i + 1}: needs name")
            check_date(path, f"names {i + 1}", n.get("date"))
        check_sources(path, "place", p.get("sources"), required=pid.startswith("mm:"))
        p["_file"] = rel(path)
        c.places[pid] = p

    for path in _toml_files(os.path.join(cdir, "organisations")):
        o = read(path)
        if o is None:
            continue
        oid = o.get("organisation")
        if not check_id(path, "organisation", oid) or oid.startswith("mb:"):
            continue
        if oid in c.organisations:
            err(path, f"organisation {oid} is defined in two files")
        if oid.startswith("mm:") and not (o.get("name") and o.get("type")):
            err(path, f"new organisation {oid} needs 'name' and 'type'")
        if o.get("type") and o["type"] not in ORG_TYPES:
            err(path, f"type must be one of {sorted(ORG_TYPES)}")
        for i, n in enumerate(o.get("names", [])):
            if not n.get("name"):
                err(path, f"names {i + 1}: needs name")
            check_date(path, f"names {i + 1}", n.get("date"))
        for i, f in enumerate(o.get("fact", [])):
            w = f"fact {i + 1} ({f.get('role', '?')})"
            if f.get("role") not in ORG_ROLES:
                err(path, f"{w}: role must be one of {sorted(ORG_ROLES)}")
            if not f.get("place") and not f.get("date"):
                err(path, f"{w}: needs a place, a date, or both")
            if f.get("place"):
                check_id(path, w, f["place"])
            check_date(path, w, f.get("date"))
            check_sources(path, w, f.get("sources"))
        for i, ln in enumerate(o.get("link", [])):
            w = f"link {i + 1} ({ln.get('type', '?')})"
            if ln.get("type") not in ORG_LINK_TYPES:
                err(path, f"{w}: type must be one of {sorted(ORG_LINK_TYPES)}")
            check_id(path, w, ln.get("organisation"))
            check_date(path, w, ln.get("date"))
            check_sources(path, w, ln.get("sources"))
        o["_file"] = rel(path)
        c.organisations[oid] = o

    for path in _toml_files(os.path.join(cdir, "artists")):
        a = read(path)
        if a is None:
            continue
        aid = a.get("artist")
        if not check_id(path, "artist", aid) or aid.startswith("mb:"):
            continue
        if aid in c.artists:
            err(path, f"artist {aid} is defined in two files")
        if aid.startswith("mm:"):
            if not a.get("name"):
                err(path, f"new artist {aid} needs 'name'")
            if a.get("kind") not in ("person", "group"):
                err(path, f"new artist {aid} needs kind = \"person\" or \"group\"")
        for i, n in enumerate(a.get("names", [])):
            if not n.get("name"):
                err(path, f"names {i + 1}: needs name")
            if n.get("type", "alias") not in NAME_TYPES:
                err(path, f"names {i + 1}: type must be one of {sorted(NAME_TYPES)}")
            check_date(path, f"names {i + 1}", n.get("date"))
        for i, f in enumerate(a.get("fact", [])):
            w = f"fact {i + 1} ({f.get('role', '?')})"
            if f.get("role") not in ROLES:
                err(path, f"{w}: role must be one of {sorted(ROLES)}")
            if not f.get("place") and not f.get("date"):
                err(path, f"{w}: needs a place, a date, or both")
            if f.get("place"):
                check_id(path, w, f["place"])
            check_date(path, w, f.get("date"))
            if f.get("status", "accepted") not in ("accepted", "disputed"):
                err(path, f"{w}: status must be 'accepted' or 'disputed' (use [[reject]] to reject)")
            check_sources(path, w, f.get("sources"))
        for i, o in enumerate(a.get("open", [])):        # sources genuinely disagree: keep every claim, ask no more
            if o.get("role") not in ROLES:
                err(path, f"open {i + 1}: role must be one of {sorted(ROLES)}")
            check_sources(path, f"open {i + 1}", o.get("sources"), required=False)
        for i, r in enumerate(a.get("reject", [])):
            w = f"reject {i + 1} ({r.get('role', '?')})"
            if r.get("role") not in ROLES:
                err(path, f"{w}: role must be one of {sorted(ROLES)}")
            if not r.get("place") and not r.get("date"):
                err(path, f"{w}: say which claim to reject with place and/or date")
            if "exact" in r and not isinstance(r["exact"], bool):
                err(path, f"{w}: exact must be true or false")
            if r.get("place"):
                check_id(path, w, r["place"])
            check_date(path, w, r.get("date"))
            if not r.get("reason"):
                err(path, f"{w}: needs a reason")
            check_sources(path, w, r.get("sources"), required=False)
        for key in ("affiliation", "reject_affiliation"):
            for i, af in enumerate(a.get(key, [])):
                w = f"{key} {i + 1} ({af.get('role', '?')})"
                if af.get("role") not in AFFILIATION_ROLES:
                    err(path, f"{w}: role must be one of {sorted(AFFILIATION_ROLES)}")
                if not check_id(path, w, af.get("organisation")):
                    continue
                if key == "affiliation":
                    if af.get("place"):
                        check_id(path, w, af["place"])
                    check_date(path, w, af.get("date"))
                    if af.get("status", "accepted") not in ("accepted", "disputed"):
                        err(path, f"{w}: status must be 'accepted' or 'disputed'")
                    check_sources(path, w, af.get("sources"))
                else:
                    if not af.get("reason"):
                        err(path, f"{w}: needs a reason")
                    check_sources(path, w, af.get("sources"), required=False)
        for key in ("connection", "reject_connection"):
            for i, cn in enumerate(a.get(key, [])):
                w = f"{key} {i + 1} ({cn.get('type', '?')})"
                if cn.get("type") not in CONNECTION_TYPES:
                    err(path, f"{w}: type must be one of {sorted(CONNECTION_TYPES)}")
                if not check_id(path, w, cn.get("artist")):
                    continue
                if cn["artist"] == aid:
                    err(path, f"{w}: an artist cannot be connected to itself")
                if key == "connection":
                    if cn.get("place"):
                        check_id(path, w, cn["place"])
                    check_date(path, w, cn.get("date"))
                    if cn.get("status", "accepted") not in ("accepted", "disputed"):
                        err(path, f"{w}: status must be 'accepted' or 'disputed'")
                    check_sources(path, w, cn.get("sources"))
                else:
                    if not cn.get("reason"):
                        err(path, f"{w}: needs a reason")
                    check_sources(path, w, cn.get("sources"), required=False)
        a["_file"] = rel(path)
        c.artists[aid] = a

    # cross-references to curated (mm:) entities must exist
    for aid, a in c.artists.items():
        for cn in a.get("connection", []) + a.get("reject_connection", []):
            o = cn.get("artist")
            if isinstance(o, str) and o.startswith("mm:") and o not in c.artists:
                c.errors.append(f"{a['_file']}: artist {o} has no file in curation/artists/")
        for af in a.get("affiliation", []) + a.get("reject_affiliation", []):
            o = af.get("organisation")
            if isinstance(o, str) and o.startswith("mm:") and o not in c.organisations:
                c.errors.append(f"{a['_file']}: organisation {o} has no file in curation/organisations/")
        for f in a.get("fact", []) + a.get("reject", []) + a.get("connection", []) + a.get("affiliation", []):
            pl = f.get("place")
            if isinstance(pl, str) and pl.startswith("mm:") and pl not in c.places:
                c.errors.append(f"{a['_file']}: place {pl} has no file in curation/places/")
    for oid, o in c.organisations.items():
        for f in o.get("fact", []):
            pl = f.get("place")
            if isinstance(pl, str) and pl.startswith("mm:") and pl not in c.places:
                c.errors.append(f"{o['_file']}: place {pl} has no file in curation/places/")
        for ln in o.get("link", []):
            x = ln.get("organisation")
            if isinstance(x, str) and x.startswith("mm:") and x not in c.organisations:
                c.errors.append(f"{o['_file']}: organisation {x} has no file in curation/organisations/")
    for pid, p in c.places.items():
        for par in p.get("parent", []):
            pl = par.get("place")
            if isinstance(pl, str) and pl.startswith("mm:") and pl not in c.places:
                c.errors.append(f"{p['_file']}: parent {pl} has no file in curation/places/")
    wpath = os.path.join(cdir, "web_lookups.jsonl")
    if os.path.exists(wpath):
        import json
        with open(wpath, encoding="utf-8") as fh:
            for i, line in enumerate(fh, 1):
                if not line.strip():
                    continue
                try:
                    x = json.loads(line)
                except json.JSONDecodeError as e:
                    err(wpath, f"line {i}: not valid JSON ({e})")
                    continue
                if not str(x.get("artist", "")).startswith(("wd:", "mm:")) or not x.get("searched"):
                    err(wpath, f"line {i}: needs artist (wd:Q… or mm:…) and searched (date)")
                elif x.get("answer") in ("none", "conflicting", "unplaced"):
                    c.web_lookups.append(x)
                elif x.get("role") not in ("born", "died", "formed") or not (x.get("place") or x.get("date")):
                    err(wpath, f"line {i}: needs role born/died/formed and a place or a date")
                elif not x.get("url") or not x.get("quote"):
                    err(wpath, f"line {i}: needs the url and quote it was read from")
                elif x.get("date") and not edtf.valid(x["date"]):
                    err(wpath, f"line {i}: date {x['date']!r} is not EDTF")
                else:
                    c.web_lookups.append(x)
    return c


def main(argv):
    if len(argv) < 2 or argv[1] != "check":
        print(__doc__)
        return 2
    c = load(argv[2] if len(argv) > 2 else DEFAULT_DIR)
    for e in c.errors:
        print("ERROR", e)
    nf = sum(len(a.get("fact", [])) for a in c.artists.values())
    nc = sum(len(a.get("connection", [])) for a in c.artists.values())
    na = sum(len(a.get("affiliation", [])) for a in c.artists.values())
    nr = sum(len(a.get("reject", [])) for a in c.artists.values())
    print(f"{len(c.genres)} genres, {len(c.seed)} seed musicians "
          f"({sum(1 for r in c.seed if r['wikidata'] or r.get('article'))} pinned to a Wikidata item or article)")
    print(f"{c.files} files: {len(c.sources)} sources, {len(c.artists)} artists "
          f"({nf} facts, {nc} connections, {na} affiliations, {nr} rejections), "
          f"{len(c.organisations)} organisations, {len(c.places)} places; {len(c.errors)} errors")
    return 1 if c.errors else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
