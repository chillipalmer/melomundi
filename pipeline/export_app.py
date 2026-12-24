"""Export the built database as compact JSON for the web app (app/).

    python pipeline/export_app.py <melomundi.sqlite> <out dir>

Writes core.json (everything the map draws: places, artists, genres, organisations, facts,
connections, affiliations, events, works) and sources.json (sources per claim, loaded when a
detail panel opens). Only accepted and disputed claims are exported; rejected ones stay in the
database. Places are exported only when something points at them and they have coordinates.
"""
import json
import os
import sqlite3
import sys


def year(iso):
    if not iso:
        return None
    try:
        y = int(iso[:5] if iso.startswith("-") else iso[:4])
    except ValueError:
        return None
    return y


SHARDS = 64


def shard(cid):
    h = 0
    for ch in str(cid):
        h = (h * 31 + ord(ch)) & 0xFFFFFFFF
    return h % SHARDS


def main(db_path, out):
    db = sqlite3.connect(db_path)
    q = lambda sql, *a: db.execute(sql, a).fetchall()
    os.makedirs(out, exist_ok=True)

    live = "status IN ('accepted', 'disputed')"
    facts = q(f"SELECT id, subject_kind, subject_id, role, place_id, date_edtf, date_earliest, date_latest, status "
              f"FROM fact WHERE {live} AND role != 'citizenship'")
    # a link the language models couldn't agree on (disputed, from the harvest) stays out of the app
    conns = q("SELECT id, type, from_id, to_id, date_edtf, date_earliest, date_latest FROM connection "
              "WHERE status = 'accepted' OR (status = 'disputed' AND origin != 'harvest')")
    affs = q(f"SELECT id, role, artist_id, organisation_id, date_edtf, date_earliest, date_latest FROM affiliation "
             f"WHERE {live} AND role != 'signed_to'")
    events = q("SELECT e.id, e.kind, e.title, e.venue_place_id, e.date_edtf, e.date_earliest, e.date_latest, e.landmark "
               "FROM event e WHERE e.venue_place_id IS NOT NULL")
    performers = {}
    for eid, aid in q("SELECT event_id, artist_id FROM event_performer"):
        performers.setdefault(eid, []).append(aid)

    # works about places: only songs and pieces credited to someone in the database
    credited = {}
    for kind, sid, aid, role in q("SELECT subject_kind, subject_id, artist_id, role FROM credit WHERE subject_kind = 'work'"):
        credited.setdefault(sid, []).append([aid, role])
    works = {wid: title for wid, title in q("SELECT id, title FROM work")}

    artists = {r[0]: r for r in q("SELECT id, kind, display_name FROM artist")}
    orgs = {r[0]: r for r in q("SELECT id, type, name FROM organisation")}
    genres = {r[0]: r for r in q("SELECT id, name, region, origin FROM genre WHERE scheme = 'melomundi'")}
    wd_to_mm = {"wd:" + w: gid for gid, w in q("SELECT id, wikidata FROM genre WHERE scheme = 'melomundi' AND wikidata IS NOT NULL")}
    artist_genres = {}
    for aid, gid in q("SELECT DISTINCT artist_id, genre_id FROM artist_genre"):
        g = wd_to_mm.get(gid) or (gid if gid in genres else None)
        if g:
            artist_genres.setdefault(aid, set()).add(g)
    images = dict(q("SELECT entity_id, MIN(value) FROM external_id WHERE entity_kind = 'artist' AND authority = 'commons_image' "
                    "GROUP BY entity_id"))
    places = {r[0]: r for r in q("SELECT id, name, precision, lat, lon FROM place WHERE lat IS NOT NULL")}

    used_places, used_artists, used_orgs, used_works = set(), set(), set(), set()
    F = []
    # "active in Leipzig" says nothing that "active in Leipzig 1723–1750" doesn't: draw only the dated one
    dated = {(sk, sid, role, pid) for _, sk, sid, role, pid, edtf, *_ in facts if pid and edtf}
    for fid, sk, sid, role, pid, edtf, lo, hi, st in facts:
        if pid and not edtf and (sk, sid, role, pid) in dated:
            continue
        if pid and pid not in places:
            pid = None
        if sk == "work":
            if sid not in credited or not pid:
                continue
            used_works.add(sid)
        if sk == "artist":
            used_artists.add(sid)
        if sk == "organisation":
            used_orgs.add(sid)
        if pid:
            used_places.add(pid)
        F.append([fid, sk[0], sid, role, pid, edtf, year(lo), year(hi), 1 if st == "disputed" else 0])
    C = [[cid, t, a, b, edtf, year(lo), year(hi)] for cid, t, a, b, edtf, lo, hi in conns]
    for c in C:
        used_artists.update((c[2], c[3]))
    A = [[i, role, a, o, edtf, year(lo), year(hi)] for i, role, a, o, edtf, lo, hi in affs if o in orgs]
    for x in A:
        used_artists.add(x[2]); used_orgs.add(x[3])
    E = []
    for eid, kind, title, pid, edtf, lo, hi, lm in events:
        if pid not in places:
            continue
        used_places.add(pid)
        ps = [a for a in performers.get(eid, []) if a in artists]
        used_artists.update(ps)
        E.append([eid, kind, title, pid, edtf, year(lo), year(hi), lm, ps])
    for w in used_works:
        for aid, _ in credited[w]:
            used_artists.add(aid)

    core = {
        "built": os.environ.get("BUILD_DATE", ""),
        "built_at": os.environ.get("BUILD_COMMIT_TIME", ""),   # the built commit's time: edits saved before it are in
        "places": [[p, n, pr, round(la, 5), round(lo, 5)] for p, (p_, n, pr, la, lo) in sorted(places.items()) if p in used_places],
        "artists": [[a, k, n, sorted(artist_genres.get(a, ())), images.get(a)]
                    for a, (a_, k, n) in sorted(artists.items()) if a in used_artists],
        "genres": [[g, n, reg, ori] for g, (g_, n, reg, ori) in sorted(genres.items())],
        "orgs": [[o, t, n] for o, (o_, t, n) in sorted(orgs.items()) if o in used_orgs],
        "works": [[w, works.get(w, w), credited[w]] for w in sorted(used_works)],
        "facts": F, "conns": C, "affs": A, "events": E,
    }
    with open(os.path.join(out, "core.json"), "w", encoding="utf-8") as fh:
        json.dump(core, fh, ensure_ascii=False, separators=(",", ":"))

    # sources per claim: {claim id: [[citation, kind, quote, stance], ...]}
    S = {}
    for table, key in (("fact_source", "fact_id"), ("connection_source", "connection_id"),
                       ("affiliation_source", "affiliation_id")):
        for cid, cit, kind, quote, stance in q(
                f"SELECT t.{key}, s.citation, s.kind, t.quote, t.stance FROM {table} t JOIN source s ON s.id = t.source_id"):
            S.setdefault(cid, []).append([cit, kind, (quote or "")[:300], stance])
    # in 64 shards (a Cloudflare asset may be at most 25 MiB; one file grew past that), by a hash of the
    # claim id that app.js computes the same way
    sd = os.path.join(out, "sources")
    os.makedirs(sd, exist_ok=True)
    shards = [{} for _ in range(SHARDS)]
    for cid, v in S.items():
        shards[shard(cid)][cid] = v
    for i, d in enumerate(shards):
        with open(os.path.join(sd, f"{i}.json"), "w", encoding="utf-8") as fh:
            json.dump(d, fh, ensure_ascii=False, separators=(",", ":"))
    if os.path.exists(os.path.join(out, "sources.json")):
        os.remove(os.path.join(out, "sources.json"))
    print(f"app data: {len(core['places'])} places, {len(core['artists'])} artists, {len(F)} facts, "
          f"{len(C)} connections, {len(A)} affiliations, {len(E)} events, {len(core['works'])} works")


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
