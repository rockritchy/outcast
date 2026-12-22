#!/usr/bin/env python3
"""Weather map builder for Outcast (ported from Jordan's Snowcast Oregon build_maps.py).

Writes compact gridded map layers (radar, model forecasts, observed rain) for each region in
config/regions.toml (its map_box), and a coarser set for the whole lower 48 ("us", see US below),
into OUT_DIR/maps/<region>/*.json, plus OUT_DIR/maps/manifest.json
listing every file (the forecast deploy uses it to carry the maps over from the live site).

Usage:  python3 -I build_maps.py OUT_DIR [region,...]       (regions from config/regions.toml, plus us)
        python3 -I build_maps.py --basemap OUT_DIR [region,...]
  --basemap  only build the static basemap-<region>.json files (terrain + roads/rivers/lines) into
             OUT_DIR. Needs /tmp/ne/*.geojson (Natural Earth 10m, from
             raw.githubusercontent.com/nvkelso/natural-earth-vector). They are committed in site/.
Needs: pip install omfiles eccodes numpy

Sources (all free, no keys):
  Radar      NOAA MRMS ReflectivityAtLowestAltitude + PrecipFlag (noaa-mrms-pds.s3.amazonaws.com), every 10 min, last 2 h
  Observed   NOAA MRMS MultiSensor QPE 24 h and 72 h (gauge-corrected radar rain)
  Models     Open-Meteo spatial files on openmeteo.s3.amazonaws.com/data_spatial: NBM, HRRR, ECMWF IFS, GFS, GEM

Grid encoding (uint8 per cell, 255 = no data), rows north to south, zlib + base64.
Boxes with "enc": "dx" in index.json (the US set) store each cell as the difference from its left
neighbor (mod 256), which packs smaller; the map viewer adds them back up.
  t  temperature F        q = (F + 30) * 2
  p  precip inches        q = sqrt(in) * 40       (amount in the period ending at the frame)
  s  snowfall inches      q = sqrt(in) * 20       (same period)
  l  snow level ft        q = ft / 50
  g  wind (gust) mph      q = mph * 2
  c  cloud %              q = pct * 2
  r  radar                q = 0 none, else type * 64 + min(63, dBZ - 4); type 0 rain, 1 snow, 2 mix, 3 freezing rain
  y  precip type (HRRR)   0 none, 1 rain, 2 snow, 3 mix, 4 freezing rain
"""
import base64, gzip, json, math, os, re, ssl, sys, time, tomllib, urllib.request, zlib
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import numpy as np

UA = "outcast-personal-maps/1.0"
CTX = ssl.create_default_context()
S3 = "https://openmeteo.s3.amazonaws.com/"
MRMS = "https://noaa-mrms-pds.s3.amazonaws.com/"

# The whole lower 48, for zooming out past a region. Coarser than the regions so a phone can load it;
# the page only downloads it once the map shows something outside the region.
US = dict(name="United States", tz="America/New_York", map_box=[51.0, 23.0, -129.0, -65.0], res_m=0.1, res_r=0.04, enc="dx")
RES_M = 0.05   # model grid
RES_R = 0.02   # radar / observed rain / terrain grid
SLR_KEYS = ("base", "per_degree", "min", "max", "if_unknown")


class Box:
    """One map area: its edges, grid steps and snow-to-liquid settings."""
    def __init__(self, rid, reg, regions=None):
        self.id, self.reg = rid, reg
        self.N, self.S, self.W, self.E = reg["map_box"]
        self.res_m, self.res_r = reg.get("res_m", RES_M), reg.get("res_r", RES_R)
        self.enc = reg.get("enc")
        self.slr = reg.get("slr") or (blend_slr(self, regions) if regions else None)

    def axis(self, res):
        lats = np.round(np.arange(self.N, self.S - 1e-9, -res), 4)
        lons = np.round(np.arange(self.W, self.E + 1e-9, res), 4)
        return lats, lons

    def pack(self, arr, step=1):
        """step: rounding used by the US set only (a multiple of it is stored), to keep files small."""
        return pack(arr, step if self.enc else 1, self.enc)


