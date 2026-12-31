#!/usr/bin/env python3
"""app/data/listen_ch.json for the site: the videos of the channels looked over by hand (listen/channels_ok.json,
Wikidata id: channel). Usage: approved.py channels.json out.json"""
import json, sys

S, ok = json.load(open(sys.argv[1])), json.load(open("listen/channels_ok.json"))
out = {q: x["v"] for q, x in S.items() if x.get("v") and ok.get(q) == x.get("c")}
json.dump(out, open(sys.argv[2], "w"), separators=(",", ":"))
print(len(out), "musicians with videos from their channel")
