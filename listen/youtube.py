#!/usr/bin/env python3
"""One YouTube video for each musician in listen/need.json, in its order (listen/order.py), a few dozen searches a day.
State is kept in state/listen_yt.json, on the branch listen-data, which is replaced at every run: YouTube's terms allow
keeping its data for 30 days at most, so nothing from it goes into the repository's history, every video is looked up
again after 20 days, and the titles kept for a look by hand (state/review.json) go after 25.
Usage: youtube.py [searches]. Needs YOUTUBE_API_KEY, which is never printed."""
import datetime as dt, json, math, os, re, sys, unicodedata, urllib.error, urllib.parse, urllib.request

KEY = os.environ.get("YOUTUBE_API_KEY", "").strip()
TODAY = dt.date.today()
BAD = re.compile(r"\b(interview\w*|entrevista\w*|entretien|intervista|intervju|making[- ]of|behind the scenes|sampler|document[aá]r\w*|documental|documentaire|biograph\w*|biograf[ií]a|tutorial|lesson|karaoke|reaction|cover(ed)? by|tribute|"
                 r"lecture|trailer|teaser|podcast|explained|full (album|concert|show)|[aá]lbum completo|album complet|show completo|concierto completo|mix(tape)?|dj set|playlist|jukebox|non ?stop|compilation|shorts?|news|"
                 r"how to|reviews?|unboxing|ringtone|slowed|sped up|nightcore|type beat|ai cover|masterclass|quiz|homenagem|homenaje|obituary|"
                 r"backstage|bastidores|soundcheck|vlog|q ?& ?a|announce(s|ment)?|episode|epis[oó]dio|episodio|epk|press conference|speech|discurso|discours|talks? (about|to|with)|speaks? (about|on|to|with)|"
                 r"story (of|behind)|history of|hist[oó]ria d[aeo]|historia de|histoire d[eu]|tour diary|in the studio|workshop|ted ?x|acervo digital|depoimento|bate[- ]papo|painel|palestra|rehearsal|ensaio|ensayo|r[eé]p[eé]tition|"
                 r"message (from|to)|mensaje|mensagem|birthday|memoriam|funeral|award speech|acceptance|unplugged full|medley completo|live ?stream|audiobook|reportage|reportaje|report)\b"
                 r"|интервью|документальн|фильм|репортаж|ドキュメンタリー|インタビュー|인터뷰|采访|訪問|纪录片|紀錄片|مقابلة|لقاء|وثائقي|حوار|مصاحبه|مستند", re.I)
LONG, MOST = 480, 900                                          # seconds: a song is rarely longer; the most, where there is nothing shorter


def key(s):
    s = "".join(c for c in unicodedata.normalize("NFKD", (s or "").lower()) if not unicodedata.combining(c))
    return re.sub(r"[\W_]+", " ", s).strip()


def yt(path, **p):
    r = urllib.request.Request("https://www.googleapis.com/youtube/v3/" + path + "?" + urllib.parse.urlencode(p), headers={"X-Goog-Api-Key": KEY})
    try:
        return json.load(urllib.request.urlopen(r, timeout=60))
    except urllib.error.HTTPError as e:
        why = e.read().decode(errors="replace").replace(KEY or "\0", "***")
        if e.code in (403, 429) and "uota" in why:
            return None                                       # the day's searches are used up
        raise SystemExit(f"{path}: {e.code} {why[:300]}")


def seconds(d):
    m = re.fullmatch(r"P(?:(\d+)D)?T?(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?", d or "")
    return sum(int(x or 0) * k for x, k in zip(m.groups(), (86400, 3600, 60, 1))) if m else 0


def playable(v):
    st, r = v.get("status", {}), v.get("contentDetails", {}).get("regionRestriction") or {}
    if not st.get("embeddable") or st.get("privacyStatus") != "public" or st.get("madeForKids"):
        return False
    if "allowed" in r:
        return "AU" in r["allowed"] and len(r["allowed"]) > 100
    return "AU" not in r.get("blocked", []) and len(r.get("blocked", [])) < 40


def within(name, text):
    return bool(name) and f" {name} " in f" {text} " or (bool(name) and not re.search(r"[a-z0-9]", name) and name in text)