def blend_slr(box, regions):
    """Snow-to-liquid settings for every US cell: a region's own numbers inside its box, fading to the
    average of the regions by distance outside, so snow totals do not jump at a region's edge."""
    lats, lons = box.axis(box.res_m)
    LA, LO = np.meshgrid(lats, lons, indexing="ij")
    regs = [r for r in regions.values() if r.get("slr")]
    weights = []
    for r in regs:
        n, s, w, e = r["map_box"]
        d = np.hypot(np.maximum(0, np.maximum(LA - n, s - LA)), np.maximum(0, np.maximum(w - LO, LO - e)))
        weights.append(1 / (d + 0.02))
    tot = sum(weights)
    return {k: (sum(w * r["slr"][k] for w, r in zip(weights, regs)) / tot).astype(np.float32) for k in SLR_KEYS}


WARN = []


def warn(msg):
    WARN.append(msg)
    print("warning:", msg, file=sys.stderr)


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
    """Nearest source cell for every cell of a box. Source files are read once for all boxes (see
    read_file): take() picks this box's cells out of the shared window."""
    def __init__(self, box, grid, res):
        lats, lons = box.axis(res)
        self.shape = (len(lats), len(lons))
        LA, LO = np.meshgrid(lats, lons, indexing="ij")
        self.yi, self.xi = grid_index(LA, LO, grid)

    def take(self, sub, y0, x0):
        y, x = self.yi - y0, self.xi - x0
        ok = (y >= 0) & (y < sub.shape[0]) & (x >= 0) & (x < sub.shape[1])
        if ok.all():
            return sub[y, x]
        return np.where(ok, sub[np.clip(y, 0, sub.shape[0] - 1), np.clip(x, 0, sub.shape[1] - 1)], np.nan)


def window(samps):
    """The smallest source window (y0, y1, x0, x1) holding every box's cells."""
    return (max(0, min(int(s.yi.min()) for s in samps)), max(int(s.yi.max()) for s in samps) + 1,
            max(0, min(int(s.xi.min()) for s in samps)), max(int(s.xi.max()) for s in samps) + 1)


def read_window(child, win):
    y0, y1, x0, x1 = win
    ny, nx = child.shape
    return np.asarray(child[y0:min(y1, ny), x0:min(x1, nx)], dtype=np.float32)


# ---------------------------------------------------------------- encoding
def q_temp(c):   return (c * 9 / 5 + 32 + 30) * 2
def q_prec(mm):  return np.sqrt(np.clip(mm, 0, None) / 25.4) * 40
def q_snow(inch): return np.sqrt(np.clip(inch, 0, None)) * 20
def q_level(m):  return m * 3.28084 / 50
def q_wind(kmh): return kmh * 0.621371 * 2
def q_cloud(p):  return p * 2


def deflate(q, enc=None):
    """uint8 grid to base64 zlib; enc "dx" stores differences from the left neighbor."""
    if enc == "dx":
        q = np.diff(q, axis=1, prepend=np.uint8(0)).astype(np.uint8)
    return base64.b64encode(zlib.compress(q.tobytes(), 9)).decode()


def pack(arr, step=1, enc=None):
    a = np.asarray(arr, dtype=np.float32)
    with np.errstate(invalid="ignore"):
        q = np.where(np.isfinite(a), np.clip(np.rint(a / step) * step, 0, 254), 255).astype(np.uint8)
    return deflate(q, enc)


def slr(tc, p):
    """Snow-to-liquid ratio from 2 m temperature (C).
    Outcast: p is the region's slr curve from config/regions.toml (the same one the forecast uses),
    so Colorado's dry snow is not undercounted on the maps. Jordan's original step table
    (8 / 10 / 13 / 16) is the fallback."""
    if not p:
        return np.where(tc > 0.5, 8.0, np.where(tc > -3, 10.0, np.where(tc > -8, 13.0, 16.0)))
    tf = np.asarray(tc, np.float32) * 9 / 5 + 32
    r = p["base"] + (28 - tf) * p["per_degree"]
    return np.where(np.isfinite(tf), np.clip(r, p["min"], p["max"]), p["if_unknown"])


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


def read_file(m, ref, vt, samps, win, want):
    """Read variables `want` from one spatial file, once for all boxes. Returns {box id: {var: 2D float array}}."""
    import omfiles
    fs = BlockFS()
    r = omfiles.OmFileReader.from_fsspec(fs, spatial_url(m["ds"], ref, vt))
    out = {rid: {} for rid in samps}
    for v in want:
        try:
            sub = read_window(r.get_child_by_name(v), win)
            for rid, s in samps.items():
                out[rid][v] = s.take(sub, win[0], win[2])
        except Exception:
            pass
    return out


