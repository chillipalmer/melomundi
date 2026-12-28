"""Wrong marks from the app, looked into by Claude (.github/workflows/read.yml).

A Wrong mark in the app writes a [[reject]] (a place fact) or [[reject_connection]] (a link) with
review = true to curation/artists/<slug>--<Q>.toml. The fact leaves the map at once; this finds out why
it was wrong and puts right what can be put right:

  python pipeline/review_wrong.py prepare   marks not yet reviewed -> reading/review/in/<key>.json, with the
                                            fact's sentences and the Wikidata item it was matched to
  (Claude reads them, following reading/REVIEW.md, and writes reading/review/out/<key>.json)
  python pipeline/review_wrong.py apply     verdicts -> curation/core_claude/reviews.json; a wrong match
                                            with the right item found -> curation/corrections.json

Verdicts: "wrong_match" (the sentence is right, the Wikidata item is not: "qid" is the right one, or null
when none exists), "wrong_reading" (the sentence does not say it), "right" (the sentence and the match
both hold up: the mark stays, and the review says so for Noah to look at again).
"""
import datetime
import glob
import gzip
import json
import os
import re
import subprocess
import sys
import tomllib

sys.path.insert(0, os.path.dirname(__file__))
import core_read as C

ROOT = C.ROOT
REVIEWS = os.path.join(ROOT, "curation", "core_claude", "reviews.json")
CORR = os.path.join(ROOT, "curation", "corrections.json")
IN = os.path.join(ROOT, "reading", "review", "in")
OUT = os.path.join(ROOT, "reading", "review", "out")


def wants_review(r):
    """Marked in the app with review = true, or with no real reason given ("-")."""
    return bool(r.get("review")) or str(r.get("reason", "")).strip() in ("", "-", "marked wrong in the app")


def marks():
    """Every Wrong mark waiting for a review: (key, musician, mark)."""
    for p in sorted(glob.glob(os.path.join(ROOT, "curation", "artists", "*--Q*.toml"))):
        q = re.search(r"--(Q\d+)\.toml$", p).group(1)
        t = tomllib.load(open(p, "rb"))
        for r in t.get("reject", []):
            if wants_review(r):
                yield f"{q}|fact|{r.get('role')}|{r.get('place', '')}|{r.get('date', '')}", q, dict(r, kind="fact")
        for r in t.get("reject_connection", []):
            if wants_review(r):
                yield f"{q}|link|{r.get('type')}|{r.get('artist', '')}", q, dict(r, kind="link")


def identified():
    """The last matching run's facts: output/core_identified.json, else the branch identified."""
    p = os.path.join(C.OUT, "core_identified.json")
    if os.path.exists(p):
        return json.load(open(p, encoding="utf-8"))
    raw = subprocess.run(["git", "show", "origin/identified:core_identified.json.gz"], cwd=ROOT,
                         capture_output=True).stdout
    return json.loads(gzip.decompress(raw)) if raw else {}


