"""Streaming ids of every read musician (Wikidata), and a trial of YouTube search on 50 of them.
Writes reports/listen_ids.json and reports/listen_test.json. Never prints the key."""
import json, os, time, urllib.error, urllib.parse, urllib.request
K = os.environ.get("YOUTUBE_API_KEY", "").strip()
I = json.load(open("pipeline/listen_in.json")); UA = "Melomundi/1.0 (https://github.com/chillipalmer/melomundi)"
TOK = os.environ.get("WIKIMEDIA_TOKEN", "")
def fetch(url, h):
    for n in range(6):
        try:
            return json.load(urllib.request.urlopen(urllib.request.Request(url, headers=h), timeout=60))
        except urllib.error.HTTPError as e:
            if e.code in (429, 500, 502, 503) and "googleapis" not in url:
                time.sleep(10 * (n + 1)); continue
            raise SystemExit(f"{url.split('?')[0]}: {e.code} {e.read().decode()[:300].replace(K or chr(0), '***')}")
def yt(path, **p):
    return fetch("https://www.googleapis.com/youtube/v3/" + path + "?" + urllib.parse.urlencode(p), {"X-Goog-Api-Key": K})
PR = {"P1902": "spotify", "P2722": "deezer", "P2850": "apple", "P2397": "youtube", "P434": "musicbrainz", "P3040": "soundcloud", "P3283": "bandcamp"}
ids = {}
h = {"User-Agent": UA, **({"Authorization": "Bearer " + TOK} if TOK else {})}
for i in range(0, len(I["all"]), 50):
    d = fetch("https://www.wikidata.org/w/api.php?" + urllib.parse.urlencode({"action": "wbgetentities", "format": "json", "ids": "|".join(I["all"][i:i + 50]), "props": "claims"}), h)
    for q, e in d["entities"].items():
        ids[q] = {v: [c["mainsnak"]["datavalue"]["value"] for c in e.get("claims", {}).get(p, []) if c["mainsnak"].get("datavalue") and c.get("rank") != "deprecated"] for p, v in PR.items() if e.get("claims", {}).get(p)}
    time.sleep(1)
json.dump(ids, open("reports/listen_ids.json", "w"))
print("ids", len(ids), {v: sum(v in x for x in ids.values()) for v in PR.values()}, "none", sum(not x for x in ids.values()))
out = {}
for q, name in I["test"]:
    r = yt("search", part="snippet", type="video", videoCategoryId=10, videoEmbeddable="true", maxResults=10, q=name)
    v = [x["id"]["videoId"] for x in r.get("items", []) if x.get("id", {}).get("videoId")]
    d = yt("videos", part="snippet,contentDetails,statistics,status", id=",".join(v))["items"] if v else []
    out[q] = {"name": name, "ids": ids.get(q), "videos": [{"id": x["id"], "title": x["snippet"]["title"], "channel": x["snippet"]["channelTitle"], "cid": x["snippet"]["channelId"], "desc": x["snippet"]["description"][:250],
              "len": x["contentDetails"]["duration"], "blocked": x["contentDetails"].get("regionRestriction"), "views": x["statistics"].get("viewCount")} for x in d]}
json.dump(out, open("reports/listen_test.json", "w"), ensure_ascii=False, indent=1)
print("tested", len(out), "nothing", [v["name"] for v in out.values() if not v["videos"]])
