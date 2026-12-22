#!/usr/bin/env python3
"""Road camera list for the Cameras tab (Outcast; replaces Jordan's ODOT/Idaho picture builder).

Writes OUT_DIR/maps/cams.json: for each resort, the state DOT road cameras near it. Only the list
is published; the pictures load live in the browser straight from each DOT (nothing is copied or
stored here). All sources are free, and only Idaho needs a key:
  OR  ODOT TripCheck camera inventory     tripcheck.com
  WA  WSDOT TravelInfoCamerasWeather      data.wsdot.wa.gov (ArcGIS)
  CA  Caltrans CCTV                       gisdata.dot.ca.gov (ArcGIS)
  ID  511 Idaho cameras                   511.idaho.gov (free key, secret IDAHO511_KEY)
  CO  CDOT cameras on the COtrip map      api-511x-co.carsprogram.org (the list behind cotrip.org's own map)
A source that fails is skipped with a warning; the rest still publish.

Usage: python3 -I cams.py OUT_DIR
"""
import json, math, os, re, ssl, sys, time, tomllib, urllib.parse, urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
UA = "outcast-personal-site/1.0"
CTX = ssl.create_default_context()
RADIUS_KM = 45      # cameras this close to a resort belong to it
PER_RESORT = 8      # at most this many per resort, nearest first
WARN = []


def warn(msg):
    WARN.append(msg)
    print("warning:", msg, file=sys.stderr)


def get(url, timeout=60, tries=3):
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=timeout, context=CTX) as r:
                return r.read()
        except Exception as e:
            last = e
            time.sleep(2 + 3 * i)
    raise last


def km(a, b, c, d):
    x = math.radians(d - b) * math.cos(math.radians((a + c) / 2))
    return 6371 * math.hypot(x, math.radians(c - a))


IMG = re.compile(r"^https?://\S+\.(jpe?g|png|gif)(\?\S*)?$", re.I)


def find_img(attrs):
    """First attribute value that looks like a picture URL (field names differ between DOTs)."""
    for k in ("currentImageURL", "ImageURL", "IMAGEURL", "ImageUrl", "imageurl", "URL", "Url", "url"):
        v = attrs.get(k)
        if isinstance(v, str) and IMG.match(v.strip()):
            return v.strip()
    for v in attrs.values():
        if isinstance(v, str) and IMG.match(v.strip()):
            return v.strip()
    return None


def find_name(attrs):
    for k in ("locationName", "CameraTitle", "Title", "TITLE", "Name", "NAME", "name", "Description", "DESCRIPTION", "CameraName"):
        v = attrs.get(k)
        if isinstance(v, str) and v.strip():
            return v.strip()
    return "Road camera"


def arcgis(url, box, where="1=1"):
    """All features of an ArcGIS layer inside box (n, s, w, e) as (attrs, lat, lon)."""
    n, s, w, e = box
    q = dict(where=where, geometry=f"{w},{s},{e},{n}", geometryType="esriGeometryEnvelope", inSR=4326, outSR=4326,
             spatialRel="esriSpatialRelIntersects", outFields="*", returnGeometry="true", f="json")
    d = json.loads(get(url + "/query?" + urllib.parse.urlencode(q)))
    if "error" in d:
        raise RuntimeError(d["error"])
    out = []
    for f in d.get("features", []):
        g = f.get("geometry") or {}
        a = f.get("attributes") or {}
        la = g.get("y", a.get("latitude") or a.get("Latitude"))
        lo = g.get("x", a.get("longitude") or a.get("Longitude"))
        if la is not None and lo is not None:
            out.append((a, float(la), float(lo)))
    return out


def box_for(resorts, pad=0.6):
    return (max(r["lat"] for r in resorts) + pad, min(r["lat"] for r in resorts) - pad,
            min(r["lon"] for r in resorts) - pad, max(r["lon"] for r in resorts) + pad)


def src_or(resorts):
    inv = json.loads(get("https://tripcheck.com/Scripts/map/data/cctvinventory.js"))
    out = []
    for f in inv["features"]:
        a = f["attributes"]
        if not a.get("filename"):
            continue
        img = "https://tripcheck.com/RoadCams/cams/" + urllib.parse.quote(a["filename"])
        out.append(dict(id=f"or{a['cameraId']}", name=a.get("title") or "ODOT camera", lat=a["latitude"], lon=a["longitude"],
                        img=img, link="https://www.tripcheck.com/", owner="ODOT TripCheck"))
    return out


def src_arcgis(prefix, url, owner, link, resorts, where="1=1"):
    out = []
    for a, la, lo in arcgis(url, box_for(resorts), where):
        img = find_img(a)
        if not img:
            continue
        oid = a.get("OBJECTID") or a.get("objectid") or a.get("CameraID") or len(out)
        out.append(dict(id=f"{prefix}{oid}", name=find_name(a), lat=la, lon=lo, img=img, link=link, owner=owner))
    if not out:
        raise RuntimeError("no cameras with a picture address")
    return out