def build_model(m, now, boxes, outroot):
    """Build one model's layers for every box. Returns {box id: (index entry, data by valid time)}."""
    t0 = time.time()
    meta = jget(f"{S3}data_spatial/{m['ds']}/latest.json")
    ref = parse_t(meta["reference_time"][:16])
    vts = [parse_t(x) for x in meta["valid_times"]]
    have = set(meta["variables"])
    samps = {b.id: Sampler(b, m["grid"], b.res_m) for b in boxes}
    win = window(samps.values())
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
            res[t] = read_file(m, ref, t, samps, win, jobs[t])
        except Exception as e:
            warn(f"{m['key']} {t:%m-%d %H}Z: {e}")
    with ThreadPoolExecutor(8) as ex:
        list(ex.map(run, sorted(jobs)))
    if not frames:
        raise RuntimeError(f"{m['key']}: no frames")
    out = {}
    for box in boxes:
        try:
            bres = {t: x[box.id] for t, x in res.items()}
            info = write_layers(m, box, ref, frames, span, bres, samps[box.id].shape, gust, level,
                                os.path.join(outroot, "maps", box.id))
            out[box.id] = (info, bres if box.id != "us" else {})
        except Exception as e:
            warn(f"{box.id} model {m['key']} failed: {e}")
    print(f"{m['key']}: {len(frames)} frames from run {ref:%m-%d %H}Z in {time.time() - t0:.0f}s", file=sys.stderr)
    return out


def write_layers(m, box, ref, frames, span, res, shape, gust, level, outdir):
    """Turn one model's data for one box into its layer files. Returns the index.json entry."""
    layers = {k: [] for k in "tpsglcy"}
    out_frames = []
    prev = frames[0] - timedelta(hours=m["step"])
    for f in frames:
        d = res.get(f)
        if not d or "temperature_2m" not in d:
            prev = f
            continue
        P = np.zeros(shape, np.float32)
        SN = np.zeros(shape, np.float32)
        SW = np.zeros(shape, np.float32)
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
                    SN += np.nan_to_num(x["snowfall_water_equivalent"]) / 25.4 * slr(tc, box.slr)
                    SW += np.nan_to_num(x["snowfall_water_equivalent"])
        if m["key"] == "hrrr":
            frac = np.where(P > 0, SW / np.maximum(P, 1e-6), 0)
            tf = d["temperature_2m"] * 9 / 5 + 32
            fz = np.nan_to_num(d.get("categorical_freezing_rain", np.zeros(shape)))
            y = np.where(frac > 0.8, 2, np.where(frac > 0.2, 3, 1))
            y = np.where((y == 1) & ((fz > 0.5) | (tf < 31)), 4, y)
            y = np.where(P >= 0.1, y, 0)
            layers["y"].append(box.pack(y))
        else:
            layers["y"].append(None)
        layers["t"].append(box.pack(q_temp(d["temperature_2m"]), 2))
        layers["p"].append(box.pack(q_prec(P)))
        layers["s"].append(box.pack(q_snow(SN)))
        layers["c"].append(box.pack(q_cloud(d["cloud_cover"]), 10) if "cloud_cover" in d else None)
        if gust and gust in d:
            layers["g"].append(box.pack(q_wind(d[gust]), 4))
        elif "wind_u_component_10m" in d:
            layers["g"].append(box.pack(q_wind(np.hypot(d["wind_u_component_10m"], d["wind_v_component_10m"]) * (3.6 if m["key"] in ("ecmwf", "gfs") else 1)), 4))
        else:
            layers["g"].append(None)
        lv = d.get(level) if level else None
        if lv is not None and level == "freezing_level_height":
            lv = lv - 300  # snow usually reaches ~1000 ft below the freezing level
        layers["l"].append(box.pack(q_level(np.clip(lv, 0, None)), 2) if lv is not None else None)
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
    return dict(key=m["key"], label=m["label"], note=m["note"], run=int(ref.timestamp()), times=out_frames,
                files=files, gust=bool(gust), level=("snow" if level == "snowfall_height" else "freezing" if level else None),
                shape=list(shape))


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


