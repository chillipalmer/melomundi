"""Casa do Choro's collection (acervo.casadochoro.com.br): the "Autores" cards of the
Enciclopédia Ilustrada do Choro — name, full name, activities, exact birth and death dates,
birth town ("Natural") and a biography.

The cards are © Instituto Casa do Choro. Melomundi keeps facts only: the fields above, and from
the biography the sentences that state something the build reads (where someone was born,
lived or died, whom they studied with or taught, which groups they played in), each as a short
quote of at most 300 characters and at most 15 per card. The biography itself is not stored.
"""
import html as _html
import re

BASE = "https://acervo.casadochoro.com.br"

_LI = re.compile(r'<a href="/cards/view/(\d+)"[^>]*>(.*?)<ul>(.*?)</ul>', re.S)
_TAG = re.compile(r"<[^>]+>")


def _text(s: str) -> str:
    return re.sub(r"\s+", " ", _html.unescape(_TAG.sub(" ", s or ""))).strip()


def parse_index(page: str) -> list[dict]:
    """A letter page of /Cards/index: [{id, name, natural}]."""
    out = []
    for m in _LI.finditer(page):
        parts = [_text(x) for x in re.findall(r"<li>(.*?)</li>", m.group(3), re.S)]
        nat = " - ".join(p.strip("∙ ").strip() for p in parts if p.strip("∙ ").strip())
        out.append({"id": int(m.group(1)), "name": _text(m.group(2)), "natural": nat or None})
    return out


def last_page(page: str, letter: str) -> int:
    nums = [int(n) for n in re.findall(r"/Cards/index/page:(\d+)\?letra=" + re.escape(letter), page)]
    return max(nums, default=1)


def _section(page: str, heading: str) -> str | None:
    m = re.search(r"<h3>\s*" + re.escape(heading) + r"\s*</h3>\s*<span>(.*?)</span>", page, re.S)
    return _text(m.group(1)) if m else None


def edtf_of(d: str | None) -> str | None:
    """'23.04.1897' -> '1897-04-23'; '00.00.1897' or '1897' -> '1897'."""
    if not d:
        return None
    m = re.fullmatch(r"(\d{1,2})\.(\d{1,2})\.(\d{4})", d.strip())
    if m:
        dd, mm, yy = m.groups()
        if mm == "00" or mm == "0":
            return yy
        if dd in ("00", "0"):
            return f"{yy}-{int(mm):02d}"
        if (dd, mm) in (("01", "01"), ("1", "1"), ("31", "12")):
            return yy                                   # 1 January / 31 December: a year written as a day
        return f"{yy}-{int(mm):02d}-{int(dd):02d}"
    m = re.fullmatch(r"(\d{4})", d.strip())
    return m.group(1) if m else None


MAX_STATEMENTS, MAX_QUOTE = 15, 300
BORN = re.compile(r"\b(nascid[oa]|nasceu|natural d[eoa]|veio ao mundo)\b", re.I)


def parse_card(page: str) -> dict | None:
    """One card: the fields Melomundi keeps."""
    m = re.search(r'<h2 class="font-special-bold">(.*?)</h2>', page, re.S)
    if not m:
        return None
    full = re.search(r"</h2>\s*<h5>(.*?)</h5>", page, re.S)
    acts = re.search(r'<ul class="list_activities">(.*?)</ul>', page, re.S)
    bio = re.search(r'<div class="content_txt">(.*?)</div>', page, re.S)
    born_sentence, statements = None, []
    if bio:
        import extract
        cues = [re.compile(rx) if isinstance(rx, str) else rx for rx in extract.PATTERNS["pt"].values()]
        for s in re.split(r"(?<=[.!?])\s+(?=[A-ZÀ-Ý])", _text(bio.group(1))):
            if BORN.search(s) and born_sentence is None:
                born_sentence = s[:250]
            if len(statements) < MAX_STATEMENTS and any(c.search(s) for c in cues):
                statements.append(s[:MAX_QUOTE])
    return {
        "name": _text(m.group(1)),
        "full_name": _text(full.group(1)) if full else None,
        "roles": [_text(x).strip("∙ ").strip() for x in re.findall(r"<li>(.*?)</li>", acts.group(1), re.S)] if acts else [],
        "born": edtf_of(_section(page, "Data detalhada de nascimento")),
        "died": edtf_of(_section(page, "Data detalhada de falecimento")),
        "natural": _section(page, "Natural"),
        "born_sentence": born_sentence,
        "statements": statements,
        "has_bio": bool(bio and _text(bio.group(1))),
    }


UF = {"AC", "AL", "AP", "AM", "BA", "CE", "DF", "ES", "GO", "MA", "MT", "MS", "MG", "PA", "PB", "PR", "PE",
      "PI", "RJ", "RN", "RS", "RO", "RR", "SC", "SP", "SE", "TO"}


NOT_A_TOWN = re.compile(r"compositor estrangeiro|estrangeir|desconhecid|ignorad|não identificad|^\W*$", re.I)


def split_natural(nat: str | None):
    """'Rio de Janeiro - RJ' -> ('Rio de Janeiro', 'RJ'); 'Lisboa - Portugal' -> ('Lisboa', 'Portugal')."""
    if not nat or NOT_A_TOWN.search(nat):
        return None, None
    parts = [p.strip() for p in re.split(r"\s+-\s+|\s*∙\s*", nat) if p.strip()]
    if not parts:
        return None, None
    return parts[0], (parts[1] if len(parts) > 1 else None)
