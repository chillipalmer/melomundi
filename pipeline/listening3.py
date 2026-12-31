"""Deezer for every read musician: ids for new ones (Wikidata, MusicBrainz, Deezer's search by exact name), whether the
player has anything to play, and evidence for telling namesakes apart (MusicBrainz' titles). Writes reports/listen_dz.json."""
import json, os, re, time, unicodedata, urllib.error, urllib.parse, urllib.request
P, NP = int(os.environ.get("PART", 0)), int(os.environ.get("PARTS", 1)); ALL = json.load(open("pipeline/listen_all.json"))["all"][P::NP]; I = json.load(open("reports/listen_ids.json")); M = json.load(open("reports/listen_more.json"))
UA = {"User-Agent": "Melomundi/1.0 (https://github.com/chillipalmer/melomundi)", "Accept": "application/json"}; TOK = os.environ.get("WIKIMEDIA_TOKEN", "")
bad = {"mb": 0, "dz": 0, "wd": 0}
def get(u, kind):
    h = {**UA, "Authorization": "Bearer " + TOK} if kind == "wd" and TOK else UA
    for n in range(6):
        try:
            d = json.load(urllib.request.urlopen(urllib.request.Request(u, headers=h), timeout=30))
            if kind == "dz":
                time.sleep(.12)
                if (d.get("error") or {}).get("code") == 4: time.sleep(5); continue      # quota
                if d.get("error"): return {}
            return d
        except urllib.error.HTTPError as e:
            if e.code == 404: return {}
            time.sleep(3 * (n + 1))
        except Exception: time.sleep(3 * (n + 1))
    bad[kind] += 1
    return {}
def key(s): return re.sub(r"[\W_]+", " ", "".join(c for c in unicodedata.normalize("NFKD", s.lower()) if not unicodedata.combining(c))).strip()
PR = {"P1902": "spotify", "P2722": "deezer", "P2850": "apple", "P2397": "youtube", "P434": "musicbrainz", "P3040": "soundcloud", "P3283": "bandcamp"}
new = [q for q, _ in ALL if q not in I]
for i in range(0, len(new), 50):
    d = get("https://www.wikidata.org/w/api.php?" + urllib.parse.urlencode({"action": "wbgetentities", "format": "json", "ids": "|".join(new[i:i + 50]), "props": "claims"}), "wd")
    for q, e in d.get("entities", {}).items():
        I[q] = {v: [c["mainsnak"]["datavalue"]["value"] for c in e.get("claims", {}).get(p, []) if c["mainsnak"].get("datavalue") and c.get("rank") != "deprecated"] for p, v in PR.items() if e.get("claims", {}).get(p)}
    time.sleep(1)
json.dump({q: I[q] for q, _ in ALL if q in I}, open(f"reports/listen_ids_s14_{P}.json", "w")); print("new", len(new), flush=True)
def more(q, name):
    o = {"name": name, "aliases": []}; mb = (I.get(q, {}).get("musicbrainz") or [None])[0]
    if mb:
        d = get(f"https://musicbrainz.org/ws/2/artist/{mb}?inc=url-rels+aliases&fmt=json", "mb"); time.sleep(1.05)
        o["aliases"] = [a["name"] for a in d.get("aliases", [])][:20] + [d.get("name", "")]
        for r in d.get("relations", []):
            for k, pat in (("spotify", r"open\.spotify\.com/artist/(\w+)"), ("deezer", r"deezer\.com/artist/(\d+)"), ("youtube", r"youtube\.com/channel/([\w-]+)"), ("youtube_url", r"(https?://(?:www\.)?youtube\.com/(?:user/|c/|@)[^/?]+)")):
                m = re.search(pat, r.get("url", {}).get("resource", ""))
                if m and not r.get("ended"): o.setdefault(k, []).append(m[1])
    if "deezer" not in o:
        names = {key(x) for x in [name] + o["aliases"] if x}; hits = {}
        for s in list(dict.fromkeys([name] + [a for a in o["aliases"] if a and key(a) != key(name)][:2])):
            for a in get("https://api.deezer.com/search/artist?" + urllib.parse.urlencode({"q": s, "limit": 10}), "dz").get("data", []):
                if key(a["name"]) in names: hits[a["id"]] = {"id": a["id"], "name": a["name"], "albums": a.get("nb_album"), "fans": a.get("nb_fan")}
        if hits: o["deezer_found"] = sorted(hits.values(), key=lambda h: -(h["fans"] or 0))[:3]
    return o
def plays(t): return bool(t.get("readable")) and bool(t.get("preview"))
def look(a, full):
    """What the artist's player holds; the first playable album when the player is empty; album titles as evidence."""
    r = {"id": a}; t = get(f"https://api.deezer.com/artist/{a}/top?limit=10", "dz").get("data", [])
    r["top"] = [[x["title"], x.get("album", {}).get("title"), [c["name"] for c in x.get("contributors", [])][:3], plays(x)] for x in t]
    if full or not any(x[3] for x in r["top"]):
        al = get(f"https://api.deezer.com/artist/{a}/albums?limit=40", "dz").get("data", []); r["albums"] = [[x["id"], x["title"], (x.get("release_date") or "")[:4]] for x in al]
        if not any(x[3] for x in r["top"]):
            for x in al[:6]:
                tr = get(f"https://api.deezer.com/album/{x['id']}/tracks?limit=30", "dz").get("data", [])
                if any(plays(y) for y in tr):
                    r["album"] = x["id"]; r["album_tracks"] = [[y["title"], (y.get("artist") or {}).get("name")] for y in tr][:10]; break
    return r
out = {}; t0 = time.time()
for i, (q, name) in enumerate(ALL):
    o = {"name": name}; ids = I.get(q, {}); m = M.get(q)
    if "deezer" in ids: o["sure"] = [look(a, False) for a in ids["deezer"][:2]]
    else:
        if m is None or ("deezer" not in m and "deezer_found" not in m and "spotify" in m): m = M[q] = more(q, name)
        if "deezer" in m: o["sure"] = [look(a, False) for a in m["deezer"][:2]]
        elif m.get("deezer_found"):
            o["maybe"] = [{**{k: h[k] for k in ("name", "fans")}, **look(h["id"], True)} for h in m["deezer_found"]]
            mb = (ids.get("musicbrainz") or [None])[0]
            if mb:
                d = get(f"https://musicbrainz.org/ws/2/release-group?artist={mb}&limit=100&fmt=json", "mb"); time.sleep(1.05)
                o["mb_titles"] = [x["title"] for x in d.get("release-groups", [])]
    out[q] = o
    if i % 100 == 0: print(i, int(time.time() - t0), bad, flush=True); json.dump(out, open(f"reports/listen_dz_s14_{P}.json", "w"), ensure_ascii=False)
json.dump(out, open(f"reports/listen_dz_s14_{P}.json", "w"), ensure_ascii=False, indent=0); json.dump({q: M[q] for q, _ in ALL if q in M}, open(f"reports/listen_more_s14_{P}.json", "w"), ensure_ascii=False, indent=0)
def ok(r): return any(x[3] for x in r["top"]) or "album" in r
print("done", bad, "sure", sum("sure" in o for o in out.values()), "that play", sum(any(map(ok, o.get("sure", []))) for o in out.values()), "maybe", sum("maybe" in o for o in out.values()), "that play", sum(any(map(ok, o.get("maybe", []))) for o in out.values()))
# 801 leading artists, 31 Dec 2026
