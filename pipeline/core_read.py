"""Read the core musicians' full Wikipedia articles with two local language models.

  cd ~/melomundi && git pull && python3 pipeline/core_read.py

For each musician in curation/core.json, in each listed language edition:
1. downloads the article (Wikidata gives the title in each language) and keeps a copy in
   output/core_docs/;
2. splits it into sentences and has qwen3:30b and qwen3:14b each read every sentence (with the
   sentence before it, for "he" and "she"): every place the sentence puts the musician in (born,
   lived, studied, worked, performed, recorded, composed, died; for a group formed and based) with
   any date, and every person it links them to and how;
3. where the two disagree about a sentence, qwen3:30b reads it again with step-by-step reasoning;
   a fact that two of the three readings find is "settled", one found by only one is "uncertain".

Writes output/core_facts.jsonl (one fact per line, with its sentence) and output/core_summary.md.
Places and people are kept as written; a name that is a link in the article keeps the link's
title, which identifies it. Progress is saved after every sentence: run it again to carry on.
Needs Ollama with qwen3:30b and qwen3:14b. No API key.
"""
import argparse
import hashlib
import json
import os
import re
import sys
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import extract  # noqa: E402
import wikitext  # noqa: E402

ROOT = os.path.dirname(HERE)
OUT = os.path.join(ROOT, "output")
DOCS = os.path.join(OUT, "core_docs")
CORE = os.path.join(ROOT, "curation", "core.json")
OLLAMA = os.environ.get("OLLAMA_HOST", "http://localhost:11434").rstrip("/")
UA = {"User-Agent": "melomundi-core-read/1.0 (github.com/chillipalmer/melomundi)"}
FIRST, SECOND = "qwen3:30b", "qwen3:14b"

PLACE_ROLES = ["born", "died", "lived", "studied", "active", "performed", "recorded", "composed", "formed", "based"]
PAIR_RELATIONS = ["taught", "influenced", "collaborated_with", "played_with", "member_of", "performed_work_of",
                  "related_to", "other"]
RELATIONS = ["student_of", "teacher_of", "influenced_by", "influenced", "collaborated", "played_with",
             "member_of", "has_member", "performed_work_by", "work_performed_by", "family"]

INSTRUCTIONS = """You read one sentence from the Wikipedia article about a musician or group, S, and list what the sentence states about S.

The article is about S: "he", "she", "they", a surname alone, or a sentence with no named subject usually means S. The sentence before is given only to tell who "he" or "she" is; list only what the given sentence states, and only about S. Something a relative, teacher or friend of S did is not about S.

First, in "reason", say in a few words who did what in the sentence.

Places: every geographic place the sentence puts S in, as {"place", "role", "date"}.
- place: a named country, region, city, town, neighbourhood, street, or a building or venue (a concert hall, church, club, conservatory, studio, house). As written, the most specific one. Never a person, an event, a work, a newspaper, an organisation without a building, or an unnamed thing ("a monastery", "his cell", "the concert platform").
- role: "born", "died" (only S's own death), "lived" (lived, grew up, moved to, settled, spent a period there), "studied" (studied at or in), "active" (worked, held a post, taught, directed there), "performed" (a concert, tour or residency there), "recorded", "composed", and for a group "formed" or "based".
- date: as written, or "".

People: every link the sentence states between S and another person or group, as {"from", "relation", "to", "date"}. "from" and "to" are "S" or the other's name as written.
- "taught": from taught, coached or trained to as a student ("Czerny taught Liszt": from Czerny, to S). Studying with, taking lessons from, or being the pupil of someone is that someone teaching S. "Disciple of" means taught only with a teaching word nearby or in traditions where discipleship is formal study (Indian classical, Japanese 弟子/門下/師事, Portuguese and Spanish "discípulo"); otherwise it is "influenced".
- "influenced": from influenced to, or to admired, imitated or followed from's style, without teaching.
- "collaborated_with": both are credited on the same work: wrote or composed it together, lyricist and composer, arranged or produced it, a duet or shared album, a credited featured artist.
- "played_with": performed together without a shared credit: on stage, on tour, in the same band or orchestra, accompanied, session work.
- "member_of": from was a member of the group to.
- "performed_work_of": from performed, conducted, recorded or arranged a work written by to, without writing it together.
- "related_to": family, by blood or marriage.
- "other": any other link: met, friend, rival, lover, patron, employer, dedicated a work to, reviewed, attended a performance by, wrote about, corresponded with. Use "other" whenever none of the above is stated.
- date: as written, or "".

Not a fact: wishes, requests, plans, rumours, negations ("never studied with"), self-taught.
Use only what the sentence states, not what you know.

Reply in JSON only: {"reason": "...", "places": [...], "people": [...]}"""

