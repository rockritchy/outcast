#!/usr/bin/env python3
"""Ready-to-send email text, built from data.json (Outcast; replaces Jordan's alerts.py).

Writes OUT/emails/daily.json and OUT/emails/alerts.json. The site only publishes this text; a
separate sender (outside this repo) emails it. The sender keeps no memory: every email and alert has
a stable id that also appears in its text, and the sender skips any id already in its Sent mail.

  daily.json   {id, date, generated_utc, season_end, subject, body, image, html}
               id SC-daily-<Pacific date>. Favorites first, then the top 5 other drivable PNW resorts
               and the top 3 Colorado resorts for today.
  alerts.json  {generated_utc, season_end, alerts: [{id, kind, resort, region, date, expires_utc, title, text,
               image}]}
    powder  8 in or more (config/site.toml powder_inches) overnight, tonight or tomorrow night,
            id SC-<resort>-<date of first chair>. Listed until that morning passes.
    storm   NWS Winter Storm, Blizzard or Ice Storm Warning (advisories do not count),
            id SC-storm-<resort>-<local date the warning starts>. The start date, not the issue
            time, so a reissued warning keeps its id. Listed until the warning ends.
            Its text also names nearby closures and chain or traction rules, from the live maps/roads.json.
  image is the address of a picture (graphics.py): daily.png, or <alert id>.png. html is the morning email as
  HTML, with the picture as its first attachment (cid:att0). Both are left out if drawing fails, so the
  text still goes out.
  Alerts are for the Northwest only: the favorites always, plus up to 5 other drivable resorts
  (resorts.toml drivable, default true) ranked by overnight snow, powder and storm ranked
  separately. Once listed, an alert stays listed until it expires, even if a later build drops it
  (the previous alerts.json is read back for that).

Usage: python3 -I alerts.py DATA_JSON OUT_DIR [PREVIOUS_ALERTS_JSON]
"""
import json, os, sys, tomllib, urllib.request
from html import escape
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # python3 -I leaves this folder out
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
with open(os.path.join(ROOT, "config", "site.toml"), "rb") as fh:
    SITE = tomllib.load(fh)
LINK = SITE["site_url"]
POWDER_IN = float(SITE.get("powder_inches", 8.0))
HOME_TZ = ZoneInfo("America/Los_Angeles")  # the owner's day; each resort's own dates use its tz
STORMS = ("Winter Storm Warning", "Blizzard Warning", "Ice Storm Warning")
with open(os.path.join(ROOT, "config", "resorts.toml"), "rb") as fh:
    DRIVABLE = {r["id"]: r.get("drivable", True) for r in tomllib.load(fh)["resort"]}
ALERT_REGIONS = ("pnw",)
OTHERS = 5


def local_today(r):
    return datetime.now(ZoneInfo(r["tz"])).date()


def dname(s):
    d = date.fromisoformat(s) if isinstance(s, str) else s
    return d.strftime("%a %b ") + str(d.day)


def inch(x):
    x = x or 0
    return "<1\"" if 0 < x < 1 else f'{round(x)}"'


def utc(dt):
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%MZ")


def last_run(data):
    """When the forecast was built, in Pacific time: 'Tue Dec 22, 2:48 AM PST'. None if unknown."""
    try:
        t = datetime.fromisoformat(data["generated_utc"].replace("Z", "+00:00")).astimezone(HOME_TZ)
    except (KeyError, AttributeError, ValueError):
        return None
    return f"{dname(t.date())}, {t.strftime('%I:%M %p').lstrip('0')} {t.strftime('%Z')}"


def score(day):
    """Jordan's 'where to ski today' score, unchanged."""
    on, sn = day.get("overnight") or 0, day.get("day") or 0
    gust, rp = day.get("lift_gust") or 0, day.get("rain_pop") or 0
    sun, cloud = day.get("sun_hours") or 0, day.get("cloud")
    s = on * 1.5 + sn * 0.5 - rp / 15 - max(0, gust - 35) * 0.2 + sun * 0.3
    bluebird = on >= 4 and cloud is not None and cloud < 30
    return s + (3 if bluebird else 0), bluebird