def src_id(resorts):
    key = os.environ.get("IDAHO511_KEY", "").strip()
    if not key:
        raise RuntimeError("no IDAHO511_KEY secret yet")
    n, s, w, e = box_for(resorts, 0.6)
    out = []
    for a in json.loads(get("https://511.idaho.gov/api/v2/get/cameras?" + urllib.parse.urlencode({"key": key, "format": "json"}))):
        lat, lon = a.get("Latitude"), a.get("Longitude")
        if lat is None or lon is None or not (s <= lat <= n and w <= lon <= e):
            continue
        # one view per camera; never publish an address that carries the key
        v = next((v for v in a.get("Views") or [] if str(v.get("Url") or "").startswith("https://") and key not in v["Url"]
                  and str(v.get("Status") or "").lower() not in ("disabled", "offline")), None)
        if v:
            name = " ".join(str(x) for x in (a.get("Location") or a.get("Roadway") or "Idaho camera", v.get("Description")) if x and x != "N/A")
            out.append(dict(id=f"id{a.get('Id')}", name=name[:80], lat=lat, lon=lon, img=v["Url"], link="https://511.idaho.gov/", owner="Idaho Transportation Department"))
    if not out:
        raise RuntimeError("no camera pictures in the list")
    return out


def src_co(resorts):
    """The camera list COtrip's public map loads. Its format is not documented, so it is read loosely: any picture
    address on CDOT's camera host counts, and live-video-only cameras are left out."""
    n, s, w, e = box_for(resorts, 0.3)
    d = json.loads(get("https://api-511x-co.carsprogram.org/cameras/map-features"))
    d = d if isinstance(d, dict) else {"features": d}
    out = []
    for f in d.get("features", []):
        g, p = f.get("geometry") or {}, f.get("properties") or f
        c = g.get("coordinates") or []
        while c and isinstance(c[0], list):
            c = c[0]
        if len(c) < 2 or not (s <= c[1] <= n and w <= c[0] <= e):
            continue
        pics = re.findall(r"https://cocam\.carsprogram\.org/[^\"\\\s<>]+\.(?:jpe?g|png)", json.dumps(f), re.I)
        if pics:
            name = str(next((p[k] for k in ("name", "title", "description", "tooltip") if isinstance(p.get(k), str) and p[k].strip()), "CDOT camera"))
            out.append(dict(id=f"co{len(out)}", name=re.sub(r"<[^>]+>", " ", name).strip()[:80], lat=c[1], lon=c[0], img=pics[0],
                            link="https://www.cotrip.org/", owner="CDOT COtrip"))
    if not out:
        raise RuntimeError(f"no still pictures in the list ({len(d.get('features', []))} entries)")
    return out


SOURCES = {
    "CO": src_co,
    "OR": lambda rs: src_or(rs),
    "WA": lambda rs: src_arcgis("wa", "https://data.wsdot.wa.gov/arcgis/rest/services/TravelInformation/TravelInfoCamerasWeather/FeatureServer/0",
                                "WSDOT", "https://wsdot.com/travel/real-time/mountainpasses", rs),
    "CA": lambda rs: src_arcgis("ca", "https://gisdata.dot.ca.gov/arcgis/rest/services/CHhighway/CCTV/FeatureServer/0",
                                "Caltrans", "https://quickmap.dot.ca.gov/", rs, "inService='true'"),
    "ID": src_id,
}


def build_cams(outroot):
    with open(os.path.join(ROOT, "config", "resorts.toml"), "rb") as fh:
        resorts = tomllib.load(fh)["resort"]
    states = sorted({r["state"] for r in resorts})
    cams = []
    for st in states:
        rs = [r for r in resorts if r["state"] == st]
        if st not in SOURCES:
            warn(f"{st}: no camera source yet")
            continue
        t = time.time()
        try:
            got = SOURCES[st](rs)
            for c in got:
                c["state"] = st
            cams += got
            print(f"cams {st}: {len(got)} cameras in {time.time() - t:.0f}s", file=sys.stderr)
        except Exception as e:
            warn(f"cams {st}: {e}")
    # nearest cameras to each resort (any state: Bluewood and Lookout sit near state lines)
    by_resort, used = {}, set()
    for r in resorts:
        near = sorted((km(r["lat"], r["lon"], c["lat"], c["lon"]), c["id"]) for c in cams)
        ids = [cid for d, cid in near if d <= RADIUS_KM][:PER_RESORT]
        by_resort[r["id"]] = ids
        used.update(ids)
    keep = {c["id"]: {k: (round(v, 4) if k in ("lat", "lon") else v) for k, v in c.items()} for c in cams if c["id"] in used}
    out = dict(generated=int(time.time()), cams=keep, resorts=by_resort, warnings=WARN)
    os.makedirs(os.path.join(outroot, "maps"), exist_ok=True)
    with open(os.path.join(outroot, "maps", "cams.json"), "w") as fh:
        json.dump(out, fh, separators=(",", ":"))
    print(f"wrote cams.json: {len(keep)} cameras for {sum(1 for v in by_resort.values() if v)} of {len(resorts)} resorts, "
          f"{len(WARN)} warnings")


if __name__ == "__main__":
    build_cams(sys.argv[1])
