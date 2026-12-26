#!/usr/bin/env python3
"""Database-wide check (asked by Noah, 25 Dec 2026): every fact the rules flag, a 1,000-fact random sample
for the error rate, then as many of the rest as time allows, searched matches before linked ones.
Judged by the same independent checker as the stage checks (reading/CHECK.md, Opus).

  python pipeline/db_sweep.py prepare       cases in sweep/in/<priority>-<n>.json, 25 a file
  python pipeline/db_sweep.py apply         verdicts in sweep/out/ → Wrong marks + reports/db-check.md

Rules (each flag says why the fact was picked):
  far        a place over 1,500 km from all of the musician's other places
  namesake   a name matched to another item than the one most musicians' facts give it
  musician   a played-with, collaborated, family, influence or member link to a person who is not a musician
  date       a date outside the musician's life (before birth, or performing after death)
"""
import collections
import glob
import json
import math
import os
import random
import re
import sys
import unicodedata

sys.path.insert(0, os.path.dirname(__file__))
import auto_check as A
import core_identify as I

ROOT = A.ROOT
IN = os.path.join(ROOT, "sweep", "in")
OUT = os.path.join(ROOT, "sweep", "out")
SAMPLE = 1000
LINK_ROLES = {"played_with", "collaborated", "family", "influenced", "influenced_by", "member_of", "has_member"}
LATE = {"performed", "recorded", "played_with", "collaborated", "active", "lived", "studied", "based", "formed"}


def norm(s):
    return re.sub(r"\s+", " ", unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode().lower()).strip()


def years(ds):
    out = []
    for d in ds or []:
        for m in re.findall(r"(?<!\d)(1[0-9]{3}|20[0-2][0-9])(?!\d)", str(d)):
            out.append(int(m))
    return out


def prepare():
    ident = A.identified()
    cache = I.load_cache()
    seen = set(json.load(open(A.SEEN, encoding="utf-8"))) if os.path.exists(A.SEEN) else set()
    cases, flags = {}, collections.defaultdict(list)
    names = collections.defaultdict(collections.Counter)      # (kind, name) -> qid counts
    for q, r in ident.items():
        for f in r["facts"]:
            if f.get("qid") and f["how"] != "unidentified":
                names[(f["kind"], norm(f["label"] if f["how"] == "link" else (f.get("names") or [f["label"]])[0]))][f["qid"]] += 1
    targets = {f["qid"] for r in ident.values() for f in r["facts"] if f["kind"] == "person" and f.get("qid")}
    I.items(cache, [t for t in targets if t not in cache["items"]])
    occs = {o for t in targets for o in cache["items"].get(t, {}).get("p106", [])}
    musical = I.musical_occupations(cache, occs, roots=I.READ_ROOTS)
    I.save_cache(cache) if hasattr(I, "save_cache") else None
    for q, r in ident.items():
        places = [f for f in r["facts"] if f["kind"] == "place" and f.get("coord")]
        life = cache["items"].get(q, {}).get("life") or [None, None]
        for f in r["facts"]:
            if not f.get("qid") or f["how"] == "unidentified":
                continue
            i = A.fid(q, f)
            if i in seen:
                continue
            case = {"id": i, "musician": r["subject"], "musician_qid": q, "kind": f["kind"], "role": f["role"],
                    "target": f["label"], "wikidata": f["qid"], "matched_how": f["how"], "coord": f.get("coord"),
                    "names_as_read": f.get("names"), "dates": f.get("dates"),
                    "sentences": [{"lang": s["lang"], "text": s["sentence"]} for s in f["sources"][:6]]}
            cases[i] = case
            why = []
            if f in places and len(places) > 2:
                d = min(A.km(f["coord"], o["coord"]) for o in places if o is not f)
                if d > 1500:
                    why.append(f"far: {int(d)} km from the musician's other places")
            key = (f["kind"], norm(f["label"] if f["how"] == "link" else (f.get("names") or [f["label"]])[0]))
            c = names.get(key)
            if c and len(c) > 1 and c[f["qid"]] < max(c.values()):
                why.append(f"namesake: this name is matched to {c.most_common(1)[0][0]} in {max(c.values())} other facts")
            if f["kind"] == "person" and f["role"] in LINK_ROLES:
                it = cache["items"].get(f["qid"], {})
                if I.HUMAN in it.get("p31", []) and it.get("p106") and not (set(it["p106"]) & musical) \
                        and not (set(it.get("p31", [])) & I.GROUP_CLASSES):
                    why.append("musician: the other person is not a musician in Wikidata")
            ys = years(f.get("dates"))
            if ys and (life[0] and min(ys) < life[0] - (0 if f["role"] in LATE else 200)
                       or life[1] and f["role"] in LATE and max(ys) > life[1] + 1):
                why.append(f"date: {min(ys)}–{max(ys)} against a life of {life[0]}–{life[1]}")
            if why:
                flags[i] = "; ".join(why)
    rng = random.Random("db-sweep-2026-12-25")
    ids = sorted(cases)
    flagged = [i for i in ids if i in flags]
    sample = rng.sample([i for i in ids if i not in flags], min(SAMPLE, len(ids) - len(flagged)))
    rest = [i for i in ids if i not in flags and i not in set(sample)]
    rng.shuffle(rest)
    searched = [i for i in rest if cases[i]["matched_how"] != "link"]
    linked = [i for i in rest if cases[i]["matched_how"] == "link"]
    os.makedirs(IN, exist_ok=True)
    for p in glob.glob(os.path.join(IN, "*.json")):
        os.remove(p)
    n = 0
    for tag, group, extra in (("0flag", flagged, lambda i: {"flag": flags[i], "sample": "flagged"}),
                              ("1rand", sample, lambda i: {"sample": "random"}),
                              ("2srch", searched, lambda i: {"sample": "rest"}),
                              ("3link", linked, lambda i: {"sample": "rest"})):
        for k in range(0, len(group), A.PER_FILE):
            json.dump([dict(cases[i], **extra(i)) for i in group[k:k + A.PER_FILE]],
                      open(os.path.join(IN, f"{tag}-{k // A.PER_FILE:04d}.json"), "w", encoding="utf-8"),
                      ensure_ascii=False, indent=0)
            n += 1
    kinds = collections.Counter(w.split(":")[0] for v in flags.values() for w in v.split("; "))
    print(f"{len(cases)} facts not yet checked: {len(flagged)} flagged ({dict(kinds)}), {len(sample)} random, "
          f"{len(searched)} other searched, {len(linked)} other linked; {n} files", flush=True)


