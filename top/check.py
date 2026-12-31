"""Checks the form of top/out/<genre>.json."""
import json, re, sys

g = sys.argv[1]; bad = []
assert re.fullmatch(r"[a-z0-9-]+", g)
d = json.load(open(f"top/out/{g}.json", encoding="utf-8"))
ns = {s["n"] for s in d["sources"]}
if len(ns) != len(d["sources"]): bad.append("source numbers repeat")
for s in d["sources"]:
    if not re.match(r"https?://", s.get("url", "")): bad.append(f"source {s['n']}: no address")
    for k, v in (("scope", ("all", "part")), ("quality", ("high", "ok", "low"))):
        if s.get(k) not in v: bad.append(f"source {s['n']}: {k} is {s.get(k)!r}")
    if not re.fullmatch(r"[a-z]{2,3}", s.get("lang", "")): bad.append(f"source {s['n']}: lang")
seen = set()
for a in d["artists"]:
    if a["name"].lower() in seen: bad.append(f"twice: {a['name']}")
    seen.add(a["name"].lower())
    if not a.get("in"): bad.append(f"{a['name']}: no source")
    for n, w in a.get("in", []):
        if n not in ns or w not in ("top", "named"): bad.append(f"{a['name']}: {n} {w}")
    if len({n for n, _ in a.get("in", [])}) != len(a.get("in", [])): bad.append(f"{a['name']}: a source twice")
    if a.get("role") not in ("composer", "performer", "both"): bad.append(f"{a['name']}: role {a.get('role')!r}")
    if a.get("wiki") and not re.match(r"[a-z-]{2,12}:.", a["wiki"]): bad.append(f"{a['name']}: wiki {a['wiki']}")
print("\n".join(bad) or f"fine: {len(d['sources'])} sources, {len(d['artists'])} artists")
