"""Plan usage from a `claude -p --output-format stream-json --verbose` log: the 7-day and 5-hour window
utilization (0–1) and status of the last rate_limit_event, printed as "<7day> <5hour> <status>" (-1 if absent)."""
import json
import sys

week, hours, status = -1, -1, "allowed"
for line in open(sys.argv[1], encoding="utf-8", errors="replace"):
    try:
        e = json.loads(line)
    except ValueError:
        continue
    if e.get("type") == "rate_limit_event":
        info = e.get("rate_limit_info", {})
        w = info.get("unifiedWindows", {})
        week = w.get("seven_day", {}).get("utilization", week)
        hours = w.get("five_hour", {}).get("utilization", hours)
        status = info.get("status", status)
print(week, hours, status)
