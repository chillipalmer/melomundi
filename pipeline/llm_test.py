"""Can a local language model read teacher/student statements better than the extraction rules?

  python3 pipeline/llm_test.py                     # default model
  python3 pipeline/llm_test.py --model qwen3:30b   # another Ollama model
  python3 pipeline/llm_test.py --limit 20          # quick trial on 20 cards

Needs Python 3.11+ and Ollama (https://ollama.com) running on this computer, with the model
pulled (`ollama pull qwen3:14b`). Nothing else: no API key, no pip packages.

The test set is every teacher/student card already judged in link review, as written into
curation/artists/: [[connection]] blocks are cards Noah accepted, [[reject_connection]]
blocks ("Rejected in link review") are cards he rejected. Each card is a sentence plus two
people. The rules proposed every one of these cards, so the rules scored
accepted / total on them at the time.

The model gets the sentence and both names (English and, from Wikidata, in the article's
language) and says what the sentence states about A and B. It is right on an accepted card
when it gives exactly the accepted relation, and right on a rejected card when it does not
give the rejected one. The summary reads the model as a filter on the rules' cards: how many
good links it would have kept, how many bad ones it would have let through.

Writes output/llm_test_<model>.md with every disagreement, for reading through.
"""
import argparse
import glob
import json
import os
import re
import sys
import time
import tomllib
import unicodedata
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.join(HERE, "..")
ARTISTS = os.path.join(ROOT, "curation", "artists")
OUT = os.path.join(ROOT, "output")
LABEL_CACHE = os.path.join(OUT, "llm_test_labels.json")
OLLAMA = os.environ.get("OLLAMA_HOST", "http://localhost:11434").rstrip("/")
KINDS = ("student_of", "teacher_of")

INSTRUCTIONS = """You read one sentence from a biography of musician A and say what it states about A and another musician, B.

The article is about A: "he", "she" or a sentence with no named subject usually means A.
A name may appear in another script or spelling.

First, in "reason", say in a few words who did what to whom, naming the people.
Then list in "teaching" every teacher-learner pair the sentence states, whoever they are. Write each person as "A", "B", or their name if they are someone else.
Teaching means: studied with, took lessons from, trained under, was taught, coached, guided or mentored by, was a pupil, apprentice or student (門下生, 弟子) of.
A sentence may list several teachers; list each pair. "C, who also taught D" adds the pair C taught D.

Not teaching:
- "Disciple of" or "follower of" with no teaching word nearby (that is influence), except Japanese 弟子/門下/師事, Indian gharana discipleship and Portuguese or Spanish "discípulo", which are teaching.
- Studying, rehearsing or playing a piece of music together with someone.
- Wishes and requests ("hoped to", "asked to become a pupil"), negation, self-taught.
- Performing or teaching someone's compositions.

Then "influence": true if the sentence says A was influenced by, admired, imitated or followed B, without B teaching A.
Then "collaborated": true if A and B are both credited on the same work: they composed or wrote it together (including lyricist and composer), one arranged or produced the other's record, or they released it jointly (a duet, a shared album, a credited featured or guest artist). A sentence that just says A "collaborated with" B counts, unless it says how and that is something else.
Then "played_with": true if A and B performed together without a shared credit: on stage, on tour, in the same band or orchestra, as accompanist, or as a session musician on the other's record.
Then "performed": every pair where one person performed or recorded a work written by the other, without working on it together, as {"performer": ..., "author": ...}. Singers who recorded a songwriter's song belong here.
Then "other": true if A and B are linked some other way (family, met, same generation or movement, listed together).
Use only what the sentence states, not what you know about these people.

Reply in JSON only, fields in this order: {"reason": "...", "teaching": [{"teacher": "...", "learner": "..."}], "influence": false, "collaborated": false, "played_with": false, "performed": [{"performer": "...", "author": "..."}], "other": false, "confidence": 0.0-1.0}"""

