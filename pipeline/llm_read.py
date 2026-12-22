"""Read the build's candidate sentences with two local language models; store what they settle on.

  cd ~/melomundi && python3 pipeline/llm_read.py

Runs on this Mac with Ollama (qwen3:14b and qwen3:30b pulled). No API key. What it does:

1. Pulls the latest code and readings, then downloads llm_candidates.jsonl from the latest build
   (branch pilot-results): every sentence that names two artists in the database.
2. Reads only sentences not read before, by the current instructions:
   - qwen3:30b and qwen3:14b each read every new sentence;
   - where they disagree, qwen3:30b reads it again with step-by-step reasoning, and the answer
     that two of the three readings share wins;
   - with no majority the reading is "uncertain": the build stores the link as disputed and the
     app leaves it out. If the readings that see a link differ only between collaborated and
     played with, the weaker, played with, is kept.
3. Adds the readings to readings/links.jsonl, commits and pushes. The push starts a rebuild, which
   puts the links in the database. Nobody reviews cards.

Progress is saved after every sentence (output/llm_read_*.jsonl), so an interrupted run carries
on where it stopped. The first run, about 3,300 sentences, takes a few hours; later runs only
read what new builds add.
"""
import argparse
import hashlib
import json
import os
import subprocess
import sys
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import llm_test as T  # noqa: E402
import readings  # noqa: E402

ROOT = os.path.dirname(HERE)
CANDIDATES_URL = "https://raw.githubusercontent.com/chillipalmer/melomundi/pilot-results/llm_candidates.jsonl"
FIRST, SECOND = "qwen3:30b", "qwen3:14b"
LINKS = set(readings.TYPES)
# the instructions and models a reading was made with: new instructions mean reading again
VERSION = hashlib.sha1((T.INSTRUCTIONS + FIRST + SECOND).encode()).hexdigest()[:10]


def sh(*cmd):
    return subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True)


def norm(rel):
    return rel if rel in LINKS else "none"


def settle(v1, v2, v3):
    """The final relation and how it was reached, from two readings and (if they differ) a third."""
    if v1 == v2:
        return v1, "agreed"
    if v3 in (v1, v2):
        return v3, "tiebreak"
    seen = [v for v in (v1, v2, v3) if v != "none"]
    if len(seen) >= 2:                           # two of three see a link, of different kinds
        if set(seen) <= {"collaborated", "played_with"}:
            return "played_with", "uncertain"
        return v3 if v3 != "none" else seen[0], "uncertain"
    return "none", "agreed-none" if len(seen) == 0 else "uncertain-none"


def progress_file(tag):
    return os.path.join(T.OUT, f"llm_read_{VERSION}_{tag.replace(':', '_')}.jsonl")