SCHEMA = {
    "type": "object",
    "properties": {
        "reason": {"type": "string"},
        "places": {"type": "array", "items": {"type": "object", "properties": {
            "place": {"type": "string"}, "role": {"type": "string", "enum": PLACE_ROLES},
            "date": {"type": "string"}}, "required": ["place", "role", "date"]}},
        "people": {"type": "array", "items": {"type": "object", "properties": {
            "from": {"type": "string"}, "relation": {"type": "string", "enum": PAIR_RELATIONS},
            "to": {"type": "string"}, "date": {"type": "string"}}, "required": ["from", "relation", "to", "date"]}},
    },
    "required": ["reason", "places", "people"],
}
VERSION = hashlib.sha1((INSTRUCTIONS + json.dumps(SCHEMA)).encode()).hexdigest()[:10]


def get_json(url, tries=6):
    """Wikimedia asks for a pause between requests and refuses bursts (429): wait and retry."""
    for i in range(tries):
        time.sleep(1)
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=120) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            if e.code not in (429, 500, 502, 503, 504) or i == tries - 1:
                raise
            wait = int(e.headers.get("Retry-After") or 0) or 5 * 2 ** i
        except (urllib.error.URLError, TimeoutError) as e:
            if i == tries - 1:
                raise
            wait = 5 * 2 ** i
        print(f"  (Wikipedia busy; trying again in {wait} s)")
        time.sleep(wait)


def article(qid, lang):
    """(title, revision id, wikitext) of the musician's article in one language, cached."""
    path = os.path.join(DOCS, f"{qid}_{lang}.json")
    if os.path.exists(path):
        d = json.load(open(path, encoding="utf-8"))
        return d["title"], d["revid"], d["text"]
    ent = get_json("https://www.wikidata.org/w/api.php?" + urllib.parse.urlencode(
        {"action": "wbgetentities", "ids": qid, "props": "sitelinks|labels", "format": "json"}))["entities"][qid]
    site = (ent.get("sitelinks") or {}).get(f"{lang}wiki")
    if not site:
        return None
    title = site["title"]
    pages = get_json(f"https://{lang}.wikipedia.org/w/api.php?" + urllib.parse.urlencode(
        {"action": "query", "prop": "revisions", "rvprop": "ids|content", "rvslots": "main", "titles": title,
         "format": "json", "formatversion": 2, "redirects": 1}))["query"]["pages"]
    rev = pages[0]["revisions"][0]
    os.makedirs(DOCS, exist_ok=True)
    d = {"qid": qid, "lang": lang, "title": title, "revid": rev["revid"], "text": rev["slots"]["main"]["content"],
         "label": (ent.get("labels", {}).get("en") or {}).get("value") or title}
    json.dump(d, open(path, "w", encoding="utf-8"), ensure_ascii=False)
    return d["title"], d["revid"], d["text"]


def label(qid):
    path = os.path.join(DOCS, f"{qid}_en.json")
    if os.path.exists(path):
        return json.load(open(path, encoding="utf-8")).get("label")
    return qid


FAILED = []


def sentences_of(qid, lang):
    try:
        a = article(qid, lang)
    except (OSError, KeyError, IndexError) as e:
        FAILED.append(f"{qid} {lang}: {e}")
        return []
    if not a:
        return []
    title, revid, text = a
    out, prev = [], ""
    for n, s in enumerate(extract.sentences(extract.clean(text))):
        plain = re.sub(r"\s+", " ", wikitext.plain(s)).strip()
        if len(plain) < 20 or not re.search(r"\w{3}", plain):
            continue
        links = [{"title": sp["title"], "shown": plain[sp["pos"]:sp["end"]]} for sp in extract.spans(s, plain)]
        sid = hashlib.sha1(f"{qid}|{lang}|{plain}".encode()).hexdigest()[:16]
        out.append({"id": sid, "qid": qid, "lang": lang, "title": title, "revid": revid, "n": n,
                    "text": plain[:1500], "before": prev[-400:], "links": links})
        prev = plain
    return out