SCHEMA = {
    "type": "object",
    "properties": {
        "reason": {"type": "string"},
        "teaching": {"type": "array", "items": {
            "type": "object",
            "properties": {"teacher": {"type": "string"}, "learner": {"type": "string"}},
            "required": ["teacher", "learner"]}},
        "influence": {"type": "boolean"},
        "collaborated": {"type": "boolean"},
        "played_with": {"type": "boolean"},
        "performed": {"type": "array", "items": {
            "type": "object",
            "properties": {"performer": {"type": "string"}, "author": {"type": "string"}},
            "required": ["performer", "author"]}},
        "other": {"type": "boolean"},
        "confidence": {"type": "number"},
    },
    "required": ["reason", "teaching", "influence", "collaborated", "played_with", "performed", "other", "confidence"],
}


STOP = {"de", "da", "do", "dos", "das", "del", "la", "el", "los", "van", "von", "der", "the", "and", "y", "e", "di", "le"}
SELF = {"a", "he", "she", "him", "her", "they", "subject", "él", "ella", "ele"}


def _fold(x):
    x = unicodedata.normalize("NFKD", str(x)).lower()
    return "".join(ch for ch in x if not unicodedata.combining(ch))


def _tokens(x):
    return {w for w in re.findall(r"\w+", _fold(x)) if len(w) > 2 and w not in STOP}


def who(x, card, labels):
    """Which of A and B a name the model wrote refers to: the model often writes names, not letters."""
    x = str(x or "").strip()
    if x in ("A", "B"):
        return x
    if _fold(x) in SELF:
        return "A"
    score = {}
    latin = bool(re.search(r"[A-Za-z]", x))
    for key in ("a", "b"):
        names = [card[f"{key}_name"], *(labels.get(card[key][3:]) or {}).values()]
        tx, best = _tokens(x), 0
        for n in names:
            if latin:
                # "Scaramuzza" or "Kalyanji" may shorten the full name; a different person who only
                # shares a surname ("Rahat Fateh Ali Khan", "Hassan Kamkar") must not match
                if tx and tx == _tokens(n):
                    best = max(best, 100)          # the exact name beats a shortening of another
                elif tx and tx <= _tokens(n):
                    best = max(best, len(tx))
            else:
                fx, fn = _fold(x).replace(" ", ""), _fold(n).replace(" ", "")
                if len(fx) >= 2 and len(fn) >= 2 and not re.search(r"[a-z]", fn) and (fx in fn or fn in fx):
                    best = max(best, 2)
        score[key.upper()] = best
    top = max(score, key=score.get)
    return top if score[top] and score["A"] != score["B"] else None


def relation(ans, card=None, labels=None):
    """The model lists teacher-learner pairs; the A-B direction is worked out here, not by the model."""
    pairs = set()
    for p in ans.get("teaching") or []:
        t, l = p.get("teacher", ""), p.get("learner", "")
        if card is not None:
            t, l = who(t, card, labels or {}), who(l, card, labels or {})
        pairs.add((t, l))
    if ("B", "A") in pairs:
        return "student_of"
    if ("A", "B") in pairs:
        return "teacher_of"
    if ans.get("collaborated"):
        return "collaborated"
    if ans.get("played_with"):
        return "played_with"
    works = set()
    for p in ans.get("performed") or []:
        w, a = p.get("performer", ""), p.get("author", "")
        if card is not None:
            w, a = who(w, card, labels or {}), who(a, card, labels or {})
        works.add((w, a))
    if ("A", "B") in works:
        return "performed_work_by"
    if ("B", "A") in works:
        return "work_performed_by"
    if ans.get("influence"):
        return "influenced_by"
    return "other" if ans.get("other") else "none"


