#!/usr/bin/env python3
"""Snowcast data builder for Mt Hood Meadows, Timberline and Mt Bachelor.

Pulls free forecast data, blends it, and writes data.json for the web page.

Sources (all free, no keys, no rate limits):
  - Open-Meteo's open-data mirror on AWS (s3://openmeteo): NOAA NBM, HRRR, GFS, ECMWF IFS,
    Canadian GEM, plus ECMWF ENS / GEFS ensemble chance of precipitation.
    Needs: pip install omfiles
  - NWS api.weather.gov: forecaster snow grid, text forecast, alerts, forecast discussion
  - USDA NRCS SNOTEL (AWDB REST): observed snow depth near each resort
  - avalanche.org: NWAC (Hood) and COAC (Bachelor) danger ratings

Usage: python3 -I build.py OUTDIR
Writes OUTDIR/data.json and keeps OUTDIR/history.json for forecast verification.
"""
import json, math, os, re, sys, ssl, time, statistics, urllib.request, urllib.parse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, date
from zoneinfo import ZoneInfo

UA = "snowcast-personal-forecast/1.0"
TZ = "America/Los_Angeles"
ZONE = ZoneInfo(TZ)
CTX = ssl.create_default_context()

RESORTS = [
    dict(id="hood-meadows", name="Mt Hood Meadows", short="Meadows", lat=45.3297, lon=-121.6650,
         point_ft=5417, base_ft=4523, summit_ft=7300,
         links=dict(report="https://www.skihood.com/the-mountain/conditions",
                    cams="https://www.skihood.com/the-mountain/webcams",
                    roads="https://www.tripcheck.com/",
                    avy="https://nwac.us/avalanche-forecast/#/mt-hood")),
    dict(id="timberline", name="Timberline", short="Timberline", lat=45.3311, lon=-121.7113,
         point_ft=6000, base_ft=4850, summit_ft=8540,
         links=dict(report="https://www.timberlinelodge.com/conditions",
                    cams="https://www.timberlinelodge.com/snowcameras",
                    roads="https://www.tripcheck.com/",
                    avy="https://nwac.us/avalanche-forecast/#/mt-hood")),
    dict(id="bachelor", name="Mt Bachelor", short="Bachelor", lat=43.9840, lon=-121.6900,
         point_ft=7000, base_ft=5700, summit_ft=9065,
         links=dict(report="https://www.mtbachelor.com/conditions-report/",
                    cams="https://www.mtbachelor.com/webcams/",
                    roads="https://www.tripcheck.com/",
                    avy="https://www.coavalanche.org/")),
    dict(id="hoodoo", name="Hoodoo", short="Hoodoo", lat=44.409, lon=-121.872,
         point_ft=5200, base_ft=4668, summit_ft=5703,
         links=dict(report="https://www.skihoodoo.com/",
                    cams="https://www.skihoodoo.com/",
                    roads="https://www.tripcheck.com/",
                    avy="https://www.coavalanche.org/")),
    dict(id="sun-valley", name="Sun Valley", short="Sun Valley", lat=43.663, lon=-114.390,
         point_ft=7450, base_ft=5750, summit_ft=9150, state="ID", tz="America/Boise",
         links=dict(report="https://www.sunvalley.com/",
                    cams="https://www.sunvalley.com/",
                    roads="https://511.idaho.gov/",
                    avy="https://www.sawtoothavalanche.com/")),
]

WARNINGS = []


def warn(msg):
    print("WARN:", msg, file=sys.stderr)
    WARNINGS.append(msg)


def get(url, tries=3, accept="application/json"):
    last = None
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": accept})
            with urllib.request.urlopen(req, timeout=40, context=CTX) as r:
                body = r.read().decode("utf-8")
                return json.loads(body) if "json" in accept else body
        except Exception as e:  # noqa
            last = e
            time.sleep(2 * (i + 1))
    raise last


# ---------- Open-Meteo open data on AWS ----------
# Open-Meteo mirrors every model it serves to the public bucket s3://openmeteo as .om
# time-series files: data/<model>/<variable>/chunk_<n>.om, shaped [y, x, time].
S3 = "https://openmeteo.s3.amazonaws.com/data/"

GRIDS = {
    "nbm":  dict(kind="lcc", lat1=25.0, lon0=-95.0, R=6371200, la1=19.228985, lo1=-126.27699, dx=2539.703),
    "hrrr": dict(kind="lcc", lat1=38.5, lon0=-97.5, R=6371229, la1=21.137995, lo1=-122.72, dx=3000.0),
    "ll025": dict(kind="ll", lat0=-90.0, lon0=-180.0, dlat=0.25, dlon=0.25),
    "gem15": dict(kind="ll", lat0=-90.0, lon0=-180.0, dlat=0.15, dlon=0.15),
    "gfs013": dict(kind="ll", lat0=-89.912125, lon0=-180.0, dlat=179.82425 / 1535, dlon=360 / 3072),
}

# label, dataset, grid, variables, blend weight in the first 48 h ("short") and after ("mid").
# NBM is NOAA's bias-corrected blend of ~30 models, so it anchors the blend.
MODELS = {
    "nbm":   dict(label="NBM", ds="ncep_nbm_conus", grid="nbm", short=0.25, mid=0.30,
                  v=dict(p="precipitation", T="temperature_2m", snow_cm="snowfall", sl="snowfall_height",
                         w="wind_speed_10m", g="wind_gusts_10m", wd="wind_direction_10m",
                         cc="cloud_cover", rh="relative_humidity_2m")),
    "hrrr":  dict(label="HRRR", ds="ncep_hrrr_conus", grid="hrrr", short=0.25, mid=0.0,
                  v=dict(p="precipitation", T="temperature_2m", swe="snowfall_water_equivalent",
                         fz="freezing_level_height", u="wind_u_component_10m", vv="wind_v_component_10m",
                         g="wind_gusts_10m", cc="cloud_cover", rh="relative_humidity_2m")),
    "ecmwf": dict(label="ECMWF", ds="ecmwf_ifs025", grid="ll025", short=0.20, mid=0.35,
                  v=dict(p="precipitation", T="temperature_2m", swe="snowfall_water_equivalent",
                         u="wind_u_component_10m", vv="wind_v_component_10m", g="wind_gusts_10m",
                         cc="cloud_cover", rh="relative_humidity_2m")),
    "gfs":   dict(label="GFS", ds="ncep_gfs013", grid="gfs013", short=0.10, mid=0.15,
                  v=dict(p="precipitation", T="temperature_2m", swe="snowfall_water_equivalent",
                         u="wind_u_component_10m", vv="wind_v_component_10m", cc="cloud_cover",
                         rh="relative_humidity_2m")),
    "gem":   dict(label="GEM", ds="cmc_gem_gdps_15km", grid="gem15", short=0.05, mid=0.10,
                  v=dict(p="precipitation", T="temperature_2m", swe="snowfall_water_equivalent",
                         w="wind_speed_10m", g="wind_gusts_10m", wd="wind_direction_10m",
                         cc="cloud_cover", rh="relative_humidity_2m")),
    # NWS forecasters' own snow grid (NBM-based, hand edited) joins the blend for its 7 days
    "nws":   dict(label="NWS", external=True, short=0.20, mid=0.15),
}
# Chance of precipitation from the ensembles (51 ECMWF + 31 GFS members).
ENSEMBLES = {"ecmwf_ens": ("ecmwf_ifs025_ensemble", "ll025"), "gefs": ("ncep_gefs025", "ll025")}
WIND_MS_TO_MPH = 2.23694


