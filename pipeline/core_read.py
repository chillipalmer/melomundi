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
RELATIONS = ["student_of", "teacher_of", "influenced_by", "influenced", "collaborated", "played_with",
             "member_of", "has_member", "performed_work_by", "work_performed_by", "family"]

INSTRUCTIONS = """You read one sentence from the Wikipedia article about a musician or group, S, and list what the sentence states about S.

The article is about S: "he", "she", "they", a surname alone, or a sentence with no named subject usually means S. The sentence before is given only to tell who "he" or "she" is; list only what the given sentence states.

Places: every place the sentence puts S in, as {"role", "place", "date"}:
- role: "born", "died", "lived" (lived, grew up, moved to, settled, was based as a person), "studied" (school, conservatory, university, or studied music in a city), "active" (worked, held a post, taught, ran a venue or school there), "performed" (a named concert, tour stop, residency or venue), "recorded", "composed", and for a group "formed" or "based".
- place: as written in the sentence, the most specific one (a venue, street or neighbourhood rather than the city). Not a country or city mentioned only as a nationality, a language, a name of something, or where someone else did something.
- date: the date or years as written, or "".

People: every person or group the sentence links S to, as {"name", "relation", "date"}:
- "student_of": S studied with, took lessons from, trained under, was coached or mentored by them, or was their pupil or apprentice. "Disciple of" alone means influenced_by, except in traditions where discipleship is formal study (Indian classical, Japanese 弟子/門下/師事, Portuguese and Spanish "discípulo").
- "teacher_of": S taught, coached or mentored them as a student.
- "influenced_by" / "influenced": S was influenced by, admired or followed them / they were influenced by S, without teaching.
- "collaborated": S and they are credited on the same work: co-wrote or composed it together, lyricist and composer, arranged or produced, a duet, a shared album, a credited featured artist.
- "played_with": performed together without a shared credit: on stage, on tour, in the same band or orchestra, accompanied, session work.
- "member_of" / "has_member": S was a member of the group / they were a member of S (a group).
- "performed_work_by" / "work_performed_by": S performed or recorded their work without working on it together / they performed or recorded S's work.
- "family": a relative.
- name: as written in the sentence. date: as written, or "".

Not a fact: wishes, requests, rumours, negations ("never studied with"), self-taught, and statements about other people that don't involve S.
Use only what the sentence states, not what you know.

Reply in JSON only: {"reason": "a few words", "places": [...], "people": [...]}"""

SCHEMA = {
    "type": "object",
    "properties": {
        "reason": {"type": "string"},
        "places": {"type": "array", "items": {"type": "object", "properties": {
            "role": {"type": "string", "enum": PLACE_ROLES}, "place": {"type": "string"},
            "date": {"type": "string"}}, "required": ["role", "place", "date"]}},
        "people": {"type": "array", "items": {"type": "object", "properties": {
            "name": {"type": "string"}, "relation": {"type": "string", "enum": RELATIONS},
            "date": {"type": "string"}}, "required": ["name", "relation", "date"]}},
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


def facts(ans, s):
    """The facts in one reading, as {key: fact}."""
    out = {}
    for p in ans.get("places") or []:
        if p.get("role") in PLACE_ROLES and str(p.get("place", "")).strip():
            k = ("place", p["role"], key(p["place"], s["links"]))
            out[k] = {"kind": "place", "role": p["role"], "name": p["place"].strip(), "date": p.get("date", "")}
    for p in ans.get("people") or []:
        if p.get("relation") in RELATIONS and str(p.get("name", "")).strip():
            k = ("person", p["relation"], key(p["name"], s["links"]))
            out[k] = {"kind": "person", "role": p["relation"], "name": p["name"].strip(), "date": p.get("date", "")}
    return out


def ask(model, s, subject, think=False):
    prompt = (f"S: {subject}\nLanguage: {s['lang']}\n" + (f"Sentence before: {s['before']}\n" if s["before"] else "") +
              f"Sentence: {s['text']}")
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
            try:
                ans = ask(model, s, subjects[s["qid"]], think)
            except OSError as e:
                sys.exit(f"\nOllama stopped answering ({e}). Run the command again to carry on.")
            fh.write(json.dumps({"id": s["id"], "answer": ans}, ensure_ascii=False) + "\n")
            fh.flush()
            done[s["id"]] = ans
            print(f"\r  {i}/{len(todo)}  about {(time.time() - t0) / i * (len(todo) - i) / 60:.0f} min left   ",
                  end="", flush=True)
    return done


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", help="one Wikidata item, e.g. Q1631 (a trial)")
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
        core = {args.only: core[args.only]}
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
    print(f"{len(sents)} sentences in all.")

    a = run_pass(FIRST, FIRST, sents, subjects)
    b = run_pass(SECOND, SECOND, sents, subjects)
    split = [s for s in sents if set(facts(a[s["id"]], s)) != set(facts(b[s["id"]], s))]
    c = run_pass(FIRST + "+think", FIRST, split, subjects, think=True) if split else {}

    counts = {"settled": 0, "uncertain": 0}
    with open(os.path.join(OUT, "core_facts.jsonl"), "w", encoding="utf-8") as fh:
        for s in sents:
            readings = [facts(a[s["id"]], s), facts(b[s["id"]], s)] + ([facts(c[s["id"]], s)] if s["id"] in c else [])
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
