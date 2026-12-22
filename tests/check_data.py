#!/usr/bin/env python3
"""Sanity checks on a freshly built data.json, run before every deploy.

Usage: python3 -I tests/check_data.py DATA_JSON [RESORT_ID ...]
Exits non-zero (blocking the deploy) when the build is clearly broken.
Prints a short report, plus a detailed look at any resort ids given.
"""
import json, os, re, subprocess, sys, tomllib
from datetime import datetime
from zoneinfo import ZoneInfo

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
cfg = tomllib.load(open(os.path.join(ROOT, "config", "resorts.toml"), "rb"))["resort"]
regions = tomllib.load(open(os.path.join(ROOT, "config", "regions.toml"), "rb"))
d = json.load(open(sys.argv[1]))
show = sys.argv[2:]
fails, notes = [], []

# the safety flag rules, checked against made-up days (run here so the workflow file needs no change)
if subprocess.run([sys.executable, "-I", os.path.join(ROOT, "tests", "test_safety.py")]).returncode:
    fails.append("safety flag rules gave a wrong answer (see above)")

# this repo and site are public: stop if an email address got into a file (the log names the file, not the address)
MAIL = re.compile(rb"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}")
for folder, dirs, files in os.walk(ROOT):
    dirs[:] = [x for x in dirs if x not in (".git", "_site", "node_modules", "__pycache__")]
    for f in files:
        if f.endswith((".png", ".jpg", ".zip")):
            continue
        with open(os.path.join(folder, f), "rb") as fh:
            if any(not m.lower().endswith((b"noreply.github.com", b"@anthropic.com")) for m in MAIL.findall(fh.read())):
                fails.append(f"{os.path.relpath(os.path.join(folder, f), ROOT)}: contains an email address")

by = {r["id"]: r for r in d["resorts"]}
missing = [c["id"] for c in cfg if c["id"] not in by]
if len(by) < 0.8 * len(cfg):
    fails.append(f"only {len(by)} of {len(cfg)} resorts built")
if missing:
    notes.append("missing resorts: " + ", ".join(missing))

for c in cfg:
    r = by.get(c["id"])
    if not r:
        continue
    tz = c.get("tz") or regions[c["region"]]["tz"]
    if r.get("tz") != tz:
        fails.append(f'{c["id"]}: tz {r.get("tz")} should be {tz}')
    fut = [x for x in r["days"] if not x["past"]]
    if len(fut) < 7:
        fails.append(f'{c["id"]}: only {len(fut)} forecast days')
    today = datetime.now(ZoneInfo(tz)).date().isoformat()
    if r.get("today") not in (today,) and abs((datetime.fromisoformat(r["today"]) - datetime.fromisoformat(today)).days) > 1:
        fails.append(f'{c["id"]}: today {r.get("today")} vs local {today}')
    for x in fut:
        if x["snow"] < 0 or x["snow"] > 80:
            fails.append(f'{c["id"]} {x["date"]}: snow {x["snow"]} in out of range')
        if x["hi"] is not None and not -40 <= x["hi"] <= 80:
            fails.append(f'{c["id"]} {x["date"]}: high {x["hi"]}F out of range')
    # temperature, feels-like and wind at each elevation, for every forecast day
    lv = r.get("elev") or {}
    by_level = {"base": lv.get("base", {}).get("days", []), "mid": fut, "summit": lv.get("summit", {}).get("days", [])}
    for name, days in by_level.items():
        if r.get("stale"):
            break
        if len(days) < 7:
            fails.append(f'{c["id"]}: only {len(days)} forecast days at the {name}')
        for x in days[:10]:
            if any(x.get(k) is None for k in ("hi", "lo", "feels_hi", "feels_lo", "wind", "gust")):
                notes.append(f'{c["id"]} {x["date"]} {name}: temperature, feels-like or wind missing')
            elif x["feels_hi"] > x["hi"] + 1 or x["feels_lo"] > x["lo"] + 1 or not 0 <= x["wind"] <= x["gust"] + 3 <= 200:
                fails.append(f'{c["id"]} {x["date"]} {name}: temps {x["hi"]}/{x["lo"]}, feels {x["feels_hi"]}/{x["feels_lo"]}, '
                             f'wind {x["wind"]} gust {x["gust"]} don\'t fit together')
            if len((x.get("blocks") or {}).get("temp", [])) != 8:
                fails.append(f'{c["id"]} {x["date"]} {name}: day details missing')
    for x in fut:
        if r.get("stale"):
            break
        if not isinstance(x.get("flags"), list) or not x.get("safety"):
            fails.append(f'{c["id"]} {x["date"]}: safety data missing')
        if (x.get("call") or {}).get("v") not in ("go", "maybe", "no") or not x["call"].get("why"):
            fails.append(f'{c["id"]} {x["date"]}: go / no-go suggestion missing')
    if not r.get("stale"):
        empty = [k for k in ("vis", "thunder", "freezing_rain", "freezing_level", "uv", "aqi")
                 if fut and all((x.get("safety") or {}).get(k) is None for x in fut[:3])]
        if empty:
            notes.append(f'{c["id"]}: no data for ' + ", ".join(empty))
    if not r.get("nws"):
        notes.append(f'{c["id"]}: no NWS data')
    if not r.get("snotel"):
        notes.append(f'{c["id"]}: no SNOTEL gauge')
    # does the model terrain at this lat/lon look like the mountain? (catches a wrong coordinate)
    nbm = (r.get("grid_elev") or {}).get("nbm", {}).get("grid_elev_ft")
    if nbm is not None and not (c["base_ft"] - 2500 <= nbm <= c["summit_ft"] + 1500):
        notes.append(f'{c["id"]}: NBM terrain {nbm} ft is far from base {c["base_ft"]} to summit {c["summit_ft"]}; check lat/lon')

