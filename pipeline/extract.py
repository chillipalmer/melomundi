"""Find sentences in Wikipedia articles that say where someone was born or lived, or who
they studied or played with, and work out which linked page each statement points at.

Deliberately rule-based: the output is a list of candidates for a person to review, each
with the sentence it came from, so precision matters more than recall."""
from __future__ import annotations

import re

import wikitext

# kind -> pattern, per language. Kinds: born, lived (places); student_of, teacher_of,
# played_with (people).
PATTERNS = {
    "pt": {
        "born": r"\bnasc(eu|ido|ida|imento)\b|\bnatural d[eoa]s?\b",
        "lived": r"\bmor(ou|ava|aram|avam|ador|adora)\b|\bresid(iu|ia|ente|ência)\b|\bcri(ou|ado|ada)-se\b|"
                 r"\bfoi criad[oa]\b|\bcresceu\b|\bviveu\b|\bmud(ou|aram)-se\b|\binfância\b|\bradic(ou|ado)\b",
        "student_of": r"\balun[oa]s? d[eoa]s?\b|\bestudou com\b|\bdiscípul[oa] d[eoa]s?\b|\baprendeu com\b|"
                      r"\baulas com\b|\borientação d[eoa]\b",
        "teacher_of": r"\bprofessor[a]? d[eoa]s?\b|\bensinou\b|\bfoi mestre d[eoa]\b",
        "played_with": r"\btoc(ou|ava) com\b|\bacompanh(ou|ava)\b",
        "collaborated": r"\bem parceria com\b|\bparceir[oa] d[eoa]s?\b|\bparceria d[eoa]s?\b",
    },
    "es": {
        "born": r"\bnaci(ó|do|da|miento)\b|\boriund[oa] de\b",
        "lived": r"\bvivi(ó|a)\b|\bresidi(ó|a)\b|\bse cri(ó|aron)\b|\bcreci(ó|eron)\b|\bse mud(ó|aron)\b|"
                 r"\bse radic(ó|aron)\b|\bse traslad(ó|aron)\b|\binfancia\b",
        "student_of": r"\balumn[oa] de\b|\bestudi(ó|aba) con\b|\bdiscípul[oa] de\b|\baprendi(ó|a) (con|de)\b|"
                      r"\bclases con\b",
        "teacher_of": r"\bmaestro de\b|\bprofesor[a]? de\b|\benseñ(ó|aba) a\b",
        "played_with": r"\btoc(ó|aba) con\b|\bacompañ(ó|aba) a\b",
        "collaborated": r"\ben colaboración con\b|\bjunto a\b|\bcompuso con\b",
    },
    "en": {
        "born": r"\bborn\b",
        "lived": r"\bgrew up\b|\blived\b|\bmoved to\b|\braised in\b|\bresided\b|\bsettled in\b|\brelocated\b|"
                 r"\bchildhood\b",
        "student_of": r"\bstudied (with|under)\b|\bstudent of\b|\bpupil of\b|\bdisciple of\b|\btaught by\b|"
                      r"\blessons (with|from)\b|\btrained (with|under)\b|\bshagird\b|\bmentored by\b",
        "teacher_of": r"\bteacher of\b|\btaught\b(?! by| at| in)|\bmentor(ed)? (of|to)\b",
        "played_with": r"\bplayed with\b|\baccompanied\b|\bperformed with\b|\brecorded with\b|\bduo with\b",
        "collaborated": r"\bco-?wrote\b|\bin collaboration with\b|\bcollaborated with\b|\bwith lyricist\b",
    },
    "el": {
        "born": r"γεννήθηκε|γέννηση",
        "lived": r"μεγάλωσε|έζησε|εγκαταστάθηκε|μετακόμισε|διέμενε|κατοικούσε|παιδικ",
        "student_of": r"μαθητής του|μαθήτρια του|μαθήτευσε|μαθήματα",
        "teacher_of": r"δάσκαλος του|δίδαξε",
        "played_with": r"έπαιξε με|συνόδευσε",
        "collaborated": r"συνεργάστηκε",
    },
    "ja": {
        "born": r"生まれ|出身",
        "lived": r"育ち|育つ|移り住|在住|転居|上京",
        "student_of": r"師事|弟子入り|門下",
        "teacher_of": r"弟子に|門下生",
        "played_with": r"共演|伴奏",
        "collaborated": r"共作",
    },
}
PATTERNS = {lang: {k: re.compile(rx, re.I) for k, rx in kinds.items()} for lang, kinds in PATTERNS.items()}
PLACE_KINDS = {"born", "lived"}
PERSON_KINDS = {"student_of", "teacher_of", "played_with", "collaborated"}
NEAR = 120          # a link belongs to a phrase that precedes it within this many characters
NEAR_JA = 15
CLAUSE = re.compile(r";|\b(que|which|who|whom|where|onde|donde|cuyo|cuja|cujo|quien|quando|when|while|enquanto)\b", re.I)        # in Japanese the verb follows: 東京生まれ, 古賀政男に師事

