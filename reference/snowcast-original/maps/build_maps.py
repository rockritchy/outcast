#!/usr/bin/env python3
"""Weather map builder shared by Snowcast Oregon and Rivercast Oregon.

Writes compact gridded map layers (radar, model forecasts, observed rain) for Oregon + Sun Valley
into OUT_DIR/maps/*.json. Both artifacts publish the same files as maps/<name>.json and draw them
on a canvas in their Maps tab.

Usage:  python3 -I build_maps.py OUT_DIR [--basemap]
  --basemap  also rebuild basemap.json (terrain + roads/rivers/lines). Needs /tmp/ne/*.geojson
             (Natural Earth 10m, from raw.githubusercontent.com/nvkelso/natural-earth-vector).
Needs: pip install omfiles eccodes numpy

Sources (all free, no keys):
  Radar      NOAA MRMS ReflectivityAtLowestAltitude + PrecipFlag (noaa-mrms-pds.s3.amazonaws.com), every 10 min, last 2 h
  Observed   NOAA MRMS MultiSensor QPE 24 h and 72 h (gauge-corrected radar rain)
  Models     Open-Meteo spatial files on openmeteo.s3.amazonaws.com/data_spatial: NBM, HRRR, ECMWF IFS, GFS, GEM

Grid encoding (uint8 per cell, 255 = no data), rows north to south, zlib + base64:
  t  temperature F        q = (F + 30) * 2
  p  precip inches        q = sqrt(in) * 40       (amount in the period ending at the frame)
  s  snowfall inches      q = sqrt(in) * 20       (same period)
  l  snow level ft        q = ft / 50
  g  wind (gust) mph      q = mph * 2
  c  cloud %              q = pct * 2
  r  radar                q = 0 none, else type * 64 + min(63, dBZ - 4); type 0 rain, 1 snow, 2 mix, 3 freezing rain
  y  precip type (HRRR)   0 none, 1 rain, 2 snow, 3 mix, 4 freezing rain
"""
import base64, gzip, io, json, math, os, re, ssl, sys, threading, time, urllib.request, zlib
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import numpy as np

UA = "oregon-weather-maps/1.0"
CTX = ssl.create_default_context()
S3 = "https://openmeteo.s3.amazonaws.com/"
MRMS = "https://noaa-mrms-pds.s3.amazonaws.com/"

# Map area: Oregon coast to Sun Valley, California line to Washington.
N, S, W, E = 46.40, 41.80, -124.70, -113.80
RES_M = 0.05   # model grid
RES_R = 0.02   # radar / observed rain / terrain grid

WARN = []
OBS = {}  # observed rain grids (mm) on the radar grid, for the place summary


def warn(msg):
    WARN.append(msg)
    print("warning:", msg, file=sys.stderr)


def axis(res):
    lats = np.round(np.arange(N, S - 1e-9, -res), 4)
    lons = np.round(np.arange(W, E + 1e-9, res), 4)
    return lats, lons


# ---------------------------------------------------------------- HTTP
def http(url, rng=None, timeout=90, tries=4):
    last = None
    for i in range(tries):
        try:
            h = {"User-Agent": UA}
            if rng:
                h["Range"] = "bytes=%d-%d" % rng
            with urllib.request.urlopen(urllib.request.Request(url, headers=h), timeout=timeout, context=CTX) as r:
                return r.read()
        except Exception as e:
            last = e
            if "404" in str(e):
                break
            time.sleep(1 + 2 * i)
    raise last


def jget(url):
    return json.loads(http(url))


class BlockFS:
    """fsspec-like ranged reader for omfiles with a 1 MB block cache (a few big requests, not hundreds)."""
    def __init__(self, block=1 << 20):
        self.B, self.cache, self.sizes = block, {}, {}

    def size(self, path):
        if path not in self.sizes:
            req = urllib.request.Request(path, method="HEAD", headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=60, context=CTX) as r:
                self.sizes[path] = int(r.headers["Content-Length"])
        return self.sizes[path]

    def cat_file(self, path, start=None, end=None, **kw):
        size = self.size(path)
        start = start or 0
        end = size if end is None else min(end, size)
        b0, b1 = start // self.B, (end - 1) // self.B
        miss = [b for b in range(b0, b1 + 1) if (path, b) not in self.cache]
        i = 0
        while i < len(miss):
            j = i
            while j + 1 < len(miss) and miss[j + 1] == miss[j] + 1:
                j += 1
            s, e = miss[i] * self.B, min((miss[j] + 1) * self.B, size)
            data = http(path, (s, e - 1))
            for k, b in enumerate(range(miss[i], miss[j] + 1)):
                self.cache[(path, b)] = data[k * self.B:(k + 1) * self.B]
            i = j + 1
        buf = b"".join(self.cache[(path, b)] for b in range(b0, b1 + 1))
        off = start - b0 * self.B
        return buf[off:off + (end - start)]


