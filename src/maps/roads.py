#!/usr/bin/env python3
"""Road and pass status for the resort pages (Outcast, Phase 3).

Writes OUT_DIR/maps/roads.json: {generated, roads: {resort_id: [{name, status, chains, lvl, note, updated,
source, link}]}, events: {resort_id: [{name, status, lvl, note, ...}]}, warnings}.
lvl is what it means for a car: 3 closed, 2 chains or traction tires required (or a long delay), 1 carry
chains or be ready, 0 nothing to do. note is that in a few words. A road closed for the season is 0: it is
not news. events are closures and long delays from the state incident lists. Runs in the hourly maps job.
Most sources need a free key the owner approved (2026-12-21, Idaho 2026-12-22), stored as a GitHub Actions secret and passed in as an environment variable.
A source whose key is missing, or that fails, is skipped with a warning.

  WA  WSDOT Mountain Pass Conditions   WSDOT_ACCESS_CODE   wsdot.wa.gov/traffic/api
  OR  ODOT TripCheck road and weather   TRIPCHECK_KEY       apiportal.odot.state.or.us
  CO  CDOT COtrip road conditions       COTRIP_API_KEY      manage-api.cotrip.org (incl. traction law)
  CA  Caltrans chain control             no key              cwwp2.dot.ca.gov (Mt Shasta)
  ID  511 Idaho winter roads            IDAHO511_KEY        511.idaho.gov/developers/doc (10 calls a minute)
Closures and delays: TripCheck incidents (no key), WSDOT Highway Alerts, COtrip incidents and 511 Idaho events (same keys).

Keys are sent only to their own service and never printed or written out.
Usage: python3 -I roads.py OUT_DIR
"""
import json, math, os, re, sys, time, tomllib, urllib.parse, urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
UA = "outcast-personal-site/1.0"
RADIUS_KM = 70
PER_RESORT = 4
EVENT_KM = 40       # closures and delays this close to a resort
EVENTS_PER = 4
WARN = []


def warn(msg):
    WARN.append(msg)
    print("warning:", msg, file=sys.stderr)


def get(url, headers=None, timeout=60, tries=3):
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json", **(headers or {})})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read())
        except urllib.error.HTTPError as e:
            if e.code in (401, 403, 404):
                raise RuntimeError(f"HTTP {e.code}") from None
            last = RuntimeError(f"HTTP {e.code}")
        except Exception as e:
            last = RuntimeError(type(e).__name__)  # never echo a URL: it may hold a key
        time.sleep(2 + 3 * i)
    raise last


def km(a, b, c, d):
    x = math.radians(d - b) * math.cos(math.radians((a + c) / 2))
    return 6371 * math.hypot(x, math.radians(c - a))


def first(d, *keys):
    for k in keys:
        v = d.get(k) if isinstance(d, dict) else None
        if v not in (None, "", []):
            return v
    return None


def ms_date(v):
    """WSDOT '/Date(1700000000000-0800)/' to 'YYYY-MM-DD HH:MM' UTC."""
    m = re.search(r"(\d{10,13})", str(v or ""))
    if not m:
        return str(v or "")[:16]
    t = int(m.group(1)) / (1000 if len(m.group(1)) == 13 else 1)
    return time.strftime("%Y-%m-%d %H:%MZ", time.gmtime(t))


def src_wa(key):
    url = ("https://www.wsdot.wa.gov/Traffic/api/MountainPassConditions/MountainPassConditionsREST.svc/"
           "GetMountainPassConditionsAsJson?" + urllib.parse.urlencode({"AccessCode": key}))
    out = []
    for p in get(url):
        rs = [x for x in (p.get("RestrictionOne"), p.get("RestrictionTwo")) if x and x.get("RestrictionText")]
        chains = "; ".join(f'{x.get("TravelDirection", "")}: {x["RestrictionText"]}'.strip(": ") for x in rs)
        if chains.lower().count("no restrictions") == len(rs):
            chains = ""
        status = " · ".join(str(x) for x in (p.get("RoadCondition"), p.get("WeatherCondition"),
                                              f'{p["TemperatureInFahrenheit"]}°F' if p.get("TemperatureInFahrenheit") is not None else None) if x)
        out.append(dict(name=p.get("MountainPassName", "Pass"), pts=[(p["Latitude"], p["Longitude"])] if p.get("Latitude") else [], status=status,
                        chains=chains, updated=ms_date(p.get("DateUpdated")), source="WSDOT",
                        link="https://wsdot.com/travel/real-time/mountainpasses"))
    return out