def run_pass(model, cards, labels, tag, think=False):
    """Read cards with one model, keeping every answer in a progress file; returns id -> relation."""
    path = progress_file(tag)
    done = {}
    if os.path.exists(path):
        for line in open(path, encoding="utf-8"):
            r = json.loads(line)
            done[r["id"]] = r
    todo = [c for c in cards if c["id"] not in done]
    if todo:
        print(f"\n{tag}: {len(todo)} sentences to read" + (f" ({len(done)} already read)" if done else ""))
    t0 = time.time()
    with open(path, "a", encoding="utf-8") as fh:
        for i, c in enumerate(todo, 1):
            try:
                ans = T.ask(model, c, labels, think=think)
            except OSError as e:
                sys.exit(f"\nOllama stopped answering ({e}). Run the command again to carry on.")
            r = {"id": c["id"], "relation": norm(ans.get("relation")), "reason": ans.get("reason", "")}
            fh.write(json.dumps(r, ensure_ascii=False) + "\n")
            fh.flush()
            done[c["id"]] = r
            left = (time.time() - t0) / i * (len(todo) - i)
            print(f"\r  {i}/{len(todo)}  about {left / 60:.0f} min left   ", end="", flush=True)
    return {k: v["relation"] for k, v in done.items()}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=0, help="read at most this many new sentences (a trial)")
    ap.add_argument("--no-push", action="store_true", help="store the readings but don't commit or push")
    args = ap.parse_args()

    try:
        with urllib.request.urlopen(f"{T.OLLAMA}/api/tags", timeout=5) as r:
            have = {m["name"] for m in json.load(r).get("models", [])}
    except OSError:
        sys.exit("Ollama isn't running. Open the Ollama app (or run `ollama serve`) and try again.")
    missing = [m for m in (FIRST, SECOND) if m not in have and f"{m}:latest" not in have]
    if missing:
        sys.exit("Missing models. Run:  " + "  ".join(f"ollama pull {m}" for m in missing))

    if not args.no_push:
        p = sh("git", "pull", "--ff-only", "-q")
        if p.returncode:
            sys.exit("git pull failed:\n" + p.stderr)
    src = os.environ.get("LLM_CANDIDATES")      # a local file instead, for testing
    if src:
        text = open(src, encoding="utf-8").read()
    else:
        print("Downloading the latest build's candidate sentences…")
        with urllib.request.urlopen(CANDIDATES_URL, timeout=120) as r:
            text = r.read().decode("utf-8")
    cands = [json.loads(line) for line in text.splitlines() if line.strip()]
    stored = readings.load()
    cards = [c for c in cands if stored.get(c["id"], {}).get("version") != VERSION]
    if args.limit:
        cards = cards[:args.limit]
    print(f"{len(cands)} sentences in the build; {len(cards)} to read.")
    if not cards:
        print("Nothing new to read.")
        return

    labels = T.native_labels(cards)
    for c in cards:                               # names as written in the sentence's language
        for k in ("a", "b"):
            if c.get(f"{k}_native"):
                labels.setdefault(c[k][3:], {}).setdefault(c["lang"], c[f"{k}_native"])
    first = run_pass(FIRST, cards, labels, FIRST)
    second = run_pass(SECOND, cards, labels, SECOND)
    split = [c for c in cards if first[c["id"]] != second[c["id"]]]
    third = run_pass(FIRST, split, labels, FIRST + "+think", think=True) if split else {}

    counts = {}
    os.makedirs(os.path.dirname(readings.PATH), exist_ok=True)
    with open(readings.PATH, "a", encoding="utf-8") as fh:
        for c in cards:
            v1, v2, v3 = first[c["id"]], second[c["id"]], third.get(c["id"])
            rel, how = settle(v1, v2, v3)
            counts[how] = counts.get(how, 0) + 1
            votes = {FIRST: v1, SECOND: v2, **({FIRST + "+think": v3} if v3 else {})}
            status = "uncertain" if how.startswith("uncertain") else "settled"
            fh.write(json.dumps({"id": c["id"], "a": c["a"], "b": c["b"], "relation": rel, "status": status,
                                 "how": how, "votes": votes, "version": VERSION}, ensure_ascii=False) + "\n")
    print(f"\n\nRead {len(cards)} sentences: " + ", ".join(f"{k} {v}" for k, v in sorted(counts.items())))
    links = sum(1 for c in cards if settle(first[c['id']], second[c['id']], third.get(c['id']))[0] != "none")
    print(f"{links} of them state a link.")

    try:                                          # a copy beside the other outputs
        import shutil
        shutil.copy(readings.PATH, os.path.join(T.OUT, "llm_readings.jsonl"))
    except OSError:
        pass
    if args.no_push:
        print(f"Readings stored in {os.path.relpath(readings.PATH, ROOT)}; not committed (--no-push).")
        return
    sh("git", "add", readings.PATH)
    c = sh("git", "commit", "-qm", f"Language-model readings: {len(cards)} sentences ({VERSION})")
    if c.returncode:
        sys.exit("git commit failed:\n" + c.stderr + c.stdout)
    p = sh("git", "push", "-q")
    if p.returncode:
        sys.exit("The readings are committed here but the push failed:\n" + p.stderr +
                 "\nRun `git push` once you're signed in to GitHub.")
    print("Pushed. The rebuild will add the links to the database in about 5 minutes.")


if __name__ == "__main__":
    main()
