#!/usr/bin/env python3
"""Checks the safety flags, go / no-go call, model scoring and road levels against made-up cases with known answers. Usage: python3 -I tests/test_safety.py"""
import importlib.util, os, time
from datetime import date
from zoneinfo import ZoneInfo

path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src", "forecast", "build.py")
spec = importlib.util.spec_from_file_location("build", path)
b = importlib.util.module_from_spec(spec)
spec.loader.exec_module(b)
b._ZONE.set(ZoneInfo("America/Denver"))

QUIET = dict(date="2026-12-29", snow=1, rain=0, hi=25, lo=10, overnight=1, lift_gust=15)
X = dict(vis=10, vis_low_hours=0, vis_blind_hours=0, snow_rate=0.1, freezing_rain=0, thunder=0, aqi=20, uv=2)


def flags(day={}, prev={}, base={}, summit={}, x={}, nws=None, avy=None, today=False):
    got = b.safety_flags({**QUIET, **day}, {**QUIET, **prev}, base, {"lift_gust": 20, "ski_feels_lo": 0, **summit}, {**X, **x}, nws, avy, today)
    return {f["k"]: f["lvl"] for f in got}


def alert(name, start, end):
    return dict(alerts=[dict(event=name, onset=start, ends=end)])


avy = dict(danger="high", level=4, start="2026-12-29T02:00:00", end="2026-12-29T23:30:00")
CASES = [
    ("quiet day", flags(), {}),
    ("gust 45", flags(summit=dict(lift_gust=45)), {"wind": 1}),
    ("gust 60", flags(summit=dict(lift_gust=60)), {"wind": 2}),
    ("feels -18", flags(summit=dict(ski_feels_lo=-18)), {}),
    ("feels -19", flags(summit=dict(ski_feels_lo=-19)), {"cold": 1}),
    ("feels -40", flags(summit=dict(ski_feels_lo=-40)), {"cold": 2}),
    ("whiteout", flags(summit=dict(lift_gust=40), x=dict(vis=.2, vis_low_hours=5, vis_blind_hours=4)), {"vis": 2}),
    ("fog, no wind", flags(x=dict(vis=.2, vis_low_hours=5, vis_blind_hours=4)), {"vis": 1}),
    ("no visibility data", flags(x=dict(vis=None, vis_low_hours=None, vis_blind_hours=None)), {}),
    ("freezing rain", flags(x=dict(freezing_rain=45)), {"ice": 2}),
    ("thunder", flags(x=dict(thunder=15)), {"thunder": 1}),
    ("12 in day", flags(day=dict(snow=12)), {"deep": 1}),
    ("two-day storm", flags(day=dict(snow=10), prev=dict(snow=9)), {"deep": 1}),
    ("thaw then freeze", flags(prev=dict(hi=38)), {"firm": 1}),
    ("thaw, then fresh snow", flags(prev=dict(hi=38), day=dict(overnight=5)), {}),
    ("snow at the base", flags(base=dict(snow=5)), {"drive": 1}),
    ("smoke", flags(x=dict(aqi=160)), {"air": 2}),
    ("warning that day", flags(nws=alert("Winter Storm Warning", "2026-12-29T05:00:00-07:00", "2026-12-30T05:00:00-07:00")), {"nws": 2}),
    ("advisory that day", flags(nws=alert("Winter Weather Advisory", "2026-12-29T05:00:00-07:00", "2026-12-30T05:00:00-07:00")), {"nws": 1}),
    ("warning over by 4 AM", flags(nws=alert("Winter Storm Warning", "2026-12-28T05:00:00-07:00", "2026-12-29T04:00:00-07:00")), {}),
    ("alert with no times still shows", flags(nws=alert("High Wind Warning", None, None)), {"nws": 2}),
    ("avalanche today", flags(avy=avy), {"avy": 2}),
    ("avalanche rating expired", flags(day=dict(date="2026-12-31"), avy=avy), {}),
    ("rating issued this evening, today", flags(day=dict(date="2026-12-28"), avy=avy, today=True), {"avy": 2}),
    ("rating issued this evening, not today", flags(day=dict(date="2026-12-28"), avy=avy), {}),
    ("everything missing", flags(day=dict(hi=None, lo=None, overnight=None, lift_gust=None), prev=dict(hi=None, snow=None),
                                 summit=dict(lift_gust=None, ski_feels_lo=None), x=dict.fromkeys(X)), {}),
    ("AQI 35.4", b.aqi_pm25(35.4), 100),
    ("Denver sunrise and sunset", b.sun_times(39.74, -104.99, date(2026, 12, 21)), ["07:17", "16:39"]),
]


def call(day={}, base={}, fl=(), lead=1):
    """fl: (key, lvl, label) triples"""
    return b.go_call({**QUIET, "cloud": 80, **day}, base, [dict(k=k, lvl=n, label=t) for k, n, t in fl], lead)["v"]