# ---------------------------------------------------------------- source grids
GRIDS = {
    "nbm":  dict(kind="lcc", lat1=25.0, lon0=-95.0, R=6371200, la1=19.228985, lo1=-126.27699, dx=2539.703),
    "hrrr": dict(kind="lcc", lat1=38.5, lon0=-97.5, R=6371229, la1=21.137995, lo1=-122.72, dx=3000.0),
    "ll025": dict(kind="ll", lat0=-90.0, lon0=-180.0, dlat=0.25, dlon=0.25),
    "gem15": dict(kind="ll", lat0=-90.0, lon0=-180.0, dlat=0.15, dlon=0.15),
    "gfs013": dict(kind="ll", lat0=-89.912125, lon0=-180.0, dlat=179.82425 / 1535, dlon=360 / 3072),
}


def grid_index(lat, lon, g):
    """Vectorised (row, col) of the nearest source cell for arrays of lat/lon."""
    g = GRIDS[g]
    if g["kind"] == "ll":
        return np.rint((lat - g["lat0"]) / g["dlat"]).astype(int), np.rint((lon - g["lon0"]) / g["dlon"]).astype(int)
    n = math.sin(math.radians(g["lat1"]))
    F = math.cos(math.radians(g["lat1"])) * math.tan(math.pi / 4 + math.radians(g["lat1"]) / 2) ** n / n

    def proj(la, lo):
        rho = g["R"] * F / np.tan(np.pi / 4 + np.radians(la) / 2) ** n
        th = n * np.radians(lo - g["lon0"])
        return rho * np.sin(th), -rho * np.cos(th)
    x, y = proj(np.asarray(lat, float), np.asarray(lon, float))
    x0, y0 = proj(np.array(g["la1"]), np.array(g["lo1"]))
    return np.rint((y - y0) / g["dx"]).astype(int), np.rint((x - x0) / g["dx"]).astype(int)


class Sampler:
    def __init__(self, grid, res):
        lats, lons = axis(res)
        self.shape = (len(lats), len(lons))
        LA, LO = np.meshgrid(lats, lons, indexing="ij")
        self.yi, self.xi = grid_index(LA, LO, grid)
        self.y0, self.y1 = int(self.yi.min()), int(self.yi.max()) + 1
        self.x0, self.x1 = int(self.xi.min()), int(self.xi.max()) + 1

    def take(self, child):
        sub = np.asarray(child[self.y0:self.y1, self.x0:self.x1], dtype=np.float32)
        return sub[self.yi - self.y0, self.xi - self.x0]


# ---------------------------------------------------------------- encoding
def q_temp(c):   return (c * 9 / 5 + 32 + 30) * 2
def q_prec(mm):  return np.sqrt(np.clip(mm, 0, None) / 25.4) * 40
def q_snow(inch): return np.sqrt(np.clip(inch, 0, None)) * 20
def q_level(m):  return m * 3.28084 / 50
def q_wind(kmh): return kmh * 0.621371 * 2
def q_cloud(p):  return p * 2


def pack(arr):
    a = np.asarray(arr, dtype=np.float32)
    q = np.where(np.isfinite(a), np.clip(np.rint(a), 0, 254), 255).astype(np.uint8)
    return base64.b64encode(zlib.compress(q.tobytes(), 9)).decode()


def slr(tc):
    """Snow-to-liquid ratio from 2 m temperature (C)."""
    return np.where(tc > 0.5, 8.0, np.where(tc > -3, 10.0, np.where(tc > -8, 13.0, 16.0)))