def cases():
    """The judged teacher/student cards, from curation/artists/."""
    out = []
    for path in sorted(glob.glob(os.path.join(ARTISTS, "*--Q*.toml"))):
        text = open(path, encoding="utf-8").read()
        name = (re.match(r"#\s*(.+)", text) or [None, ""])[1].strip()
        comments = dict(re.findall(r'artist\s*=\s*"(wd:Q\d+)"\s*#\s*(.+)', text))
        data = tomllib.loads(text)
        for head, verdict in (("connection", "accept"), ("reject_connection", "reject")):
            for b in data.get(head, []):
                if b.get("type") not in KINDS:
                    continue
                if verdict == "reject" and b.get("reason") != "Rejected in link review":
                    continue
                src = next((s for s in b.get("sources") or [] if s.get("quote")), None)
                if not src:
                    continue
                m = re.match(r"https://(\w+)\.wikipedia", src.get("url", ""))
                out.append({
                    "a": data["artist"], "a_name": name,
                    "b": b["artist"], "b_name": comments.get(b["artist"], "").strip(),
                    "type": b["type"], "verdict": verdict,
                    "lang": m[1] if m else "en", "quote": src["quote"], "url": src.get("url", ""),
                })
    return out


def native_labels(cards):
    """Each person's name in the article's language, from Wikidata (cached in output/)."""
    cache = json.load(open(LABEL_CACHE, encoding="utf-8")) if os.path.exists(LABEL_CACHE) else {}
    ids = sorted({c[k][3:] for c in cards for k in ("a", "b")} - set(cache))
    for i in range(0, len(ids), 50):
        q = urllib.parse.urlencode({"action": "wbgetentities", "ids": "|".join(ids[i:i + 50]),
                                    "props": "labels", "format": "json"})
        req = urllib.request.Request(f"https://www.wikidata.org/w/api.php?{q}",
                                     headers={"User-Agent": "melomundi-llm-test/1.0 (github.com/chillipalmer/melomundi)"})
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                ents = json.load(r).get("entities", {})
        except OSError as e:
            print(f"  (Wikidata names unavailable: {e}; going on with English names only)")
            break
        for qid, e in ents.items():
            cache[qid] = {lang: v["value"] for lang, v in (e.get("labels") or {}).items()}
    os.makedirs(OUT, exist_ok=True)
    json.dump(cache, open(LABEL_CACHE, "w", encoding="utf-8"), ensure_ascii=False)
    return cache


def names(card, key, labels):
    eng = card[f"{key}_name"]
    nat = (labels.get(card[key][3:]) or {}).get(card["lang"])
    return f"{eng} ({nat})" if nat and nat != eng else (eng or nat or card[key])


def ask(model, card, labels, think=False):
    prompt = (f"Sentence ({card['lang']}): {card['quote']}\n\n"
              f"A: {names(card, 'a', labels)}\nB: {names(card, 'b', labels)}")
    body = {"model": model, "stream": False, "format": SCHEMA, "think": think,
            "options": {"temperature": 0},
            "messages": [{"role": "system", "content": INSTRUCTIONS}, {"role": "user", "content": prompt}]}
    req = urllib.request.Request(f"{OLLAMA}/api/chat", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=1800 if think else 600) as r:
        msg = json.load(r)["message"]["content"]
    try:
        ans = json.loads(msg)
    except json.JSONDecodeError:
        ans = {"teaching": [], "confidence": 0, "reason": f"unreadable reply: {msg[:80]}"}
    ans["relation"] = relation(ans, card, labels)
    return ans


def right(card, ans):
    rel = ans.get("relation")
    return rel == card["type"] if card["verdict"] == "accept" else rel != card["type"]