print(f'data.json generated {d.get("generated_utc")}: {len(by)}/{len(cfg)} resorts, {len(d.get("warnings", []))} warnings')
for n in notes:
    print("note:", n)
for rid in show:
    r = by.get(rid)
    if not r:
        print(f"\n{rid}: not built")
        continue
    s = r["summary"]
    print(f'\n{r["name"]} ({r["region"]}, {r["tz"]}), local build time {r["generated_local"]}, today {r["today"]}')
    print(f'  next 5 days {s["next_1_5"]["snow"]}" (likely {s["next_1_5"]["p10"]}-{s["next_1_5"]["p90"]}), confidence {r["confidence"]}, best day {r["best_day"]}')
    print(f'  last 24 h {s["last_24"]}')
    sn = r.get("snotel") or {}
    print(f'  SNOTEL: {sn.get("name")} {sn.get("km")} km, depth {sn.get("depth")}", {sn.get("pct_median")}% of median')
    av = r.get("avy") or {}
    print(f'  avalanche: {av.get("center")} {av.get("zone")} {av.get("danger")}')
    print(f'  NWS office {(r.get("nws") or {}).get("office")}, alerts {[a["event"] for a in (r.get("nws") or {}).get("alerts", [])]}')
    print(f'  model terrain ft: { {k: v["grid_elev_ft"] for k, v in r["grid_elev"].items()} }')
    print("  date        snow  likely     ratio  hi/lo   snow lvl  gust  powder")
    for x in [x for x in r["days"] if not x["past"]][:7]:
        print(f'  {x["date"]}  {x["snow"]:5.1f}  {x["p10"]:>4}-{x["p90"]:<5} {str(x["ratio"]):>5}  {x["hi"]}/{x["lo"]}  {x["snow_level"]!s:>8}  {x["gust"]!s:>4}  {x["powder"]}')
    print("  safety flags (!! = serious)")
    for x in [x for x in r["days"] if not x["past"]][:7]:
        print(f'  {x["date"]}  ' + (", ".join(("!! " if q["lvl"] == 2 else "") + q["label"] for q in x.get("flags") or []) or "none"))
    print("  by elevation: hi/lo, feels hi/lo, average wind and top gust (mph)")
    for i, x in enumerate([x for x in r["days"] if not x["past"]][:7]):
        cells = []
        for name in ("base", "mid", "summit"):
            y = x if name == "mid" else r["elev"][name]["days"][i]
            cells.append(f'{name} {y["hi"]}/{y["lo"]} feels {y.get("feels_hi")}/{y.get("feels_lo")} wind {y.get("wind")} g{y.get("gust")}')
        print(f'  {x["date"]}  ' + " | ".join(cells))
if fails:
    print("\nFAILED:")
    for f in fails:
        print(" -", f)
    sys.exit(1)
print("\nall checks passed")
