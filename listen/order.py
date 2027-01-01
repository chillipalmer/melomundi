#!/usr/bin/env python3
"""Puts listen/need.json in order for the daily YouTube searches (listen/youtube.py), and adds to it: first whoever
gives a genre its first video, then its second and so on, up to five, also musicians who have a Deezer player
only; every third search goes to a composer of classical music without a channel, the best connected first
(Noah, 2 Jan 2027). Run it now and then, when many videos have come in.
Usage: order.py core.json state-folder (the site's data/core.json; a copy of the branch listen-data)."""
import gzip, heapq, json, sys
from collections import Counter, defaultdict

ENOUGH = 5
CLASSICAL = {"baroque-music", "classical-period", "classical-western-art-music", "contemporary-classical-20th-century", "early-music-medieval-renaissance",
             "galant-music", "impressionism-music", "minimalism", "renaissance-music", "romantic-music"}


def main():
    core = json.load(open(sys.argv[1])); st = lambda f: json.load(open(f"{sys.argv[2]}/{f}"))
    K = json.load(gzip.open("listen/known.json.gz")); N = json.load(open("listen/need.json")); have = json.load(open("app/listen.json"))
    ok = json.load(open("listen/channels_ok.json")); chan, single = st("channels.json"), st("listen_yt.json")
    A = {a[0][3:]: a for a in core["artists"] if a[0].startswith("wd:")}
    placed = {f[2][3:] for f in core["facts"] if f[1] == "a" and f[4] and f[2].startswith("wd:")}
    links = Counter(x[3:] for c in core["conns"] for x in (c[2], c[3]) if x.startswith("wd:"))
    genres = lambda q: [g.split(":", 1)[-1] for g in A[q][3]] if q in A else []
    seen = {q for q in ok if chan.get(q, {}).get("v")} | {q for q, x in single.items() if x.get("v")}
    n = Counter(g for q in seen for g in genres(q))
    names = {q: [q, name, *al] for q, name, *al in N["need"]}
    for q in have:
        q = q[3:]
        if q in placed and q not in seen and q not in names and q in A: names[q] = [q, *([K[q][0], *K[q][2]] if q in K else [A[q][2]])]
    first = {q for q, *_ in N["need"] if not (have.get("wd:" + q) or [None])[0]}          # nothing at all to hear yet
    done = {q for q in names if q in single}
    composers = sorted((q for q in names if set(genres(q)) & CLASSICAL and q not in done and q in placed), key=lambda q: -links[q])
    of = defaultdict(list)
    for q in names:
        if q not in done and q in placed:
            for g in genres(q): of[g].append(q)
    for g in of: of[g].sort(key=lambda q: (q not in first, -links[q]))
    heap = [(n[g], -len(of[g]), g) for g in of if n[g] < ENOUGH]; heapq.heapify(heap); used, rare = set(), []
    while heap:
        k, s, g = heapq.heappop(heap)
        if k != n[g]:
            if n[g] < ENOUGH: heapq.heappush(heap, (n[g], s, g))
            continue
        q = next((q for q in of[g] if q not in used), None)
        if q is None: continue
        used.add(q); rare.append(q)
        for x in genres(q): n[x] += 1
        if n[g] < ENOUGH: heapq.heappush(heap, (n[g], s, g))
    rest = [q for q, *_ in N["need"] if q in first and q not in used and q not in done]
    order, taken, ci = [], set(), iter(composers)
    for q in rare + rest:
        if q not in taken: order.append(q); taken.add(q)
        if len(order) % 3 == 2:
            c = next((c for c in ci if c not in taken), None)
            if c: order.append(c); taken.add(c)
    for c in ci:
        if c not in taken: order.append(c); taken.add(c)
    order = [q for q in names if q in done] + order
    N = {"about": "Whom listen/youtube.py looks for, in this order (listen/order.py): Wikidata id, name, other names (MusicBrainz). composers: a recording that names them as its composer counts.",
         "composers": [q for q in order if q in set(composers) or set(genres(q)) & CLASSICAL], "need": [names[q] for q in order]}
    open("listen/need.json", "w").write('{\n "about": ' + json.dumps(N["about"]) + ',\n "composers": ' + json.dumps(N["composers"]) + ',\n "need": [\n' + ",\n".join("  " + json.dumps(x, ensure_ascii=False) for x in N["need"]) + "\n ]\n}\n")
    print(len(done), "done,", len(rare), "for rare genres,", len(composers), "composers,", len(order) - len(done), "to look for;", sum(1 for g in of if not Counter(x for q in seen for x in genres(q))[g]), "genres without a video")
    print(" ; ".join(f"{names[q][1]} ({', '.join(genres(q)[:2])})" for q in order[len(done):len(done) + 60]))


if __name__ == "__main__":
    main()
