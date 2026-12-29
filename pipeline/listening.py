"""Does the YouTube key work? One cheap request and one search. Never prints the key."""
import json, os, urllib.error, urllib.parse, urllib.request
K = os.environ.get("YOUTUBE_API_KEY", "").strip()
print("key set:", bool(K))
def get(path, **p):
    try:
        r = urllib.request.Request("https://www.googleapis.com/youtube/v3/" + path + "?" + urllib.parse.urlencode(p), headers={"X-Goog-Api-Key": K})
        return json.load(urllib.request.urlopen(r, timeout=30))
    except urllib.error.HTTPError as e:
        d = json.loads(e.read().decode() or "{}").get("error", {})
        return {"failed": e.code, "why": d.get("message", "").replace(K or "\0", "***")[:300], "reason": [x.get("reason") for x in d.get("errors", [])]}
a = get("channels", part="snippet", id="UC_x5XG1OV2P6uZZ5FSM9Ttw")
print("cheap request:", a if "failed" in a else [i["snippet"]["title"] for i in a.get("items", [])])
b = get("search", part="snippet", type="video", videoEmbeddable="true", maxResults=5, q="Jacob do Bandolim Noites Cariocas")
print("search:", b if "failed" in b else [(i["snippet"]["title"], i["snippet"]["channelTitle"]) for i in b.get("items", [])])
