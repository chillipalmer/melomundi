"""Seconds to wait before the next genre: until the 5-hour window starts again, once three quarters of it are used."""
import json, sys, time

# Noah, 31 Dec, 3:51 pm: start now; so the window that ends at 06:50 UTC may be used nearly to its end
LIMIT = .95 if time.time() < 1798699800 else .75
use, status, reset = 0, "allowed", 0
for line in open(sys.argv[1], encoding="utf-8", errors="replace"):
    try: e = json.loads(line)
    except ValueError: continue
    if e.get("type") == "rate_limit_event":
        i = e.get("rate_limit_info", {}); w = i.get("unifiedWindows", {}).get("five_hour", {})
        use, status = w.get("utilization", use), i.get("status", status)
        for k, v in w.items():
            if "reset" in k.lower() and isinstance(v, (int, float)): reset = v / 1000 if v > 1e11 else v
print(0 if use < LIMIT and status != "rejected" else int(min(18000, max(60, reset - time.time() + 60))) if reset > time.time() else 2400)