def mrms_grid(key, boxes):
    """Decode one MRMS GRIB2 file to each box's radar grid. Returns {box id: float array} (missing = nan)."""
    import eccodes
    raw = gzip.decompress(http(MRMS + key, timeout=120))
    h = eccodes.codes_new_from_message(raw)
    try:
        ni, nj = eccodes.codes_get(h, "Ni"), eccodes.codes_get(h, "Nj")
        la1 = eccodes.codes_get(h, "latitudeOfFirstGridPointInDegrees")
        lo1 = eccodes.codes_get(h, "longitudeOfFirstGridPointInDegrees")
        di = eccodes.codes_get(h, "iDirectionIncrementInDegrees")
        dj = eccodes.codes_get(h, "jDirectionIncrementInDegrees")
        vals = eccodes.codes_get_values(h).reshape(nj, ni).astype(np.float32)
    finally:
        eccodes.codes_release(h)
    if lo1 > 180:
        lo1 -= 360
    res = {}
    for box in boxes:
        lats, lons = box.axis(box.res_r)
        # the strongest of the 0.01 deg cells inside each target cell (keeps storm cores visible)
        yi = np.rint((la1 - lats) / dj).astype(int)
        xi = np.rint((lons - lo1) / di).astype(int)
        k = max(1, int(round(box.res_r / di)))
        out = np.full((len(lats), len(lons)), np.nan, np.float32)
        for dy in range(k):
            for dx in range(k):
                y, x = np.clip(yi + dy, 0, nj - 1), np.clip(xi + dx, 0, ni - 1)
                v = vals[y[:, None], x[None, :]]
                out = np.fmax(out, np.where(v < -90, np.nan, v))
        res[box.id] = out
    return res


def surface_now(now, boxes):
    """HRRR 2 m temperature (C) and freezing-rain flag for the current hour on each box's radar grid, for
    radar precip type. Returns {box id: (temperature, flag)}, empty when it could not be read."""
    import omfiles
    try:
        meta = jget(f"{S3}data_spatial/ncep_hrrr_conus/latest.json")
        ref = parse_t(meta["reference_time"][:16])
        vts = [parse_t(x) for x in meta["valid_times"]]
        vt = min(vts, key=lambda t: abs((t - now).total_seconds()))
        samps = {b.id: Sampler(b, "hrrr", b.res_r) for b in boxes}
        win = window(samps.values())
        r = omfiles.OmFileReader.from_fsspec(BlockFS(), spatial_url("ncep_hrrr_conus", ref, vt))
        tc = read_window(r.get_child_by_name("temperature_2m"), win)
        try:
            fz = read_window(r.get_child_by_name("categorical_freezing_rain"), win)
        except Exception:
            fz = np.zeros_like(tc)
        # outside the HRRR domain nothing is known: leave as rain/snow from the radar flag
        return {rid: (s.take(tc, win[0], win[2]), np.nan_to_num(s.take(fz, win[0], win[2]))) for rid, s in samps.items()}
    except Exception as e:
        warn(f"radar precip type: {e}")
        return {}


