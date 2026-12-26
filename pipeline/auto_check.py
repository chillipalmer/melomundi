"""Claude's check of a reading stage, in place of Noah's fresh 50 (agreed 24 Dec 2026).

After a stage is read and matched, an independent checker (a stronger model than the reader, seeing
only each fact's sentences and its Wikidata item, never the reader's output) judges 200 random facts
of the stage that no check has seen, plus facts the map flags (a place over 1,500 km from all of the
musician's other places). Facts it finds wrong become Wrong marks (review = true), which Claude's review
(review_wrong.py) then puts right where it can. Calibrated on Noah's 100 marked facts of Stages 1 and 2:
it caught all 4 wrong, and its 3 other disagreements were stricter readings that held up.

  python pipeline/auto_check.py run <stage>      prepare, run the checker (claude -p), apply, report
  (or the steps: prepare <stage> / apply <stage>)

Outputs: curation/artists/*.toml (Wrong marks), curation/core_claude/checked.json (facts seen by a check),
reports/stage-<n>-check.md.
"""
import glob
import gzip
import hashlib
import json
import math
import os
import random
import re
import subprocess
import sys
import tomllib
import unicodedata

sys.path.insert(0, os.path.dirname(__file__))
import core_read as C

ROOT = C.ROOT
IN = os.path.join(ROOT, "reading", "check", "in")
OUT = os.path.join(ROOT, "reading", "check", "out")
SEEN = os.path.join(ROOT, "curation", "core_claude", "checked.json")
SAMPLE, FLAGGED, PER_FILE = 200, 30, 25
PROMPT = """Read reading/CHECK.md and follow it exactly for every file in reading/check/in/. Write one
reading/check/out/<name>.json for each. When all are done, check every output parses as JSON with
python3, and stop."""
TOOLS = "Read,Write,Glob,Bash(python3:*),Bash(python:*),Bash(ls:*)"


def km(a, b):
    p = math.pi / 180
    x = math.sin((b[0] - a[0]) * p / 2) ** 2 + math.cos(a[0] * p) * math.cos(b[0] * p) * math.sin((b[1] - a[1]) * p / 2) ** 2
    return 12742 * math.asin(math.sqrt(min(1.0, x)))


def fid(q, f):
    t = f["qid"] or "name:" + f["label"].lower()
    return hashlib.sha1(f"{q}|{f['kind']}|{f['role']}|{t}".encode()).hexdigest()[:16]


def identified():
    p = os.path.join(C.OUT, "core_identified.json")
    if os.path.exists(p):
        return json.load(open(p, encoding="utf-8"))
    raw = subprocess.run(["git", "show", "origin/identified:core_identified.json.gz"], cwd=ROOT, capture_output=True).stdout
    return json.loads(gzip.decompress(raw)) if raw else {}


def stage_qids(stage):
    q = json.load(open(os.path.join(ROOT, "curation", "reading_queue.json"), encoding="utf-8"))["queue"]
    return {m["qid"] for m in q if str(m.get("stage")) == str(stage)}


def prepare(stage):
    ident, qs = identified(), stage_qids(stage)
    seen = set(json.load(open(SEEN, encoding="utf-8"))) if os.path.exists(SEEN) else set()
    pop, flagged = [], []
    for q, r in ident.items():
        if q not in qs:
            continue
        places = [f for f in r["facts"] if f["kind"] == "place" and f.get("coord")]
        for f in r["facts"]:
            i = fid(q, f)
            if i in seen:
                continue
            case = {"id": i, "musician": r["subject"], "musician_qid": q, "kind": f["kind"], "role": f["role"],
                    "target": f["label"], "wikidata": f["qid"], "matched_how": f["how"], "coord": f.get("coord"),
                    "names_as_read": f.get("names"), "dates": f.get("dates"),
                    "sentences": [{"lang": s["lang"], "text": s["sentence"]} for s in f["sources"][:6]]}
            pop.append(case)
            if f in places and len(places) > 2 and f["how"] == "searched":
                d = min(km(f["coord"], o["coord"]) for o in places if o is not f)
                if d > 1500:
                    flagged.append(dict(case, flag=f"{int(d)} km from the musician's other places"))
    rng = random.Random(f"stage-{stage}")
    pick = rng.sample(pop, min(SAMPLE, len(pop)))
    ids = {c["id"] for c in pick}
    extra = [c for c in rng.sample(flagged, min(FLAGGED, len(flagged))) if c["id"] not in ids]
    os.makedirs(IN, exist_ok=True)
    os.makedirs(OUT, exist_ok=True)
    cases = [dict(c, sample="random") for c in pick] + [dict(c, sample="flagged") for c in extra]
    for n in range(0, len(cases), PER_FILE):
        json.dump(cases[n:n + PER_FILE], open(os.path.join(IN, f"{n // PER_FILE:03d}.json"), "w", encoding="utf-8"),
                  ensure_ascii=False, indent=0)
    print(f"stage {stage}: {len(pop)} facts not yet checked; {len(pick)} random and {len(extra)} flagged to check", flush=True)
    return len(cases)


