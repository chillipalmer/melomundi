"""More links for musicians without a Spotify or Deezer id: MusicBrainz' own links, then Deezer's artist search
(exact names only, kept as candidates with their top tracks). Writes reports/listen_more.json."""
import json, time, unicodedata, re, urllib.error, urllib.parse, urllib.request
N = json.load(open("pipeline/listen_need.json"))["need"]; UA = {"User-Agent": "Melomundi/1.0 (https://github.com/chillipalmer/melomundi)", "Accept": "application/json"}
bad = {"mb": 0, "dz": 0}
def get(u, kind):
    for n in range(5):
        try:
            return json.load(urllib.request.urlopen(urllib.request.Request(u, headers=UA), timeout=30))
        except urllib.error.HTTPError as e:
            if e.code == 404: return {}
            time.sleep(3 * (n + 1))
        except Exception:
            time.sleep(3 * (n + 1))
    bad[kind] += 1
    return None
def key(s): return re.sub(r"[\W_]+", " ", "".join(c for c in unicodedata.normalize("NFKD", s.lower()) if not unicodedata.combining(c))).strip()
out = {}
for i, (q, name, mb) in enumerate(N):
    o = out[q] = {"name": name, "aliases": []}
    if mb and bad["mb"] < 25:
        d = get(f"https://musicbrainz.org/ws/2/artist/{mb}?inc=url-rels+aliases&fmt=json", "mb"); time.sleep(1.05)
        if d:
            o["aliases"] = [a["name"] for a in d.get("aliases", [])][:20] + [d.get("name", "")]
            for r in d.get("relations", []):
                u = r.get("url", {}).get("resource", ""); 
                for k, pat in (("spotify", r"open\.spotify\.com/artist/(\w+)"), ("deezer", r"deezer\.com/artist/(\d+)"), ("youtube", r"youtube\.com/channel/([\w-]+)"), ("youtube_url", r"(https?://(?:www\.)?youtube\.com/(?:user/|c/|@)[^/?]+)")):
                    m = re.search(pat, u)
                    if m and not r.get("ended"): o.setdefault(k, []).append(m[1])
    if "spotify" not in o and "deezer" not in o:
        names = {key(x) for x in [name] + o["aliases"] if x}; hits = {}
        for s in list(dict.fromkeys([name] + [a for a in o["aliases"] if key(a) != key(name)][:2])):
            d = get("https://api.deezer.com/search/artist?" + urllib.parse.urlencode({"q": s, "limit": 10}), "dz"); time.sleep(.15)
            for a in (d or {}).get("data", []):
                if key(a["name"]) in names: hits[a["id"]] = {"id": a["id"], "name": a["name"], "albums": a.get("nb_album"), "fans": a.get("nb_fan")}
        for h in sorted(hits.values(), key=lambda h: -(h["fans"] or 0))[:3]:
            t = get(f"https://api.deezer.com/artist/{h['id']}/top?limit=6", "dz") or {}; time.sleep(.15)
            h["top"] = [[x["title"], x.get("album", {}).get("title"), [c["name"] for c in x.get("contributors", [])][:3]] for x in t.get("data", [])]
            o.setdefault("deezer_found", []).append(h)
    if i % 100 == 0: print(i, bad, flush=True)
json.dump(out, open("reports/listen_more.json", "w"), ensure_ascii=False, indent=0)
print("done", bad, {k: sum(k in x for x in out.values()) for k in ("spotify", "deezer", "youtube", "youtube_url", "deezer_found")}, "nothing", sum(not any(k in x for k in ("spotify", "deezer", "youtube", "youtube_url", "deezer_found")) for x in out.values()))
