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


def _qual(st, p):
    for s in (st.get("qualifiers") or {}).get(p, []):
        v = _value(s)
        if v:
            return v
    return None


def statements(e: dict) -> dict:
    """Item-valued statements per property, as the build reads them: [{v, start, end, pit}],
    deprecated ones left out (as the harvest queries do)."""
    out = {}
    for p, sts in (e.get("claims") or {}).items():
        for st in sts:
            if st.get("rank") == "deprecated":
                continue
            v = _value(st.get("mainsnak") or {})
            if isinstance(v, str) and v[:1] == "Q" and v[1:].isdigit():
                out.setdefault(p, []).append({"v": v, "start": _qual(st, "P580"), "end": _qual(st, "P582"),
                                              "pit": _qual(st, "P585")})
    return out


def names(e: dict, extra=True) -> set:
    out = {(v, l, "label") for l, v in e.get("labels", {}).items()}
    out |= {(a, l, "alias") for l, vs in e.get("aliases", {}).items() for a in vs}
    if extra:
        for p, t in NAME_PROPS.items():
            for st in (e.get("claims") or {}).get(p, []):
                snak = st.get("mainsnak") or {}
                dv = (snak.get("datavalue") or {}).get("value")
                if isinstance(dv, dict) and dv.get("language") in LANGS:
                    out.add((dv["text"], dv["language"], t))
                elif isinstance(dv, str):
                    out.add((dv, None, t))
    return out


def dates(e: dict, width) -> dict:
    """Birth, death, founding and dissolution dates as EDTF, the most precise of each."""
    out = {}
    for p in DATE_PROPS:
        for st in (e.get("claims") or {}).get(p, []):
            if st.get("rank") == "deprecated":
                continue
            dv = ((st.get("mainsnak") or {}).get("datavalue") or {}).get("value")
            if not isinstance(dv, dict) or "time" not in dv:
                continue
            d = edtf.from_wikidata(dv["time"].lstrip("+"), int(dv.get("precision") or 0))
            if d and (p not in out or width(d) < width(out[p])):
                out[p] = d
    return out


def values(e: dict, p: str) -> list:
    """Plain values of one property (ids, strings, coordinates), deprecated ones left out."""
    return [v for st in (e.get("claims") or {}).get(p, []) if st.get("rank") != "deprecated"
            for v in [_value(st.get("mainsnak") or {})] if v is not None]