def apply():
    cases = {c["id"]: c for p in glob.glob(os.path.join(IN, "*.json")) for c in json.load(open(p, encoding="utf-8"))}
    verdicts = {}
    for p in glob.glob(os.path.join(OUT, "*.json")):
        try:
            for v in json.load(open(p, encoding="utf-8")):
                if v.get("id") in cases:
                    verdicts[v["id"]] = v
        except (ValueError, OSError, KeyError, TypeError, AttributeError):
            print(f"  {os.path.basename(p)}: not usable", flush=True)
    done = [cases[i] for i in verdicts]
    wrong = [c for c in done if verdicts[c["id"]].get("verdict") == "wrong"]
    # review = false: the facts leave the map at the next build; Claude's re-matching (review_wrong.py) runs
    # afterwards, when these are set to true (python pipeline/db_sweep.py review)
    marked = sum(A.mark(c, "database check: " + verdicts[c["id"]].get("why", ""), review=False)
                 for c in wrong if c["wikidata"])
    seen = set(json.load(open(A.SEEN, encoding="utf-8"))) if os.path.exists(A.SEEN) else set()
    json.dump(sorted(seen | set(verdicts)), open(A.SEEN, "w", encoding="utf-8"), indent=0)

    def rate(cs):
        n = len(cs)
        w = sum(1 for c in cs if verdicts[c["id"]].get("verdict") == "wrong")
        r = w / n if n else 0
        return n, w, r, 1.96 * math.sqrt(r * (1 - r) / n) if n else 0
    lines = ["# Database-wide check (25 Dec 2026)", "",
             f"{len(done)} of {len(cases)} facts checked; {len(wrong)} wrong; {marked} Wrong marks written for Claude's "
             "review (the rest have no Wikidata item to mark or were marked already).", ""]
    n, w, r, e = rate([c for c in done if c["sample"] == "random"])
    lines.append(f"**Random sample (the database's error rate):** {n} facts, {w} wrong — {r:.1%} (±{e:.1%}).")
    for k in ("searched", "link"):
        n, w, r, e = rate([c for c in done if c["sample"] == "random" and (c["matched_how"] == "link") == (k == "link")])
        lines.append(f"- {'linked' if k == 'link' else 'searched'} matches: {n} facts, {w} wrong — {r:.1%} (±{e:.1%})")
    lines.append("")
    for k in ("far", "namesake", "musician", "date"):
        cs = [c for c in done if c["sample"] == "flagged" and k + ":" in c.get("flag", "")]
        n, w, r, e = rate(cs)
        lines.append(f"- flagged **{k}**: {n} checked, {w} wrong ({r:.0%})")
    n, w, r, e = rate([c for c in done if c["sample"] == "rest"])
    lines += [f"- the rest, checked as time allowed: {n}, {w} wrong ({r:.1%})", "", "## Wrong", ""]
    for c in sorted(wrong, key=lambda c: (c["musician"], c["role"])):
        lines.append(f"- **{c['musician']}** — {c['role']} — {c['target']}"
                     f"{' (flag: ' + c['flag'] + ')' if c.get('flag') else ''}: {verdicts[c['id']].get('why', '')}")
    os.makedirs(os.path.join(ROOT, "reports"), exist_ok=True)
    open(os.path.join(ROOT, "reports", "db-check.md"), "w", encoding="utf-8").write("\n".join(lines) + "\n")
    print("\n".join(lines[:14]), flush=True)


def review():
    """The database check's Wrong marks, set aside at first, go to Claude's review."""
    n = 0
    for p in glob.glob(os.path.join(ROOT, "curation", "artists", "*.toml")):
        t = open(p, encoding="utf-8").read()
        u = re.sub(r'(reason = "Claude\'s stage check: database check: [^\n]*\n)review = false', r"\1review = true", t)
        if u != t:
            n += t.count("review = false") - u.count("review = false")
            open(p, "w", encoding="utf-8").write(u)
    print(f"{n} marks of the database check sent to Claude's review")


if __name__ == "__main__":
    {"prepare": prepare, "apply": apply, "review": review}[sys.argv[1]]()