# ---------------------------------------------------------------- models
MODELS = [
    # key, label, dataset, grid, frame plan (hour step until 72 h, step after), max hours, note
    dict(key="nbm", label="NBM blend", ds="ncep_nbm_conus", grid="nbm", step=3, step2=6, after=36, hmax=168,
         note="NOAA National Blend of Models, 2.5 km. Bias-corrected blend of about 30 models; usually the most reliable single map."),
    dict(key="hrrr", label="HRRR", ds="ncep_hrrr_conus", grid="hrrr", step=1, step2=1, hmax=48,
         note="NOAA High-Resolution Rapid Refresh, 3 km, new run every hour. Best for the next 18 hours; its rain map works like a future radar."),
    dict(key="ecmwf", label="ECMWF", ds="ecmwf_ifs025", grid="ll025", step=3, step2=6, hmax=168,
         note="European model, 25 km. Often the best global model past day 3."),
    dict(key="gfs", label="GFS", ds="ncep_gfs013", grid="gfs013", step=3, step2=6, hmax=168,
         note="US global model, 13 km."),
    dict(key="gem", label="GEM", ds="cmc_gem_gdps_15km", grid="gem15", step=3, step2=6, hmax=168,
         note="Canadian global model, 15 km."),
]


def spatial_url(ds, ref, vt):
    return f"{S3}data_spatial/{ds}/{ref:%Y/%m/%d/%H%MZ}/{vt:%Y-%m-%dT%H%M}.om"


