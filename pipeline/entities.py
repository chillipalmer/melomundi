"""Full Wikidata items, kept in the document store as "wd:Q…" documents, and read back into
the shapes the build uses (names, statements, dates, coordinates). Every item-valued statement
is kept, not only the properties the current rules use, so a new rule needs no new download."""
from __future__ import annotations

import edtf

# names and descriptions are kept in these languages (all statements are kept whatever their language)
LANGS = ["en", "mul", "pt", "es", "fr", "it", "de", "el", "ja", "ar", "ur", "hi", "pa", "yo", "zh", "kea",
         "ko", "ru", "tr", "fa", "he", "bn", "ta", "id", "vi", "th", "pl", "nl", "sv", "ca", "gl", "sw", "am", "ha"]
NAME_PROPS = {"P742": "pseudonym", "P1449": "nickname", "P1559": "native", "P1477": "legal"}
DATE_PROPS = ("P569", "P570", "P571", "P576")


def _trim_refs(refs):
    """Keep a reference's 'stated in', URL and page; drop the rest (retrieval dates, archive copies)."""
    out = []
    for r in refs or []:
        snaks = {p: v for p, v in (r.get("snaks") or {}).items() if p in ("P248", "P854", "P304", "P813")}
        if snaks:
            out.append({"snaks": snaks})
    return out


def _trim_snak(s):
    return {k: s[k] for k in ("snaktype", "property", "datatype", "datavalue") if k in s}


def trim(e: dict) -> dict:
    """What is kept of a wbgetentities item: names in LANGS, all statements with qualifiers and
    their main references, sitelink titles."""
    claims = {}
    for p, sts in (e.get("claims") or {}).items():
        claims[p] = [{"id": st.get("id"), "rank": st.get("rank"),
                      "mainsnak": _trim_snak(st.get("mainsnak") or {}),
                      **({"qualifiers": {qp: [_trim_snak(x) for x in qs] for qp, qs in st["qualifiers"].items()}}
                         if st.get("qualifiers") else {}),
                      **({"references": _trim_refs(st.get("references"))} if _trim_refs(st.get("references")) else {})}
                     for st in sts]
    pick = lambda d: {l: v for l, v in (d or {}).items() if l in LANGS}
    return {"id": e["id"], "lastrevid": e.get("lastrevid"),
            "labels": {l: v["value"] for l, v in pick(e.get("labels")).items()},
            "descriptions": {l: v["value"] for l, v in pick(e.get("descriptions")).items()},
            "aliases": {l: [a["value"] for a in v] for l, v in pick(e.get("aliases")).items()},
            "claims": claims,
            "sitelinks": {s: v["title"] for s, v in (e.get("sitelinks") or {}).items()}}


# ---------------------------------------------------------------- compact encoding
# Wikidata's own format wraps every value in several layers ({"mainsnak": {"snaktype": "value",
# "datavalue": {"type": …, "value": {"id": "Q5", "entity-type": "item", …}}}}). The store keeps the
# same information as plain values:
#   item "Q5" · string "abc" · time ["T", "+1897-04-23T00:00:00Z", 11] · monolingual ["M", text, lang]
#   coordinate ["C", lat, lon] · quantity ["N", amount, unit] · no value "-" · unknown value "?"
# A statement is [value, rank, qualifiers, references]: rank "p" preferred, "d" deprecated, "" normal;
# qualifiers {P: [value, …]}; references [{P: [value, …]}, …]. Trailing empty parts are dropped.
FORMAT = "wikibase-compact"


def _cv(snak):
    st = snak.get("snaktype")
    if st == "novalue":
        return "-"
    if st == "somevalue":
        return "?"
    dv = (snak.get("datavalue") or {}).get("value")
    if isinstance(dv, dict):
        if "id" in dv:
            return dv["id"]
        if "time" in dv:
            return ["T", dv["time"], int(dv.get("precision") or 0)]
        if "text" in dv:
            return ["M", dv["text"], dv.get("language")]
        if "latitude" in dv:
            return ["C", dv["latitude"], dv["longitude"]]
        if "amount" in dv:
            unit = dv.get("unit", "1")
            return ["N", dv["amount"], unit.rsplit("/", 1)[-1] if unit != "1" else ""]
        return ["X", dv]
    return dv


