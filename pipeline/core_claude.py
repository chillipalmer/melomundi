"""Turn Claude's readings of the core articles (curation/core_claude/<Q>_<lang>.jsonl) into
output/core_facts.jsonl, then identify them with core_identify.

Each reading line is {"n": sentence number, "kind": "place"|"person", "role", "name", "date"}, with the
same sentence numbering as core_read.sentences_of. Every fact counts as settled (one careful reader).
"""
import glob
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(__file__))
import core_read as C

DIR = os.path.join(C.ROOT, "curation", "core_claude")
VERSION = "claude-sonnet-1"


def named(x, text):
    """The name is in the sentence, allowing for case endings (Θεοδωράκης / Θεοδωράκη, Москва / в Москве):
    every word of four letters or more must appear with at most its last two letters changed."""
    t = C.fold(text)
    if C.fold(x) in t:
        return True
    words = [w for w in re.findall(r"\w+", C.fold(x)) if len(w) >= 4]
    return bool(words) and all(w[:max(3, len(w) - 2)] in t for w in words)


def main():
    core = {k: v for k, v in json.load(open(C.CORE, encoding="utf-8")).items() if not k.startswith("_")}
    queue = json.load(open(os.path.join(C.ROOT, "curation", "reading_queue.json"), encoding="utf-8"))["queue"]
    subjects = {q: C.label(q) for q in core} | {m["qid"]: m["label"] for m in queue}
    # names as written with grammatical endings ("Bécsben", "in Vienna") -> the form an article title has;
    # null: not a specific place or person ("színházban", "in a theatre")
    base = json.load(open(os.path.join(DIR, "base_names.json"), encoding="utf-8"))
    out, bad = [], 0
    for path in sorted(glob.glob(os.path.join(DIR, "*.jsonl"))):
        q, lang = os.path.basename(path)[:-6].split("_")
        if q not in subjects:
            continue
        sents = {s["n"]: s for s in C.sentences_of(q, lang)}
        seen = set()
        for line in open(path, encoding="utf-8"):
            if not line.strip():
                continue
            r = json.loads(line)
            s = sents.get(r.get("n"))
            name = str(r.get("base") or r.get("name", "")).strip()
            if r.get("kind") == "place" and re.search(r"\d", str(r.get("name", ""))) and not re.search(r"\d", name):
                name = str(r["name"]).strip()        # an address keeps its house number
            if name in base.get(lang, {}) and not (re.search(r"\d", name) and r.get("kind") == "place"):
                if not base[lang][name]:
                    bad += 1
                    continue
                name = base[lang][name]
            # the reader sometimes gives a neighbouring sentence's number (long articles, lists): when the
            # name is not in that sentence, the nearest sentence within twelve that has it holds the fact (long
            # discography lists drift furthest);
            # the one just before also keeps the sentence given ("He worked there from 1971 to 1979.")
            shown = ""
            if s and not any(named(x, s["text"]) for x in {name, str(r.get("name", "")).strip()} if x):
                for d in [x for i in range(1, 13) for x in (-i, i)]:
                    t = sents.get(r["n"] + d)
                    if t and any(C.fold(x) in C.fold(t["text"]) for x in {name, str(r.get("name", "")).strip()} if x):
                        shown = t["text"] + " " + s["text"] if d == -1 else ""
                        s = t
                        break
            ok_role = r.get("role") in (C.PLACE_ROLES if r.get("kind") == "place" else C.RELATIONS)
            if not s or not name or not ok_role or name.lower() in ("s", subjects[q].lower()):
                bad += 1
                continue
            # a place must be the whole link ("Bayreuth" is not the link "Bayreuth Festival");
            # a person may be part of one ("Czerny" in "Carl Czerny")
            links = s["links"] if r["kind"] == "person" else [
                lk for lk in s["links"] if C.fold(name) in (C.fold(lk["shown"]), C.fold(lk["title"]))]
            k = (s["n"], r["kind"], r["role"], C.key(name, links))
            if k in seen:
                continue
            seen.add(k)
            link = k[3][5:] if k[3].startswith("link:") else None
            out.append({"qid": q, "subject": subjects[q], "lang": lang,
                        "url": f"https://{lang}.wikipedia.org/w/index.php?oldid={s['revid']}",
                        "n": s["n"], "sentence": shown or s["text"], "kind": r["kind"], "role": r["role"], "name": name,
                        "date": r.get("date", ""), "link": link, "latin": str(r.get("latin") or "").strip() or None, "musician": r.get("musician") is True, "status": "settled", "found_by": 1,
                        "readings": 1, "version": VERSION})
    os.makedirs(C.OUT, exist_ok=True)
    with open(os.path.join(C.OUT, "core_facts.jsonl"), "w", encoding="utf-8") as fh:
        for f in out:
            fh.write(json.dumps(f, ensure_ascii=False) + "\n")
    print(f"{len(out)} facts from Claude's readings ({bad} unusable lines skipped).", flush=True)
    import core_identify
    core_identify.main()


if __name__ == "__main__":
    main()
