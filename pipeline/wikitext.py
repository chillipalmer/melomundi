"""Just enough wikitext handling to read infoboxes: find a template, split its parameters,
list its links, strip markup to plain text, and read Portuguese/English dates."""
from __future__ import annotations

import re

import edtf

LINK = re.compile(r"\[\[([^\[\]|#]+)(?:#[^\[\]|]*)?(?:\|([^\[\]]*))?\]\]")


def _match_close(text: str, i: int) -> int:
    """Index just past the '}}' closing the template that starts at text[i] == '{{'."""
    depth = 0
    n = len(text)
    while i < n:
        if text.startswith("{{", i):
            depth += 1
            i += 2
        elif text.startswith("}}", i):
            depth -= 1
            i += 2
            if depth == 0:
                return i
        else:
            i += 1
    return n


def _split_top(body: str) -> list[str]:
    """Split on '|' that are not inside [[ ]], {{ }} or <ref>…</ref>."""
    parts, cur, depth_l, depth_t, i = [], [], 0, 0, 0
    in_ref = False
    while i < len(body):
        if body.startswith("<ref", i) and not body.startswith("<ref/", i):
            close = body.find(">", i)
            self_closing = close > 0 and body[close - 1] == "/"
            in_ref = not self_closing
        elif body.startswith("</ref>", i):
            in_ref = False
        two = body[i:i + 2]
        if two == "[[":
            depth_l += 1
            cur.append(two)
            i += 2
            continue
        if two == "]]":
            depth_l = max(0, depth_l - 1)
            cur.append(two)
            i += 2
            continue
        if two == "{{":
            depth_t += 1
            cur.append(two)
            i += 2
            continue
        if two == "}}":
            depth_t = max(0, depth_t - 1)
            cur.append(two)
            i += 2
            continue
        if body[i] == "|" and depth_l == 0 and depth_t == 0 and not in_ref:
            parts.append("".join(cur))
            cur = []
        else:
            cur.append(body[i])
        i += 1
    parts.append("".join(cur))
    return parts


def infobox(text: str, prefixes=("Info/", "Info ", "Infobox")) -> tuple[str, dict] | None:
    """First template whose name starts with one of the prefixes: (name, {param: raw value})."""
    for m in re.finditer(r"\{\{\s*([^|{}\n]+?)\s*(?=\||\}\}|\n)", text):
        name = m.group(1).strip()
        if not any(name.lower().startswith(p.lower()) for p in prefixes):
            continue
        end = _match_close(text, m.start())
        body = text[m.start() + 2:end - 2]
        parts = _split_top(body)
        params = {}
        for p in parts[1:]:
            if "=" in p:
                k, v = p.split("=", 1)
                k = k.strip().lower()
                v = v.strip()
                if k and v:
                    params[k] = v
        return name, params
    return None


def links(value: str) -> list[str]:
    """Titles of the wikilinks in a value (namespace links like File: excluded)."""
    out = []
    for m in LINK.finditer(value or ""):
        t = m.group(1).strip().replace("_", " ")
        if not t or ":" in t:
            continue
        out.append(t[:1].upper() + t[1:])
    return out


def plain(value: str) -> str:
    """Markup removed: refs, comments, templates, links -> their text, bold/italic, tags."""
    v = value or ""
    v = strip_files(v)
    v = re.sub(r"<!--.*?-->", "", v, flags=re.S)
    v = re.sub(r"<ref[^>]*/>", "", v)
    v = re.sub(r"<ref[^>]*>.*?</ref>", "", v, flags=re.S)
    v = re.sub(r"<br\s*/?>", ", ", v)
    v = re.sub(r"<[^>]+>", "", v)
    while True:   # innermost templates first
        nv = re.sub(r"\{\{[^{}]*\}\}", "", v)
        if nv == v:
            break
        v = nv
    v = LINK.sub(lambda m: (m.group(2) or m.group(1)).strip(), v)
    v = re.sub(r"\[https?://\S+\s*([^\]]*)\]", r"\1", v)
    v = v.replace("'''", "").replace("''", "")
    v = re.sub(r"\s+", " ", v).strip(" ,;")
    return v