def score(v, names, composer=False):
    """How surely the video is a piece of music by (or with) the musician; 0: not at all."""
    s = v["snippet"]; title, chan, desc = key(s["title"]), key(s["channelTitle"]), s.get("description", "")
    n = seconds(v.get("contentDetails", {}).get("duration"))   # missing for a stream to come
    if not 80 <= n <= MOST or not playable(v) or BAD.search(s["title"]) or s.get("liveBroadcastContent", "none") != "none":
        return 0
    auto = "Provided to YouTube by" in desc
    credit = key(" ".join(x for x in desc.split("\n")[1:4] if "·" in x)) if auto else ""
    p = 0
    for a in names:
        if chan == a + " topic": p = max(p, 9 if auto else 7)
        elif chan == a or chan in (a + " official", a + "vevo", a + " vevo", "official " + a): p = max(p, 7)
        if within(a, credit): p = max(p, 8)
        if composer and auto and any(within(a, key(x)) for x in re.findall(r"(?im)^(?:composer|music)[^:\n]*: *(.+)$", desc)): p = max(p, 8)
        # a single word counts in a title only as "Perotin: Viderunt omnes"
        if within(a, title): p = max(p, 5 if " " in a or not re.search(r"[a-z]", a) or key(re.split(r"[:–—|-]", s["title"])[0]) == a else 2)
    if p < 5:
        return 0
    return p + min(math.log10(int(v.get("statistics", {}).get("viewCount", 0)) + 1), 7) / 3.5 - (1.5 if n > LONG else 0)


def main():
    most = int(sys.argv[1]) if len(sys.argv) > 1 else 90
    N = json.load(open("listen/need.json")); need, composers = N["need"], set(N.get("composers", ()))
    hand = json.load(open("listen/by_hand.json"))
    os.makedirs("state", exist_ok=True)
    load = lambda f: json.load(open(f"state/{f}")) if os.path.exists(f"state/{f}") else {}
    S, R = load("listen_yt.json"), load("review.json")
    old = lambda d, days: (TODAY - dt.date.fromisoformat(d)).days >= days
    want = {q for q, *_ in need}
    S = {q: x for q, x in S.items() if q in want and x.get("hand") == hand.get(q)}
    # every video again after 20 days
    due = [q for q, x in S.items() if x.get("v") and (old(x["at"], 20) or x.get("r") != 2)]
    for i in range(0, len(due), 50):
        d = yt("videos", part="status,contentDetails", id=",".join(S[q]["v"] for q in due[i:i + 50]))
        if d is None: break
        ok = {v["id"] for v in d["items"] if playable(v) and seconds(v.get("contentDetails", {}).get("duration")) <= MOST}
        for q in due[i:i + 50]:
            if S[q]["v"] in ok: S[q].update(at=str(TODAY), r=2)
            else: del S[q]
    # what could not be looked up again in time goes, whatever the reason
    S = {q: x for q, x in S.items() if not (x.get("v") and old(x["at"], 29))}
    n = 0
    for q, name, *al in need:
        if n >= most: break
        if q not in want or (q in S and (S[q].get("v") or not old(S[q]["at"], 90))): continue
        h = hand.get(q)
        if h and "none" in h: S[q] = {"at": str(TODAY), "hand": h}; R.pop(q, None); continue
        if h: al = h["names"]
        r = yt("search", part="snippet", type="video", videoCategoryId=10, videoEmbeddable="true", maxResults=15, q=h["search"] if h else name)
        if r is None: print("the day's searches are used up"); break
        n += 1; ids = [x["id"]["videoId"] for x in r.get("items", []) if x.get("id", {}).get("videoId")]
        d = yt("videos", part="snippet,contentDetails,statistics,status", id=",".join(ids)) if ids else {"items": []}
        if d is None: print("the day's requests are used up"); break
        vs = d["items"]
        names = [k for k in dict.fromkeys(key(x) for x in [name, *al]) if len(k) > 1]
        sure = lambda v: score(v, names, q in composers)
        best = max(vs, key=sure, default=None); p = sure(best) if best else 0
        S[q] = {"at": str(TODAY), **({"v": best["id"], "r": 2} if p else {}), **({"hand": h} if h else {})}
        R[q] = {"at": str(TODAY), "name": name, "score": round(p, 1), "title": best["snippet"]["title"] if p else None, "channel": best["snippet"]["channelTitle"] if p else None,
                "others": [[v["snippet"]["title"][:80], v["snippet"]["channelTitle"], v.get("contentDetails", {}).get("duration")] for v in vs[:4]] if not p else []}
    R = {q: x for q, x in R.items() if not old(x["at"], 25)}
    json.dump(S, open("state/listen_yt.json", "w"), separators=(",", ":")); json.dump(R, open("state/review.json", "w"), ensure_ascii=False, indent=0)
    print(f"{n} searches; {sum('v' in x for x in S.values())} videos, {sum('v' not in x for x in S.values())} without, {len(want) - len(S)} still to look for")


if __name__ == "__main__":
    main()