def parse_t(s):
    return datetime.strptime(s.replace("Z", ""), "%Y-%m-%dT%H:%M" if len(s) <= 17 else "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc)


def read_file(m, ref, vt, samp, want):
    """Read variables `want` from one spatial file. Returns {var: 2D float array}."""
    import omfiles
    fs = BlockFS()
    r = omfiles.OmFileReader.from_fsspec(fs, spatial_url(m["ds"], ref, vt))
    out = {}
    for v in want:
        try:
            out[v] = samp.take(r.get_child_by_name(v))
        except Exception:
            pass
    return out


def build_model(m, now, outdir):
    t0 = time.time()
    meta = jget(f"{S3}data_spatial/{m['ds']}/latest.json")
    ref = parse_t(meta["reference_time"][:16])
    vts = [parse_t(x) for x in meta["valid_times"]]
    have = set(meta["variables"])
    samp = Sampler(m["grid"], RES_M)
    start = now.replace(minute=0, second=0, microsecond=0)
    if m["step"] > 1:
        start = start.replace(hour=start.hour - start.hour % m["step"])
    # frames: every `step` hours to 72 h, then every `step2` hours
    end = start + timedelta(hours=m["hmax"])
    frames = [t for t in vts if start <= t <= end and
              t.hour % (m["step"] if t - start < timedelta(hours=m.get("after", 72)) else m["step2"]) == 0]
    # every valid time whose precipitation falls inside the frames' span (precip is the sum over the preceding step)
    span = [t for t in vts if frames and frames[0] - timedelta(hours=m["step"]) < t <= frames[-1]]
    inst = ["temperature_2m", "cloud_cover"]
    gust = "wind_gusts_10m" if "wind_gusts_10m" in have else None
    if gust:
        inst.append(gust)
    elif "wind_u_component_10m" in have:
        inst += ["wind_u_component_10m", "wind_v_component_10m"]
    level = "snowfall_height" if "snowfall_height" in have else ("freezing_level_height" if "freezing_level_height" in have else None)
    if level:
        inst.append(level)
    if m["key"] == "hrrr" and "categorical_freezing_rain" in have:
        inst.append("categorical_freezing_rain")
    accum = ["precipitation"] + (["snowfall"] if "snowfall" in have else ["snowfall_water_equivalent"] if "snowfall_water_equivalent" in have else [])
    jobs = {}
    for t in sorted(set(span) | set(frames)):
        want = list(accum) if t in span else []
        if t in frames:
            want += inst
            if "temperature_2m" not in want:
                want.append("temperature_2m")
        if t in span and "temperature_2m" not in want and "snowfall_water_equivalent" in accum:
            want.append("temperature_2m")
        jobs[t] = want
    res = {}

    def run(t):
        try:
            res[t] = read_file(m, ref, t, samp, jobs[t])
        except Exception as e:
            warn(f"{m['key']} {t:%m-%d %H}Z: {e}")
    with ThreadPoolExecutor(8) as ex:
        list(ex.map(run, sorted(jobs)))
    layers = {k: [] for k in "tpsglcy"}
    out_frames = []
    prev = frames[0] - timedelta(hours=m["step"])
    ok_frames = []
    for f in frames:
        d = res.get(f)
        if not d or "temperature_2m" not in d:
            prev = f
            continue
        P = np.zeros(samp.shape, np.float32)
        SN = np.zeros(samp.shape, np.float32)
        SW = np.zeros(samp.shape, np.float32)
        miss = 0
        for t in span:
            if prev < t <= f:
                x = res.get(t)
                if not x or "precipitation" not in x:
                    miss += 1
                    continue
                P += np.nan_to_num(x["precipitation"])
                if "snowfall" in x:
                    SN += np.nan_to_num(x["snowfall"]) / 2.54
                elif "snowfall_water_equivalent" in x:
                    tc = x.get("temperature_2m", d["temperature_2m"])
                    SN += np.nan_to_num(x["snowfall_water_equivalent"]) / 25.4 * slr(tc)
                    SW += np.nan_to_num(x["snowfall_water_equivalent"])
        if m["key"] == "hrrr":
            frac = np.where(P > 0, SW / np.maximum(P, 1e-6), 0)
            tf = d["temperature_2m"] * 9 / 5 + 32
            fz = np.nan_to_num(d.get("categorical_freezing_rain", np.zeros(samp.shape)))
            y = np.where(frac > 0.8, 2, np.where(frac > 0.2, 3, 1))
            y = np.where((y == 1) & ((fz > 0.5) | (tf < 31)), 4, y)
            y = np.where(P >= 0.1, y, 0)
            layers["y"].append(pack(y))
        else:
            layers["y"].append(None)
        layers["t"].append(pack(q_temp(d["temperature_2m"])))
        layers["p"].append(pack(q_prec(P)))
        layers["s"].append(pack(q_snow(SN)))
        layers["c"].append(pack(q_cloud(d["cloud_cover"])) if "cloud_cover" in d else None)
        if gust and gust in d:
            layers["g"].append(pack(q_wind(d[gust])))
        elif "wind_u_component_10m" in d:
            layers["g"].append(pack(q_wind(np.hypot(d["wind_u_component_10m"], d["wind_v_component_10m"]) * (3.6 if m["key"] in ("ecmwf", "gfs") else 1))))
        else:
            layers["g"].append(None)
        lv = d.get(level) if level else None
        if lv is not None and level == "freezing_level_height":
            lv = lv - 300  # snow usually reaches ~1000 ft below the freezing level
        layers["l"].append(pack(q_level(np.clip(lv, 0, None))) if lv is not None else None)
        out_frames.append(int(f.timestamp()))
        prev = f
    if not out_frames:
        raise RuntimeError(f"{m['key']}: no frames")
    names = {"t": "temp", "p": "precip", "s": "snow", "g": "wind", "l": "level", "c": "cloud", "y": "ptype"}
    files = {}
    for k, arr in layers.items():
        if all(a is None for a in arr):
            continue
        fn = f"m-{m['key']}-{names[k]}.json"
        with open(os.path.join(outdir, fn), "w") as fh:
            json.dump({"frames": arr}, fh, separators=(",", ":"))
        files[k] = fn
    info = dict(key=m["key"], label=m["label"], note=m["note"], run=int(ref.timestamp()), times=out_frames,
                files=files, gust=bool(gust), level=("snow" if level == "snowfall_height" else "freezing" if level else None),
                shape=list(samp.shape))
    print(f"{m['key']}: {len(out_frames)} frames from run {ref:%m-%d %H}Z in {time.time() - t0:.0f}s", file=sys.stderr)
    return info, res, frames


# ---------------------------------------------------------------- MRMS radar
def mrms_list(product, day):
    keys, token = [], None
    while True:
        u = f"{MRMS}?list-type=2&prefix=CONUS/{product}/{day:%Y%m%d}/"
        if token:
            u += "&continuation-token=" + urllib.request.quote(token)
        x = http(u).decode()
        keys += re.findall(r"<Key>([^<]+)</Key>", x)
        m = re.search(r"<NextContinuationToken>([^<]+)<", x)
        if not m:
            return keys
        token = m.group(1)


def mrms_time(key):
    m = re.search(r"_(\d{8})-(\d{6})\.grib2", key)
    return datetime.strptime(m.group(1) + m.group(2), "%Y%m%d%H%M%S").replace(tzinfo=timezone.utc)


def mrms_grid(key):
    """Decode one MRMS GRIB2 file to our radar grid (RES_R). Returns float array (missing = nan)."""
    import eccodes
    raw = gzip.decompress(http(MRMS + key, timeout=120))
    h = eccodes.codes_new_from_message(raw)
    try:
        ni, nj = eccodes.codes_get(h, "Ni"), eccodes.codes_get(h, "Nj")
        la1 = eccodes.codes_get(h, "latitudeOfFirstGridPointInDegrees")
        lo1 = eccodes.codes_get(h, "longitudeOfFirstGridPointInDegrees")
        di = eccodes.codes_get(h, "iDirectionIncrementInDegrees")
        dj = eccodes.codes_get(h, "jDirectionIncrementInDegrees")
        vals = eccodes.codes_get_values(h).reshape(nj, ni)
    finally:
        eccodes.codes_release(h)
    if lo1 > 180:
        lo1 -= 360
    lats, lons = axis(RES_R)
    # average the 0.01 deg cells that fall inside each target cell (max for reflectivity keeps cores visible)
    yi = np.rint((la1 - lats) / dj).astype(int)
    xi = np.rint((lons - lo1) / di).astype(int)
    k = max(1, int(round(RES_R / di)))
    sub = vals[yi.min():yi.max() + k, xi.min():xi.max() + k].astype(np.float32)
    sub[sub < -90] = np.nan
    out = np.full((len(lats), len(lons)), np.nan, np.float32)
    for dy in range(k):
        for dx in range(k):
            v = sub[(yi - yi.min() + dy)[:, None], (xi - xi.min() + dx)[None, :]]
            out = np.fmax(out, v)
    return out


def surface_now(now):
    """HRRR 2 m temperature (C) and freezing-rain flag for the current hour on the radar grid, for radar precip type."""
    import omfiles
    try:
        meta = jget(f"{S3}data_spatial/ncep_hrrr_conus/latest.json")
        ref = parse_t(meta["reference_time"][:16])
        vts = [parse_t(x) for x in meta["valid_times"]]
        vt = min(vts, key=lambda t: abs((t - now).total_seconds()))
        samp = Sampler("hrrr", RES_R)
        r = omfiles.OmFileReader.from_fsspec(BlockFS(), spatial_url("ncep_hrrr_conus", ref, vt))
        tc = samp.take(r.get_child_by_name("temperature_2m"))
        try:
            fz = samp.take(r.get_child_by_name("categorical_freezing_rain"))
        except Exception:
            fz = np.zeros_like(tc)
        # outside the HRRR domain nothing is known: leave as rain/snow from the radar flag
        return tc, np.nan_to_num(fz)
    except Exception as e:
        warn(f"radar precip type: {e}")
        return None, None


def build_radar(now, outdir):
    t0 = time.time()
    keys = []
    for d in (now - timedelta(days=1), now):
        try:
            keys += mrms_list("ReflectivityAtLowestAltitude_00.50", d)
        except Exception as e:
            warn(f"radar list {d:%m-%d}: {e}")
    flags = {}
    for d in (now - timedelta(days=1), now):
        try:
            for k in mrms_list("PrecipFlag_00.00", d):
                flags[mrms_time(k)] = k
        except Exception as e:
            warn(f"precip flag list: {e}")
    keys = sorted(keys, key=mrms_time)
    if not keys:
        raise RuntimeError("no radar files")
    last = mrms_time(keys[-1])
    picks = []
    for i in range(20, -1, -1):  # 2 hours, every 6 minutes
        want = last - timedelta(minutes=6 * i)
        best = min(keys, key=lambda k: abs((mrms_time(k) - want).total_seconds()))
        if abs((mrms_time(best) - want).total_seconds()) < 180 and best not in picks:
            picks.append(best)
    frames, times = [None] * len(picks), [0] * len(picks)
    tc, fzr = surface_now(now)

    def run(i):
        k = picks[i]
        t = mrms_time(k)
        try:
            dbz = mrms_grid(k)
            fk = min(flags, key=lambda x: abs((x - t).total_seconds())) if flags else None
            snow = np.zeros(dbz.shape, bool)
            if fk is not None and abs((fk - t).total_seconds()) < 400:
                fl = mrms_grid(flags[fk])
                snow = fl == 3
            typ = np.where(snow, 1, 0)
            if tc is not None:
                tf = tc * 9 / 5 + 32
                typ = np.where(snow & (tf >= 35), 2, typ)                       # wet snow / mix near the snow line
                typ = np.where(~snow & (tf < 34) & (tf >= 31), 2, typ)          # rain near freezing: mix
                typ = np.where(~snow & (tf < 31), 1, typ)                       # radar says rain but it is well below freezing: snow
                typ = np.where(fzr > 0.5, 3, typ)                               # HRRR diagnoses freezing rain here
            inten = np.clip(np.rint(dbz - 4), 1, 63)
            q = np.where(np.isfinite(dbz) & (dbz >= 5), typ * 64 + inten, 0)
            frames[i] = base64.b64encode(zlib.compress(q.astype(np.uint8).tobytes(), 9)).decode()
            times[i] = int(t.timestamp())
        except Exception as e:
            warn(f"radar {k}: {e}")
    with ThreadPoolExecutor(4) as ex:
        list(ex.map(run, range(len(picks))))
    ok = [(t, f) for t, f in zip(times, frames) if f]
    with open(os.path.join(outdir, "radar.json"), "w") as fh:
        json.dump({"times": [t for t, _ in ok], "frames": [f for _, f in ok]}, fh, separators=(",", ":"))
    print(f"radar: {len(ok)} frames to {last:%H:%M}Z in {time.time() - t0:.0f}s", file=sys.stderr)
    # observed rain, gauge-corrected (Pass2), 24 h and 72 h
    obs = {}
    for hrs in (24, 72):
        try:
            prod = f"MultiSensor_QPE_{hrs:02d}H_Pass2_00.00"
            ks = []
            for d in (now - timedelta(days=1), now):
                try:
                    ks += mrms_list(prod, d)
                except Exception:
                    pass
            k = max(ks, key=mrms_time)
            mm = mrms_grid(k)
            obs[str(hrs)] = dict(t=int(mrms_time(k).timestamp()), d=pack(q_prec(mm)))
            OBS[str(hrs)] = mm
        except Exception as e:
            warn(f"observed rain {hrs}h: {e}")
    with open(os.path.join(outdir, "observed.json"), "w") as fh:
        json.dump(obs, fh, separators=(",", ":"))
    return dict(times=[t for t, _ in ok], file="radar.json", shape=list(axis(RES_R)[0].shape) + list(axis(RES_R)[1].shape),
                observed={k: v["t"] for k, v in obs.items()})


# ---------------------------------------------------------------- point summary for places
def point_summary(places, model_res, frames_by_model, now):
    """Per place: NBM precip/snow totals next 24 h and 5 days, lowest snow level, from the NBM grid."""
    out = {}
    lats, lons = axis(RES_M)
    for key in ("nbm", "ecmwf", "gfs", "gem", "hrrr"):
        if key not in model_res:
            continue
        res, frames = model_res[key]
        for p in places:
            yi = int(round((N - p["lat"]) / RES_M)); xi = int(round((p["lon"] - W) / RES_M))
            if not (0 <= yi < len(lats) and 0 <= xi < len(lons)):
                continue
            o = out.setdefault(p["id"], {})
            for hrs in (24, 120):
                end = now + timedelta(hours=hrs)
                pr = sn = 0.0
                for t, x in res.items():
                    if now < t <= end and "precipitation" in x:
                        pr += float(np.nan_to_num(x["precipitation"][yi, xi])) / 25.4
                        if "snowfall" in x:
                            sn += float(np.nan_to_num(x["snowfall"][yi, xi])) / 2.54
                        elif "snowfall_water_equivalent" in x and "temperature_2m" in x:
                            sn += float(np.nan_to_num(x["snowfall_water_equivalent"][yi, xi])) / 25.4 * float(slr(x["temperature_2m"][yi, xi]))
                o.setdefault(key, {})[f"p{hrs}"] = round(pr, 2)
                o[key][f"s{hrs}"] = round(sn, 1)
            lv = [float(x["snowfall_height"][yi, xi]) for t, x in res.items()
                  if now < t <= now + timedelta(hours=120) and "snowfall_height" in x and np.isfinite(x["snowfall_height"][yi, xi])]
            if lv:
                o[key]["lmin"] = int(round(min(lv) * 3.28084 / 100) * 100)
                o[key]["lmax"] = int(round(max(lv) * 3.28084 / 100) * 100)
    rl, rn = axis(RES_R)
    for p in places:
        yi = int(round((N - p["lat"]) / RES_R)); xi = int(round((p["lon"] - W) / RES_R))
        for k, mm in OBS.items():
            if 0 <= yi < len(rl) and 0 <= xi < len(rn):
                win = mm[max(0, yi - 1):yi + 2, max(0, xi - 1):xi + 2]
                if np.isfinite(win).any():
                    out.setdefault(p["id"], {})["obs" + k] = round(float(np.nanmean(win)) / 25.4, 2)
    return out


# ---------------------------------------------------------------- basemap (static)
def simplify(pts, tol):
    if len(pts) < 3:
        return pts
    a, b = np.array(pts[0]), np.array(pts[-1])
    P = np.array(pts)
    d = b - a
    nrm = math.hypot(*d) or 1e-12
    dist = np.abs(d[0] * (P[:, 1] - a[1]) - d[1] * (P[:, 0] - a[0])) / nrm
    i = int(np.argmax(dist))
    if dist[i] > tol:
        return simplify(pts[:i + 1], tol)[:-1] + simplify(pts[i:], tol)
    return [pts[0], pts[-1]]


def clip_lines(geom, pad=0.3):
    if not geom:
        return []
    t = geom["type"]
    parts = geom["coordinates"] if t in ("MultiLineString", "Polygon") else [geom["coordinates"]] if t == "LineString" else \
        [r for poly in geom["coordinates"] for r in poly] if t == "MultiPolygon" else []
    out = []
    for line in parts:
        seg = []
        for x, y, *_ in line:
            if S - pad <= y <= N + pad and W - pad <= x <= E + pad:
                seg.append((round(x, 3), round(y, 3)))
            else:
                if len(seg) > 1:
                    out.append(seg)
                seg = []
        if len(seg) > 1:
            out.append(seg)
    return out


def build_basemap(outdir, nedir="/tmp/ne"):
    import omfiles
    lats, lons = axis(RES_R)
    LA, LO = np.meshgrid(lats, lons, indexing="ij")
    yi, xi = grid_index(LA, LO, "nbm")
    r = omfiles.OmFileReader.from_fsspec(BlockFS(), S3 + "data/ncep_nbm_conus/static/HSURF.om")
    sub = np.asarray(r[yi.min():yi.max() + 1, xi.min():xi.max() + 1], np.float32)
    elev = sub[yi - yi.min(), xi - xi.min()] * 3.28084
    # land/sea: NBM HSURF is ~0 over the ocean; keep sea as 255
    q = np.where(elev > 3, np.clip(elev / 50, 0, 254), 255)
    terrain = pack(q)

    def load(name):
        with open(os.path.join(nedir, name + ".geojson")) as fh:
            return json.load(fh)["features"]

    def lines(feats, tol, keep=lambda p: True):
        out = []
        for f in feats:
            if not keep(f["properties"]):
                continue
            for seg in clip_lines(f["geometry"]):
                s = simplify(seg, tol)
                if len(s) > 1:
                    out.append([c for xy in s for c in xy])
        return out
    roads = lines(load("ne_10m_roads"), 0.004,
                  lambda p: p.get("continent") == "North America" and p.get("type") in ("Major Highway", "Secondary Highway") and (p.get("scalerank") or 99) <= 8)
    road_names = {}
    rivers = lines(load("ne_10m_rivers_lake_centerlines") + load("ne_10m_rivers_north_america"), 0.004,
                   lambda p: (p.get("scalerank") or 99) <= 12)
    states = lines(load("ne_10m_admin_1_states_provinces_lines"), 0.004, lambda p: p.get("adm0_a3") == "USA")
    coast = lines(load("ne_10m_coastline"), 0.003)
    lakes = lines(load("ne_10m_lakes") + load("ne_10m_lakes_north_america"), 0.003, lambda p: (p.get("scalerank") or 99) <= 12)
    towns = []
    for f in load("ne_10m_populated_places_simple"):
        p = f["properties"]
        x, y = f["geometry"]["coordinates"][:2]
        if S <= y <= N and W <= x <= E and p.get("adm0_a3") == "USA" and (p.get("pop_max") or 0) >= 8000:
            towns.append(dict(n=p["name"], lat=round(y, 3), lon=round(x, 3), pop=p.get("pop_max") or 0))
    towns.sort(key=lambda t: -t["pop"])
    # route labels from Natural Earth road numbers
    for f in load("ne_10m_roads"):
        p = f["properties"]
        if p.get("continent") != "North America":
            continue
        segs = clip_lines(f["geometry"], 0)
        if not segs or p.get("type") not in ("Major Highway", "Secondary Highway"):
            continue
        num = str(p.get("name") or "").strip()
        if not num or num in road_names:
            continue
        seg = max(segs, key=len)
        x, y = seg[len(seg) // 2]
        road_names[num] = dict(lat=y, lon=x, kind=p.get("label") or "")
    bm = dict(bbox=[N, S, W, E], res=RES_R, terrain=terrain, roads=roads, rivers=rivers, states=states,
              coast=coast, lakes=lakes, towns=towns[:60])
    with open(os.path.join(outdir, "basemap.json"), "w") as fh:
        json.dump(bm, fh, separators=(",", ":"))
    print(f"basemap: {len(roads)} road lines, {len(rivers)} rivers, {len(towns)} towns", file=sys.stderr)


# ---------------------------------------------------------------- main
PLACES = [  # ids match the site data: resorts in Snowcast, rivers (basin rain points) in Rivercast
    dict(id="hood-meadows", lat=45.3297, lon=-121.665), dict(id="timberline", lat=45.3311, lon=-121.7113),
    dict(id="bachelor", lat=43.984, lon=-121.69), dict(id="hoodoo", lat=44.409, lon=-121.872),
    dict(id="sun-valley", lat=43.663, lon=-114.39),
    dict(id="necanicum", lat=45.93, lon=-123.80), dict(id="nehalem", lat=45.75, lon=-123.55),
    dict(id="wilson", lat=45.57, lon=-123.55), dict(id="kilchis", lat=45.55, lon=-123.75),
    dict(id="trask", lat=45.42, lon=-123.62), dict(id="sandy", lat=45.36, lon=-122.00),
    dict(id="clackamas", lat=45.10, lon=-122.10),
]


def main():
    outroot = sys.argv[1]
    outdir = os.path.join(outroot, "maps")
    os.makedirs(outdir, exist_ok=True)
    if "--basemap" in sys.argv or not os.path.exists(os.path.join(outdir, "basemap.json")):
        build_basemap(outdir)
    now = datetime.now(timezone.utc)
    index = dict(generated=int(now.timestamp()), bbox=[N, S, W, E], res_m=RES_M, res_r=RES_R, models=[], radar=None)
    try:
        index["radar"] = build_radar(now, outdir)
    except Exception as e:
        warn(f"radar failed: {e}")
    model_res = {}
    for m in MODELS:
        try:
            info, res, frames = build_model(m, now, outdir)
            index["models"].append(info)
            model_res[m["key"]] = (res, frames)
        except Exception as e:
            warn(f"model {m['key']} failed: {e}")
    try:
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        from cams import build_cams
        index["cams"] = build_cams(outdir, http)
        print(f"cams: {len(index['cams'])} pictures", file=sys.stderr)
    except Exception as e:
        warn(f"cams failed: {e}")
        index["cams"] = []
    try:
        index["places"] = point_summary(PLACES, model_res, None, now)
    except Exception as e:
        warn(f"place summary failed: {e}")
    index["warnings"] = WARN
    with open(os.path.join(outdir, "index.json"), "w") as fh:
        json.dump(index, fh, separators=(",", ":"))
    # the list of files to publish (as/path pairs) for both artifacts
    here = os.path.dirname(os.path.abspath(__file__))
    files = [{"as": "maps/wxmap.js", "path": os.path.join(here, "wxmap.js")}]
    for f in sorted(os.listdir(outdir)):
        if f.endswith(".json"):
            files.append({"as": "maps/" + f, "path": os.path.join(os.path.abspath(outdir), f)})
    with open(os.path.join(outroot, "publish_files.json"), "w") as fh:
        json.dump(files, fh, indent=0)
    total = sum(os.path.getsize(os.path.join(dp, f)) for dp, _, fs in os.walk(outdir) for f in fs)
    print(f"wrote maps: radar {len((index['radar'] or {}).get('times', []))} frames, {len(index['models'])} models, {len(index['cams'])} cams, "
          f"{total / 1e6:.1f} MB, {len(WARN)} warnings")


if __name__ == "__main__":
    main()