def fold(x):
    x = unicodedata.normalize("NFKD", str(x)).lower()
    return " ".join(re.findall(r"\w+", "".join(c for c in x if not unicodedata.combining(c))))


def key(name, links):
    """A link's title when the name is (part of) a link in the sentence, else the folded name."""
    f = fold(name)
    for lk in links:
        if f and (f == fold(lk["shown"]) or f == fold(lk["title"]) or f in fold(lk["shown"]) or fold(lk["shown"]) in f):
            return "link:" + lk["title"]
    return "name:" + f


UNNAMED = re.compile(r"^(a|an|the|his|her|their|its|this|that)\b", re.I)


def is_s(name, subject):
    """"S", or a shortening of the subject's own name ("Liszt" for Franz Liszt)."""
    f = fold(name)
    if f in ("s", "he", "she", "they", "him", "her", "them"):
        return True
    t, st = set(f.split()), set(fold(subject).split())
    return bool(t) and t <= st


def person_fact(p, subject):
    """A pair from the reading as S's link: (relation of S to the other, the other's name), or None."""
    rel, a, b = p.get("relation"), str(p.get("from", "")).strip(), str(p.get("to", "")).strip()
    sa, sb = is_s(a, subject), is_s(b, subject)
    if rel not in PAIR_RELATIONS or rel == "other" or sa == sb or not (a and b):
        return None
    other = b if sa else a
    return {
        "taught": "teacher_of" if sa else "student_of",
        "influenced": "influenced" if sa else "influenced_by",
        "collaborated_with": "collaborated", "played_with": "played_with", "related_to": "family",
        "member_of": "member_of" if sa else "has_member",
        "performed_work_of": "performed_work_by" if sa else "work_performed_by",
    }[rel], other


def facts(ans, s, subject):
    """The facts in one reading, as {key: fact}."""
    out = {}
    for p in ans.get("places") or []:
        name = str(p.get("place", "")).strip()
        if p.get("role") in PLACE_ROLES and name and not UNNAMED.match(name):
            k = ("place", p["role"], key(name, s["links"]))
            out[k] = {"kind": "place", "role": p["role"], "name": name, "date": p.get("date", "")}
    for p in ans.get("people") or []:
        pf = person_fact(p, subject)
        if pf:
            rel, name = pf
            k = ("person", rel, key(name, s["links"]))
            out[k] = {"kind": "person", "role": rel, "name": name, "date": p.get("date", "")}
    return out


def ask(model, s, subject, think=False):
    names = "; ".join(dict.fromkeys(lk["shown"] for lk in s["links"]))
    prompt = (f"S: {subject}\nLanguage: {s['lang']}\n" + (f"Sentence before: {s['before']}\n" if s["before"] else "") +
              f"Sentence: {s['text']}" + (f"\nLinked names in the sentence: {names}" if names else ""))
    body = {"model": model, "stream": False, "format": SCHEMA, "think": think, "options": {"temperature": 0},
            "messages": [{"role": "system", "content": INSTRUCTIONS}, {"role": "user", "content": prompt}]}
    req = urllib.request.Request(f"{OLLAMA}/api/chat", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=1800 if think else 600) as r:
        msg = json.load(r)["message"]["content"]
    try:
        return json.loads(msg)
    except json.JSONDecodeError:
        return {"reason": "unreadable reply", "places": [], "people": []}


