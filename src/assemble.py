#!/usr/bin/env python3
"""Put the whole site together in one folder for a GitHub Pages deploy.

Each deploy replaces the entire site, so the forecast job and the maps job both call this. The part
a job did not rebuild is copied from the live site, so a forecast deploy keeps the latest maps and a
maps deploy keeps the latest forecast.

Usage: python3 -I src/assemble.py OUT_DIR [--data data.json] [--maps MAPS_DIR] [--emails EMAILS_DIR]
  --data  the freshly built data.json (otherwise the live one is downloaded; the deploy fails without it)
  --maps  the freshly built maps/ folder (otherwise the live maps are downloaded using maps/manifest.json)
  --emails the freshly built emails/ folder (otherwise the live files and their pictures are downloaded)
"""
import json, os, shutil, sys, time, tomllib, urllib.request
from concurrent.futures import ThreadPoolExecutor

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
UA = "outcast-personal-site/1.0"


def arg(name):
    a = sys.argv
    return a[a.index(name) + 1] if name in a else None


def fetch(url, tries=3):
    for i in range(tries):
        try:
            req = urllib.request.Request(url + ("&" if "?" in url else "?") + f"t={int(time.time())}", headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=60) as r:
                return r.read()
        except Exception as e:
            last = e
            time.sleep(2 + 3 * i)
    raise last


def main():
    out = sys.argv[1]
    with open(os.path.join(ROOT, "config", "site.toml"), "rb") as fh:
        live = tomllib.load(fh)["site_url"].rstrip("/") + "/"
    with open(os.path.join(ROOT, "config", "regions.toml"), "rb") as fh:
        regions = list(tomllib.load(fh))
    os.makedirs(out, exist_ok=True)

    # page, map viewer, icons (basemaps go under maps/<region>/)
    site = os.path.join(ROOT, "site")
    for f in os.listdir(site):
        if not f.startswith("basemap-"):
            shutil.copy(os.path.join(site, f), out)

    # forecast
    data = arg("--data")
    if data:
        shutil.copy(data, os.path.join(out, "data.json"))
    else:
        raw = fetch(live + "data.json")
        json.loads(raw)  # must be valid
        open(os.path.join(out, "data.json"), "wb").write(raw)
        print(f"data.json: copied from the live site ({len(raw) // 1024} KB)")

    # maps
    maps = os.path.join(out, "maps")
    src = arg("--maps")
    if src:
        shutil.copytree(src, maps, dirs_exist_ok=True)
    else:
        try:
            man = json.loads(fetch(live + "maps/manifest.json"))

            def copy(f):
                if ".." in f or f.startswith("/"):
                    return 0
                try:
                    raw = fetch(live + "maps/" + f)
                except Exception as e:
                    print(f"warning: maps/{f} not copied: {e}")
                    return 0
                os.makedirs(os.path.dirname(os.path.join(maps, f)), exist_ok=True)
                open(os.path.join(maps, f), "wb").write(raw)
                return 1
            os.makedirs(maps, exist_ok=True)
            with ThreadPoolExecutor(8) as ex:
                n = sum(ex.map(copy, man["files"]))
            json.dump(man, open(os.path.join(maps, "manifest.json"), "w"))
            print(f"maps: copied {n} of {len(man['files'])} files from the live site")
        except Exception as e:
            print(f"warning: no live maps to copy ({e}); the Maps tab will be empty until the maps job runs")
    # email text (built with the forecast)
    em = os.path.join(out, "emails")
    if arg("--emails"):
        shutil.copytree(arg("--emails"), em, dirs_exist_ok=True)
    else:
        os.makedirs(em, exist_ok=True)
        for f in ("daily.json", "alerts.json"):
            try:
                raw = fetch(live + "emails/" + f)
                doc = json.loads(raw)
                open(os.path.join(em, f), "wb").write(raw)
                print(f"emails/{f}: copied from the live site")
                # the pictures it names (daily.png, <alert id>.png)
                for item in [doc] + doc.get("alerts", []):
                    pic = os.path.basename(item.get("image") or "")
                    if pic.endswith(".png"):
                        open(os.path.join(em, pic), "wb").write(fetch(live + "emails/" + pic))
            except Exception as e:
                print(f"warning: emails/{f} not copied: {e}")
    for rid in regions + ["us"]:  # us: the whole lower 48, for zooming out
        bm = os.path.join(site, f"basemap-{rid}.json")
        if os.path.exists(bm):
            os.makedirs(os.path.join(maps, rid), exist_ok=True)
            shutil.copy(bm, os.path.join(maps, rid, "basemap.json"))

    size = sum(os.path.getsize(os.path.join(dp, f)) for dp, _, fs in os.walk(out) for f in fs)
    print(f"site assembled: {size / 1e6:.1f} MB")


if __name__ == "__main__":
    main()
