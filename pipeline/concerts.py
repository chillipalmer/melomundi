"""Collect concerts (date and place only) from setlist.fm, a daily quota at a time.

The archive concerts_setlistfm.json.gz is kept on the `harvests` branch next to the harvest
snapshots and grows run by run: each run continues where the last one stopped, artists in
priority order (listed musicians in the first 100 Melomundi genres, then the rest of the list,
then pilot-genre artists). Once an artist's concerts are all in, it is re-checked monthly for
new ones. Songs are not kept: only date, venue, city (with coordinates), country and tour name.

setlist.fm's API is free for non-commercial use; a standard key allows 2 requests a second and
1,440 a day. Environment: SETLISTFM_API_KEY, SNAPSHOT_DIR (harvest snapshots, where the archive
is read and written), CURATION_DIR, MAX_REQUESTS (default 1400).
"""
from __future__ import annotations

import datetime as dt
import gzip
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

ARCHIVE = "concerts_setlistfm.json.gz"
API = "https://api.setlist.fm/rest/1.0"
FIRST_GENRES = 100          # genres.toml order: the first batch of 100 genres comes first
RECHECK_DAYS = 30


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


def load_archive(path):
    if os.path.exists(path):
        with gzip.open(path, "rt", encoding="utf-8") as fh:
            return json.load(fh)
    return {"artists": {}, "concerts": {}}


def save_archive(path, a):
    data = json.dumps(a, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    with open(path + ".tmp", "wb") as raw:
        with gzip.GzipFile(fileobj=raw, mode="wb", mtime=0) as fh:
            fh.write(data)
    os.replace(path + ".tmp", path)


def priority(snapshot_dir, curation_dir):
    """(mbid, qid) in collection order."""
    import build
    import curation
    cur = curation.load(curation_dir)
    h = build.load_harvests(snapshot_dir)
    first = set(list(cur.genres)[:FIRST_GENRES])
    seed_q = []
    for r in cur.seed:
        e = h.seed.get(r["name"]) or {}
        q = e.get("qid") or (r["wikidata"][3:] if r.get("wikidata") else None)
        if q:
            seed_q.append((0 if first & set(r["genres"]) else 1, q))
    order = [q for _, q in sorted(seed_q, key=lambda x: x[0])]          # stable: list order within a tier
    order += sorted(q for q, a in h.artists.items() if a["genres"])     # pilot-genre artists
    out, seen = [], set()
    for q in order:
        a = h.artists.get(q)
        if not a or q in seen:
            continue
        seen.add(q)
        mbids = sorted(a["ids"].get("musicbrainz") or [])
        if mbids:
            out.append((mbids[0], q))
    return out


class Quota(Exception):
    pass


class Client:
    def __init__(self, key, max_requests):
        self.key, self.left, self.last = key, max_requests, 0.0

    def get(self, path, **params):
        if self.left <= 0:
            raise Quota("request budget for this run used up")
        url = API + path + ("?" + urllib.parse.urlencode(params) if params else "")
        for attempt in range(4):
            wait = self.last + 0.6 - time.time()          # stay under 2 requests a second
            if wait > 0:
                time.sleep(wait)
            self.last = time.time()
            self.left -= 1
            req = urllib.request.Request(url, headers={"x-api-key": self.key, "Accept": "application/json",
                                                       "User-Agent": "Melomundi (github.com/chillipalmer/melomundi)"})
            try:
                with urllib.request.urlopen(req, timeout=60) as r:
                    return json.load(r)
            except urllib.error.HTTPError as e:
                if e.code == 404:
                    return None                           # artist unknown to setlist.fm, or no setlists
                if e.code == 429:
                    if attempt == 3:
                        raise Quota("setlist.fm says the daily limit is reached")
                    time.sleep(10 * (attempt + 1))
                    continue
                if e.code >= 500 and attempt < 3:
                    time.sleep(5)
                    continue
                raise
        return None


def concert(s, mbid):
    """Date and place of one setlist; songs are left out."""
    d = s.get("eventDate") or ""
    try:
        date = dt.datetime.strptime(d, "%d-%m-%Y").date().isoformat()
    except ValueError:
        date = None
    v = s.get("venue") or {}
    c = v.get("city") or {}
    co = c.get("coords") or {}
    return {"mbid": mbid, "date": date, "tour": (s.get("tour") or {}).get("name"),
            "venue": {"id": v.get("id"), "name": v.get("name")},
            "city": {"id": c.get("id"), "name": c.get("name"), "state": c.get("state"),
                     "country": (c.get("country") or {}).get("name"),
                     "country_code": (c.get("country") or {}).get("code"),
                     "lat": co.get("lat"), "lon": co.get("long")}}


def collect(client, archive, order, today):
    """Fetch concerts until the budget runs out. Returns (artists touched, concerts added)."""
    touched, added = 0, 0
    pending = [(m, q) for m, q in order if not (archive["artists"].get(m) or {}).get("done")]
    stale = [(m, q) for m, q in order if (archive["artists"].get(m) or {}).get("done")
             and archive["artists"][m].get("checked", "") < (today - dt.timedelta(days=RECHECK_DAYS)).isoformat()]
    for mbid, q in pending + stale:
        st = archive["artists"].setdefault(mbid, {"qid": q, "next_page": 1, "total": None, "done": False})
        recheck = st["done"]
        page = 1 if recheck else st["next_page"]
        touched += 1
        while True:
            res = client.get(f"/artist/{mbid}/setlists", p=page)
            items = (res or {}).get("setlist") or []
            new = 0
            for s in items:
                if s.get("id") and s["id"] not in archive["concerts"]:
                    archive["concerts"][s["id"]] = concert(s, mbid)
                    new += 1
            added += new
            st["total"] = (res or {}).get("total", st["total"] or 0)
            per = (res or {}).get("itemsPerPage") or 20
            last = not items or page * per >= (st["total"] or 0)
            if recheck and new == 0:
                last = True                               # caught up with what we already had
            if last:
                st.update(done=True, next_page=1, checked=today.isoformat())
                break
            page += 1
            if not recheck:
                st["next_page"] = page
    return touched, added


def main():
    key = os.environ.get("SETLISTFM_API_KEY")
    if not key:
        log("No SETLISTFM_API_KEY set: nothing to do. Add it as a repository secret.")
        return
    snap = os.environ["SNAPSHOT_DIR"]
    import curation
    cdir = os.environ.get("CURATION_DIR", curation.DEFAULT_DIR)
    path = os.path.join(snap, ARCHIVE)
    archive = load_archive(path)
    order = priority(snap, cdir)
    log(f"{len(order)} artists with a MusicBrainz id; {len(archive['concerts'])} concerts stored so far")
    client = Client(key, int(os.environ.get("MAX_REQUESTS", "1400")))
    touched, added = 0, 0
    try:
        touched, added = collect(client, archive, order, dt.date.today())
    except Quota as e:
        log(str(e))
    finally:
        save_archive(path, archive)
        done = sum(1 for m, _ in order if (archive["artists"].get(m) or {}).get("done"))
        log(f"added {added} concerts; {len(archive['concerts'])} stored; artists complete {done}/{len(order)}")


if __name__ == "__main__":
    main()