class HTTPRange:
    """Minimal fsspec-like object for omfiles: ranged GETs with urllib."""
    def size(self, path):
        req = urllib.request.Request(path, method="HEAD", headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=60, context=CTX) as r:
            return int(r.headers["Content-Length"])

    def cat_file(self, path, start=None, end=None, **kw):
        last = None
        for i in range(4):
            try:
                req = urllib.request.Request(path, headers={"User-Agent": UA, "Range": f"bytes={start}-{end - 1}"})
                with urllib.request.urlopen(req, timeout=60, context=CTX) as r:
                    return r.read()
            except Exception as e:
                last = e
                time.sleep(1 + i)
        raise last


FS = HTTPRange()
META = {}


def meta(ds):
    if ds not in META:
        META[ds] = get(S3 + ds + "/static/meta.json")
    return META[ds]


def grid_index(lat, lon, g):
    g = GRIDS[g]
    if g["kind"] == "ll":
        return round((lat - g["lat0"]) / g["dlat"]), round((lon - g["lon0"]) / g["dlon"])

    def proj(la, lo):  # Lambert conformal conic, tangent cone, spherical earth
        n = math.sin(math.radians(g["lat1"]))
        F = math.cos(math.radians(g["lat1"])) * math.tan(math.pi / 4 + math.radians(g["lat1"]) / 2) ** n / n
        rho = g["R"] * F / math.tan(math.pi / 4 + math.radians(la) / 2) ** n
        th = n * math.radians(lo - g["lon0"])
        return rho * math.sin(th), -rho * math.cos(th)
    x, y = proj(lat, lon)
    x0, y0 = proj(g["la1"], g["lo1"])
    return round((y - y0) / g["dx"]), round((x - x0) / g["dx"])


