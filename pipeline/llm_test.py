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
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.join(HERE, "..")
ARTISTS = os.path.join(ROOT, "curation", "artists")
OUT = os.path.join(ROOT, "output")
LABEL_CACHE = os.path.join(OUT, "llm_test_labels.json")
OLLAMA = os.environ.get("OLLAMA_HOST", "http://localhost:11434").rstrip("/")
KINDS = ("student_of", "teacher_of")

INSTRUCTIONS = """You read one sentence from a biography and say what it states about two musicians, A and B.

Answer with the relation of A to B that the sentence itself states:
- "student_of": A studied with, took lessons from, was taught or trained by B, or was B's pupil or apprentice.
- "teacher_of": A taught, gave lessons to, trained or mentored B as a student.
- "influenced_by": A admired, was inspired by, imitated or followed B's style, without the sentence saying B taught A.
- "other": the sentence links A and B some other way (played together, same band, family, recorded, met, shared a teacher), or it is about someone else teaching them.
- "none": the sentence does not connect A and B at all, or denies a link.

Rules:
- Only what the sentence states. Do not use what you know about these people.
- Check who does what. In "C, who also taught B, ..." or "A learned from C, who also taught B", the teacher of B is C, not A.
- "Disciple of" or "follower of" alone means influenced_by. It means student_of only with a teaching word nearby (lessons, studied, taught), or for traditions where discipleship is formal study (Indian classical gharanas, Japanese 弟子/門下/師事, Portuguese and Spanish "discípulo").
- Self-taught, negation ("never studied with") and wishes ("hoped to study with") are "none" for that pair.
- Nobody studies with someone who was already dead when the student was a child.
- A name may appear in the sentence in another script or spelling, or as a pronoun.

Reply in JSON only: {"relation": "...", "confidence": 0.0-1.0, "reason": "a few words"}"""

SCHEMA = {
    "type": "object",
    "properties": {
        "relation": {"type": "string", "enum": ["student_of", "teacher_of", "influenced_by", "other", "none"]},
        "confidence": {"type": "number"},
        "reason": {"type": "string"},
    },
    "required": ["relation", "confidence", "reason"],
}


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


def ask(model, card, labels):
    prompt = (f"Sentence ({card['lang']}): {card['quote']}\n\n"
              f"A: {names(card, 'a', labels)}\nB: {names(card, 'b', labels)}")
    body = {"model": model, "stream": False, "format": SCHEMA, "think": False,
            "options": {"temperature": 0},
            "messages": [{"role": "system", "content": INSTRUCTIONS}, {"role": "user", "content": prompt}]}
    req = urllib.request.Request(f"{OLLAMA}/api/chat", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=600) as r:
        msg = json.load(r)["message"]["content"]
    try:
        return json.loads(msg)
    except json.JSONDecodeError:
        return {"relation": "none", "confidence": 0, "reason": f"unreadable reply: {msg[:80]}"}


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

    # The model as a filter on the rules' proposals: it keeps a card when it gives the card's relation.
    acc = [r for r in results if r[0]["verdict"] == "accept"]
    rej = [r for r in results if r[0]["verdict"] == "reject"]
    kept_good = sum(r[1].get("relation") == r[0]["type"] for r in acc)
    kept_bad = sum(r[1].get("relation") == r[0]["type"] for r in rej)
    kept = kept_good + kept_bad
    print(f"\n\nIf the model had checked the rules' cards before you saw them:")
    print(f"  good links kept:     {kept_good} of {len(acc)}  ({100 * kept_good / max(len(acc), 1):.0f}%)")
    print(f"  bad links let through: {kept_bad} of {len(rej)}")
    print(f"  so the cards you'd see would be {pct(kept_good, kept)} right")
    print(f"\nCompare: the rules' cards were {pct(len(acc), len(results))} right when proposed,")
    print("and 87% right in the latest review round (fresh cards).")
    print("The rules were later tuned on these same cards; the model sees them fresh.")
    dumb_good = sum(r[0]["type"] == "student_of" for r in acc)
    dumb_all = dumb_good + sum(r[0]["type"] == "student_of" for r in rej)
    print(f"A model that always answered student_of would score {pct(dumb_good, dumb_all)}: "
          "the bar to beat is above that.")
    by_lang = {}
    for c, ans, _ in results:
        by_lang.setdefault(c["lang"], []).append(c["verdict"] == "accept" and ans.get("relation") == c["type"]
                                                 or c["verdict"] == "reject" and ans.get("relation") != c["type"])
    print("Agreement with you by language: " + ", ".join(f"{k} {pct(sum(v), len(v))}" for k, v in sorted(by_lang.items())))
    sure = [r for r in results if r[1].get("relation") == r[0]["type"] and r[1].get("confidence", 0) >= 0.8]
    if sure:
        print(f"Kept with confidence >= 0.8: {len(sure)} cards, {pct(sum(r[0]['verdict'] == 'accept' for r in sure), len(sure))} right")
    print(f"Time: {secs / 60:.1f} min ({secs / max(len(results), 1):.1f} s a card)")

    os.makedirs(OUT, exist_ok=True)
    report = os.path.join(OUT, f"llm_test_{re.sub(r'[^A-Za-z0-9._-]', '_', args.model)}.md")
    with open(report, "w", encoding="utf-8") as fh:
        fh.write(f"# Model {args.model}: disagreements with link review\n\n")
        for c, ans, ok in results:
            if ok:
                continue
            said = "accepted" if c["verdict"] == "accept" else "rejected"
            fh.write(f"## {c['a_name']} → {c['b_name']}\n\n"
                     f"- You {said}: **{c['type']}**\n"
                     f"- Model: **{ans.get('relation')}** ({ans.get('confidence')}): {ans.get('reason')}\n"
                     f"- Sentence ({c['lang']}): {c['quote']}\n- {c['url']}\n\n")
    print(f"Disagreements written to {os.path.relpath(report, ROOT)}")


if __name__ == "__main__":
    main()
