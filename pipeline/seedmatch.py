"""How seed musician names (curation/seed_musicians.csv) are matched to Wikidata items.

Kept apart from harvest.py on purpose: a change to this file changes only the matching, so the
workflow re-runs just the matching against the stored snapshot (minutes) instead of a full refresh.
"""
import json
import re
import sys
from collections import Counter, defaultdict


def _harvest_module():
    """harvest.py's helpers, whether it was imported or is running as the main script."""
    m = sys.modules.get("harvest")
    return m if m is not None and hasattr(m, "chunks") else sys.modules["__main__"]


def _norm(s):
    import unicodedata
    s = unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode().lower()
    s = re.sub(r"^the\s+", "", s)
    return re.sub(r"[^a-z0-9]+", "", s)


def tier(name, h, i):
    """2: the name is the item's label; 1: one of its aliases; 0: neither (a looser match)."""
    same = lambda t: bool(t) and _norm(t) == _norm(name)
    m = h.get("match") or {}
    t = h.get("tier", 0)
    if same(m.get("text")):
        t = max(t, 2 if m.get("type") == "label" else 1)
    if same(h.get("label")) or same(i["label"]):
        t = max(t, 2)
    if any(same(a) for a in h.get("aliases") or []):
        t = max(t, 1)
    return t


def ranked(name, cands, info, test):
    best = {}
    for h in cands.get(name, []):
        i = info.get(h["id"])
        if i and test(i):
            t = tier(name, h, i)
            if t >= best.get(h["id"], (-1,))[0]:
                best[h["id"]] = (t, i["sitelinks"], h["id"], i)
    return sorted(best.values(), key=lambda m: (-m[0], -m[1]))


def choose(rows, cands, info, by_article):
    """Which item each listed name is, from the stored search results (cands: name -> hits),
    candidate facts (info: qid -> label, description, sitelinks, human, music, group) and
    article pins (by_article: title -> qid). Returns ({name: seed entry}, {qid: kind or None}).
    Runs in the harvest and again in the build, so matching rules can change without downloads."""
    entries, chosen = {}, {}
    musical = lambda name: ranked(name, cands, info, lambda i: (i["human"] and i["music"]) or i["group"])
    for r in rows:
        name = r["name"]
        if r.get("wikidata"):
            q = r["wikidata"][3:]
            entries[name] = {"genres": r["genres"], "qid": q, "status": "confirmed"}
            chosen[q] = None
            continue
        if r.get("article"):
            q = by_article.get(r["article"][1])
            i = info.get(q) or {}
            if q and (i.get("human") or i.get("group")):
                entries[name] = {"genres": r["genres"], "qid": q, "status": "confirmed", "label": i.get("label"),
                                 "description": i.get("description"), "sitelinks": i.get("sitelinks")}
                chosen[q] = "group" if (i.get("group") and not i.get("human")) else "person"
            else:      # no such article, or it isn't about a person or group (e.g. a disambiguation page)
                entries[name] = {"genres": r["genres"], "qid": None, "status": "unresolved",
                                 "alternatives": [f"article {r['article'][0]}wiki:{r['article'][1]} → {q or 'not found'}"]}
            continue
        if name not in cands:
            continue                       # never searched (the harvest hasn't seen this name yet)
        ms = musical(name)
        unverified = False
        if not ms:
            # a person with exactly this name whom Wikidata doesn't record as a musician (e.g. a lyricist
            # recorded only as a poet): proposed, but flagged for review
            ms = [m for m in ranked(name, cands, info, lambda i: i["human"]) if m[0] >= 1]
            unverified = bool(ms)
        if not ms:
            entries[name] = {"genres": r["genres"], "qid": None, "status": "unresolved",
                             "alternatives": sorted({h.get("id") for h in cands.get(name, [])})[:5]}
            continue
        t, sl, q, i = ms[0]
        rivals = [m for m in ms[1:] if m[0] == t and m[1] >= 0.5 * max(sl, 1)]
        status = ("unverified" if unverified else "ok" if t >= 1 and not rivals
                  else "ambiguous" if t >= 1 else "inexact")
        entries[name] = {"genres": r["genres"], "qid": q, "status": status, "label": i["label"],
                         "description": i["description"], "sitelinks": sl,
                         "alternatives": [f"{m[2]} {m[3]['label'] or ''} ({m[3]['description'] or ''}, {m[1]})"
                                          for m in ms[1:4]]}
        chosen[q] = "group" if (i["group"] and not i["human"]) else "person"
    return entries, chosen


