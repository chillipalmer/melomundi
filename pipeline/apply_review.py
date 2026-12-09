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
        lines = ["[[reject]]", f"role = {q(item['type'])}", f"place = {q(item['to'])}   # {item['toName']}",
                 'reason = "Rejected in link review: the article sentence does not support it"', f"sources = [{src}]"]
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


def main(decisions_path, items_path):
    items = {x["id"]: x for x in json.load(open(items_path, encoding="utf-8"))}
    decisions = json.load(open(decisions_path, encoding="utf-8"))
    by_artist, counts = {}, {"accept": 0, "reject": 0, "already": 0, "unknown": 0}
    for d in decisions:
        x = items.get(d["id"])
        if not x or d.get("decision") not in ("accept", "reject"):
            counts["unknown"] += 1
            continue
        by_artist.setdefault(x["from"], []).append((x, d["decision"]))
    for aid, rows in by_artist.items():
        path = file_for(aid, rows[0][0]["fromName"])
        text = open(path, encoding="utf-8").read() if os.path.exists(path) else \
            f"# {rows[0][0]['fromName']}\nartist = {q(aid)}\n"
        for x, dec in rows:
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