OR_CHAINS = {  # fallback if ODOT's code list can't be read: wording ODOT's own comments show in the feed
    "B": "Chains required on vehicles towing or over 10,000 GVW",
    "C": "Chains required. Traction tires allowed in place of chains on vehicles under 10,000 GVW",
}


def _id(v):
    v = str(v if v is not None else "").strip()
    try:
        return str(int(float(v)))
    except ValueError:
        return v.upper()


def or_meta(key):
    """ODOT's list of what each weather, road and chain code means (Metadata: Road and Weather)."""
    try:
        d = get("https://api.odot.state.or.us/tripcheck/RW/Metadata", {"Ocp-Apim-Subscription-Key": key}, tries=2)
        it = d.get("road-weather-items", {})
        m = dict(weather={_id(x.get("weather-id")): x.get("weather-desc") for x in it.get("weather-condition-list", [])},
                 road={_id(x.get("road-cond-id")): x.get("road-cond-desc") for x in it.get("road-condition-list", [])},
                 chains={_id(x.get("restriction-id")): x.get("restriction-desc") for x in it.get("driving-restriction-list", [])})
        print("TripCheck codes:", m, file=sys.stderr)
        return m
    except Exception as e:
        warn(f"roads OR: code list not read ({e}), conditions shown without road words")
        return dict(weather={}, road={}, chains={})


def src_or(key):
    d = get("https://api.odot.state.or.us/tripcheck/RW/Reports", {"Ocp-Apim-Subscription-Key": key})
    meta = or_meta(key)
    out = []
    for r in d.get("road-weather-reports", []) if isinstance(d, dict) else []:
        L = r.get("location") or {}
        pts = []
        for end, la, lo in (("start-location", "start-lat", "start-long"), ("end-location", "end-lat", "end-long")):
            e = L.get(end) or {}
            try:
                y, x = float(e[la]), float(e[lo])
                if 41 < y < 47 and -125 < x < -116:  # the feed has a sign slip or two
                    pts.append((y, x))
            except (KeyError, TypeError, ValueError):
                pass
        if not pts:
            continue
        comment = " ".join(str(r.get("comments") or "").split())
        code = _id((r.get("driving-restriction") or {}).get("restriction-id"))
        chains = meta["chains"].get(code) or OR_CHAINS.get(code, "")
        chains = (chains or "").strip("<> ")
        if re.match(r"(no|none)\b", chains, re.I):
            chains = ""
        road = meta["road"].get(_id((r.get("road-conditions") or {}).get("road-cond-id")))
        sky = meta["weather"].get(_id((r.get("weather-conditions") or {}).get("weather-id")))
        if comment and (chains == "" or not comment.lower().startswith("chains")):
            note = comment[:1].upper() + comment[1:].lower() if comment.isupper() or comment[:1].islower() else comment
        else:
            note = ""
        t = r.get("air-temperature")
        try:
            temp = f"{float(t) * 9 / 5 + 32:.0f}°F"  # ODOT reports Celsius
        except (TypeError, ValueError):
            temp = None
        name = str(L.get("location-name") or "Oregon road").title().replace(" Smt", " Summit")
        name = re.sub(r"\b(Nb|Sb|Eb|Wb)\b", lambda m: m.group(1).upper(), name)
        route = str(L.get("route-id") or "").replace("HWY", "Hwy ").replace("OR", "OR ").replace("US", "US ").replace("I", "I-", 1) if L.get("route-id") else ""
        out.append(dict(name=f"{name} {route}".strip(), pts=pts,
                        status=" · ".join(str(x) for x in (road, sky, note, temp) if x and not re.match(r"(n/?a|unknown|none)$", str(x), re.I)),
                        chains=chains, updated=(str(r.get("entry-time"))[:16].replace("T", " ") + " PT") if r.get("entry-time") else "",
                        source="ODOT TripCheck", link="https://www.tripcheck.com/"))
    if not out:
        raise RuntimeError("no reports with a location")
    return out