ABBREV = re.compile(r"(\b(Dr|Dra|Sr|Sra|St|Sta|Av|Mr|Mrs|Ms|Jr|Prof|Profa|Vol|nº|ca|c|Rev|Gen|Cel|Pe|Fr)\.|\b[A-Z]\.)$")


def clean(text: str) -> str:
    """Article wikitext without references, comments, files, tables, templates and headings."""
    v = wikitext.strip_files(text)
    v = re.sub(r"<!--.*?-->", "", v, flags=re.S)
    v = re.sub(r"<ref[^>]*/>", "", v)
    v = re.sub(r"<ref[^>]*>.*?</ref>", "", v, flags=re.S)
    v = re.sub(r"\{\|.*?\|\}", "", v, flags=re.S)
    while True:
        nv = re.sub(r"\{\{[^{}]*\}\}", "", v)
        if nv == v:
            break
        v = nv
    v = re.sub(r"^=+.*?=+\s*$", "\n", v, flags=re.M)
    v = re.sub(r"<[^>]+>", " ", v)
    return v


def sentences(text: str) -> list[str]:
    """Split cleaned wikitext into sentences, not breaking inside [[links]] or after
    common abbreviations."""
    out = []
    for para in re.split(r"\n\s*\n|\n(?=[*#:;])", text):
        para = para.strip()
        if not para:
            continue
        pieces = re.split(r"(?<=[.!?])\s+(?=\S)|(?<=。)", para)
        cur = ""
        for p in pieces:
            cur = f"{cur} {p}".strip() if cur else p
            if cur.count("[[") > cur.count("]]") or ABBREV.search(cur):
                continue
            out.append(cur)
            cur = ""
        if cur:
            out.append(cur)
    return out


def analyse(sentence: str, lang: str):
    """For one sentence: plain text, and each link with the statement kind it belongs to
    (the nearest preceding matching phrase, else the nearest following one)."""
    pats = PATTERNS.get(lang)
    if not pats:
        return None
    plain = wikitext.plain(sentence)
    hits = [(m.start(), kind) for kind, rx in pats.items() for m in rx.finditer(plain)]
    if not hits:
        return None
    hits.sort()
    found = []
    pos_from = 0
    for m in wikitext.LINK.finditer(sentence):
        title = m.group(1).strip().replace("_", " ")
        if not title or ":" in title:
            continue
        title = title[:1].upper() + title[1:]
        shown = wikitext.plain(m.group(0))
        pos = plain.find(shown, pos_from) if shown else -1
        if pos < 0:
            pos = plain.find(shown) if shown else 0
        else:
            pos_from = pos + len(shown)
        end = pos + len(shown or "")
        if lang == "ja":
            after = [k for p, k in hits if end <= p <= end + NEAR_JA]
            kind = after[0] if after else None
        else:
            before = [(p, k) for p, k in hits if p <= pos and pos - p <= NEAR]
            kind = None
            if before:
                p, k = before[-1]
                # a relative clause between the phrase and the link starts a new statement
                if not CLAUSE.search(plain[p:pos]):
                    kind = k
        if kind:
            found.append({"title": title, "kind": kind})
    if not found:
        return None
    years = re.findall(r"\b(1[6-9]\d\d|20[0-4]\d)\b", plain)
    return {"text": plain[:400], "links": found, "years": sorted(set(years))}


def extract(text: str, lang: str, limit=40000) -> list[dict]:
    """Sentences of an article that make a born/lived/teacher/played-with statement
    and link to something."""
    out = []
    for s in sentences(clean(text[:limit])):
        a = analyse(s, lang)
        if a:
            out.append(a)
    return out