def read_point(ds, var, y, x, t0, t1):
    """Values of one variable at one grid cell from unix time t0 to t1. Returns ({unix: value}, step)."""
    import omfiles
    m = meta(ds)
    dt, L = m["temporal_resolution_seconds"], m["chunk_time_length"]
    out = {}
    for ci in range(int(t0 // dt // L), int(t1 // dt // L) + 1):
        try:
            r = omfiles.OmFileReader.from_fsspec(FS, f"{S3}{ds}/{var}/chunk_{ci}.om")
            arr = r[y, x, :]
        except Exception as e:
            if "404" not in str(e):
                warn(f"{ds}/{var}/chunk_{ci}: {e}")
            continue
        base = ci * L * dt
        for i, v in enumerate(arr.tolist()):
            t = base + i * dt
            if t0 <= t <= t1 and v == v:  # skip NaN
                out[t] = v
    return out, dt


def hsurf(ds, y, x):
    import omfiles
    try:
        r = omfiles.OmFileReader.from_fsspec(FS, f"{S3}{ds}/static/HSURF.om")
        return float(r[y:y + 1, x:x + 1][0][0])
    except Exception:
        return None


def local_key(unix):
    return datetime.fromtimestamp(unix, ZONE).strftime("%Y-%m-%dT%H:00")


# ---------- snow physics ----------
def slr(temp_f):
    """Snow-to-liquid ratio from temperature at the forecast point.
    Cascade snow is wet: ~6:1 near freezing, ~10:1 at 28F, up to ~20:1 when very cold."""
    if temp_f is None:
        return 10.0
    return max(6.0, min(20.0, 10.0 + (28.0 - temp_f) * 0.6))


def wet_bulb_c(t_c, rh):
    """Stull (2011) wet-bulb temperature from 2 m temperature and relative humidity."""
    if t_c is None or rh is None:
        return t_c
    rh = max(5.0, min(100.0, rh))
    return (t_c * math.atan(0.151977 * (rh + 8.313659) ** 0.5) + math.atan(t_c + rh) - math.atan(rh - 1.676331)
            + 0.00391838 * rh ** 1.5 * math.atan(0.023101 * rh) - 4.686035)


def snow_fraction_sl(tw_f, snow_level_ft, elev_ft):
    """Share of precipitation falling as snow at elev_ft, from the consensus snow level
    (all snow above it, rain/snow mix in the 1000 ft below it, as NWS Portland draws it),
    checked against the wet-bulb temperature at the point itself."""
    fs = max(0.0, min(1.0, (elev_ft - (snow_level_ft - 1000)) / 1000))
    if tw_f is not None:
        if tw_f >= 35.5:
            return 0.0
        if tw_f <= 30:
            return max(fs, 0.8)
    return fs


def snow_fraction(temp_f, snow_level_ft, elev_ft):
    """Fallback share of snow when no consensus snow level exists."""
    ft = None
    if temp_f is not None:
        ft = 1.0 if temp_f <= 33 else 0.0 if temp_f >= 37 else (37 - temp_f) / 4
    fs = None
    if snow_level_ft is not None:
        fs = 0.0 if elev_ft <= snow_level_ft - 300 else 1.0 if elev_ft >= snow_level_ft + 300 \
            else (elev_ft - snow_level_ft + 300) / 600
    if ft is None and fs is None:
        return 1.0
    if ft is None:
        return fs
    if fs is None or temp_f <= 31:  # clearly cold at the point: trust temperature
        return ft
    return min(ft, fs)


def c2f(c):
    return None if c is None else c * 9 / 5 + 32


def wind_chill(t_f, mph):
    if t_f is None or mph is None or t_f > 50 or mph < 3:
        return t_f
    v = mph ** 0.16
    return 35.74 + 0.6215 * t_f - 35.75 * v + 0.4275 * t_f * v


def wcode(p_in_hr, frac, cc):
    if p_in_hr and p_in_hr >= 0.01:
        if frac >= 0.5:
            return 75 if p_in_hr >= 0.1 else 73 if p_in_hr >= 0.04 else 71
        return 65 if p_in_hr >= 0.1 else 63 if p_in_hr >= 0.04 else 61
    if cc is None:
        return None
    return 0 if cc < 20 else 1 if cc < 45 else 2 if cc < 80 else 3


# ---------- per-model point forecast ----------
def fetch_model(res, key, t0, t1):
    md = MODELS[key]
    ds = md["ds"]
    y, x = grid_index(res["lat"], res["lon"], md["grid"])
    hs = hsurf(ds, y, x)
    raw, step = {}, 3600
    for k, var in md["v"].items():
        try:
            raw[k], dt = read_point(ds, var, y, x, t0, t1)
            if k == "p":
                step = dt
        except Exception as e:
            warn(f"{res['id']} {key} {var}: {e}")
            raw[k] = {}
    if not raw.get("p"):
        raise RuntimeError("no precipitation data")
    return (raw, hs, step), dict(grid_elev_ft=None if hs is None else round(hs * 3.28084))


def series_at(raw_pack, elev_ft, consensus_sl=None):
    """Hourly point forecast from one model's raw grid-cell data, corrected to elev_ft."""
    raw, hs, step = raw_pack
    elev_m = elev_ft / 3.28084
    lapse = 0.0 if hs is None else 0.0065 * (hs - elev_m)  # deg C: model ground lower -> point colder
    n = max(1, step // 3600)
    out = {}
    for t in sorted(raw["p"]):
        p_mm = raw["p"][t]

        def g(k):
            return raw.get(k, {}).get(t)
        T = g("T")
        Tf = c2f(T + lapse) if T is not None else None
        if g("sl") is not None:
            sl = g("sl") * 3.28084
        elif g("fz") is not None:
            sl = g("fz") * 3.28084 - 1000
        else:
            sl = None
        tw = None if T is None else c2f(wet_bulb_c(T + lapse, g("rh")))
        csl = (consensus_sl or {}).get(local_key(t))
        if csl is not None:
            sl = csl
            frac = snow_fraction_sl(tw, sl, elev_ft)
        else:
            if sl is None and tw is not None:  # wet-bulb-zero height, ~3 F per 1000 ft moist lapse
                sl = elev_ft + (tw - 32) / 3.0 * 1000
            frac = snow_fraction(Tf, sl, elev_ft)
            swe = g("swe")
            if swe is not None and p_mm > 0.05 and hs is not None and abs(hs - elev_m) < 200:
                frac = (frac + max(0.0, min(1.0, swe / p_mm))) / 2
        p_in = p_mm / 25.4
        snow = p_in * frac * slr(Tf)
        if g("snow_cm") is not None and hs is not None and abs(hs - elev_m) < 250 and frac > 0.9:
            snow = (snow + g("snow_cm") / 2.54) / 2  # average with NBM's own calibrated snowfall
        if g("u") is not None and g("vv") is not None:
            w = math.hypot(g("u"), g("vv"))
            wd = (math.degrees(math.atan2(-g("u"), -g("vv"))) + 360) % 360
        else:
            w, wd = g("w"), g("wd")
        wmph = None if w is None else w * WIND_MS_TO_MPH
        gust = None if g("g") is None else g("g") * WIND_MS_TO_MPH
        rec = dict(p=p_in, s=snow, rn=p_in * (1 - frac), T=Tf, at=wind_chill(Tf, wmph), rh=g("rh"), sl=sl, w=wmph, g=gust, wd=wd,
                   cc=g("cc"), wc=wcode(p_in / n, frac, g("cc")), r=slr(Tf) if frac > 0 else None)
        # spread multi-hour steps over each hour so all models line up hourly
        for i in range(n):
            hr = dict(rec)
            hr["p"], hr["s"], hr["rn"] = rec["p"] / n, rec["s"] / n, rec["rn"] / n
            out[local_key(t - (n - 1 - i) * 3600)] = hr
    return out


def fetch_pop(res, t0, t1):
    """Ensemble chance of precipitation per local day: max within the day, averaged over ECMWF ENS and GEFS."""
    vals = {}
    for key, (ds, grid) in ENSEMBLES.items():
        try:
            y, x = grid_index(res["lat"], res["lon"], grid)
            ser, _ = read_point(ds, "precipitation_probability", y, x, t0, t1)
            for t, v in ser.items():
                vals.setdefault(local_key(t)[:10], {}).setdefault(key, []).append(v)
        except Exception as e:
            warn(f"{res['id']} {key} pop: {e}")
    out = {}
    for d, kv in vals.items():
        maxes = [max(v) for v in kv.values() if v]
        if maxes:
            out[d] = round(sum(maxes) / len(maxes))
    return out


def uncertainty(lead_days, spread_ratio):
    """Half-width of the likely range, as a share of the forecast. Grows with lead time
    and with disagreement between models: about +-30% at day 1, +-60% by day 5, +-90% by day 10."""
    base = min(0.95, 0.25 + 0.07 * lead_days)
    return min(1.0, base + 0.5 * spread_ratio)


def likely_range(best, model_vals, lead_days):
    """10th-90th percentile style range around the blend, from lead time and model spread."""
    vals = [v for v in model_vals if v is not None]
    mean = statistics.mean(vals) if vals else best
    spread = (statistics.pstdev(vals) / mean) if vals and mean > 0.5 else 0
    h = uncertainty(lead_days, spread)
    lo, hi = best * (1 - h), best * (1 + 1.3 * h)
    if vals:
        lo, hi = min(lo, min(vals)), max(hi, max(vals))
    return round(max(0, lo), 1), round(hi, 1)


# ---------- NWS ----------
def iso_hours(dur):
    m = re.match(r"P(?:(\d+)D)?(?:T(?:(\d+)H)?)?", dur)
    return max(1, int(m.group(1) or 0) * 24 + int(m.group(2) or 0))


def fetch_nws(res):
    out = dict(periods=[], alerts=[], afd=None, grid={}, office=None)
    pt = get(f"https://api.weather.gov/points/{res['lat']},{res['lon']}", accept="application/geo+json")["properties"]
    out["office"] = pt.get("cwa")
    try:
        fc = get(pt["forecast"], accept="application/geo+json")["properties"]["periods"]
        out["periods"] = [dict(name=p["name"], text=p["detailedForecast"], temp=p.get("temperature"),
                               day=p.get("isDaytime")) for p in fc[:8]]
    except Exception as e:
        warn(f"NWS text forecast {res['id']}: {e}")
    try:
        g = get(pt["forecastGridData"], accept="application/geo+json")["properties"]

        def hourly(field):
            res_ = {}
            for v in g.get(field, {}).get("values", []):
                start, dur = v["validTime"].split("/")
                hours = iso_hours(dur)
                st = datetime.fromisoformat(start)
                for i in range(hours):
                    k = (st + timedelta(hours=i)).astimezone(ZONE).strftime("%Y-%m-%dT%H:00")
                    res_[k] = (v["value"] or 0) / hours
            return res_
        snow_mm, qpf_mm = hourly("snowfallAmount"), hourly("quantitativePrecipitation")
        out["sl"] = {}
        for v in g.get("snowLevel", {}).get("values", []):
            start, dur = v["validTime"].split("/")
            st = datetime.fromisoformat(start)
            if v["value"] is None:
                continue
            for i in range(iso_hours(dur)):
                out["sl"][(st + timedelta(hours=i)).astimezone(ZONE).strftime("%Y-%m-%dT%H:00")] = v["value"] * 3.28084
        for k, v in snow_mm.items():
            out["grid"][k] = dict(s=v / 25.4, p=qpf_mm.get(k, 0) / 25.4)
    except Exception as e:
        warn(f"NWS grid {res['id']}: {e}")
    try:
        al = get(f"https://api.weather.gov/alerts/active?point={res['lat']},{res['lon']}",
                 accept="application/geo+json")["features"]
        out["alerts"] = [dict(event=a["properties"]["event"], headline=a["properties"].get("headline"),
                              ends=a["properties"].get("ends") or a["properties"].get("expires"),
                              severity=a["properties"].get("severity")) for a in al]
    except Exception as e:
        warn(f"NWS alerts {res['id']}: {e}")
    return out


def fetch_afd(office):
    lst = get(f"https://api.weather.gov/products/types/AFD/locations/{office}", accept="application/ld+json")
    items = lst.get("@graph", [])
    if not items:
        return None
    p = get(items[0]["@id"], accept="application/ld+json")
    return dict(issued=p.get("issuanceTime"), office=office, text=afd_excerpt(p.get("productText", "")))


def afd_excerpt(text):
    """Keep the key messages / synopsis / short term sections."""
    keep, cur, sections = [], None, {}
    for line in text.splitlines():
        s = line.strip()
        if s.startswith(".") and s[1:2].isalpha() and ("..." in s or s.endswith(".")):
            cur = s.strip(".").split("...")[0].strip().upper()
            sections[cur] = []
            rest = s.split("...", 1)[1] if "..." in s else ""
            if rest.strip():
                sections[cur].append(rest.strip())
            continue
        if s.startswith("&&") or s.startswith("$$"):
            cur = None
            continue
        if cur:
            sections[cur].append(s)
    for want in ("KEY MESSAGES", "SYNOPSIS", "SHORT TERM", "DISCUSSION", "LONG TERM"):
        for k, v in sections.items():
            if k.startswith(want) and v:
                body = " ".join(" ".join(v).split())
                keep.append(dict(title=k.title(), text=body[:1400] + ("…" if len(body) > 1400 else "")))
                break
        if len(keep) >= 3:
            break
    return keep


# ---------- SNOTEL ----------
SNOTEL_CACHE = {}


def nearest_snotel(res):
    st_key = "stations-" + res.get("state", "OR")
    if st_key not in SNOTEL_CACHE:
        SNOTEL_CACHE[st_key] = get("https://wcc.sc.egov.usda.gov/awdbRestApi/services/v1/stations?"
                                   f"stationTriplets=*:{res.get('state', 'OR')}:SNTL&elements=SNWD&activeOnly=true")
    best = None
    for s in SNOTEL_CACHE[st_key]:
        try:
            d = haversine(res["lat"], res["lon"], s["latitude"], s["longitude"])
        except Exception:
            continue
        score = d + abs((s.get("elevation") or 0) - res["point_ft"]) / 400  # km, penalise elevation gap
        if best is None or score < best[0]:
            best = (score, d, s)
    return best


def fetch_snotel(res):
    key = (res["lat"] // 0.1, res["lon"] // 0.1)
    if key not in SNOTEL_CACHE:
        SNOTEL_CACHE[key] = _fetch_snotel(res)
    return SNOTEL_CACHE[key]


def _fetch_snotel(res):
    best = nearest_snotel(res)
    if not best:
        return None
    _, dist, st = best
    trip = st["stationTriplet"]
    end = datetime.now(ZONE)
    begin = end - timedelta(days=16)
    q = dict(stationTriplets=trip, elements="SNWD,WTEQ,TOBS,PREC", duration="HOURLY",
             beginDate=begin.strftime("%Y-%m-%d %H:%M"), endDate=end.strftime("%Y-%m-%d %H:%M"))
    d = get("https://wcc.sc.egov.usda.gov/awdbRestApi/services/v1/data?" + urllib.parse.urlencode(q))
    series = {}
    for blk in d[0]["data"]:
        el = blk["stationElement"]["elementCode"]
        series[el] = [(v["date"], v.get("value")) for v in blk.get("values", []) if v.get("value") is not None]
    depth = series.get("SNWD", [])
    if not depth:
        return dict(name=st["name"], triplet=trip, elev=st.get("elevation"), km=round(dist, 1))
    now_d = depth[-1][1]

    def depth_at(hours_ago):
        cutoff = datetime.strptime(depth[-1][0], "%Y-%m-%d %H:%M") - timedelta(hours=hours_ago)
        cand = [v for t, v in depth if datetime.strptime(t, "%Y-%m-%d %H:%M") <= cutoff]
        return cand[-1] if cand else None
    daily = {}
    for t, v in depth:
        daily[t[:10]] = v  # last reading of each day
    tobs, swe = series.get("TOBS", []), series.get("WTEQ", [])
    # New snow from the gauge's measured water: each hour's precipitation-gauge gain, the share
    # that fell as snow at the gauge temperature, times a temperature-based snow ratio.
    # Depth alone undercounts in big storms because the pack settles as new snow piles up.
    temp_at = dict(tobs)
    prec = series.get("PREC", [])
    new_snow = []
    for (t0_, p0), (t1_, p1) in zip(prec, prec[1:]):
        dp = p1 - p0
        if dp <= 0 or dp > 1.0:  # gauge noise, resets, or bad spikes
            continue
        tf = temp_at.get(t1_)
        frac = 1.0 if tf is None or tf <= 33 else 0.0 if tf >= 37 else (37 - tf) / 4
        # gauge-side ratio: fresh Cascade snow averages ~10:1, a bit denser near freezing
        g_slr = 10.0 if tf is None else max(6.0, min(13.0, 8.0 + (30.0 - tf) * 0.3))
        new_snow.append((t1_, dp * frac * g_slr))
    est_daily = {}
    for t, v in new_snow:
        est_daily[t[:10]] = est_daily.get(t[:10], 0) + v
    last_t = datetime.strptime(depth[-1][0], "%Y-%m-%d %H:%M")

    def est_since(hours):
        cut = (last_t - timedelta(hours=hours)).strftime("%Y-%m-%d %H:%M")
        return round(sum(v for t, v in new_snow if t > cut), 1) if prec else None
    pack = {}
    try:  # season snow water equivalent since Oct 1 with the NRCS 1991-2020 daily median
        season_start = date(end.year if end.month >= 10 else end.year - 1, 10, 1)
        q = dict(stationTriplets=trip, elements="WTEQ", duration="DAILY", centralTendencyType="MEDIAN",
                 beginDate=season_start.isoformat(), endDate=end.strftime("%Y-%m-%d"))
        dd = get("https://wcc.sc.egov.usda.gov/awdbRestApi/services/v1/data?" + urllib.parse.urlencode(q))
        vals = dd[0]["data"][0].get("values", [])
        ser = [dict(date=v["date"], swe=v.get("value"), median=v.get("median")) for v in vals]
        last = next((v for v in reversed(ser) if v["swe"] is not None and v["median"]), None)
        pack = dict(season_swe=ser,
                    median_swe=last["median"] if last else None,
                    swe_today=last["swe"] if last else None,
                    pct_median=round(100 * last["swe"] / last["median"]) if last and last["median"] else None,
                    median_peak=dd[0]["data"][0].get("timingCentralTendencies", {}).get("medianPeak"))
    except Exception as e:
        warn(f"SNOTEL normals {trip}: {e}")
    return dict(name=st["name"], triplet=trip, elev=st.get("elevation"), km=round(dist, 1), **pack,
                updated=depth[-1][0], depth=now_d,
                d24=None if depth_at(24) is None else now_d - depth_at(24),
                d72=None if depth_at(72) is None else now_d - depth_at(72),
                new24=est_since(24), new72=est_since(72),
                swe=swe[-1][1] if swe else None, temp=tobs[-1][1] if tobs else None,
                daily=[dict(date=k, depth=v, new=round(est_daily.get(k, 0), 1) if prec else None)
                       for k, v in sorted(daily.items())])


# ---------- avalanche ----------
def fetch_avy():
    return get("https://api.avalanche.org/v2/public/products/map-layer").get("features", [])


def avy_for(res, features):
    for f in features:
        geom = f.get("geometry") or {}
        polys = geom.get("coordinates", [])
        if geom.get("type") == "Polygon":
            polys = [polys]
        for poly in polys:
            if poly and point_in_ring(res["lon"], res["lat"], poly[0]):
                p = f["properties"]
                return dict(center=p.get("center_id"), zone=p.get("name"), danger=p.get("danger"),
                            level=p.get("danger_level"), advice=p.get("travel_advice"),
                            link=p.get("link"), start=p.get("start_date"), end=p.get("end_date"),
                            off_season=p.get("off_season"))
    return None


def point_in_ring(x, y, ring):
    inside = False
    j = len(ring) - 1
    for i in range(len(ring)):
        xi, yi = ring[i][0], ring[i][1]
        xj, yj = ring[j][0], ring[j][1]
        if (yi > y) != (yj > y) and x < (xj - xi) * (y - yi) / (yj - yi + 1e-12) + xi:
            inside = not inside
        j = i
    return inside


def haversine(a, b, c, d):
    p1, p2 = math.radians(a), math.radians(c)
    dp, dl = p2 - p1, math.radians(d - b)
    h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * 6371 * math.asin(math.sqrt(h))


# ---------- blending ----------
def blend(runs, now_key):
    """Weighted blend of all models per hour."""
    times = sorted(set().union(*[set(r) for r in runs.values()]))
    nowdt = datetime.fromisoformat(now_key)
    out = {}
    for t in times:
        lead = (datetime.fromisoformat(t) - nowdt).total_seconds() / 3600
        key = "short" if lead <= 48 else "mid"
        vals = [(MODELS[m][key], runs[m][t]) for m in runs if t in runs[m] and MODELS[m][key] > 0]
        if not vals:
            vals = [(1.0, runs[m][t]) for m in runs if t in runs[m]]
        if not vals:
            continue

        def avg(k):
            xs = [(w, v[k]) for w, v in vals if v.get(k) is not None]
            ws = sum(w for w, _ in xs)
            return None if not ws else sum(w * x for w, x in xs) / ws
        row = {k: avg(k) for k in ("p", "s", "rn", "T", "at", "rh", "sl", "w", "g", "cc")}
        codes = [v["wc"] for _, v in vals if v.get("wc") is not None]
        row["wc"] = statistics.mode(codes) if codes else None
        row["wd"] = next((v["wd"] for _, v in vals if v.get("wd") is not None), None)
        row["n"] = len(vals)
        row["r"] = None if not row["p"] or row["p"] < 0.005 else (row["s"] / row["p"] if row["s"] else 0)
        out[t] = row
    return out


def sum_window(series, start, end, k="s"):
    return sum(v.get(k) or 0 for t, v in series.items() if start <= t < end)


def powder_quality(snow, ratio, gust):
    if snow is None or snow < 1:
        return None
    score = snow + (2 if (ratio or 0) >= 13 else 0) - (2 if (gust or 0) >= 45 else 0)
    return "Excellent" if score >= 8 else "Good" if score >= 4 else "Okay"


def r0(v):
    return None if v is None else round(v)


def consensus_snow_level(raws, nws):
    """Snow level (ft) per local hour: NWS forecasters' snowLevel grid (days 1-7, built on NBM's
    wet-bulb-zero height and hand edited) averaged with NBM's own snow level (to ~day 11).
    Beyond that each model's wet-bulb-zero estimate is used instead."""
    out = {}
    nbm = {}
    if "nbm" in raws:
        raw, _, step = raws["nbm"]
        for t, v in raw.get("sl", {}).items():
            nbm[local_key(t)] = v * 3.28084
    nws_sl = (nws or {}).get("sl") or {}
    for k in set(nbm) | set(nws_sl):
        vals = [x for x in (nbm.get(k), nws_sl.get(k)) if x is not None]
        if vals:
            out[k] = sum(vals) / len(vals)
    return out


def day_sky(B, d):
    """Ski-hours sky and lift wind for one local date: cloud % 9am-3pm, hours of sun 8am-4pm,
    mean wind and max gust 9am-4pm (model 10 m wind at the resort's grid cell, mph)."""
    ski = [B.get(f"{d}T{h:02d}:00") for h in range(9, 16)]
    day = [B.get(f"{d}T{h:02d}:00") for h in range(8, 17)]
    lift = [B.get(f"{d}T{h:02d}:00") for h in range(9, 17)]
    cc = [h["cc"] for h in ski if h and h.get("cc") is not None]
    sun = [1 - h["cc"] / 100 for h in day if h and h.get("cc") is not None and (h.get("p") or 0) < 0.01]
    w = [h["w"] for h in lift if h and h.get("w") is not None]
    g = [h["g"] for h in lift if h and h.get("g") is not None]
    return dict(cloud=r0(statistics.mean(cc)) if cc else None,
                sun_hours=round(sum(sun), 1) if cc else None,
                lift_wind=r0(statistics.mean(w)) if w else None,
                lift_gust=r0(max(g)) if g else None)


def precip_type(rain, precip):
    if precip is None or precip < 0.02:
        return None
    share = 1 - (rain or 0) / precip
    return "snow" if share >= 0.8 else "rain" if share <= 0.2 else "mix"


def build_resort(res, avy_features, now):
    now_key = now.strftime("%Y-%m-%dT%H:00")
    t0 = int((now - timedelta(days=16)).replace(tzinfo=ZONE).timestamp())
    t1 = int((now + timedelta(days=16)).replace(tzinfo=ZONE).timestamp())
    runs, info, raws = {}, {}, {}
    with ThreadPoolExecutor(5) as ex:
        futs = {m: ex.submit(fetch_model, res, m, t0, t1) for m in MODELS if not MODELS[m].get("external")}
        pop_f = ex.submit(fetch_pop, res, int(now.replace(tzinfo=ZONE).timestamp()) - 86400, t1)
        nws_f = ex.submit(fetch_nws, res)
    for m, f in futs.items():
        try:
            raws[m], info[m] = f.result()
        except Exception as e:
            warn(f"{res['id']} {m}: {e}")
    if not raws:
        raise RuntimeError("no model data for " + res["id"])
    try:
        pop = pop_f.result()
    except Exception as e:
        warn(f"{res['id']} pop: {e}")
        pop = {}
    nws = None
    try:
        nws = nws_f.result()
    except Exception as e:
        warn(f"NWS {res['id']}: {e}")
    consensus = consensus_snow_level(raws, nws)
    runs = {m: series_at(p, res["point_ft"], consensus) for m, p in raws.items()}
    if nws is not None:
        grid = nws.pop("grid")
        nws.pop("sl", None)
        if grid:
            runs["nws"] = grid
    B = blend(runs, now_key)
    today = now.date()
    snotel = None
    try:
        snotel = fetch_snotel(res)
    except Exception as e:
        warn(f"SNOTEL {res['id']}: {e}")
    # Measured new snow at a gauge close to the resort: the larger of the depth gain and the
    # snow implied by the gauge's measured water (depth alone misses settling in big storms)
    measured = {}
    if snotel and snotel.get("daily") and (snotel.get("km") or 99) <= 6:
        dl = snotel["daily"]
        for prev, cur in zip(dl, dl[1:]):
            if cur["depth"] is not None and prev["depth"] is not None:
                measured[cur["date"]] = round(max(0, cur["depth"] - prev["depth"], cur.get("new") or 0))

    def dstr(dd):
        return dd.strftime("%Y-%m-%dT00:00")

    # ----- daily rows (15 past + 16 future), plus overnight 5pm-9am for powder
    days = []
    for off in range(-15, 16):
        d0 = today + timedelta(days=off)
        a, b = dstr(d0), dstr(d0 + timedelta(days=1))
        hrs = [v for t, v in B.items() if a <= t < b]
        if not hrs:
            continue
        snow = sum(h["s"] or 0 for h in hrs)
        precip = sum(h["p"] or 0 for h in hrs)
        day_s = sum_window(B, a[:10] + "T05:00", a[:10] + "T17:00")
        night_s = sum_window(B, a[:10] + "T17:00", (d0 + timedelta(days=1)).strftime("%Y-%m-%dT05:00"))
        overnight = sum_window(B, (d0 - timedelta(days=1)).strftime("%Y-%m-%dT17:00"), a[:10] + "T09:00")
        temps = [h["T"] for h in hrs if h["T"] is not None]
        sls = [h["sl"] for h in hrs if h["sl"] is not None and (h["p"] or 0) > 0.01] or \
              [h["sl"] for h in hrs if h["sl"] is not None]
        gusts = [h["g"] for h in hrs if h["g"] is not None]
        winds = [h["w"] for h in hrs if h["w"] is not None]
        ratios = [h["r"] for h in hrs if h.get("r")]
        per_model = {}
        for m, r in runs.items():
            ms = [v for t, v in r.items() if a <= t < b]
            if len(ms) >= 20:
                per_model[MODELS[m]["label"]] = round(sum(v["s"] for v in ms), 1)
        rain = sum(h.get("rn") or 0 for h in hrs)
        sky = day_sky(B, a[:10])
        row = dict(date=a[:10], **sky, snow=round(snow, 1), day=round(day_s, 1), night=round(night_s, 1),
                   precip=round(precip, 2), rain=round(rain, 2), type=precip_type(rain, precip), hi=r0(max(temps)) if temps else None,
                   lo=r0(min(temps)) if temps else None,
                   snow_level=round(statistics.median(sls) / 100) * 100 if sls else None,
                   wind=r0(statistics.mean(winds)) if winds else None,
                   gust=r0(max(gusts)) if gusts else None,
                   ratio=r0(statistics.median(ratios)) if ratios else None,
                   models=per_model, past=off < 0)
        if off < 0 and a[:10] in measured:
            row["model_snow"], row["snow"], row["measured"] = row["snow"], measured[a[:10]], True
        if off >= 0:
            row["p10"], row["p90"] = likely_range(snow, list(per_model.values()), off + 0.5)
            row["pop"] = pop.get(a[:10])
            row["powder"] = powder_quality(overnight, row["ratio"], row["gust"])
            row["overnight"] = round(overnight, 1)
        days.append(row)

    # ----- bucket summary
    def hkey(h):
        return (now + timedelta(hours=h)).strftime("%Y-%m-%dT%H:00")

    def past_bucket(o1, o2):  # calendar days, measured where the gauge is close
        ds = [today + timedelta(days=o) for o in range(o1, o2)]
        if measured and all(d.isoformat() in measured for d in ds):
            return dict(snow=round(sum(measured[d.isoformat()] for d in ds), 1), measured=True)
        return dict(snow=round(sum_window(B, dstr(ds[0]), dstr(ds[-1] + timedelta(days=1))), 1))

    def next_bucket(h1, h2):  # forecast windows start at the current hour, same as the model bars
        a, b = hkey(h1), hkey(h2)
        v = sum_window(B, a, b)
        per = [sum_window(r, a, b) for m, r in runs.items() if sum(1 for t in r if a <= t < b) > (h2 - h1) * 0.8]
        lo, hi = likely_range(v, per, (h1 + h2) / 48)
        return dict(snow=round(v, 1), p10=lo, p90=hi)
    last24 = dict(snow=round(sum_window(B, hkey(-24), now_key), 1))
    if snotel and (snotel.get("km") or 99) <= 6 and snotel.get("d24") is not None:
        last24 = dict(snow=round(max(0, snotel["d24"], snotel.get("new24") or 0)), measured=True,
                      depth_gain=snotel["d24"], model=last24["snow"])
    summary = {
        "prev_11_15": past_bucket(-15, -10), "prev_6_10": past_bucket(-10, -5), "prev_1_5": past_bucket(-5, 0),
        "last_24": last24, "so_far_today": dict(snow=round(sum_window(B, dstr(today), now_key), 1)),
        "next_1_5": next_bucket(0, 120), "next_6_10": next_bucket(120, 240), "next_11_15": next_bucket(240, 360),
    }

    # ----- model agreement for next 5 days
    a5, b5 = now_key, (now + timedelta(hours=120)).strftime("%Y-%m-%dT%H:00")
    agree, full = {}, []
    for m, r in runs.items():
        hrs = sum(1 for t in r if a5 <= t < b5)
        if hrs < 12:
            continue
        v = round(sum_window(r, a5, b5), 1)
        if hrs > 108:
            agree[MODELS[m]["label"]] = v
            full.append(v)
        else:
            agree[f'{MODELS[m]["label"]} ({round(hrs / 24)} days only)'] = v
    conf = None
    if full:
        mean = statistics.mean(full)
        cv = (statistics.pstdev(full) / mean) if mean > 1 else 0
        conf = "High" if cv < 0.25 else "Medium" if cv < 0.5 else "Low"

    # ----- hourly next 72h
    hourly = []
    for t in sorted(B):
        if t < now_key:
            continue
        h = B[t]
        hourly.append(dict(t=t, snow=round(h["s"] or 0, 2), precip=round(h["p"] or 0, 3),
                           rain=round(h.get("rn") or 0, 3),
                           temp=r0(h["T"]), feels=r0(h["at"]),
                           sl=None if h["sl"] is None else round(h["sl"] / 100) * 100,
                           wind=r0(h["w"]), gust=r0(h["g"]), cloud=r0(h["cc"]), rh=r0(h["rh"]),
                           ratio=None if not h.get("r") else round(h["r"]), code=h["wc"]))
        if len(hourly) >= 72:
            break
    cur = B.get(now_key)

    # ----- NWS + SNOTEL + avy
    if nws is not None:
        end72 = (now + timedelta(hours=72)).strftime("%Y-%m-%dT%H:00")
        nws["snow_72h"] = round(sum_window(runs["nws"], now_key, end72), 1) if "nws" in runs else None
        nws["blend_72h"] = round(sum_window(B, now_key, end72), 1)
    avy = avy_for(res, avy_features) if avy_features else None

    # ----- best upcoming ski day (next 7 days): fresh snow overnight, low wind, cold enough
    best = None
    for d in days:
        if d["past"] or d["date"] > (today + timedelta(days=7)).isoformat():
            continue
        score = (d.get("overnight") or 0) * 1.5 + (d["day"] or 0) * 0.5 - max(0, (d["gust"] or 0) - 35) * 0.2 \
            - (3 if (d["hi"] or 0) > 38 else 0)
        if best is None or score > best[0]:
            best = (score, d["date"])

    elev = dict(mid=dict(ft=res["point_ft"]))
    mid_models = blend({m: r for m, r in runs.items() if m != "nws"}, now_key)
    for lvl, eft in (("base", res["base_ft"]), ("summit", res["summit_ft"])):
        try:
            elev[lvl] = level_view(raws, B, mid_models, eft, now, pop, consensus)
        except Exception as e:
            warn(f"{res['id']} {lvl}: {e}")
    base_rp = {d["date"]: d.get("rain_pop") for d in elev.get("base", {}).get("days", [])}
    for d in days:
        if not d["past"]:
            d["rain_pop"] = base_rp.get(d["date"])
    return dict(id=res["id"], name=res["name"], short=res["short"], lat=res["lat"], lon=res["lon"],
                point_ft=res["point_ft"], base_ft=res["base_ft"], summit_ft=res["summit_ft"], links=res["links"],
                now=None if not cur else dict(temp=r0(cur["T"]), feels=r0(cur["at"]), wind=r0(cur["w"] or 0),
                                              gust=r0(cur["g"] or 0), wd=cur["wd"], code=cur["wc"],
                                              sl=round((cur["sl"] or 0) / 100) * 100),
                summary=summary, days=days, hourly=hourly, agreement=agree, confidence=conf,
                models_used=[MODELS[m]["label"] for m in runs], grid_elev=info,
                nws=nws, snotel=snotel, avy=avy, best_day=best[1] if best and best[0] > 1 else None,
                elev=elev)


def level_view(raws, B_mid, mid_models, elev_ft, now, pop, consensus):
    """Compact forecast at another elevation. Snow follows the full mid-mountain blend (which
    includes the NWS forecasters) scaled hour by hour by how the models differ between levels."""
    now_key = now.strftime("%Y-%m-%dT%H:00")
    today = now.date()
    runs = {m: series_at(p, elev_ft, consensus) for m, p in raws.items()}
    Be = blend(runs, now_key)
    for t, h in Be.items():
        if t in B_mid and t in mid_models:
            ms, es = mid_models[t]["s"] or 0, h["s"] or 0
            h["s"] = (B_mid[t]["s"] or 0) * (es / ms) if ms > 0.01 else es
            h["r"] = None if not h["p"] or h["p"] < 0.005 else h["s"] / h["p"]

    def hkey(hh):
        return (now + timedelta(hours=hh)).strftime("%Y-%m-%dT%H:00")

    def dstr(dd):
        return dd.strftime("%Y-%m-%dT00:00")

    def next_bucket(h1, h2):
        a, b = hkey(h1), hkey(h2)
        v = sum_window(Be, a, b)
        per = [sum_window(r, a, b) for r in runs.values() if sum(1 for t in r if a <= t < b) > (h2 - h1) * 0.8]
        lo, hi = likely_range(v, per, (h1 + h2) / 48)
        return dict(snow=round(v, 1), p10=lo, p90=hi)
    summary = dict(last_24=dict(snow=round(sum_window(Be, hkey(-24), now_key), 1)),
                   so_far_today=dict(snow=round(sum_window(Be, dstr(today), now_key), 1)),
                   next_1_5=next_bucket(0, 120), next_6_10=next_bucket(120, 240), next_11_15=next_bucket(240, 360))
    days = []
    for off in range(0, 16):
        d0 = today + timedelta(days=off)
        a, b = dstr(d0), dstr(d0 + timedelta(days=1))
        hrs = [v for t, v in Be.items() if a <= t < b]
        if not hrs:
            continue
        snow = sum(h["s"] or 0 for h in hrs)
        precip = sum(h["p"] or 0 for h in hrs)
        rain = sum(h.get("rn") or 0 for h in hrs)
        temps = [h["T"] for h in hrs if h["T"] is not None]
        sls = [h["sl"] for h in hrs if h["sl"] is not None and (h["p"] or 0) > 0.01] or \
              [h["sl"] for h in hrs if h["sl"] is not None]
        ratios = [h["r"] for h in hrs if h.get("r")]
        gusts = [h["g"] for h in hrs if h["g"] is not None]
        per = [sum(v["s"] for t, v in r.items() if a <= t < b) for r in runs.values()
               if sum(1 for t in r if a <= t < b) >= 20]
        overnight = sum_window(Be, (d0 - timedelta(days=1)).strftime("%Y-%m-%dT17:00"), a[:10] + "T09:00")
        p10, p90 = likely_range(snow, per, off + 0.5)
        ratio = r0(statistics.median(ratios)) if ratios else None
        wet = [m for m, r in runs.items() if sum(1 for t in r if a <= t < b) >= 20]
        rainy = [m for m in wet if sum(v.get("rn") or 0 for t, v in runs[m].items() if a <= t < b) >= 0.05]
        p_day = pop.get(a[:10])
        rain_pop = None if not wet or p_day is None else round(p_day * len(rainy) / len(wet))
        days.append(dict(date=a[:10], **day_sky(Be, a[:10]), rain_pop=rain_pop,
                         snow=round(snow, 1), p10=p10, p90=p90, precip=round(precip, 2),
                         rain=round(rain, 2), type=precip_type(rain, precip),
                         day=round(sum_window(Be, a[:10] + "T05:00", a[:10] + "T17:00"), 1),
                         night=round(sum_window(Be, a[:10] + "T17:00", (d0 + timedelta(days=1)).strftime("%Y-%m-%dT05:00")), 1),
                         hi=r0(max(temps)) if temps else None, lo=r0(min(temps)) if temps else None,
                         snow_level=round(statistics.median(sls) / 100) * 100 if sls else None,
                         ratio=ratio, overnight=round(overnight, 1), pop=pop.get(a[:10]),
                         powder=powder_quality(overnight, ratio, max(gusts) if gusts else None)))
    hourly = [dict(t=t, snow=round(Be[t]["s"] or 0, 2), rain=round(Be[t].get("rn") or 0, 3), temp=r0(Be[t]["T"]),
                   sl=None if Be[t]["sl"] is None else round(Be[t]["sl"] / 100) * 100, code=Be[t]["wc"])
              for t in sorted(Be) if t >= now_key][:72]
    return dict(ft=elev_ft, summary=summary, days=days, hourly=hourly)


# ---------- verification ----------
def verify(outdir, resorts, today):
    path = os.path.join(outdir, "history.json")
    try:
        hist = json.load(open(path))
    except Exception:
        hist = {}
    for r in resorts:
        h = hist.setdefault(r["id"], {})
        for d in r["days"]:
            if d["past"]:
                continue
            lead = (date.fromisoformat(d["date"]) - today).days
            if lead in (1, 3, 5):
                h.setdefault(d["date"], {})[f"f{lead}"] = d["snow"]
        dl = (r.get("snotel") or {}).get("daily") or []
        for prev, cur in zip(dl, dl[1:]):
            if cur["date"] in h and cur["depth"] is not None and prev["depth"] is not None:
                h[cur["date"]]["obs"] = max(0, cur["depth"] - prev["depth"])
        for k in sorted(h)[:-120]:
            del h[k]
    json.dump(hist, open(path, "w"))
    score = {}
    for rid, h in hist.items():
        s = {}
        for lead in (1, 3, 5):
            pairs = [(v[f"f{lead}"], v["obs"]) for k, v in h.items()
                     if k < today.isoformat() and f"f{lead}" in v and "obs" in v]
            if pairs:
                s[f"day{lead}"] = dict(n=len(pairs), mae=round(sum(abs(a - b) for a, b in pairs) / len(pairs), 1),
                                       bias=round(sum(a - b for a, b in pairs) / len(pairs), 1))
        score[rid] = s
    return score


def main():
    global ZONE
    outdir = sys.argv[1] if len(sys.argv) > 1 else "."
    now = datetime.now(ZONE).replace(tzinfo=None)
    try:
        avy = fetch_avy()
    except Exception as e:
        warn(f"avalanche.org: {e}")
        avy = []
    resorts = []
    for r in RESORTS:
        ZONE = ZoneInfo(r.get("tz", TZ))  # each resort's days and hours in its own local time
        try:
            out = build_resort(r, avy, datetime.now(ZONE).replace(tzinfo=None))
            out["tz"] = r.get("tz", TZ)
            resorts.append(out)
        except Exception as e:
            warn(f"{r['id']} failed: {e}")
    ZONE = ZoneInfo(TZ)
    if not resorts:
        sys.exit("no resorts built")
    afds = {}
    for r in resorts:
        off = (r.get("nws") or {}).get("office")
        if off and off not in afds:
            try:
                afds[off] = fetch_afd(off)
            except Exception as e:
                warn(f"AFD {off}: {e}")
        if off:
            r["nws"]["afd"] = afds.get(off)
    score = verify(outdir, resorts, now.date())
    for r in resorts:
        r["verification"] = score.get(r["id"], {})
        if r.get("snotel") and r["snotel"].get("daily"):
            r["snotel"] = dict(r["snotel"], daily=r["snotel"]["daily"][-15:])
    data = dict(generated=now.strftime("%Y-%m-%dT%H:%M"), tz=TZ, resorts=resorts, warnings=WARNINGS)
    tmp = os.path.join(outdir, "data.json.tmp")
    json.dump(data, open(tmp, "w"), separators=(",", ":"))
    os.replace(tmp, os.path.join(outdir, "data.json"))
    print(f"wrote data.json: {len(resorts)} resorts, {len(WARNINGS)} warnings")


if __name__ == "__main__":
    main()
