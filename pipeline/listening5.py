"""Where each musician's Deezer tracks may be played (available_countries): the artist's top tracks, else an album."""
import json, os, re, time, unicodedata, urllib.request
P, NP = int(os.environ["PART"]), int(os.environ["PARTS"]); ALL = json.load(open("pipeline/listen_au.json"))["all"][P::NP]
bad = 0
def get(path):
    global bad
    for n in range(6):
        try:
            d = json.load(urllib.request.urlopen(urllib.request.Request("https://api.deezer.com/" + path, headers={"User-Agent": "Melomundi/1.0 (https://github.com/chillipalmer/melomundi)"}), timeout=30)); time.sleep(.11)
            if (d.get("error") or {}).get("code") == 4: time.sleep(5); continue
            return {} if d.get("error") else d
        except Exception: time.sleep(2 * (n + 1))
    bad += 1
    return {}
def key(s): return re.sub(r"[\W_]+", " ", "".join(c for c in unicodedata.normalize("NFKD", (s or "").lower()) if not unicodedata.combining(c))).strip()
def where(t): return get(f"track/{t}").get("available_countries") or []
TEST = ["AU", "US", "GB", "DE", "FR", "BR", "JP", "IN", "ZA", "MX"]
out = {}; t0 = time.time()
for i, (q, name, ids) in enumerate(ALL):
    o = out[q] = {"name": name, "artists": []}
    for a in ids:
        top = get(f"artist/{a}/top?limit=10").get("data", []); c = [where(t["id"]) for t in top]
        r = {"id": a, "top": len(top), "in": {k: sum(k in x for x in c) for k in TEST}}; o["artists"].append(r)
        if r["in"]["AU"]: break
        nm = key(get(f"artist/{a}").get("name")); r["albums"] = []
        for x in get(f"artist/{a}/albums?limit=40").get("data", [])[:12]:
            tr = get(f"album/{x['id']}/tracks?limit=60").get("data", []); own = [t for t in tr if key((t.get("artist") or {}).get("name")) == nm]
            if not tr: continue
            s = [where(t["id"]) for t in (own or tr)[:4]]
            r["albums"].append([x["id"], x["title"], len(tr), len(own), len(s), sum("AU" in y for y in s), sum("US" in y for y in s), [t["title"] for t in tr[:3]]])
            if s and all("AU" in y for y in s) and len(own) >= len(tr) / 2: break
        if any(x[5] for x in r["albums"]): break
    if i % 50 == 0: print(i, int(time.time() - t0), bad, flush=True); json.dump(out, open(f"reports/listen_au_{P}.json", "w"), ensure_ascii=False)
json.dump(out, open(f"reports/listen_au_{P}.json", "w"), ensure_ascii=False, indent=0); print("done", bad)
