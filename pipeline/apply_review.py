"""Write decisions from the link review page into curation/artists/.

  python pipeline/apply_review.py decisions.json items.json

decisions.json: a list of {"id", "decision": "accept"|"reject"} (exported from the review
page's store). items.json: the suggestions the page showed. Accepted links become
[[connection]] blocks, rejected ones [[reject_connection]] blocks, so the build never
suggests them again. Blocks already present in an artist's file are not added twice.
"""
import glob
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from build import slug  # noqa: E402

ARTISTS = os.path.join(HERE, "..", "curation", "artists")


def q(s):
    return json.dumps(s, ensure_ascii=False)


PLACE_ROLES = {"born", "lived", "formed", "died", "active", "studied"}
# decisions carry the chosen place of a conflict card as "choice"


def place_block(item, decision):
    """A place from article text: confirmed as a curated fact, or rejected (kept, marked rejected)."""
    src = f'{{ url = {q(item["url"])}, quote = {q(item["quote"])} }}'
    if decision == "accept":
        lines = ["[[fact]]", f"role = {q(item['type'])}", f"place = {q(item['to'])}   # {item['toName']}"]
        if item.get("date"):
            lines.append(f"date = {q(item['date'])}")
        lines.append(f"sources = [{src}]")
        lines.append('note = "Confirmed in link review"')
    else:
        lines = ["[[reject]]", f"role = {q(item['type'])}"]
        if item.get("to"):
            lines.append(f"place = {q(item['to'])}   # {item['toName']}")
        if item.get("reject_date"):
            lines.append(f"date = {q(item['reject_date'])}")    # only this date is wrong
        lines += ['reason = "Rejected in link review"', f"sources = [{src}]"]
    return "\n".join(lines) + "\n"


def block(item, decision):
    if item["type"] in PLACE_ROLES:
        return place_block(item, decision)
    head = "connection" if decision == "accept" else "reject_connection"
    src = {"url": item["url"], "quote": item["quote"]} if item.get("url") else None
    lines = [f"[[{head}]]", f"type = {q(item['type'])}", f"artist = {q(item['to'])}   # {item['toName']}"]
    if decision == "accept" and item.get("date"):
        lines.append(f"date = {q(item['date'])}")
    if decision == "reject":
        lines.append('reason = "Rejected in link review"')
    if src:
        lines.append(f"sources = [{{ url = {q(src['url'])}, quote = {q(src['quote'])} }}]")
    return "\n".join(lines) + "\n"


def file_for(aid, name):
    hits = glob.glob(os.path.join(ARTISTS, f"*--{aid[3:]}.toml"))
    return hits[0] if hits else os.path.join(ARTISTS, f"{slug(name)}--{aid[3:]}.toml")


PLACES = os.path.join(HERE, "..", "curation", "places")


