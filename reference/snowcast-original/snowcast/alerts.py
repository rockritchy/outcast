#!/usr/bin/env python3
"""Email text for Snowcast Oregon alerts, from data.json.

  python3 -I alerts.py DIR powder         -> JSON {"send": bool, "subject", "body", "keys"} for new powder alerts
  python3 -I alerts.py DIR mark KEY...    -> record those powder alerts as sent (DIR/sent_log.json)
  python3 -I alerts.py DIR daily          -> JSON {"subject", "body"} for the 6 AM "where to ski today" email
"""
import json, os, sys
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

LINK = "https://YOUR-SITE-URL"  # page link put in the alert emails
POWDER_IN = 8.0


def load(d):
    return json.load(open(os.path.join(d, "data.json")))


def today_for(r):
    return datetime.now(ZoneInfo(r.get("tz", "America/Los_Angeles"))).date()


def dname(s):
    return date.fromisoformat(s).strftime("%a %b %-d")


def powder(d):
    data = load(d)
    try:
        sent = set(json.load(open(os.path.join(d, "sent_log.json"))))
    except Exception:
        sent = set()
    hits = []
    for r in data["resorts"]:
        t = today_for(r)
        rows = {x["date"]: x for x in r["days"] if not x["past"]}
        for k in (1, 2):  # tonight (ends tomorrow 9 AM) and tomorrow night
            day = rows.get((t + timedelta(days=k)).isoformat())
            if not day or (day.get("overnight") or 0) < POWDER_IN:
                continue
            key = f'{r["id"]}:{day["date"]}'
            if key in sent:
                continue
            f = day["overnight"] / day["snow"] if day.get("snow") else 1
            lo = round(max((day.get("p10") or 0) * f, day["overnight"] * 0.5))
            hi = round(max((day.get("p90") or 0) * f, day["overnight"]))
            hits.append((key, r, day, lo, hi))
    if not hits:
        return dict(send=False)
    lines = ["Powder alert from Snowcast Oregon", ""]
    for key, r, day, lo, hi in hits:
        night = "tonight" if day["date"] == (today_for(r) + timedelta(days=1)).isoformat() else "tomorrow night"
        lines.append(f'{r["name"]}: {round(day["overnight"])}" expected {night} (5 PM to 9 AM), likely {lo}" to {hi}", '
                     f'for first chair {dname(day["date"])}.')
        if r.get("best_day"):
            lines.append(f'  Best day this week at {r["short"]}: {dname(r["best_day"])}.')
        if day.get("type") and day["type"] != "snow":
            lines.append(f'  Heads up: {day["type"]} is possible at the base.')
    lines += ["", f"Full forecast: {LINK}", "", "Sent automatically by your Snowcast refresh. Alerts stop April 4."]
    names = ", ".join(dict.fromkeys(h[1]["short"] for h in hits))
    return dict(send=True, subject=f"Powder alert: {names}", body="\n".join(lines), keys=[h[0] for h in hits])


def mark(d, keys):
    p = os.path.join(d, "sent_log.json")
    try:
        sent = json.load(open(p))
    except Exception:
        sent = []
    sent = list(dict.fromkeys(sent + keys))[-500:]
    json.dump(sent, open(p, "w"))
    return dict(marked=keys)


def daily(d):
    data = load(d)
    ranked = []
    for r in data["resorts"]:
        t = today_for(r).isoformat()
        day = next((x for x in r["days"] if x["date"] == t), None)
        if not day:
            continue
        on, sn = day.get("overnight") or 0, day.get("day") or 0
        gust, rp = day.get("lift_gust") or 0, day.get("rain_pop") or 0
        sun, cloud = day.get("sun_hours") or 0, day.get("cloud")
        score = on * 1.5 + sn * 0.5 - rp / 15 - max(0, gust - 35) * 0.2 + sun * 0.3
        bluebird = on >= 4 and cloud is not None and cloud < 30
        if bluebird:
            score += 3
        ranked.append((score, r, day, bluebird))
    ranked.sort(key=lambda x: -x[0])
    lines = [f"Where to ski today, {date.today().strftime('%A %B %-d')}", ""]
    for i, (sc, r, day, bb) in enumerate(ranked, 1):
        bits = [f'{round(day.get("overnight") or 0)}" overnight', f'{round(day.get("day") or 0)}" during the day']
        if day.get("lift_gust") is not None:
            bits.append(f'gusts to {day["lift_gust"]} mph')
        if day.get("rain_pop"):
            bits.append(f'{day["rain_pop"]}% rain risk at the base')
        if day.get("sun_hours") is not None:
            bits.append(f'{day["sun_hours"]} hours of sun')
        tag = " (bluebird powder day!)" if bb else ""
        lines.append(f'{i}. {r["name"]}{tag}: ' + ", ".join(bits) + f'. High {day.get("hi")}°F.')
    lines += ["", f"Full forecast: {LINK}", "", "Sent automatically by Snowcast. Daily emails stop April 4."]
    top = ranked[0][1]["name"] if ranked else "no data"
    return dict(subject=f"Ski today: {top}", body="\n".join(lines))


if __name__ == "__main__":
    d, cmd = sys.argv[1], sys.argv[2]
    out = powder(d) if cmd == "powder" else mark(d, sys.argv[3:]) if cmd == "mark" else daily(d)
    print(json.dumps(out, indent=1))