def line(r, day, bb):
    bits = [f'{inch(day.get("overnight"))} overnight', f'{inch(day.get("day"))} during the day']
    if day.get("lift_gust") is not None:
        bits.append(f'gusts to {day["lift_gust"]} mph')
    if day.get("rain_pop"):
        bits.append(f'{day["rain_pop"]}% rain risk at the base')
    if day.get("sun_hours") is not None:
        bits.append(f'{day["sun_hours"]} h of sun')
    hi = f' High {round(day["hi"])}F.' if day.get("hi") is not None else ""
    return f'{r["name"]}{" (bluebird powder day!)" if bb else ""}: ' + ", ".join(bits) + "." + hi


def daily(data, now, outdir):
    today = now.astimezone(HOME_TZ).date()
    favs = favorites(data)
    rows = []
    for r in data["resorts"]:
        t = local_today(r).isoformat()
        day = next((x for x in r["days"] if x["date"] == t), None)
        if day:
            sc, bb = score(day)
            rows.append((sc, r, day, bb))
    rows.sort(key=lambda x: -x[0])
    fav = sorted([x for x in rows if x[1]["id"] in favs], key=lambda x: favs.index(x[1]["id"]))
    pnw = [x for x in rows if x[1]["region"] == "pnw" and x[1]["id"] not in favs and DRIVABLE.get(x[1]["id"], True)][:5]
    co = [x for x in rows if x[1]["region"] == "colorado" and x[1]["id"] not in favs][:3]
    eid = f"SC-daily-{today.isoformat()}"
    best = rows[0][1]["name"] if rows else "no data"
    groups = (("Your favorites", fav), ("Best of the rest, Pacific Northwest", pnw), ("Colorado I-70", co))
    ran = last_run(data)
    out = [f"Where to ski today, {today.strftime('%A %B ')}{today.day}"] + ([f"Forecast last run: {ran}"] if ran else []) + [""]
    for title, part in groups:
        if not part:
            continue
        out.append(title)
        out += [f"- {line(r, day, bb)}" for sc, r, day, bb in part]
        out.append("")
    if rows:
        out.append(f"Top pick overall: {best}.")
    out += ["", f"Full forecast: {LINK}", f"Daily emails stop after {data['season_end']}.", "", eid]
    res = dict(id=eid, date=today.isoformat(), generated_utc=data.get("generated_utc"), season_end=data["season_end"],
                subject=f"Ski today: {best} [{eid}]", body="\n".join(out))
    try:
        import graphics
        byid = {r["id"]: r for r in data["resorts"]}
        graphics.daily_png(os.path.join(outdir, "daily.png"), today.strftime("%A, %B ") + str(today.day), best,
                           [(t, [(r, d) for _, r, d, _ in part]) for t, part in groups if part],
                           [byid[i] for i in favs if i in byid], ran)
        res["image"] = f"{LINK}emails/daily.png"
        res["html"] = daily_html(best, groups, data["season_end"], eid, ran)
    except Exception as e:
        print(f"daily picture failed, sending text only: {e}", file=sys.stderr)
    return res


def daily_html(best, groups, season_end, eid, ran):
    """Picture, a link to the site, then the same lines as the plain text (for when pictures are blocked)."""
    font = "font-family:Arial,Helvetica,sans-serif;color:#15261f"
    h = [f'<div style="max-width:600px;{font};font-size:14px;line-height:1.45">',
         f'<p style="margin:0 0 10px;font-size:15px"><b>Forecast last run: {escape(ran)}</b></p>' if ran else "",
         f'<img src="cid:att0" width="600" alt="Snow chart. Top pick today: {escape(best)}" style="width:100%;max-width:600px;height:auto;border:0">',
         f'<p style="margin:16px 0"><a href="{LINK}" style="color:#13664f;font-weight:bold">Open the full forecast</a></p>']
    for title, part in groups:
        if part:
            items = "".join(f"<li>{escape(line(r, d, bb), quote=False)}</li>" for _, r, d, bb in part)
            h.append(f'<p style="margin:14px 0 4px"><b>{escape(title)}</b></p><ul style="margin:0;padding-left:20px">{items}</ul>')
    h.append(f'<p style="font-size:12px;color:#5a6b64">Daily emails stop after {season_end}.<br>{eid}</p></div>')
    return "\n".join(h)


