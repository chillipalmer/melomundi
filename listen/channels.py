#!/usr/bin/env python3
"""Up to five much-played videos from the YouTube channel of each musician in listen/known.json.gz, without any search
(those are limited to 100 a day; this uses the 10,000 other requests). A musician without a known channel gets a try at
likely channel names (@oumousangare), kept only if the channel has the name and videos with titles known to be theirs.
Kept in state/channels.json and state/channels_review.json on the branch listen-data, replaced at every run: YouTube's
terms allow keeping its data for 30 days at most, so every channel is read again after 20. The app uses only the
channels in listen/channels_ok.json (listen/approved.py), looked over by hand.
Usage: channels.py [requests]. Needs YOUTUBE_API_KEY, which is never printed."""
import gzip, json, os, re, sys
from youtube import BAD, LONG, MOST, TODAY, dt, key, playable, seconds, yt

LEFT = [0]
RULES = 2                                                      # a new number: every approved channel is read again


def ask(path, **p):
    if LEFT[0] <= 0:
        return None
    LEFT[0] -= 1
    try:
        return yt(path, **p)
    except SystemExit as e:                                   # a playlist that doesn't exist
        if re.search(r": 404 ", str(e)): return {"items": []}
        raise


def song(t, names):
    t = re.sub(r"\s*[\(\[].*?[\)\]]", "", t)
    k = f" {key(t)} "
    for a in names: k = k.replace(f" {a} ", " ")
    return k.strip()


def videos(ch, names, known, no=()):
    """The channel's most played pieces of music: [ids], [[title, views, known]], how many titles are known."""
    for pre in ("UULP", "UU"):                                # popular videos; all of them, newest first
        r = ask("playlistItems", part="contentDetails", playlistId=pre + ch[2:], maxResults=50)
        if r is None: return None
        ids = [x["contentDetails"]["videoId"] for x in r.get("items", [])]
        if ids: break
    if not ids: return [], [], 0
    r = ask("videos", part="snippet,contentDetails,statistics,status,topicDetails", id=",".join(ids))
    if r is None: return None
    out, seen, hits = [], set(), 0
    for v in sorted(r["items"], key=lambda v: -int(v.get("statistics", {}).get("viewCount", 0))):
        t = v["snippet"]["title"]; s = song(t, names); hit = any(f" {k} " in f" {key(t)} " for k in known); hits += hit
        n = seconds(v["contentDetails"].get("duration")); views = int(v.get("statistics", {}).get("viewCount", 0))
        if not 80 <= n <= MOST or not playable(v) or BAD.search(t) or any(key(k) in key(t) for k in no) or v["snippet"].get("liveBroadcastContent", "none") != "none" or s in seen: continue
        # a song: known as theirs, or a recording YouTube got from the label, or one YouTube itself files under music
        auto = "Provided to YouTube by" in v["snippet"].get("description", "")
        topic = any("usic" in x for x in v.get("topicDetails", {}).get("topicCategories", []))
        if not (hit or auto or topic and v["snippet"].get("categoryId") == "10"): continue
        seen.add(s); out.append((v["id"], t, views, hit, n, auto))
    out = [x for x in out if x[4] <= LONG] or sorted(out, key=lambda x: x[4])[:2]      # something long only where there is nothing shorter
    return [x[0] for x in out[:5]], [[x[1][:90], x[2], int(x[3]), x[4], int(x[5])] for x in out[:5]], hits


def main():
    LEFT[0] = int(sys.argv[1]) if len(sys.argv) > 1 else 6000
    K = json.load(gzip.open("listen/known.json.gz"))          # Wikidata id: [name, channel or null, other names, known titles]
    os.makedirs("state", exist_ok=True)
    load = lambda f: json.load(open(f"state/{f}")) if os.path.exists(f"state/{f}") else {}
    S, R = load("channels.json"), load("channels_review.json")
    old = lambda d, days: (TODAY - dt.date.fromisoformat(d)).days >= days
    ok = json.load(open("listen/channels_ok.json")) if os.path.exists("listen/channels_ok.json") else {}
    no = json.load(open("listen/channels_no.json"))           # words in titles that aren't songs, by hand
    S = {q: x for q, x in S.items() if q in K}
    due = [q for q, x in S.items() if x.get("v") and q in ok and (old(x["at"], 20) or x.get("r") != RULES or x.get("no") != no.get(q))]
    todo = due + [q for q in K if q not in S and K[q][1]] + [q for q in K if q not in S and not K[q][1]]
    n = 0
    for q in todo:
        name, ch, al, titles = K[q]; names = [k for k in dict.fromkeys(key(x) for x in [name, *al]) if len(k) > 1]; how = "known"
        if q in due: ch = S[q]["c"]; how = R.get(q, {}).get("how", "again")
        if ch:
            cs = [(ch, None)]
        else:
            how = "name"; cs = []; b = names[0].replace(" ", "") if names else ""
            if not re.fullmatch(r"[a-z0-9]{4,24}", b): S[q] = {"at": str(TODAY)}; continue
            for h in (b, b + "official", b + "vevo"):
                r = ask("channels", part="snippet", forHandle="@" + h)
                if r is None: break
                for c in r.get("items", []):
                    t = key(c["snippet"]["title"])
                    if any(a in t or a.replace(" ", "") in t.replace(" ", "") for a in names): cs.append((c["id"], c["snippet"]["title"]))
        best = None
        for c, title in dict.fromkeys(cs):
            v = videos(c, names, titles, no.get(q, ()))
            if v is None: break
            if how == "name" and not v[2]: continue
            if v[0] and (best is None or v[2] > best[1][2]): best = (c, v, title)
        if LEFT[0] <= 0: break
        S[q] = {"at": str(TODAY), "r": RULES, **({"no": no[q]} if q in no else {}), **({"c": best[0], "v": best[1][0]} if best else {"c": ch} if ch else {})}; n += 1
        R[q] = {"at": str(TODAY), "name": name, "how": how, "channel": best[0] if best else ch, "title": best[2] if best else None, "hits": best[1][2] if best else 0, "videos": best[1][1] if best else []}
    S = {q: x for q, x in S.items() if not (x.get("v") and old(x["at"], 29))}
    R = {q: x for q, x in R.items() if x["videos"] and not old(x["at"], 25)}
    json.dump(S, open("state/channels.json", "w"), separators=(",", ":")); json.dump(R, open("state/channels_review.json", "w"), ensure_ascii=False, indent=0)
    print(f"{n} musicians; {sum(bool(x.get('v')) for x in S.values())} with videos, {len(K) - len(S)} still to do, {LEFT[0]} requests left")


if __name__ == "__main__":
    main()