def slug(s):
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", "-", s).strip("-")[:60] or "artist"


def mark(case, why, review=True):
    """A Wrong mark in the musician's curation file, as the app writes it, for Claude's review."""
    q = case["musician_qid"]
    files = glob.glob(os.path.join(ROOT, "curation", "artists", f"*--{q}.toml"))
    p = files[0] if files else os.path.join(ROOT, "curation", "artists", f"{slug(case['musician'])}--{q}.toml")
    target = case["wikidata"] or ""
    ref = target if ":" in target else f"wd:{target}"
    reason = json.dumps(f"Claude's stage check: {why}", ensure_ascii=False)
    if case["kind"] == "place":
        body = f'\n[[reject]]\nrole = "{case["role"]}"\nplace = "{ref}"   # {case["target"]}\nreason = {reason}\nreview = {"true" if review else "false"}\n'
    else:                                        # the readings' "family" is curation's "related"
        body = f'\n[[reject_connection]]\ntype = "{"related" if case["role"] == "family" else case["role"]}"\nartist = "{ref}"   # {case["target"]}\nreason = {reason}\nreview = {"true" if review else "false"}\n'
    if os.path.exists(p):
        t = tomllib.load(open(p, "rb"))
        dup = [r for r in t.get("reject", []) + t.get("reject_connection", [])
               if (r.get("place") or r.get("artist")) == ref and
               (r.get("role") or r.get("type")) in (case["role"], "related" if case["role"] == "family" else None)]
        if dup:
            return False
    head = "" if os.path.exists(p) else f"# {case['musician']}\nartist = \"wd:{q}\"\n"   # before open() creates the file
    open(p, "a", encoding="utf-8").write(head + body)
    return True


def apply(stage):
    cases = {c["id"]: c for p in glob.glob(os.path.join(IN, "*.json")) for c in json.load(open(p, encoding="utf-8"))}
    verdicts = {}
    for p in glob.glob(os.path.join(OUT, "*.json")):
        try:
            for v in json.load(open(p, encoding="utf-8")):
                verdicts[v["id"]] = v
        except (ValueError, OSError, KeyError, TypeError):
            print(f"  {os.path.basename(p)}: not usable", flush=True)
    rand = [c for c in cases.values() if c["sample"] == "random" and c["id"] in verdicts]
    flag = [c for c in cases.values() if c["sample"] == "flagged" and c["id"] in verdicts]
    wrong = [c for c in rand + flag if verdicts[c["id"]].get("verdict") == "wrong"]
    marked = sum(mark(c, verdicts[c["id"]].get("why", "")) for c in wrong if c["wikidata"])
    nw = sum(1 for c in rand if verdicts[c["id"]].get("verdict") == "wrong")
    n = len(rand)
    rate = nw / n if n else 0
    se = math.sqrt(rate * (1 - rate) / n) if n else 0
    seen = set(json.load(open(SEEN, encoding="utf-8"))) if os.path.exists(SEEN) else set()
    json.dump(sorted(seen | set(verdicts)), open(SEEN, "w", encoding="utf-8"), indent=0)
    os.makedirs(os.path.join(ROOT, "reports"), exist_ok=True)
    lines = [f"# Stage {stage}: Claude's check", "",
             f"{n} random facts checked: {n - nw} right, {nw} wrong — {rate:.1%} wrong (±{1.96 * se:.1%}).",
             f"{len(flag)} facts flagged by the map (far from the musician's other places) checked as well: "
             f"{sum(1 for c in flag if verdicts[c['id']].get('verdict') == 'wrong')} wrong.",
             f"{marked} Wrong marks written for Claude's review; {len(wrong) - marked} wrong facts have no Wikidata item "
             "to mark (an unidentified name) or were marked already.", "", "## Wrong", ""]
    for c in sorted(wrong, key=lambda c: (c["sample"], c["musician"])):
        lines.append(f"- {'(flagged) ' if c['sample'] == 'flagged' else ''}**{c['musician']}** — {c['role']} — "
                     f"{c['target']}: {verdicts[c['id']].get('why', '')}")
    open(os.path.join(ROOT, "reports", f"stage-{stage}-check.md"), "w", encoding="utf-8").write("\n".join(lines) + "\n")
    print("\n".join(lines[:5]), flush=True)


def run(stage):
    if not prepare(stage):                       # nothing matched for this stage yet: no report, so it is
        return                                   # checked on the next run instead of passed as empty
    cmd = ["claude", "-p", PROMPT, "--model", "opus", "--max-turns", "400", "--allowedTools", TOOLS]
    subprocess.run(cmd, cwd=ROOT)
    apply(stage)


if __name__ == "__main__":
    {"run": run, "prepare": prepare, "apply": apply}[sys.argv[1]](sys.argv[2])