def compact(t: dict) -> dict:
    """trim() output (Wikidata's format) to the compact one; already-compact data is returned as is."""
    if t.get("format") == FORMAT:
        return t
    claims = {}
    for p, sts in (t.get("claims") or {}).items():
        out = []
        for st in sts:
            rank = {"preferred": "p", "deprecated": "d"}.get(st.get("rank"), "")
            quals = {qp: [_cv(x) for x in qs] for qp, qs in (st.get("qualifiers") or {}).items()}
            refs = [{rp: [_cv(x) for x in xs] for rp, xs in r["snaks"].items()} for r in st.get("references") or []]
            row = [_cv(st.get("mainsnak") or {}), rank, quals, refs]
            while len(row) > 1 and not row[-1]:
                row.pop()
            out.append(row)
        claims[p] = out
    return {"format": FORMAT, "id": t["id"], "lastrevid": t.get("lastrevid"), "labels": t.get("labels", {}),
            "descriptions": t.get("descriptions", {}), "aliases": t.get("aliases", {}),
            "claims": claims, "sitelinks": t.get("sitelinks", {})}


def _plain(v):
    """A compact value as the build uses it: ids and strings as they are, times as the time string,
    monolingual text as its text, coordinates as (lat, lon), quantities as the amount."""
    if isinstance(v, list) and v:
        tag = v[0]
        if tag == "T":
            return v[1].lstrip("+")
        if tag == "M":
            return v[1]
        if tag == "C":
            return (v[1], v[2])
        if tag == "N":
            return v[1]
        return None
    if v in ("-", "?"):
        return None
    return v


def _rows(e, p):
    """Statements of property p as (value, rank, qualifiers). e must be compact (callers convert once)."""
    for row in e["claims"].get(p, []):
        yield row[0], (row[1] if len(row) > 1 else ""), (row[2] if len(row) > 2 else {})


def _value(snak):
    if snak.get("snaktype") != "value":
        return None
    dv = (snak.get("datavalue") or {}).get("value")
    if isinstance(dv, dict):
        if "id" in dv:
            return dv["id"]
        if "time" in dv:
            return dv["time"].lstrip("+")
        if "text" in dv:
            return dv["text"]
        if "latitude" in dv:
            return (dv["latitude"], dv["longitude"])
        if "amount" in dv:
            return dv["amount"]
    return dv


# a person is born and dies in one place: where Wikidata marks one value preferred, the others are
# alternatives it ranks lower (Billie Holiday: Philadelphia preferred, Baltimore normal)
BEST_ONLY = {"P19", "P20", "P740"}


def statements(e: dict) -> dict:
    """Item-valued statements per property, as the build reads them: [{v, start, end, pit}],
    deprecated ones left out (as the harvest queries do), and for BEST_ONLY properties only the
    preferred value when there is one."""
    e = compact(e)
    out = {}
    for p in e["claims"]:
        rows = list(_rows(e, p))
        best = p in BEST_ONLY and any(r == "p" for _, r, _ in rows)
        for v, rank, quals in rows:
            if rank == "d" or (best and rank != "p") or not (isinstance(v, str) and v[:1] == "Q" and v[1:].isdigit()):
                continue
            q = lambda qp: next((x for x in map(_plain, quals.get(qp, [])) if x), None)
            out.setdefault(p, []).append({"v": v, "start": q("P580"), "end": q("P582"), "pit": q("P585")})
    return out


def names(e: dict, extra=True) -> set:
    e = compact(e)
    out = {(v, l, "label") for l, v in e.get("labels", {}).items()}
    out |= {(a, l, "alias") for l, vs in e.get("aliases", {}).items() for a in vs}
    if extra:
        for p, t in NAME_PROPS.items():
            for v, rank, _ in _rows(e, p):
                if rank == "d":
                    continue
                if isinstance(v, list) and v[:1] == ["M"] and v[2] in LANGS:
                    out.add((v[1], v[2], t))
                elif isinstance(v, str) and v not in ("-", "?"):
                    out.add((v, None, t))
    return out


def dates(e: dict, width) -> dict:
    """Birth, death, founding and dissolution dates as EDTF, the most precise of each."""
    e = compact(e)
    out = {}
    for p in DATE_PROPS:
        for v, rank, _ in _rows(e, p):
            if rank == "d" or not (isinstance(v, list) and v[:1] == ["T"]):
                continue
            d = edtf.from_wikidata(v[1].lstrip("+"), int(v[2] or 0))
            if d and (p not in out or width(d) < width(out[p])):
                out[p] = d
    return out


def values(e: dict, p: str) -> list:
    """Plain values of one property (ids, strings, coordinates), deprecated ones left out."""
    e = compact(e)
    return [x for v, rank, _ in _rows(e, p) if rank != "d" for x in [_plain(v)] if x is not None]


def time_value(e: dict, p: str):
    """[time, precision] of the first non-deprecated time statement of p, or None."""
    e = compact(e)
    for v, rank, _ in _rows(e, p):
        if rank != "d" and isinstance(v, list) and v[:1] == ["T"]:
            return [v[1].lstrip("+"), int(v[2] or 0)]
    return None