def run_pass(tag, model, sents, subjects, think=False):
    path = os.path.join(OUT, f"core_{VERSION}_{tag.replace(':', '_')}.jsonl")
    done = {}
    if os.path.exists(path):
        for line in open(path, encoding="utf-8"):
            r = json.loads(line)
            done[r["id"]] = r["answer"]
    todo = [s for s in sents if s["id"] not in done]
    if not todo:
        return done
    print(f"\n{tag}: {len(todo)} sentences" + (f" ({len(done)} done earlier)" if done else ""))
    t0 = time.time()
    with open(path, "a", encoding="utf-8") as fh:
        for i, s in enumerate(todo, 1):
            for flag in ("STOP", "RESTART"):         # left by Claude to stop or reload the run remotely
                if os.path.exists(os.path.join(OUT, flag)):
                    sys.exit(f"\n{flag} file found: stopping.")
            try:
                ans = ask(model, s, subjects[s["qid"]], think)
            except OSError as e:
                sys.exit(f"\nOllama stopped answering ({e}). Run the command again to carry on.")
            fh.write(json.dumps({"id": s["id"], "answer": ans}, ensure_ascii=False) + "\n")
            fh.flush()
            done[s["id"]] = ans
            if i % 10 == 0:
                open(os.path.join(OUT, "status.txt"), "w").write(f"{tag}: {i}/{len(todo)} at {time.strftime('%H:%M')}\n")
            print(f"\r  {i}/{len(todo)}  about {(time.time() - t0) / i * (len(todo) - i) / 60:.0f} min left   ",
                  end="", flush=True)
    return done


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", help="one Wikidata item, e.g. Q1631 (a trial)")
    ap.add_argument("--lang", help="with --only: one language edition")
    ap.add_argument("--limit", type=int, default=0, help="read only the first N sentences (a trial)")
    args = ap.parse_args()
    try:
        with urllib.request.urlopen(f"{OLLAMA}/api/tags", timeout=5) as r:
            have = {m["name"] for m in json.load(r).get("models", [])}
    except OSError:
        sys.exit("Ollama isn't running. Open the Ollama app (or run `ollama serve`) and try again.")
    missing = [m for m in (FIRST, SECOND) if m not in have]
    if missing:
        sys.exit("Missing models. Run:  " + "  ".join(f"ollama pull {m}" for m in missing))

    core = {k: v for k, v in json.load(open(CORE, encoding="utf-8")).items() if not k.startswith("_")}
    if args.only:
        core = {args.only: [args.lang] if args.lang else core[args.only]}
    print("Downloading the articles…")
    sents, subjects = [], {}
    for qid, langs in core.items():
        got = []
        for lang in langs:
            ss = sentences_of(qid, lang)
            sents += ss
            if ss:
                got.append(f"{lang} {len(ss)}")
        subjects[qid] = label(qid)
        print(f"  {subjects[qid]}: " + (", ".join(got) or "no articles"))
    if FAILED:
        sys.exit("Some articles couldn't be downloaded, so nothing was read:\n  " + "\n  ".join(FAILED) +
                 "\nRun the command again in a few minutes; articles already downloaded are kept.")
    if args.limit:
        sents = sents[:args.limit]
    print(f"{len(sents)} sentences in all.")

    a = run_pass(FIRST, FIRST, sents, subjects)
    b = run_pass(SECOND, SECOND, sents, subjects)
    sub = lambda s: subjects[s["qid"]]
    split = [s for s in sents if set(facts(a[s["id"]], s, sub(s))) != set(facts(b[s["id"]], s, sub(s)))]
    c = run_pass(FIRST + "+think", FIRST, split, subjects, think=True) if split else {}

    counts = {"settled": 0, "uncertain": 0}
    with open(os.path.join(OUT, "core_facts.jsonl"), "w", encoding="utf-8") as fh:
        for s in sents:
            readings = [facts(a[s["id"]], s, sub(s)), facts(b[s["id"]], s, sub(s))] + (
                [facts(c[s["id"]], s, sub(s))] if s["id"] in c else [])
            for k in sorted({k for r in readings for k in r}):
                n = sum(k in r for r in readings)
                f = next(r[k] for r in readings if k in r)
                status = "settled" if n >= 2 else "uncertain"
                counts[status] += 1
                link = k[2][5:] if k[2].startswith("link:") else None
                fh.write(json.dumps({"qid": s["qid"], "subject": subjects[s["qid"]], "lang": s["lang"],
                                     "url": f"https://{s['lang']}.wikipedia.org/w/index.php?oldid={s['revid']}",
                                     "n": s["n"], "sentence": s["text"], **f, "link": link, "status": status,
                                     "found_by": n, "readings": len(readings), "version": VERSION},
                                    ensure_ascii=False) + "\n")
    lines = [f"# Core reading ({VERSION})", "", f"{len(sents)} sentences, {len(split)} read a third time.",
             f"Facts: {counts['settled']} settled (found by two of the readings), {counts['uncertain']} uncertain.", ""]
    print("\n\n" + "\n".join(lines))
    open(os.path.join(OUT, "core_summary.md"), "w", encoding="utf-8").write("\n".join(lines) + "\n")
    print("Facts written to output/core_facts.jsonl.")


if __name__ == "__main__":
    main()
