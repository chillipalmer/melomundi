"""Turn Claude's readings of books into facts and identify them (books are private: run this on the
private texts repository, never publish its outputs as they hold the books' sentences).

Reads <texts>/books/<slug>/{meta.json,sentences.jsonl} and <texts>/readings/<slug>__<part>.jsonl, works out
which musician each fact is about (its "who"), writes output/book_facts.jsonl and runs core_identify,
which writes output/book_identified.json and output/book_dropped.jsonl.
Usage: python pipeline/book_claude.py <texts folder>
"""
import glob
import json
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
import core_read as C
import core_identify as I


def musician(cache, it):
    return I.HUMAN in it.get("p31", []) and bool(I.MUSICIAN & set(it.get("p106", []))) \
        or bool(I.GROUP_CLASSES & set(it.get("p31", [])))


def resolve(cache, lang, names):
    """Each "who" name -> the Wikidata item of a musician or group of that name, or None."""
    names = sorted(names)
    for l in dict.fromkeys([lang, "en"]):
        I.exact(cache, l, names)
    for n in names:
        for l in dict.fromkeys([lang, "en"]):
            if not cache.get("exact", {}).get(f"{l}:{n}"):
                I.search(cache, l, n)
    cands = {n: list(dict.fromkeys(q for l in dict.fromkeys([lang, "en"]) for q in cache["search"].get(f"{l}:{n}", [])))
             for n in names}
    I.items(cache, [q for c in cands.values() for q in c])
    I.MUSICIAN.update(I.musical_occupations(cache, {o for c in cands.values() for q in c
                                                     for o in cache["items"].get(q, {}).get("p106", [])}))
    out = {}
    for n, c in cands.items():
        fits = [q for q in c if musician(cache, cache["items"].get(q, {}))
                and (q == cache.get("exact", {}).get(f"{lang}:{n}") or I.name_ok({"kind": "person", "name": n}, cache["items"][q]))]
        out[n] = fits[0] if fits else None
    return out


def main(root):
    cache = I.load_cache()
    facts, unknown = [], {}
    for d in sorted(glob.glob(os.path.join(root, "books", "*"))):
        slug = os.path.basename(d)
        meta = json.load(open(os.path.join(d, "meta.json"), encoding="utf-8"))
        sents = {}
        if os.path.exists(os.path.join(d, "sentences.jsonl")):
            sents = {r["n"]: r for r in map(json.loads, open(os.path.join(d, "sentences.jsonl"), encoding="utf-8"))}
        rows = [json.loads(l) for p in sorted(glob.glob(os.path.join(root, "readings", f"{slug}__*.jsonl")))
                for l in open(p, encoding="utf-8") if l.strip()]
        if not rows:
            continue
        lang = meta["lang"]
        who = resolve(cache, lang, {r.get("who", "").strip() for r in rows if r.get("who") and r.get("who") != meta.get("subject_name")})
        if meta.get("subject"):
            who[meta.get("subject_name")] = meta["subject"]
        json.dump(cache, open(I.CACHE, "w", encoding="utf-8"), ensure_ascii=False)
        for r in rows:
            w = (r.get("who") or meta.get("subject_name") or "").strip()
            q, s = who.get(w), sents.get(r.get("n"))
            name = str(r.get("base") or r.get("name", "")).strip()
            ok = r.get("role") in (C.PLACE_ROLES if r.get("kind") == "place" else C.RELATIONS)
            if not q:
                unknown[w] = unknown.get(w, 0) + 1
            if not (q and s and name and ok):
                continue
            facts.append({"qid": q, "subject": w, "lang": lang,
                          "url": f"book:{slug}#{s['n']} ({meta['title']}, {s['chapter']})",
                          "n": s["n"], "sentence": s["text"], "kind": r["kind"], "role": r["role"], "name": name,
                          "date": r.get("date", ""), "link": None, "latin": str(r.get("latin") or "").strip() or None, "musician": r.get("musician") is True, "status": "settled", "found_by": 1,
                          "readings": 1, "version": "claude-book-1"})
    os.makedirs(C.OUT, exist_ok=True)
    path = os.path.join(C.OUT, "book_facts.jsonl")
    with open(path, "w", encoding="utf-8") as fh:
        for f in facts:
            fh.write(json.dumps(f, ensure_ascii=False) + "\n")
    print(f"{len(facts)} facts from books; musicians not found in Wikidata: "
          + ", ".join(f"{k} ({v})" for k, v in sorted(unknown.items(), key=lambda x: -x[1])[:30]), flush=True)
    if facts:
        I.main(path, prefix="book")


if __name__ == "__main__":
    main(sys.argv[1])