CASES += [
    ("call: fresh snow", call(dict(overnight=6)), "go"),
    ("call: sunny, no new snow", call(dict(cloud=10)), "go"),
    ("call: gray, no new snow", call(), "maybe"),
    ("call: fresh, one caution", call(dict(overnight=6), fl=[("wind", 1, "Wind hold possible")]), "go"),
    ("call: fresh, two cautions", call(dict(overnight=6), fl=[("wind", 1, "Wind hold possible"), ("vis", 1, "Low visibility")]), "maybe"),
    ("call: wind hold likely", call(dict(overnight=9), fl=[("wind", 2, "Wind hold likely")]), "no"),
    ("call: winter storm warning", call(dict(overnight=9), fl=[("nws", 2, "Winter Storm Warning")]), "maybe"),
    ("call: blizzard warning", call(dict(overnight=9), fl=[("nws", 2, "Blizzard Warning")]), "no"),
    ("call: rain at the base", call(dict(overnight=9, rain_pop=70), dict(rain=.3)), "no"),
    ("call: trace of base rain", call(dict(overnight=9, rain_pop=70), dict(rain=.03)), "maybe"),
    ("call: high avalanche danger", call(dict(overnight=9), fl=[("avy", 2, "Avalanche: high")]), "maybe"),
]

# model scores: a dry day is left out, a model with no number is skipped
month = {}
b.add_scores(month, dict(new=5, f1=8, m1=dict(NBM=4, GFS=None)))
b.add_scores(month, dict(new=0, f1=0.4, m1=dict(NBM=0, GFS=9)))
b.add_scores(month, dict(new=2, f1=0, m1=dict(NBM=6)))
CASES += [("model scores", month, {"1": {"NBM": [2, 5, 3], "Blend": [2, 5, 1]}})]

# what a road report means for a car
spec = importlib.util.spec_from_file_location("roads", os.path.join(os.path.dirname(path), "..", "maps", "roads.py"))
rd = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rd)
for chains, status, want in [
    ("Chains Required. Traction tires allowed in place of chains on vehicles under 10,000 GVW and not towing.", "", 2),
    ("Chains Required on vehicles towing or over 10,000 GVW", "", 1),
    ("Eastbound: Traction Tires Required, Chains required on Vehicles over 10,000 gross vehicle weight.", "", 2),
    ("Eastbound: Traction Tires Advised, Oversize Vehicles Prohibited.", "", 1),
    ("Carry Chains or Traction Tires", "Packed Snow", 1),
    ("Eastbound: Closed for the season", "SR 123 Cayuse Pass is closed for the season.", 0),
    ("", "State Route 123/Cayuse Pass is closed from State Route 410 (milepost 16) to south of Stevens Canyon Road (milepost 2) for the season.", 0),
    ("", "SR 542 is closed at milepost 47 due to avalanche control", 3),
    ("", "Bare and wet. Left lane closed for repairs", 0),
    ("", "Bare and dry", 0),
]:
    CASES.append((f"road: {(chains or status)[:50]}", rd.level(chains, status)[0], want))

# 511 Idaho records, in the shape its API pages describe (the example line is from Google's polyline page)
now = int(time.time())
LINE = "_p~iF~ps|U_ulLnnqC_mqNvxq`@"
CASES.append(("idaho line", rd.polyline(LINE), [(38.5, -120.2), (40.7, -120.95), (43.252, -126.453)]))
FAKE = {"v3/get/winterroads": [
            {"LocationDescription": "Banks/Cascade", "RoadwayName": "ID-55", "Overall Status": "Snow Covered", "Weather Conditions": ["Cloudy", "Fog"],
             "Special Conditions": ["Chains Required"], "EncodedPolyline": [LINE], "LastUpdated": now},
            {"LocationDescription": "US-95", "Overall Status": "No Report", "EncodedPolyline": [LINE], "LastUpdated": now},
            {"LocationDescription": "Old report", "Overall Status": "Closed", "EncodedPolyline": [LINE], "LastUpdated": now - 30 * 86400}],
        "v2/get/event": [
            {"RoadwayName": "ID-21", "Description": "Avalanche. All lanes closed.", "IsFullClosure": True, "Latitude": 44.1, "Longitude": -115.2, "LastUpdated": now},
            {"RoadwayName": "Thompson Pass Rd", "Description": "Closed to traffic", "IsFullClosure": True, "Latitude": 47.5, "Longitude": -115.7, "LastUpdated": now},
            {"RoadwayName": "I-84", "Description": "Shoulder work", "IsFullClosure": False, "Latitude": 43.6, "Longitude": -116.2}]}
rd.id_get = lambda key, path: FAKE[path]
got = rd.src_id("k")
CASES.append(("idaho roads", [(x["name"], x["status"], rd.level(x["chains"], x["status"])) for x in got],
              [("ID-55: Banks/Cascade", "Snow Covered \u00b7 Cloudy, Fog", (2, "Chains required"))]))
CASES.append(("idaho closures", [(x["name"], x["lvl"]) for x in rd.ev_id("k")], [("ID-21", 3), ("Thompson Pass Rd", 1)]))

CASES.append(("washington road names", [rd.wa_road(x) for x in ("090", "002", "123", "SR 20")], ["I-90", "US 2", "SR 123", "SR 20"]))

bad = [(n, got, want) for n, got, want in CASES if got != want]
for n, got, want in bad:
    print(f"FAILED {n}: got {got}, expected {want}")
print(f"{len(CASES) - len(bad)} of {len(CASES)} safety, go / no-go, scoring and road checks passed")
raise SystemExit(bool(bad))
