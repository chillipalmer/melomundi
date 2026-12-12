"""Blind test: the model judges link cards Noah hasn't reviewed yet.

  python3 pipeline/llm_blind.py                      # qwen3:14b
  python3 pipeline/llm_blind.py --model qwen3:30b

The cards are pipeline/blind_cards.json: every unreviewed teacher/student card in the latest
build plus a fixed random sample of unreviewed collaboration cards, 50 in all. They appear in
the review page under "Blind test" without the model's answers. The answers are written only to
output/llm_blind_<model>.jsonl, so they stay out of sight until the cards are judged; then they
are compared with the decisions.

Same model setup as llm_test.py: Ollama on this computer, no API key.
"""
import argparse
import json
import os
import re
import sys
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import llm_test as T  # noqa: E402

CARDS = os.path.join(HERE, "blind_cards.json")


def as_case(x):
    """A review card in the shape llm_test asks the model about: A is the card's first artist."""
    return {"id": x["id"], "a": x["from"], "a_name": x["fromName"], "b": x["to"], "b_name": x["toName"],
            "type": x["type"], "lang": x.get("lang") or "en", "quote": x["quote"], "url": x.get("url", "")}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default="qwen3:14b")
    args = ap.parse_args()
    try:
        with urllib.request.urlopen(f"{T.OLLAMA}/api/tags", timeout=5) as r:
            have = [m["name"] for m in json.load(r).get("models", [])]
    except OSError:
        sys.exit("Ollama isn't running. Open the Ollama app (or run `ollama serve`) and try again.")
    if args.model not in have and f"{args.model}:latest" not in have:
        sys.exit(f"Model {args.model} isn't downloaded. Run:  ollama pull {args.model}")

    cards = [as_case(x) for x in json.load(open(CARDS, encoding="utf-8"))]
    labels = T.native_labels(cards)
    print(f"{len(cards)} unreviewed cards; model {args.model}")
    out = os.path.join(T.OUT, f"llm_blind_{re.sub(r'[^A-Za-z0-9._-]', '_', args.model)}.jsonl")
    t0 = time.time()
    with open(out, "w", encoding="utf-8") as fh:
        for i, c in enumerate(cards, 1):
            ans = T.ask(args.model, c, labels)
            fh.write(json.dumps({"card": c, "answer": ans}, ensure_ascii=False) + "\n")
            print(f"\r  {i}/{len(cards)}", end="", flush=True)
    print(f"\n\nDone in {(time.time() - t0) / 60:.1f} min. Answers saved to {os.path.relpath(out, T.ROOT)}")
    print("Don't open that file: judge the cards under \"Blind test\" in the review page first.")


if __name__ == "__main__":
    main()