def osm_place_file(item):
    """A confirmed OpenStreetMap street is kept in curation with its coordinates, so it stays even if
    OpenStreetMap changes or the street can no longer be found."""
    pid = item["to"]
    path = os.path.join(PLACES, pid.replace(":", "-") + ".toml")
    if os.path.exists(path) or item.get("toLat") is None:
        return
    osm = pid[4:].replace(":", "/")
    lines = [f"# {item['toName']}: present-day street on OpenStreetMap, confirmed in link review",
             f"place = {q(pid)}", f"name = {q(item['toName'])}", 'precision = "site"',
             f"lat = {item['toLat']}", f"lon = {item['toLon']}", "radius_m = 150",
             f'sources = [{{ url = "https://www.openstreetmap.org/{osm}" }}]']
    if item.get("toParent"):
        lines += ["", "[[parent]]", f"place = {q(item['toParent'])}", 'relation = "admin"']
    os.makedirs(PLACES, exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")


GENRES = os.path.join(HERE, "..", "curation", "genres.toml")


def genre_blocks(item):
    """An accepted genre card: each place shown becomes a curated [[<genre>.fact]], role originated,
    with the card's own sources (the Wikipedia revision and quote, or the Wikidata item)."""
    key = item["from"][3:]
    out = []
    for p in item.get("places") or []:
        if p.get("curated"):
            continue
        srcs = []
        for s_ in p.get("sources") or []:
            if s_.get("url"):
                srcs.append(f"{{ url = {q(s_['url'])}" + (f", quote = {q(s_['quote'][:400])}" if s_.get("quote") else "") + " }")
        if not srcs:
            continue
        lines = [f"[[{key}.fact]]", 'role = "originated"', f"place = {q(p['place'])}   # {p['name']}"]
        if p.get("date"):
            lines.append(f"date = {q(p['date'])}")
        lines += [f"sources = [{', '.join(srcs)}]", 'note = "Confirmed in genre review"']
        out.append((f"[[{key}.fact]]\nrole = \"originated\"\nplace = {q(p['place'])}", "\n".join(lines) + "\n"))
    return out


def apply_genres(rows, counts):
    text = open(GENRES, encoding="utf-8").read()
    if "# ---- Confirmed in genre review" not in text:
        text = text.rstrip("\n") + "\n\n# ---- Confirmed in genre review: where each genre originated\n"
    for x, dec in rows:
        if dec != "accept":
            continue                  # a wrong card is fixed from its note, by hand
        for marker, blk in genre_blocks(x):
            if marker in text:
                counts["already"] += 1
                continue
            text = text.rstrip("\n") + "\n\n" + blk
            counts["accept"] += 1
    with open(GENRES, "w", encoding="utf-8") as fh:
        fh.write(text)


def dispute_items(x, d):
    """A conflict card: the chosen claim becomes a curated fact, the others rejections. "None of these"
    is fixed from its note by hand."""
    if d.get("decision") != "accept" or not d.get("choice"):
        return []
    out = []
    opts = x.get("places") or []
    chosen_i = next((i for i, p in enumerate(opts) if p.get("place") == d["choice"]), None)
    chosen = opts[chosen_i] if chosen_i is not None else {}
    for i, p in enumerate(opts):
        src = next((s_ for s_ in p.get("sources") or [] if s_.get("url")), {})
        item = {"type": x["role"], "to": p.get("place"), "toName": p["name"], "date": p.get("date"),
                "url": src.get("url") or f"https://www.wikidata.org/wiki/{x['from'][3:]}", "quote": src.get("quote") or ""}
        if i == chosen_i:
            out.append((item, "accept"))
        elif not p.get("place") or p.get("place") == chosen.get("place"):
            # the same place (or none) with another date: only that date is wrong
            if p.get("date") and p.get("date") != chosen.get("date"):
                out.append(({**item, "to": p.get("place"), "reject_date": p["date"]}, "reject"))
        else:
            out.append((item, "reject"))
    # a claim that never conflicted (a city containing the chosen bairro) is left alone, and so is a
    # coarser place right around the chosen one (Istanbul, when Arnavutköy is chosen)
    import math
    rank = {"site": 0, "neighbourhood": 1, "locality": 2, "region": 3, "country": 4}
    chosen = next((p for p in x.get("places") or [] if p.get("place") == d["choice"]), {})
    def around(p):
        if None in (p.get("lat"), chosen.get("lat")) or rank.get(p.get("precision"), 5) <= rank.get(chosen.get("precision"), 5):
            return False
        la1, lo1, la2, lo2 = map(math.radians, (p["lat"], p["lon"], chosen["lat"], chosen["lon"]))
        km = 6371 * 2 * math.asin(math.sqrt(math.sin((la2 - la1) / 2) ** 2 + math.cos(la1) * math.cos(la2) * math.sin((lo2 - lo1) / 2) ** 2))
        return km <= 25 and p.get("precision") != "country"
    out = [(xi, dec) for (xi, dec) in out
           if dec == "accept" or xi.get("reject_date") or
           not around(next(p for p in opts if p.get("place") == xi["to"] and p.get("date") == xi["date"]))]
    return out


def main(decisions_path, items_path):
    items = {x["id"]: x for x in json.load(open(items_path, encoding="utf-8"))}
    decisions = json.load(open(decisions_path, encoding="utf-8"))
    by_artist, counts = {}, {"accept": 0, "reject": 0, "already": 0, "unknown": 0}
    for d in decisions:
        x = items.get(d["id"])
        if not x or d.get("decision") not in ("accept", "reject", "open"):
            counts["unknown"] += 1
            continue
        if x["type"] == "dispute" and d.get("decision") == "open":
            by_artist.setdefault(x["from"], []).append(({"type": "open", "role": x["role"], "fromName": x["fromName"],
                                                         "note": d.get("note") or ""}, "open"))
            continue
        if x["type"] == "dispute":
            for xi, dec in dispute_items(x, d):
                by_artist.setdefault(x["from"], []).append(({**xi, "fromName": x["fromName"]}, dec))
            continue
        by_artist.setdefault(x["from"], []).append((x, d["decision"]))
    genre_rows = [r for k in [k for k in by_artist if k.startswith("mm:")] for r in by_artist.pop(k)]
    if genre_rows:
        apply_genres(genre_rows, counts)
    for aid, rows in by_artist.items():
        path = file_for(aid, rows[0][0]["fromName"])
        text = open(path, encoding="utf-8").read() if os.path.exists(path) else \
            f"# {rows[0][0]['fromName']}\nartist = {q(aid)}\n"
        for x, dec in rows:
            if dec == "open":
                blk = (f'[[open]]\nrole = {q(x["role"])}\n'
                       f'note = {q(x["note"] or "Sources genuinely disagree (conflict review)")}\n')
                if blk.split("note")[0] not in text:
                    text = text.rstrip("\n") + "\n\n" + blk
                    counts["accept"] += 1
                continue
            if x["type"] in PLACE_ROLES:
                marker = f"role = {q(x['type'])}\nplace = {q(x['to'])}"
            else:
                head = "connection" if dec == "accept" else "reject_connection"
                marker = f"[[{head}]]\ntype = {q(x['type'])}\nartist = {q(x['to'])}"
            if marker in text:
                counts["already"] += 1
                continue
            text = text.rstrip("\n") + "\n\n" + block(x, dec)
            counts[dec] += 1
            if dec == "accept" and str(x["to"]).startswith("osm:"):
                osm_place_file(x)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)
    print(f"{counts['accept']} accepted, {counts['reject']} rejected written; "
          f"{counts['already']} already present; {counts['unknown']} not matched")


if __name__ == "__main__":
    main(*sys.argv[1:3])