def pct(n, d):
    return f"{100 * n / d:.0f}% ({n}/{d})" if d else "–"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default="qwen3:14b")
    ap.add_argument("--limit", type=int, default=0)
    args = ap.parse_args()

    try:
        with urllib.request.urlopen(f"{OLLAMA}/api/tags", timeout=5) as r:
            have = [m["name"] for m in json.load(r).get("models", [])]
    except OSError:
        sys.exit("Ollama isn't running. Open the Ollama app (or run `ollama serve`) and try again.")
    if args.model not in have and f"{args.model}:latest" not in have:
        sys.exit(f"Model {args.model} isn't downloaded. Run:  ollama pull {args.model}")

    cards = cases()
    if args.limit:
        cards = cards[:args.limit]
    labels = native_labels(cards)
    n_acc = sum(c["verdict"] == "accept" for c in cards)
    print(f"{len(cards)} judged teacher/student cards ({n_acc} accepted, {len(cards) - n_acc} rejected); model {args.model}\n")

    results, t0 = [], time.time()
    for i, c in enumerate(cards, 1):
        ans = ask(args.model, c, labels)
        ok = right(c, ans)
        results.append((c, ans, ok))
        print(f"\r  {i}/{len(cards)}", end="", flush=True)
    secs = time.time() - t0

    summary = []

    def say(*xs):
        line = " ".join(str(x) for x in xs)
        print(line)
        summary.append(line.strip("\n"))

    # The model as a filter on the rules' proposals: it keeps a card when it gives the card's relation.
    acc = [r for r in results if r[0]["verdict"] == "accept"]
    rej = [r for r in results if r[0]["verdict"] == "reject"]
    kept_good = sum(r[1].get("relation") == r[0]["type"] for r in acc)
    kept_bad = sum(r[1].get("relation") == r[0]["type"] for r in rej)
    kept = kept_good + kept_bad
    say(f"\n\nIf the model had checked the rules' cards before you saw them:")
    say(f"  good links kept:     {kept_good} of {len(acc)}  ({100 * kept_good / max(len(acc), 1):.0f}%)")
    say(f"  bad links let through: {kept_bad} of {len(rej)}")
    say(f"  so the cards you'd see would be {pct(kept_good, kept)} right")
    say(f"\nCompare: the rules' cards were {pct(len(acc), len(results))} right when proposed,")
    say("and 87% right in the latest review round (fresh cards).")
    say("Both the rules and the model's instructions have now been tuned on these cards.")
    dumb_good = sum(r[0]["type"] == "student_of" for r in acc)
    dumb_all = dumb_good + sum(r[0]["type"] == "student_of" for r in rej)
    say(f"A model that always answered student_of would score {pct(dumb_good, dumb_all)}: "
          "the bar to beat is above that.")
    by_lang = {}
    for c, ans, _ in results:
        by_lang.setdefault(c["lang"], []).append(c["verdict"] == "accept" and ans.get("relation") == c["type"]
                                                 or c["verdict"] == "reject" and ans.get("relation") != c["type"])
    say("Agreement with you by language: " + ", ".join(f"{k} {pct(sum(v), len(v))}" for k, v in sorted(by_lang.items())))
    sure = [r for r in results if r[1].get("relation") == r[0]["type"] and r[1].get("confidence", 0) >= 0.8]
    if sure:
        say(f"Kept with confidence >= 0.8: {len(sure)} cards, {pct(sum(r[0]['verdict'] == 'accept' for r in sure), len(sure))} right")
    say(f"Time: {secs / 60:.1f} min ({secs / max(len(results), 1):.1f} s a card)")

    os.makedirs(OUT, exist_ok=True)
    report = os.path.join(OUT, f"llm_test_{re.sub(r'[^A-Za-z0-9._-]', '_', args.model)}.md")
    with open(report, "w", encoding="utf-8") as fh:
        fh.write(f"# Model {args.model}: test against link review\n\n```\n" + "\n".join(summary) + "\n```\n\n## Disagreements\n\n")
        for c, ans, ok in results:
            if ok:
                continue
            said = "accepted" if c["verdict"] == "accept" else "rejected"
            fh.write(f"### {c['a_name']} → {c['b_name']}\n\n"
                     f"- You {said}: **{c['type']}**\n"
                     f"- Model: **{ans.get('relation')}** (pairs {', '.join(p.get('teacher', '?') + '→' + p.get('learner', '?') for p in ans.get('teaching') or []) or 'none'}, "
                     f"{ans.get('confidence')}): {ans.get('reason')}\n"
                     f"- Sentence ({c['lang']}): {c['quote']}\n- {c['url']}\n\n")
    with open(report[:-3] + ".jsonl", "w", encoding="utf-8") as fh:
        for c, ans, ok in results:
            fh.write(json.dumps({"card": c, "answer": ans, "agrees": ok}, ensure_ascii=False) + "\n")
    print(f"Summary and disagreements written to {os.path.relpath(report, ROOT)}")


if __name__ == "__main__":
    main()