def live_roads():
    """The road status the hourly maps job last published. Without it the alert goes out with no travel line."""
    try:
        req = urllib.request.Request(f"{LINK}maps/roads.json", headers={"User-Agent": "outcast-personal-site/1.0"})
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read())
    except Exception as e:
        print(f"road status not read, storm alerts go out without travel notices: {e}", file=sys.stderr)
        return {}


TRAVEL_KM = 40  # the same distance the page uses for its travel notices


def travel(roads, rid, now):
    """Closures and chain or traction rules near a resort, worst first: 'Travel: Closed: I-90. Chains required: US 26.'"""
    if now.timestamp() - (roads.get("generated") or 0) > 6 * 3600:
        return ""
    by = {}
    for x in (roads.get("events") or {}).get(rid, []) + (roads.get("roads") or {}).get(rid, []):
        if x.get("lvl") and (x.get("km") or 0) <= TRAVEL_KM:
            by.setdefault((-x["lvl"], x["note"]), []).append(x["name"])
    if not by:
        return ""
    return "\nTravel: " + " ".join(f'{note}: {", ".join(dict.fromkeys(names))}.' for (_, note), names in sorted(by.items())) + " Check again before you leave."


def favorites(data):
    return data.get("default_favorites") or SITE.get("default_favorites", [])


def overnight_soon(r):
    t = local_today(r)
    rows = {x["date"]: x for x in r["days"] if not x["past"]}
    return max((rows.get((t + timedelta(days=k)).isoformat()) or {}).get("overnight") or 0 for k in (1, 2))


def pick(cands, favs):
    """Favorites always, plus the OTHERS best other resorts by overnight snow."""
    fav = [c for c in cands if c["resort"] in favs]
    rest = sorted([c for c in cands if c["resort"] not in favs], key=lambda c: -c["_rank"])
    top = []
    for c in rest:
        if c["resort"] not in top and len(top) < OTHERS:
            top.append(c["resort"])
    return fav + [c for c in rest if c["resort"] in top]