def strip_files(v: str) -> str:
    """Remove [[File:…]] / [[Imagem:…]] links, whose captions can contain links of their own."""
    out, i = [], 0
    rx = re.compile(r"\[\[\s*(File|Image|Imagem|Ficheiro|Arquivo|Archivo)\s*:", re.I)
    while True:
        m = rx.search(v, i)
        if not m:
            out.append(v[i:])
            return "".join(out)
        out.append(v[i:m.start()])
        depth, j = 0, m.start()
        while j < len(v):
            if v.startswith("[[", j):
                depth += 1
                j += 2
            elif v.startswith("]]", j):
                depth -= 1
                j += 2
                if depth == 0:
                    break
            else:
                j += 1
        i = j


def lead(text: str, limit=4000) -> str:
    """Article text before the first section heading, without the infobox."""
    head = re.split(r"\n==[^=]", text, maxsplit=1)[0]
    box = re.search(r"\{\{\s*(Info|Infobox)", head, re.I)
    if box:
        head = head[:box.start()] + head[_match_close(head, box.start()):]
    return head.strip()[:limit]


MONTHS = {m: i + 1 for i, m in enumerate(
    ["janeiro", "fevereiro", "março", "abril", "maio", "junho", "julho", "agosto", "setembro",
     "outubro", "novembro", "dezembro"])}
MONTHS.update({m: i + 1 for i, m in enumerate(
    ["january", "february", "march", "april", "may", "june", "july", "august", "september",
     "october", "november", "december"])})
MONTHS["marco"] = 3


def date(value: str) -> str | None:
    """A date in an infobox value -> EDTF, or None. Handles date templates with numeric
    arguments ({{dni|23|3|1947}}, {{Data de início e idade|1947|3|23}}, {{start date|1947|3|23}}),
    '23 de março de 1947', 'March 23, 1947', '23/03/1947', 'março de 1947' and a bare year."""
    v = value or ""
    for m in re.finditer(r"\{\{([^{}]+)\}\}", v):
        args = [a.strip() for a in m.group(1).split("|")[1:] if "=" not in a]
        nums = [int(a) for a in args if re.fullmatch(r"\d{1,4}", a)]
        years = [n for n in nums if 1000 <= n <= 2100]
        if years:
            y = years[0]
            rest = nums[nums.index(y) + 1:] if nums.index(y) == 0 else nums[:nums.index(y)]
            if nums.index(y) == 0 and len(rest) >= 2:          # year|month|day
                mo, d = rest[0], rest[1]
            elif nums.index(y) > 0 and len(rest) >= 2:         # day|month|year
                d, mo = rest[0], rest[1]
            else:
                mo = d = None
            return _edtf(y, mo, d)
    t = plain(v).lower()
    circa = bool(re.search(r"\b(c\.|ca\.|circa|cerca de|por volta de|aprox)", t))
    found = _text_date(t)
    return f"{found}~" if found and circa and edtf.valid(f"{found}~") else found


def _text_date(t: str) -> str | None:
    m = re.search(r"(\d{1,2})º?\s+de\s+([a-zç]+)\s+de\s+(\d{4})", t)
    if m and m.group(2) in MONTHS:
        return _edtf(int(m.group(3)), MONTHS[m.group(2)], int(m.group(1)))
    m = re.search(r"([a-z]+)\s+(\d{1,2}),\s*(\d{4})", t)
    if m and m.group(1) in MONTHS:
        return _edtf(int(m.group(3)), MONTHS[m.group(1)], int(m.group(2)))
    m = re.search(r"(\d{1,2})\s+([a-z]+)\s+(\d{4})", t)
    if m and m.group(2) in MONTHS:
        return _edtf(int(m.group(3)), MONTHS[m.group(2)], int(m.group(1)))
    m = re.search(r"\b(\d{1,2})/(\d{1,2})/(\d{4})\b", t)
    if m:
        return _edtf(int(m.group(3)), int(m.group(2)), int(m.group(1)))
    m = re.search(r"([a-zç]+)\s+de\s+(\d{4})", t)
    if m and m.group(1) in MONTHS:
        return _edtf(int(m.group(2)), MONTHS[m.group(1)], None)
    m = re.search(r"\b(1[5-9]\d\d|20\d\d)\b", t)
    if m:
        return m.group(1)
    return None


def _edtf(y, mo, d):
    if mo and d and 1 <= mo <= 12 and 1 <= d <= 31:
        s = f"{y:04d}-{mo:02d}-{d:02d}"
    elif mo and 1 <= mo <= 12:
        s = f"{y:04d}-{mo:02d}"
    else:
        s = f"{y:04d}"
    return s if edtf.valid(s) else f"{y:04d}"