def genre_parts(name):
    """'Cajun & zydeco' -> ['Cajun', 'zydeco']; 'Classical (Western art music)' -> ['Classical',
    'Western art music']: Wikidata usually has the parts of a combined genre as separate items."""
    inner = re.findall(r"\(([^)]*)\)", name)
    outer = re.sub(r"\([^)]*\)", " ", name)
    parts = []
    for chunk in [outer] + inner:
        parts += [p.strip() for p in re.split(r"\s*(?:&|/|,)\s*", chunk) if p.strip()]   # not "and": rhythm and blues
    return list(dict.fromkeys(parts))


def choose_genres(genres, cands, info):
    """Which Wikidata item(s) each Melomundi genre is, from stored search hits (cands: "key|part" ->
    hits) and candidate facts (info: qid -> label, sitelinks, genre). A combined genre is matched
    part by part. Runs in the harvest and again in the build."""
    out = {}
    for key, g in sorted(genres.items()):
        pin = g.get("wikidata")
        if pin:
            out[key] = {"qids": [pin] if isinstance(pin, str) else list(pin), "status": "confirmed", "parts": {}}
            continue
        parts = {}
        for part in genre_parts(g["name"]):
            if f"{key}|{part}" not in cands:
                continue
            names = {_norm(part), _norm(part + " music")}
            best = {}
            for h in cands[f"{key}|{part}"]:
                i = info.get(h["id"])
                if not i or not i["genre"]:
                    continue
                texts = [h.get("label"), (h.get("match") or {}).get("text"), i["label"]] + (h.get("aliases") or [])
                exact = any(_norm(t) in names for t in texts if t)
                best[h["id"]] = max(best.get(h["id"], (False, 0)), (exact, i["sitelinks"]))
            if best:
                q, (exact, _) = sorted(best.items(), key=lambda kv: (not kv[1][0], -kv[1][1], kv[0]))[0]
                parts[part] = {"qid": q, "status": "ok" if exact else "inexact", "label": info[q]["label"]}
            else:
                parts[part] = {"qid": None, "status": "unresolved"}
        if not parts:
            continue                       # never searched
        qids = list(dict.fromkeys(p["qid"] for p in parts.values() if p["qid"]))
        sts = {p["status"] for p in parts.values()}
        status = ("unresolved" if not qids else "ok" if sts == {"ok"}
                  else "partial" if "unresolved" in sts else "inexact")
        out[key] = {"qids": qids, "status": status, "parts": parts}
    return out