def alerts(data, now, previous=None, roads=None):
    favs = favorites(data)
    ran = last_run(data)
    stamp_line = f"\nForecast last run: {ran}" if ran else ""
    out = []
    for r in data["resorts"]:
        if r["region"] not in ALERT_REGIONS or not (r["id"] in favs or DRIVABLE.get(r["id"], True)):
            continue
        rank = overnight_soon(r)
        tz = ZoneInfo(r["tz"])
        t = local_today(r)
        rows = {x["date"]: x for x in r["days"] if not x["past"]}
        # powder: tonight (ends tomorrow 9 AM) and tomorrow night
        for k in (1, 2):
            dd = t + timedelta(days=k)
            day = rows.get(dd.isoformat())
            if not day or (day.get("overnight") or 0) < POWDER_IN:
                continue
            f = day["overnight"] / day["snow"] if day.get("snow") else 1
            lo = round(max((day.get("p10") or 0) * f, day["overnight"] * 0.5))
            hi = round(max((day.get("p90") or 0) * f, day["overnight"]))
            night = "tonight" if k == 1 else "tomorrow night"
            text = (f'{r["name"]}: {round(day["overnight"])}" expected {night} (5 PM to 9 AM), likely {lo}" to {hi}", '
                    f'for first chair {dname(dd)}.')
            if r.get("best_day"):
                text += f' Best day this week at {r["short"]}: {dname(r["best_day"])}.'
            if day.get("type") and day["type"] != "snow":
                text += f' Heads up: {day["type"]} possible at the base.'
            aid = f'SC-{r["id"]}-{dd.isoformat()}'
            out.append(dict(id=aid, kind="powder", _rank=day["overnight"], resort=r["id"], region=r["region"], date=dd.isoformat(),
                            expires_utc=utc(datetime.combine(dd, time(9, 0), tz)),
                            title=f'Powder alert: {r["name"]}, {round(day["overnight"])}" by {dname(dd)} [{aid}]',
                            text=text + stamp_line + f"\n{LINK}#{r['id']}\n{aid}"))
        # storm warnings
        for a in (r.get("nws") or {}).get("alerts") or []:
            if a.get("event") not in STORMS or not a.get("onset"):
                continue
            try:
                on = datetime.fromisoformat(a["onset"]).astimezone(tz)
                end = datetime.fromisoformat(a["ends"]) if a.get("ends") else on + timedelta(days=1)
            except ValueError:
                continue
            if end < now:
                continue
            aid = f'SC-storm-{r["id"]}-{on.date().isoformat()}'
            if any(x["id"] == aid for x in out):
                continue
            out.append(dict(id=aid, kind="storm", _rank=rank, resort=r["id"], region=r["region"], date=on.date().isoformat(),
                            expires_utc=utc(end), title=f'{a["event"]}: {r["name"]} [{aid}]',
                            text=f'{a.get("headline") or a["event"]}.{travel(roads or {}, r["id"], now)}{stamp_line}\n{LINK}#{r["id"]}\n{aid}'))
    chosen = pick([a for a in out if a["kind"] == "powder"], favs) + pick([a for a in out if a["kind"] == "storm"], favs)
    for a in chosen:
        a.pop("_rank", None)
    # once listed, an alert stays until it expires
    have = {a["id"] for a in chosen}
    stamp = utc(now)
    for a in (previous or {}).get("alerts", []):
        if a.get("id") not in have and a.get("expires_utc", "") > stamp:
            chosen.append(a)
            have.add(a["id"])
    return dict(generated_utc=data.get("generated_utc"), season_end=data["season_end"], alerts=chosen)


def alert_pictures(data, doc, outdir):
    """One card per listed alert. An alert whose picture fails simply has no image."""
    byid = {r["id"]: r for r in data["resorts"]}
    for a in doc["alerts"]:
        a.pop("image", None)
        try:
            import graphics
            r = byid[a["resort"]]
            if a["kind"] == "storm":
                end = datetime.fromisoformat(a["expires_utc"].replace("Z", "+00:00")).astimezone(ZoneInfo(r["tz"]))
                label, detail = a["title"].split(":")[0], f"Until {end.strftime('%a')} {end.strftime('%I:%M %p').lstrip('0').replace(':00', '')}"
            else:
                first = a["text"].split("\n")[0].split(", for first chair")[0]
                label, detail = "Powder alert", first.split(": ", 1)[-1].replace(" (5 PM to 9 AM)", "")
            graphics.alert_png(os.path.join(outdir, a["id"] + ".png"), a["kind"], label, r, detail, last_run(data))
            a["image"] = f"{LINK}emails/{a['id']}.png"
        except Exception as e:
            print(f"picture for {a['id']} failed, sending text only: {e}", file=sys.stderr)


def main():
    data = json.load(open(sys.argv[1]))
    outdir = os.path.join(sys.argv[2], "emails")
    os.makedirs(outdir, exist_ok=True)
    now = datetime.now(timezone.utc)
    try:
        previous = json.load(open(sys.argv[3])) if len(sys.argv) > 3 else None
    except Exception:
        previous = None
    d, a = daily(data, now, outdir), alerts(data, now, previous, live_roads())
    alert_pictures(data, a, outdir)
    json.dump(d, open(os.path.join(outdir, "daily.json"), "w"), indent=1)
    json.dump(a, open(os.path.join(outdir, "alerts.json"), "w"), indent=1)
    print(f"emails: daily {d['id']}, {len(a['alerts'])} alerts "
          f"({', '.join(x['id'] for x in a['alerts']) or 'none'})")


if __name__ == "__main__":
    main()