def co_text(conds):
    """COtrip gives '4 - wet', '9 - icy spots', '8-10 snow', 'forecast text included': keep the words, drop the codes."""
    seen = []
    for c in conds or []:
        t = re.sub(r"^\s*\d[\d\s-]*(?:[a-z]\s*-\s*|-?\s*)", "", str(c.get("conditionDescription") or "")).strip()
        if t and "forecast text" not in t.lower() and t not in seen:
            seen.append(t)
    return ", ".join(seen).capitalize()


def src_co(key):
    d = get("https://data.cotrip.org/api/v1/roadConditions?limit=1000&" + urllib.parse.urlencode({"apiKey": key}))
    feats = d.get("features", []) if isinstance(d, dict) else d
    out = []
    for f in feats:
        p = f.get("properties", {})
        pts = []
        for a, b in (("primaryLatitude", "primaryLongitude"), ("secondaryLatitude", "secondaryLongitude")):
            try:
                pts.append((float(p[a]), float(p[b])))
            except (KeyError, TypeError, ValueError):
                pass
        coords = (f.get("geometry") or {}).get("coordinates") or []
        while coords and isinstance(coords[0], list) and coords[0] and isinstance(coords[0][0], list):
            coords = [c for part in coords for c in part]  # multiline: flatten
        pts += [(c[1], c[0]) for c in coords[:: max(1, len(coords) // 20)] if isinstance(c, list) and len(c) >= 2]
        if not pts:
            continue
        text = co_text(p.get("currentConditions"))
        law = ", ".join(t for t in text.split(", ") if re.search(r"traction|chain|closed|closure", t, re.I))
        upd = max((int(c.get("updateTime") or 0) for c in p.get("currentConditions") or [] if str(c.get("updateTime") or "").isdigit()), default=0)
        out.append(dict(name=str(p.get("name") or p.get("routeName") or "Colorado road"), pts=pts,
                        status=text[:160], chains=law[:160], updated=ms_date(upd) if upd else "",
                        source="CDOT COtrip", link="https://www.cotrip.org/"))
    if not out:
        raise RuntimeError("no road segments with a location")
    return out


SEASONAL = re.compile(r"closed\b[^;]{0,250}?\bfor the (season|winter)|seasonal(ly)? clos", re.I)
OLD_DAYS = 30  # a closure that has stood this long (a lost bridge, a slide) is not news for a day trip


def wa_road(n):
    """WSDOT gives the bare number: '090' is I-90, '002' is US 2, '123' is SR 123."""
    m = re.fullmatch(r"\s*0*(\d+)\s*", str(n or ""))
    if not m:
        return str(n or "").strip()
    k = int(m.group(1))
    return ("I-" if k in (5, 82, 90, 182, 205, 405, 705) else "US " if k in (2, 12, 97, 101, 195, 197, 395, 730) else "SR ") + str(k)


def ms_age(v):
    """Days since a WSDOT '/Date(...)/', or 0 when there is none."""
    m = re.search(r"(\d{12,13})", str(v or ""))
    return (time.time() - int(m.group(1)) / 1000) / 86400 if m else 0


CLOSED = re.compile(r"\b(road|highway|pass|route|lanes|interstate|sr ?\d+|us ?\d+|i-?\d+|or ?\d+|(east|west|north|south)bound|both directions)\b[^.;]{0,60}\bclosed\b"
                    r"|^\W*closed\b|: closed\b|\bclosure\b", re.I)
NOT_ROAD = re.compile(r"rest area|shoulder|(one|left|right|center|single) lane|ramp", re.I)
TRUCKS = re.compile(r"(chains? required|chain law)[^.;,]*(towing|over 10,?000|commercial|gross|gvw|trucks?)", re.I)


def level(chains, status=""):
    """(lvl, note) for a car, from the road service's own words."""
    c, both = chains or "", f"{chains or ''}. {status or ''}"
    if SEASONAL.search(both):
        return 0, "Closed for the season"
    if any(CLOSED.search(p) and not NOT_ROAD.search(p) for p in re.split(r"[.;\u00b7]", both)):
        return 3, "Closed"
    # "Chains required. Traction tires allowed in place of chains on vehicles under 10,000 GVW" is about cars too
    cars = TRUCKS.sub("", c)
    if re.search(r"traction (tires|law)[^.;,]*(required|in effect)|passenger[^.;]*(traction|chain) law", cars, re.I):
        return 2, "Traction law in effect" if "law" in cars.lower() else "Traction tires required"
    if re.search(r"chains? (are )?required|chain law", cars, re.I):
        swap = re.search(r"traction tires allowed|except|snow tires", c, re.I)
        return 2, "Chains or traction tires required" if swap else "Chains required"
    if re.search(r"carry chains|advised|recommended", c, re.I):
        return 1, "Carry chains or traction tires" if "carry" in c.lower() else "Traction tires advised"
    if TRUCKS.search(c):
        return 1, "Chains required for trucks and towing"
    return 0, ""


def src_ca(_key):
    """Caltrans chain control signs, district 2 (Shasta, Siskiyou). R-1 and R-2 let cars with snow tires or 4WD through."""
    says = {"R-1": "Chains required, except cars and light trucks with snow tires on two drive wheels",
            "R-2": "Chains required, except four-wheel or all-wheel drive with snow tires on all wheels",
            "R-3": "Chains required on all vehicles, no exceptions"}
    d = get("https://cwwp2.dot.ca.gov/data/d2/cc/ccStatusD02.json")
    out = []
    for row in d.get("data", []):
        c = row.get("cc", {})
        L, S = c.get("location", {}), c.get("statusData", {})
        if str(c.get("inService", "true")).lower() != "true":
            continue
        try:
            pt = (float(L["latitude"]), float(L["longitude"]))
        except (KeyError, TypeError, ValueError):
            continue
        code = re.sub(r"\s", "", str(S.get("status") or "")).upper()
        t = S.get("statusTimestamp", {})
        out.append(dict(name=f'{L.get("locationName") or L.get("nearbyPlace") or "Chain control"} {L.get("route") or ""} {(L.get("direction") or "").lower()}'.strip(),
                        pts=[pt], status="No chain controls" if code == "R-0" else says.get(code) or str(S.get("statusDescription") or "")[:200],
                        chains=says.get(code, ""),  # the time is when the sign last changed, so it only means something while a rule is on
                        updated=f'{t.get("statusDate", "")} {str(t.get("statusTime", ""))[:5]} PT' if t.get("statusDate") and code != "R-0" else "",
                        source="Caltrans", link="https://quickmap.dot.ca.gov/"))
    if not out:
        raise RuntimeError("no chain control signs with a location")
    return out


def polyline(s):
    """Points of a Google encoded polyline, as (lat, lon)."""
    out, i, at = [], 0, [0, 0]
    while i < len(s):
        for k in (0, 1):
            shift = val = 0
            while i < len(s):
                b = ord(s[i]) - 63
                i += 1
                val |= (b & 31) << shift
                shift += 5
                if b < 32:
                    break
            at[k] += ~(val >> 1) if val & 1 else val >> 1
        out.append((at[0] / 1e5, at[1] / 1e5))
    return out


def id_get(key, path):
    d = get(f"https://511.idaho.gov/api/{path}?" + urllib.parse.urlencode({"key": key, "format": "json"}))
    if not isinstance(d, list):
        raise RuntimeError("the answer was not a list")
    return d


def id_name(a):
    """'US-95: Sandpoint/Samuels from MP 474 to MP 486': many descriptions leave the road out."""
    road, where = str(a.get("RoadwayName") or "").strip(), str(a.get("LocationDescription") or "").strip()
    return where if road and road in where else ": ".join(x for x in (road, where) if x) or "Idaho road"


def src_id(key):
    out = []
    for a in id_get(key, "v3/get/winterroads"):
        lines = a.get("EncodedPolyline") or []
        pts = [p for line in ([lines] if isinstance(lines, str) else lines) for p in polyline(line)]
        now = [", ".join(str(x).strip() for x in (v if isinstance(v, list) else [v]) if x) for v in (first(a, *k) for k in
               (("Overall Status", "OverallStatus"), ("Weather Conditions", "WeatherConditions"), ("Special Conditions", "SpecialConditions")))]
        when = a.get("LastUpdated") or 0
        if not pts or now[0].lower() in ("", "no report") or time.time() - when > 14 * 86400:  # a report nobody has touched in two weeks says nothing
            continue
        rule = now[2] if re.search(r"chain|traction", now[2], re.I) else ""
        out.append(dict(name=id_name(a)[:110], pts=pts[:: max(1, len(pts) // 40)],
                        status=" \u00b7 ".join(x for x in now if x and x != rule), chains=rule,
                        updated=time.strftime("%Y-%m-%d %H:%MZ", time.gmtime(when)), source="511 Idaho", link="https://511.idaho.gov/"))
    return out


def ev_id(key):
    out = []
    for a in id_get(key, "v2/get/event"):
        text = " ".join(str(a.get("Description") or "").split())
        if not a.get("IsFullClosure") or SEASONAL.search(text) or not a.get("Latitude") or not time.time() - OLD_DAYS * 86400 < (a.get("StartDate") or time.time() - 1) < time.time():
            continue
        pts = [(a["Latitude"], a["Longitude"])]
        if a.get("LatitudeSecondary"):
            pts.append((a["LatitudeSecondary"], a["LongitudeSecondary"]))
        road = str(a.get("RoadwayName") or "Idaho road")
        highway = re.match(r"(I|US|SH|ID|SR)[- ]?\d", road)
        out.append(dict(name=road, pts=pts, status=text[:300], lvl=3 if highway else 1, note="Closed" if highway else "Side road closed",
                        updated=time.strftime("%Y-%m-%d %H:%MZ", time.gmtime(a.get("LastUpdated") or 0)), source="511 Idaho", link="https://511.idaho.gov/"))
    return out


def ev_or(_key):
    d = get("https://www.tripcheck.com/Scripts/map/data/incd.js", {"Accept": "*/*"})  # it refuses to send JSON by that name
    out = []
    for f in d.get("features", []):
        a = f.get("attributes", {})
        sev, text = str(a.get("odotSeverityDescript") or ""), " ".join(str(a.get("comments") or "").split())
        lvl = 3 if sev == "Closure" else 2 if "2 hours" in sev or "over 2" in sev.lower() else 0
        if not lvl or SEASONAL.search(text) or not a.get("startLatitude"):
            continue
        off = re.search(r"\boff\b[^.]{0,20}\b(OR|US|I-?)\s?\d+", text)  # a side road, not the highway itself
        out.append(dict(name=f'{a.get("route") or "Oregon road"}, {str(a.get("beginMarker") or a.get("locationName") or "").split(", ", 1)[-1].replace("Intersection with ", "")}',
                        pts=[(a["startLatitude"], a["startLongitude"])], status=text, lvl=1 if off and lvl == 3 else lvl,
                        note=("Side road closed" if off else "Closed") if lvl == 3 else level(text)[1] or "Delays of 20 minutes or more",
                        updated=str(a.get("lastUpdated") or "")[:16].replace("T", " ") + " PT", source="ODOT TripCheck", link="https://www.tripcheck.com/"))
    return out


def ev_wa(key):
    d = get("https://www.wsdot.wa.gov/Traffic/api/HighwayAlerts/HighwayAlertsREST.svc/GetAlertsAsJson?" + urllib.parse.urlencode({"AccessCode": key}))
    out = []
    for a in d:
        text = " ".join(re.sub(r"<[^>]*>", " ", str(a.get("HeadlineDescription") or "")).split())
        shut = "closure" in str(a.get("EventCategory") or "").lower() or level("", text)[0] == 3
        if str(a.get("EventStatus") or "Open").lower() == "closed" or SEASONAL.search(text) or NOT_ROAD.search(text) or ms_age(a.get("StartTime")) > OLD_DAYS:
            continue
        if not shut and str(a.get("Priority") or "").lower() != "highest":
            continue
        pts = [(L["Latitude"], L["Longitude"]) for L in (a.get("StartRoadwayLocation") or {}, a.get("EndRoadwayLocation") or {}) if L.get("Latitude")]
        L = a.get("StartRoadwayLocation") or {}
        out.append(dict(name=" ".join(str(x) for x in (wa_road(L.get("RoadName")), L.get("Description")) if x) or "Washington highway", pts=pts, status=text,
                        lvl=3 if shut else 2, note="Closed" if shut else "Major delay", updated=ms_date(a.get("LastUpdatedTime")), source="WSDOT",
                        link="https://wsdot.com/travel/real-time/"))
    return out


def ev_co(key):
    """COtrip incidents. Its field names are not documented publicly, so read them loosely."""
    d = get("https://data.cotrip.org/api/v1/incidents?limit=1000&" + urllib.parse.urlencode({"apiKey": key}))
    out = []
    for f in d.get("features", []) if isinstance(d, dict) else []:
        p = f.get("properties", {})
        text = " ".join(str(first(p, "travelerInformationMessage", "description", "name") or "").split())
        shut = level("", text)[0] == 3 or re.search(r"closure|closed", str(first(p, "type", "category", "laneImpacts") or ""), re.I)
        law = re.search(r"passenger[^.]*(traction|chain) law|traction law", text, re.I)
        if not text or not (shut or law) or (SEASONAL.search(text)) or (NOT_ROAD.search(text) and not law):
            continue
        c = (f.get("geometry") or {}).get("coordinates") or []
        while c and isinstance(c[0], list) and c[0] and isinstance(c[0][0], list):
            c = [x for part in c for x in part]
        c = c if c and isinstance(c[0], list) else [c]
        pts = [(x[1], x[0]) for x in c[:: max(1, len(c) // 20)] if len(x) >= 2]
        out.append(dict(name=str(first(p, "routeName", "name") or "Colorado road")[:80], pts=pts, status=text[:300],
                        lvl=3 if shut else 2, note="Closed" if shut else "Traction law in effect",
                        updated=str(first(p, "lastUpdated", "startTime") or "")[:16].replace("T", " ") + "Z", source="CDOT COtrip", link="https://www.cotrip.org/"))
    return out


SOURCES = [("WA", "WSDOT_ACCESS_CODE", src_wa), ("OR", "TRIPCHECK_KEY", src_or), ("CO", "COTRIP_API_KEY", src_co),
           ("CA", None, src_ca), ("ID", "IDAHO511_KEY", src_id)]
EVENTS = [("WA", "WSDOT_ACCESS_CODE", ev_wa), ("OR", None, ev_or), ("CO", "COTRIP_API_KEY", ev_co), ("ID", "IDAHO511_KEY", ev_id)]


def collect(sources, what):
    items = []
    for st, env, fn in sources:
        key = os.environ.get(env, "").strip() if env else None
        if env and not key:
            warn(f"{what} {st}: no {env} secret yet")
            continue
        t = time.time()
        try:
            got = fn(key)
            items += [x for x in got if x.get("pts")]
            print(f"{what} {st}: {len(got)} items in {time.time() - t:.0f}s", file=sys.stderr)
        except Exception as e:
            warn(f"{what} {st}: {e}")
    return items


def nearest(r, items, radius, n):
    near = sorted(((min(km(r["lat"], r["lon"], y, x) for y, x in it["pts"]), i) for i, it in enumerate(items)), key=lambda z: z[0])
    out, seen = [], set()
    for d, i in near:
        k = (items[i]["name"], items[i]["status"])
        if d <= radius and k not in seen and len(out) < n:
            seen.add(k)
            out.append({k: v for k, v in items[i].items() if k != "pts"} | {"km": round(d)})
    return out


def build_roads(outroot):
    with open(os.path.join(ROOT, "config", "resorts.toml"), "rb") as fh:
        resorts = tomllib.load(fh)["resort"]
    items, evs = collect(SOURCES, "roads"), collect(EVENTS, "events")
    for it in items:
        it["lvl"], it["note"] = level(it["chains"], it["status"])
    roads = {r["id"]: x for r in resorts if (x := nearest(r, items, RADIUS_KM, PER_RESORT))}
    events = {r["id"]: x for r in resorts if (x := nearest(r, evs, EVENT_KM, EVENTS_PER))}
    os.makedirs(os.path.join(outroot, "maps"), exist_ok=True)
    with open(os.path.join(outroot, "maps", "roads.json"), "w") as fh:
        json.dump(dict(generated=int(time.time()), roads=roads, events=events, warnings=WARN), fh, separators=(",", ":"))
    print(f"wrote roads.json: {len(items)} items, {len(roads)} of {len(resorts)} resorts covered, {len(evs)} closures and delays, {len(WARN)} warnings")


if __name__ == "__main__":
    build_roads(sys.argv[1])