class SeedMatching:
    MUSIC_OCCUPATIONS = "wd:Q822146 wd:Q639669 wd:Q177220 wd:Q36834 wd:Q753110 wd:Q488205 wd:Q158852 wd:Q130857 wd:Q183945 wd:Q2252262"

    _norm = staticmethod(_norm)

    @classmethod
    def _close_title(cls, title, name):
        """A Wikipedia title close enough to a listed name to propose it: the same words with some left
        out ("Samini" for "Batman Samini"), or a near-identical spelling ("Amédé" for "Amédée")."""
        import difflib
        import unicodedata
        words = lambda s: [w for w in re.split(r"[^a-z0-9]+", unicodedata.normalize("NFKD", s).encode(
            "ascii", "ignore").decode().lower()) if w and w not in ("and", "the", "e", "y", "et")]
        t = words(re.sub(r"\s*\([^)]*\)$", "", title))
        n = words(name)
        if t and set(t) <= set(n):
            return True
        return difflib.SequenceMatcher(None, "".join(t), "".join(n)).ratio() >= 0.85

    def seed_musicians(self, rows):
        """Resolve seed names to Wikidata items (or take the confirmed id), then fetch them.
        Status: confirmed (id given), ok, ambiguous (another musical item matching the name equally
        well is at least half as well known), inexact (no exact name match), unverified (exact name,
        but not recorded as a musician), unresolved. An item whose label is the name outranks one
        that only has it as an alias.
        Pass 1 searches English (and 'mul') labels; names left without a musical candidate get
        pass 2: other-language label search, full-text search and an exact label/alias lookup."""
        H = _harvest_module()
        chunks, values_clause, val, log, NAME_LANGS = H.chunks, H.values_clause, H.val, H.log, H.NAME_LANGS
        cands = defaultdict(list)
        info = {}
        for attr in ("seed_evidence", "seed_info", "seed_articles"):
            if not hasattr(self, attr):
                setattr(self, attr, {})

        def add(name, hits):
            for h in hits:
                if re.fullmatch(r"Q\d+", h.get("id", "")):
                    cands[name].append(h)          # the same item may come from several searches

        def describe(ids):
            ids = sorted(set(ids) - set(info))
            for batch in chunks(ids, 150):
                self._run(f"""SELECT ?c ?l ?d ?sl ?human ?mus ?grp WHERE {{ {values_clause('c', batch)}
                    OPTIONAL {{ ?c rdfs:label ?le FILTER(LANG(?le) = "en") }}
                    OPTIONAL {{ ?c rdfs:label ?lm FILTER(LANG(?lm) = "mul") }}
                    BIND(COALESCE(?le, ?lm) AS ?l)
                    OPTIONAL {{ ?c schema:description ?d FILTER(LANG(?d) = "en") }}
                    OPTIONAL {{ ?c wikibase:sitelinks ?sl }}
                    BIND(EXISTS {{ ?c wdt:P31 wd:Q5 }} AS ?human)
                    BIND((EXISTS {{ VALUES ?o {{ {self.MUSIC_OCCUPATIONS} }} ?c wdt:P106/wdt:P279* ?o }}
                          || EXISTS {{ ?c wdt:P1303 [] }} || EXISTS {{ ?c wdt:P412 [] }} || EXISTS {{ ?c wdt:P264 [] }}) AS ?mus)
                    BIND(EXISTS {{ VALUES ?g {{ wd:Q215380 wd:Q2088357 }} ?c wdt:P31/wdt:P279* ?g }} AS ?grp)
                  }}""", lambda r: info.setdefault(val(r, "c"), {
                    "label": val(r, "l"), "description": val(r, "d"), "sitelinks": int(val(r, "sl") or 0),
                    "human": val(r, "human") == "true", "music": val(r, "mus") == "true",
                    "group": val(r, "grp") == "true"}))

        musical = lambda name: ranked(name, cands, info, lambda i: (i["human"] and i["music"]) or i["group"])

        todo = [r["name"] for r in rows if not r.get("wikidata") and not r.get("article")]
        # names pinned to a Wikipedia article: the item that article is about
        by_article = {}
        arts = [r for r in rows if r.get("article") and not r.get("wikidata")]
        for batch in chunks(arts, 100):
            vals = " ".join(f"({json.dumps(r['article'][1])}@{r['article'][0]} <https://{r['article'][0]}.wikipedia.org/>)"
                            for r in batch)
            self._run(f"""SELECT ?t ?site ?c WHERE {{ VALUES (?t ?site) {{ {vals} }}
                            ?a schema:about ?c ; schema:isPartOf ?site ; schema:name ?t }}""",
                      lambda r: by_article.__setitem__(val(r, "t"), val(r, "c")))
        for name in todo:                                            # pass 1
            try:
                add(name, self.net.wd_entities(name))
            except Exception as e:
                self.errors.append(f"seed search {name!r}: {e}")
        describe(h["id"] for hs in cands.values() for h in hs)
        retry = [n for n in todo if not musical(n)]
        for name in retry:                                           # pass 2
            for lang in ("pt", "es", "fr", "de", "it"):
                try:
                    add(name, self.net.wd_entities(name, lang=lang))
                except Exception as e:
                    self.errors.append(f"seed search {name!r} ({lang}): {e}")
            try:
                add(name, [{"id": q} for q in self.net.wd_search(name, limit=20)])
            except Exception as e:
                self.errors.append(f"seed full-text search {name!r}: {e}")
        for batch in chunks(retry, 40):                              # exact label or alias, any harvested language
            vals = " ".join(f"{json.dumps(n)}@{l}" for n in batch for l in NAME_LANGS)
            self._run(f"""SELECT ?c ?n ?t WHERE {{ VALUES ?n {{ {vals} }}
                            {{ ?c rdfs:label ?n BIND(2 AS ?t) }} UNION {{ ?c skos:altLabel ?n BIND(1 AS ?t) }} }} LIMIT 4000""",
                      lambda r: add(val(r, "n"), [{"id": val(r, "c"), "tier": int(val(r, "t"))}]))
        describe([h["id"] for n in retry for h in cands[n]] + list(by_article.values()))
        # pass 3: English Wikipedia's own search copes with spellings and forms Wikidata labels miss
        # ("Amédé Ardoin", "Mehr Ali and Sher Ali"); matches found this way are at best "inexact"
        still = [n for n in retry if not musical(n)]
        found = defaultdict(list)
        for name in still:
            try:
                res = self.net.wiki("en", action="query", list="search", srsearch=name, srlimit=5)
                for x in (res.get("query") or {}).get("search", []):
                    if self._close_title(x["title"], name):
                        found[x["title"]].append(name)
            except Exception as e:
                self.errors.append(f"seed Wikipedia search {name!r}: {e}")
        for batch in chunks(sorted(found), 100):
            vals = " ".join(f"{json.dumps(t)}@en" for t in batch)
            self._run(f"""SELECT ?t ?c WHERE {{ VALUES ?t {{ {vals} }}
                            ?a schema:about ?c ; schema:isPartOf <https://en.wikipedia.org/> ; schema:name ?t }}""",
                      lambda r: [add(n, [{"id": val(r, "c")}]) for n in found.get(val(r, "t"), [])])
        describe(h["id"] for n in still for h in cands[n])
        if still:
            log(f"  Wikipedia search for {len(still)} names: {sum(1 for n in still if musical(n))} now have a candidate")
        if retry:
            log(f"  second pass for {len(retry)} names: {sum(1 for n in retry if musical(n))} now have a candidate")
        # keep the evidence, so the build can run the choice again when the matching rules change
        for name in todo:
            self.seed_evidence[name] = [{k: h[k] for k in ("id", "match", "label", "aliases", "tier") if k in h}
                                        for h in cands.get(name, [])]
        self.seed_info.update(info)
        self.seed_articles.update(by_article)
        entries, chosen = choose(rows, self.seed_evidence, self.seed_info, self.seed_articles)
        self.seed.update(entries)
        # fetch everything about the chosen items
        need_kind = [q for q, k in chosen.items() if k is None and q not in self.artists]
        types = defaultdict(set)
        for batch in chunks(need_kind):
            self._run(f"""SELECT ?a ?type WHERE {{ {values_clause('a', batch)} ?a wdt:P31 ?type }}""",
                      lambda r: types[val(r, "a")].add(val(r, "type")))
        kinds = self._kinds(types)
        new = []
        for q, k in sorted(chosen.items()):
            if q not in self.artists:
                self._add_artist(q, k or kinds.get(q, "other"), 0)
                new.append(q)
        st = Counter(e["status"] for e in self.seed.values())
        log(f"  {len(rows)} seed names: {dict(st)}; {len(new)} artists to fetch")
        self.artist_details(new)
