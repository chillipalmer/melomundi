"""Links between artists as read by local language models (pipeline/llm_read.py, run on Noah's Mac).

The build lists every candidate sentence: one that names the article's artist and another artist in
the database, or where the extraction rules find a statement about two artists. It writes them to
output/llm_candidates.jsonl. llm_read.py has two models read each new candidate, settles
disagreements with a third, careful reading, and commits the results to readings/links.jsonl. The
build then uses a reading in place of the rules' guess for that sentence:

- agreed or settled by the third reading: the link is accepted (origin harvest; the Wikipedia
  sentence is its source);
- no majority: the link is stored as disputed, and the web app leaves it out;
- no link: nothing is stored, and the rules' suggestion for that sentence is dropped.

Curated decisions still win: a link rejected in curation is never added from a reading.
"""
import hashlib
import json
import os

HERE = os.path.dirname(os.path.abspath(__file__))
PATH = os.path.join(HERE, "..", "readings", "links.jsonl")

# relation of A to B -> (connection type, direction): out = A -> B, in = B -> A, sym = either way
TYPES = {
    "student_of": ("taught", "in"), "teacher_of": ("taught", "out"),
    "influenced_by": ("influenced", "in"),
    "collaborated": ("collaborated", "sym"), "played_with": ("played_with", "sym"),
    "performed_work_by": ("performed_work", "out"), "work_performed_by": ("performed_work", "in"),
    "arranged_work_by": ("arranged_work", "out"), "work_arranged_by": ("arranged_work", "in"),
    "set_text_by": ("text_setting", "out"), "text_set_by": ("text_setting", "in"),
}


def candidate_id(a, b, quote):
    """The same pair in the same sentence is one candidate, whichever way round it was found."""
    x, y = sorted((a, b))
    return hashlib.sha1(f"{x}|{y}|{quote}".encode()).hexdigest()[:16]


def load(path=PATH):
    """id -> reading. A later line for the same id replaces an earlier one."""
    out = {}
    if not os.path.exists(path):
        return out
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if line:
                r = json.loads(line)
                out[r["id"]] = r
    return out


def as_link(reading):
    """(type, frm, to, status) for a reading that states a link, else None."""
    t = TYPES.get(reading.get("relation"))
    if not t:
        return None
    ctype, direction = t
    a, b = reading["a"], reading["b"]
    frm, to = (b, a) if direction == "in" else (a, b)
    return ctype, frm, to, "disputed" if reading.get("status") == "uncertain" else None