def build_radar(now, boxes, outroot):
    """Radar loop and observed rain for every box. Returns {box id: (index entry, observed rain grids in mm)}."""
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
    frames, times = {b.id: [None] * len(picks) for b in boxes}, [0] * len(picks)
    surface = surface_now(now, boxes)

    def run(i):
        k = picks[i]
        t = mrms_time(k)
        try:
            grids = mrms_grid(k, boxes)
            fk = min(flags, key=lambda x: abs((x - t).total_seconds())) if flags else None
            fl = mrms_grid(flags[fk], boxes) if fk is not None and abs((fk - t).total_seconds()) < 400 else None
            for box in boxes:
                dbz = grids[box.id]
                snow = fl[box.id] == 3 if fl else np.zeros(dbz.shape, bool)
                typ = np.where(snow, 1, 0)
                if box.id in surface:
                    tc, fzr = surface[box.id]
                    tf = tc * 9 / 5 + 32
                    typ = np.where(snow & (tf >= 35), 2, typ)                       # wet snow / mix near the snow line
                    typ = np.where(~snow & (tf < 34) & (tf >= 31), 2, typ)          # rain near freezing: mix
                    typ = np.where(~snow & (tf < 31), 1, typ)                       # radar says rain but it is well below freezing: snow
                    typ = np.where(fzr > 0.5, 3, typ)                               # HRRR diagnoses freezing rain here
                inten = np.clip(np.rint(np.nan_to_num(dbz) - 4), 1, 63)
                q = np.where(np.isfinite(dbz) & (dbz >= 5), typ * 64 + inten, 0)
                frames[box.id][i] = deflate(q.astype(np.uint8), box.enc)
            times[i] = int(t.timestamp())
        except Exception as e:
            warn(f"radar {k}: {e}")
    with ThreadPoolExecutor(4) as ex:
        list(ex.map(run, range(len(picks))))
    ok = [i for i, t in enumerate(times) if t]
    if not ok:
        raise RuntimeError("no radar frames")
    tt = [times[i] for i in ok]
    print(f"radar: {len(ok)} frames to {last:%H:%M}Z in {time.time() - t0:.0f}s", file=sys.stderr)
    # observed rain, gauge-corrected (Pass2), 24 h and 72 h
    obs, mm = {b.id: {} for b in boxes}, {b.id: {} for b in boxes}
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
            for rid, g in mrms_grid(k, boxes).items():
                mm[rid][str(hrs)] = g
        except Exception as e:
            warn(f"observed rain {hrs}h: {e}")
            continue
        for box in boxes:
            obs[box.id][str(hrs)] = dict(t=int(mrms_time(k).timestamp()), d=box.pack(q_prec(mm[box.id][str(hrs)])))
    out = {}
    for box in boxes:
        outdir = os.path.join(outroot, "maps", box.id)
        with open(os.path.join(outdir, "radar.json"), "w") as fh:
            json.dump({"times": tt, "frames": [frames[box.id][i] for i in ok]}, fh, separators=(",", ":"))
        with open(os.path.join(outdir, "observed.json"), "w") as fh:
            json.dump(obs[box.id], fh, separators=(",", ":"))
        out[box.id] = (dict(times=tt, file="radar.json", shape=[len(a) for a in box.axis(box.res_r)],
                            observed={k: v["t"] for k, v in obs[box.id].items()}), mm[box.id])
    return out


# ---------------------------------------------------------------- point summary for places
def point_summary(box, places, model_res, obs, now):
    """Per place: NBM precip/snow totals next 24 h and 5 days, lowest snow level, from the NBM grid."""
    out = {}
    N, W, RES_M, RES_R = box.N, box.W, box.res_m, box.res_r
    lats, lons = box.axis(RES_M)
    for key in ("nbm", "ecmwf", "gfs", "gem", "hrrr"):
        if key not in model_res:
            continue
        res = model_res[key]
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
                            sn += float(np.nan_to_num(x["snowfall_water_equivalent"][yi, xi])) / 25.4 * float(slr(x["temperature_2m"][yi, xi], box.slr))
                o.setdefault(key, {})[f"p{hrs}"] = round(pr, 2)
                o[key][f"s{hrs}"] = round(sn, 1)
            lv = [float(x["snowfall_height"][yi, xi]) for t, x in res.items()
                  if now < t <= now + timedelta(hours=120) and "snowfall_height" in x and np.isfinite(x["snowfall_height"][yi, xi])]
            if lv:
                o[key]["lmin"] = int(round(min(lv) * 3.28084 / 100) * 100)
                o[key]["lmax"] = int(round(max(lv) * 3.28084 / 100) * 100)
    rl, rn = box.axis(RES_R)
    for p in places:
        yi = int(round((N - p["lat"]) / RES_R)); xi = int(round((p["lon"] - W) / RES_R))
        for k, mm in obs.items():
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


def clip_lines(geom, box, pad=0.3):
    if not geom:
        return []
    t = geom["type"]
    parts = geom["coordinates"] if t in ("MultiLineString", "Polygon") else [geom["coordinates"]] if t == "LineString" else \
        [r for poly in geom["coordinates"] for r in poly] if t == "MultiPolygon" else []
    out = []
    for line in parts:
        seg = []
        for x, y, *_ in line:
            if box.S - pad <= y <= box.N + pad and box.W - pad <= x <= box.E + pad:
                seg.append((round(x, 3), round(y, 3)))
            else:
                if len(seg) > 1:
                    out.append(seg)
                seg = []
        if len(seg) > 1:
            out.append(seg)
    return out


