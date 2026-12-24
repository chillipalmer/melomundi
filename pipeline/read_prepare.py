"""Prepare the next batch of articles for Claude to read (.github/workflows/read.yml).

Takes musicians from curation/reading_queue.json that have no reading yet, downloads each article
(English plus the languages they were mentioned in), pins its revision in
curation/core_claude/revisions.json, and writes it as numbered sentences to reading/in/<Q>_<lang>.txt.
Usage: python pipeline/read_prepare.py [number of musicians, default 15]
"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
import core_read as C
import core_identify as I

READ = os.path.join(C.ROOT, "curation", "core_claude")
IN = os.path.join(C.ROOT, "reading", "in")


def reread(names):
    """Read again articles already read (new reading rules): same pinned revisions, readings replaced."""
    os.makedirs(IN, exist_ok=True)
    rev = json.load(open(os.path.join(READ, "revisions.json"), encoding="utf-8"))
    queue = {m["qid"]: m["label"] for m in json.load(open(os.path.join(C.ROOT, "curation", "reading_queue.json"),
                                                            encoding="utf-8"))["queue"]}
    for name in names:
        if not rev.get(name):
            continue
        qid, lang = name.split("_")
        sents = C.sentences_of(qid, lang)
        with open(os.path.join(IN, name + ".txt"), "w", encoding="utf-8") as fh:
            fh.write(f"# {queue.get(qid) or C.label(qid)} — {lang}.wikipedia\n\n")
            for s in sents:
                fh.write(f"[{s['n']}] {s['text']}\n")
        print(f"  {name}: {len(sents)} sentences, read again", flush=True)


def main(n=15):
    again = os.path.join(C.ROOT, "reading", "again")
    if os.path.exists(again):                            # one line per <Q>_<lang> to read again
        reread([l.strip() for l in open(again, encoding="utf-8") if l.strip() and not l.startswith("#")])
        return
    if n <= 0:                                           # identify again without reading anything new
        print("No new musicians this run.", flush=True)
        return
    queue = json.load(open(os.path.join(C.ROOT, "curation", "reading_queue.json"), encoding="utf-8"))["queue"]
    revpath = os.path.join(READ, "revisions.json")
    rev = json.load(open(revpath, encoding="utf-8"))
    os.makedirs(IN, exist_ok=True)
    skpath = os.path.join(READ, "skipped.json")
    skipped = json.load(open(skpath, encoding="utf-8")) if os.path.exists(skpath) else {}
    cache = I.load_cache()
    kp = os.path.join(READ, "keep_subjects.json")      # kept by hand although Wikidata disagrees
    keep = json.load(open(kp, encoding="utf-8")).get("keep", {}) if os.path.exists(kp) else {}
    skipped = {q: v for q, v in skipped.items() if q not in keep}
    taken = 0
    for m in queue:
        todo = [l for l in m["langs"] if f"{m['qid']}_{l}" not in rev]
        if not todo or m["qid"] in skipped:
            continue
        why = None if m["qid"] in keep else I.not_musician(cache, m["qid"])
        if why:                                          # never read; listed so it can be checked
            skipped[m["qid"]] = {"label": m["label"], "why": why}
            json.dump(skipped, open(skpath, "w", encoding="utf-8"), ensure_ascii=False, indent=1, sort_keys=True)
            print(f"  {m['qid']} {m['label']}: skipped, {why}", flush=True)
            continue
        for lang in todo:
            name = f"{m['qid']}_{lang}"
            try:
                sents = C.sentences_of(m["qid"], lang)
            except Exception as e:                       # keep going; this one is tried next time
                print(f"  {name}: {e}", flush=True)
                continue
            if not sents:
                rev[name] = None                         # no article in that language
                continue
            rev[name] = sents[0]["revid"]
            with open(os.path.join(IN, name + ".txt"), "w", encoding="utf-8") as fh:
                fh.write(f"# {m['label']} — {lang}.wikipedia\n\n")
                for s in sents:
                    fh.write(f"[{s['n']}] {s['text']}\n")
            print(f"  {name}: {len(sents)} sentences", flush=True)
        json.dump(rev, open(revpath, "w", encoding="utf-8"), indent=0, sort_keys=True)
        taken += 1
        if taken >= n:
            break
    json.dump(cache, open(I.CACHE, "w", encoding="utf-8"), ensure_ascii=False)
    left = sum(1 for m in queue if m["qid"] not in skipped and any(f"{m['qid']}_{l}" not in rev for l in m["langs"]))
    print(f"{taken} musicians prepared; {left} still to go.", flush=True)


if __name__ == "__main__":
    main(int(sys.argv[1]) if len(sys.argv) > 1 else 15)