def prepare():
    done = json.load(open(REVIEWS, encoding="utf-8")) if os.path.exists(REVIEWS) else {}
    todo = [(k, q, m) for k, q, m in marks() if k not in done]
    if not todo:
        print("no Wrong marks to review", flush=True)
        return
    ident = identified()
    os.makedirs(IN, exist_ok=True)
    os.makedirs(OUT, exist_ok=True)
    for n, (k, q, m) in enumerate(todo):
        r = ident.get(q, {})
        target = (m.get("place") or m.get("artist") or "").replace("wd:", "")
        kind = "place" if m["kind"] == "fact" else "person"
        facts = [f for f in r.get("facts", []) if f["kind"] == kind and f.get("qid") == target and
                 (m["kind"] == "link" or f["role"] == m.get("role"))]
        case = {"key": k, "musician": r.get("subject", q), "musician_qid": q, "mark": m,
                "matched_to": target, "facts": [{"role": f["role"], "names_as_read": f.get("names"),
                                                 "matched_label": f.get("label"), "how": f.get("how"),
                                                 "dates": f.get("dates"), "sentences": f["sources"][:6]}
                                                for f in facts]}
        json.dump(case, open(os.path.join(IN, f"{n:03d}.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print(f"{len(todo)} Wrong marks to review", flush=True)


def misread(case, f):
    """The names of a marked fact that go to the right item. A people link can hold several names (Dick Kniss
    and John Denver, both matched to Kniss): those that are the matched person's own stay with them."""
    names = f.get("names_as_read") or []
    marked = case["mark"].get("type")            # prepare() lists the person's other links too, for the reader
    if marked and f["role"] != ("family" if marked == "related" else marked):
        return []
    if case["mark"]["kind"] != "link" or len(names) < 2:
        return names
    own = set(C.fold(f.get("matched_label") or "").split())
    return ([n for n in names if not set(C.fold(n).split()) <= own] or
            [n for n in names if set(C.fold(n).split()) != own] or names)


def unmark(case):
    """Take Claude's own Wrong mark out of curation/artists again."""
    m, kind = case["mark"], "reject_connection" if case["mark"]["kind"] == "link" else "reject"
    head = (f'[[{kind}]]\ntype = "{m["type"]}"\nartist = "wd:{case["matched_to"]}"' if kind == "reject_connection" else
            f'[[{kind}]]\nrole = "{m["role"]}"\nplace = "wd:{case["matched_to"]}"')
    for path in glob.glob(os.path.join(C.ROOT, "curation", "artists", f"*--{case['musician_qid']}.toml")):
        s = open(path, encoding="utf-8").read()
        i = s.find(head)
        if i < 0 or "database check: " not in s[i:].split("\n[[", 1)[0]:     # never a mark of Noah's
            continue
        j = s.find("\n[[", i + 5)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(s[:i].rstrip("\n") + "\n" + ("\n" + s[j + 1:] if j > 0 else ""))
        return True
    return False


def stands(case, v):
    """A marked fact that stays on the map after the review: one it finds right (but no link to someone who is
    not a musician), and a birth, death or origin place that is only wider than the article's, when the exact
    one has no Wikidata item (Calypso Rose: Tobago, not Bethel Village; Noah, 27 Dec 2026)."""
    why = case["mark"].get("reason", "")
    if v["verdict"] == "right":
        return not re.search(r"\b(not|as) (mainly |plainly not |plainly )?a (singer or )?musician|\bactress\b|\bactor\b", why)
    return bool(v["verdict"] == "wrong_match" and not v.get("qid") and case["mark"].get("role") in ("born", "died", "formed")
                and re.search(r"(less|more) specific", why))


def apply():
    done = json.load(open(REVIEWS, encoding="utf-8")) if os.path.exists(REVIEWS) else {}
    corr = json.load(open(CORR, encoding="utf-8"))
    fixed = back = 0
    for p in sorted(glob.glob(os.path.join(OUT, "*.json"))):
        try:
            v = json.load(open(p, encoding="utf-8"))
            case = json.load(open(os.path.join(IN, os.path.basename(p)), encoding="utf-8"))
        except (ValueError, OSError) as e:
            print(f"  {os.path.basename(p)}: not usable ({e.__class__.__name__})", flush=True)
            continue
        if v.get("verdict") not in ("wrong_match", "wrong_reading", "right"):
            continue
        k = case["key"]
        done[k] = {"musician": case["musician"], "verdict": v["verdict"], "why": v.get("why", ""),
                   "right_item": v.get("qid"), "date": datetime.date.today().isoformat()}
        if v["verdict"] == "wrong_match" and v.get("qid") and re.fullmatch(r"Q\d+", str(v["qid"])):
            town = f"@{v['town']}" if re.fullmatch(r"Q\d+", str(v.get("town") or "")) else ""
            for f in case["facts"]:                  # only this role: the name can be right in the others
                role = "" if f["role"] == "family" else f"|{f['role']}"   # (matching itself turns roles into family)
                for name in misread(case, f):
                    corr["items"][f"{case['musician_qid']}|{name}{role}"] = f"wd:{v['qid']}{town}"
            fixed += 1
        if stands(case, v) and unmark(case):
            back += 1
            print(f"  {case['musician']}: back on the map", flush=True)
        print(f"  {case['musician']}: {v['verdict']} — {v.get('why', '')[:120]}", flush=True)
    json.dump(done, open(REVIEWS, "w", encoding="utf-8"), ensure_ascii=False, indent=1, sort_keys=True)
    json.dump(corr, open(CORR, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print(f"{fixed} wrong matches put right, {back} marked facts back on the map", flush=True)


if __name__ == "__main__":
    {"prepare": prepare, "apply": apply}[sys.argv[1]]()