def big_lakes(box, nedir):
    """True for cells inside a big lake (Natural Earth 10m lakes)."""
    from PIL import Image, ImageDraw
    lats, lons = box.axis(box.res_r)
    im = Image.new("L", (len(lons), len(lats)))
    dr = ImageDraw.Draw(im)
    xy = lambda ring: [((x - box.W) / box.res_r, (box.N - y) / box.res_r) for x, y, *_ in ring]
    with open(os.path.join(nedir, "ne_10m_lakes.geojson")) as fh:
        for f in json.load(fh)["features"]:
            g = f["geometry"]
            if not g or (f["properties"].get("scalerank") or 0) > 2:
                continue
            for poly in g["coordinates"] if g["type"] == "MultiPolygon" else [g["coordinates"]]:
                dr.polygon(xy(poly[0]), fill=1)
                for hole in poly[1:]:
                    dr.polygon(xy(hole), fill=0)
    return np.asarray(im).astype(bool)


def build_basemap(box, outdir, nedir="/tmp/ne", name="basemap.json"):
    """Regions get every road, river and town of 8,000 or more. The US one is drawn far out, so it keeps
    only main highways, big rivers and lakes, and cities, with coarser lines."""
    import omfiles
    us = box.id == "us"
    N, S, W, E = box.N, box.S, box.W, box.E
    r = omfiles.OmFileReader.from_fsspec(BlockFS(), S3 + "data/ncep_nbm_conus/static/HSURF.om")
    s = Sampler(box, "nbm", box.res_r)
    win = window([s])
    elev = s.take(read_window(r, win), win[0], win[2]) * 3.28084
    # land/sea: NBM HSURF is ~0 over the ocean; keep sea as 255
    q = np.where(elev > 3, np.clip(elev / 50, 0, 254), np.nan)
    if us:  # the Great Lakes and other big lakes are water too
        q[big_lakes(box, nedir)] = np.nan
    terrain = box.pack(q)

    def load(name):
        with open(os.path.join(nedir, name + ".geojson")) as fh:
            return json.load(fh)["features"]

    def lines(feats, tol, keep=lambda p: True):
        out = []
        for f in feats:
            if not keep(f["properties"]):
                continue
            for seg in clip_lines(f["geometry"], box):
                s = simplify(seg, max(tol, 0.015) if us else tol)
                if len(s) > 1:
                    out.append([c for xy in s for c in xy])
        return out
    roads = lines(load("ne_10m_roads"), 0.004,
                  lambda p: p.get("continent") == "North America" and p.get("type") in ("Major Highway", "Secondary Highway") and (p.get("scalerank") or 99) <= (5 if us else 8))
    road_names = {}
    rivers = lines(load("ne_10m_rivers_lake_centerlines") + load("ne_10m_rivers_north_america"), 0.004,
                   lambda p: (p.get("scalerank") or 99) <= (6 if us else 12))
    states = lines(load("ne_10m_admin_1_states_provinces_lines"), 0.004, lambda p: p.get("adm0_a3") in (("USA", "CAN", "MEX") if us else ("USA",)))
    if us:
        states += lines(load("ne_10m_admin_0_boundary_lines_land"), 0.004)
    coast = lines(load("ne_10m_coastline"), 0.003)
    lakes = lines(load("ne_10m_lakes") + load("ne_10m_lakes_north_america"), 0.003, lambda p: (p.get("scalerank") or 99) <= (4 if us else 12))
    towns = []
    for f in load("ne_10m_populated_places_simple"):
        p = f["properties"]
        x, y = f["geometry"]["coordinates"][:2]
        if S <= y <= N and W <= x <= E and p.get("adm0_a3") == "USA" and (p.get("pop_max") or 0) >= (100000 if us else 8000):
            towns.append(dict(n=p["name"], lat=round(y, 3), lon=round(x, 3), pop=p.get("pop_max") or 0))
    towns.sort(key=lambda t: -t["pop"])
    # route labels from Natural Earth road numbers
    for f in load("ne_10m_roads"):
        p = f["properties"]
        if p.get("continent") != "North America":
            continue
        segs = clip_lines(f["geometry"], box, 0)
        if not segs or p.get("type") not in ("Major Highway", "Secondary Highway"):
            continue
        num = str(p.get("name") or "").strip()
        if not num or num in road_names:
            continue
        seg = max(segs, key=len)
        x, y = seg[len(seg) // 2]
        road_names[num] = dict(lat=y, lon=x, kind=p.get("label") or "")
    bm = dict(bbox=[N, S, W, E], res=box.res_r, enc=box.enc, terrain=terrain, roads=roads, rivers=rivers, states=states,
              coast=coast, lakes=lakes, towns=towns[:250 if us else 60])
    with open(os.path.join(outdir, name), "w") as fh:
        json.dump(bm, fh, separators=(",", ":"))
    print(f"basemap: {len(roads)} road lines, {len(rivers)} rivers, {len(towns)} towns", file=sys.stderr)


# ---------------------------------------------------------------- main
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def load_toml(name):
    with open(os.path.join(ROOT, "config", name), "rb") as fh:
        return tomllib.load(fh)


def build_all(boxes, resorts, outroot, now):
    """Read every source once and write each box's files. Returns {box id: index}."""
    t0 = time.time()
    index = {}
    for b in boxes:
        os.makedirs(os.path.join(outroot, "maps", b.id), exist_ok=True)
        index[b.id] = dict(generated=int(now.timestamp()), region=b.id, tz=b.reg["tz"], bbox=[b.N, b.S, b.W, b.E],
                           res_m=b.res_m, res_r=b.res_r, enc=b.enc, models=[], radar=None, cams=[])
    obs = {b.id: {} for b in boxes}
    try:
        for rid, (info, mm) in build_radar(now, boxes, outroot).items():
            index[rid]["radar"], obs[rid] = info, mm
    except Exception as e:
        warn(f"radar failed: {e}")
    model_res = {b.id: {} for b in boxes}
    for m in MODELS:
        try:
            for rid, (info, res) in build_model(m, now, boxes, outroot).items():
                index[rid]["models"].append(info)
                model_res[rid][m["key"]] = res
        except Exception as e:
            warn(f"model {m['key']} failed: {e}")
    for b in boxes:
        idx, outdir = index[b.id], os.path.join(outroot, "maps", b.id)
        places = [dict(id=r["id"], lat=r["lat"], lon=r["lon"]) for r in resorts if r["region"] == b.id]
        if places:
            try:
                idx["places"] = point_summary(b, places, model_res[b.id], obs[b.id], now)
            except Exception as e:
                warn(f"{b.id} place summary failed: {e}")
        idx["warnings"] = list(WARN)
        with open(os.path.join(outdir, "index.json"), "w") as fh:
            json.dump(idx, fh, separators=(",", ":"))
        size = sum(os.path.getsize(os.path.join(outdir, f)) for f in os.listdir(outdir))
        print(f"{b.id}: radar {len((idx['radar'] or {}).get('times', []))} frames, {len(idx['models'])} models, {size / 1e6:.1f} MB")
    print(f"maps built in {time.time() - t0:.0f}s, {len(WARN)} warnings")
    return index


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    outroot = args[0]
    regions = load_toml("regions.toml")
    want = args[1].split(",") if len(args) > 1 else list(regions) + ["us"]
    boxes = [Box(rid, US, regions) if rid == "us" else Box(rid, regions[rid]) for rid in want]
    if "--basemap" in sys.argv:
        os.makedirs(outroot, exist_ok=True)
        for b in boxes:
            build_basemap(b, outroot, name=f"basemap-{b.id}.json")
        return
    resorts = load_toml("resorts.toml")["resort"]
    now = datetime.now(timezone.utc)
    index = build_all(boxes, resorts, outroot, now)
    ok = [rid for rid, idx in index.items() if idx["radar"] or idx["models"]]
    # every file under maps/, so a deploy that did not rebuild the maps can copy them from the live site
    mdir = os.path.join(outroot, "maps")
    files = sorted(os.path.relpath(os.path.join(dp, f), mdir) for dp, _, fs in os.walk(mdir) for f in fs
                   if f.endswith(".json") and f != "manifest.json")
    with open(os.path.join(mdir, "manifest.json"), "w") as fh:
        json.dump(dict(generated=int(now.timestamp()), regions=ok, files=files), fh, separators=(",", ":"))
    print(f"wrote maps for {', '.join(ok) or 'no regions'}: {len(files)} files, {len(WARN)} warnings")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
