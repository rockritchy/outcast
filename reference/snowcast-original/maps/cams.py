"""Travel camera snapshots for the weather maps (called from build_maps.py).

ODOT TripCheck: camera list https://tripcheck.com/Scripts/map/data/cctvinventory.js, images /RoadCams/cams/<filename>.
Idaho 511: images https://511.idaho.gov/map/Cctv/<imageId>.
Writes OUT/maps/cams.json ({id: JPEG data URI}, resized) and returns the list for index.json.
Tags: s = Snowcast, r = Rivercast.
"""
import base64, io, json, os, shutil, sys, time, urllib.parse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

# ODOT camera ids picked by hand from the inventory (title is replaced by our short name)
ODOT = [
    (203, "Government Camp", "s"), (910, "US 26 at Ski Bowl", "s"), (435, "US 26 at Hwy 35", "s"),
    (850, "Hwy 35 at Meadows", "s"), (911, "Hwy 35 at Parkdale", "s"), (446, "Blue Box Pass", "s"),
    (365, "US 26 at Zigzag", "sr"), (1062, "US 26 at Sandy", "sr"), (349, "US 26 at Brightwood", "r"),
    (429, "I-84 at Hood River", "s"),
    (567, "Santiam Pass", "s"), (401, "Santiam Junction", "s"), (332, "US 20 at Tombstone Pass", "s"),
    (221, "Hwy 22 at Detroit", "s"), (236, "Sisters", "s"),
    (768, "Century Drive toward Bachelor", "s"), (1232, "Bend Parkway", "s"), (197, "US 97 at Lava Butte", "s"),
    (207, "Willamette Pass", "s"),
    (1011, "US 26 near Seaside (Necanicum)", "r"), (1093, "US 26 at David Douglas Park", "r"),
    (420, "US 26 at Quartz Creek", "r"), (462, "US 26 at Sunset Rest Area", "r"), (443, "US 26 at Staleys Junction", "r"),
    (282, "Seaside", "r"), (1025, "Cannon Beach", "r"), (469, "US 101 at Camp Rilea", "r"), (277, "Astoria", "r"),
    (395, "Hwy 6 at Lees Camp (Wilson)", "r"), (1009, "Hwy 6 at Fairview", "r"), (1008, "Hwy 6 at Olsen Rd", "r"),
    (1087, "Hwy 6 at Gales Creek Rd", "r"), (1098, "Hwy 47 at Stub Stewart", "r"),
    (831, "Hwy 224 at Hwy 212 (Clackamas)", "r"),
]
GROUP = {203: "Mt Hood", 910: "Mt Hood", 435: "Mt Hood", 850: "Mt Hood", 911: "Mt Hood", 446: "Mt Hood",
         365: "Mt Hood", 1062: "Mt Hood", 349: "Sandy and Clackamas", 429: "Mt Hood",
         567: "Santiam Pass and Hoodoo", 401: "Santiam Pass and Hoodoo", 332: "Santiam Pass and Hoodoo",
         221: "Santiam Pass and Hoodoo", 236: "Santiam Pass and Hoodoo",
         768: "Bend and Bachelor", 1232: "Bend and Bachelor", 197: "Bend and Bachelor", 207: "Willamette Pass",
         831: "Sandy and Clackamas"}
# Idaho 511: (image id, name, lat, lon)
IDAHO = [
    (2, "SH-75 Wood River", 43.5946, -114.345), (1273, "Ketchum, SH-75 at 5th St", 43.6817, -114.3659),
    (342, "SH-75 Smiley Creek (Galena)", 43.9096, -114.802), (911, "SH-75 Timmerman Hill", 43.3253, -114.28),
]


def build_cams(outdir, http):
    from PIL import Image
    old = os.path.join(outdir, "cams")
    if os.path.isdir(old):
        shutil.rmtree(old)
    inv = json.loads(http("https://tripcheck.com/Scripts/map/data/cctvinventory.js"))
    by = {f["attributes"]["cameraId"]: f["attributes"] for f in inv["features"]}
    todo = []
    for cid, name, tag in ODOT:
        a = by.get(cid)
        if not a:
            continue
        url = "https://tripcheck.com/RoadCams/cams/" + urllib.parse.quote(a["filename"])
        todo.append(dict(id=f"o{cid}", name=name, tag=tag, g=GROUP.get(cid, "North Coast"), lat=round(a["latitude"], 4), lon=round(a["longitude"], 4), src=url, url=url))
    for iid, name, la, lo in IDAHO:
        url = f"https://511.idaho.gov/map/Cctv/{iid}"
        todo.append(dict(id=f"i{iid}", name=name, tag="s", g="Sun Valley", lat=la, lon=lo, src=url, url=url))
    now = int(datetime.now(timezone.utc).timestamp())
    out, pics = [], {}

    def get(c):
        try:
            raw = http(c["src"] + ("?rand=%d" % now if "tripcheck" in c["src"] else ""), timeout=40, tries=2)
            im = Image.open(io.BytesIO(raw)).convert("RGB")
            im.thumbnail((640, 480))
            buf = io.BytesIO()
            im.save(buf, "JPEG", quality=70)
            pics[c["id"]] = "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()
            c2 = {k: v for k, v in c.items() if k != "src"}
            c2.update(t=now)
            out.append(c2)
        except Exception as e:
            print(f"warning: cam {c['name']}: {e}", file=sys.stderr)
    with ThreadPoolExecutor(6) as ex:
        list(ex.map(get, todo))
    with open(os.path.join(outdir, "cams.json"), "w") as fh:
        json.dump(pics, fh, separators=(",", ":"))
    order = {c["id"]: i for i, c in enumerate(todo)}
    out.sort(key=lambda c: order[c["id"]])
    return out
