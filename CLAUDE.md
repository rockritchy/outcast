# CLAUDE.md

Standing decisions for this repository. Read this before changing anything.
This repo is PUBLIC. Never commit an email address, a home location, travel dates, or any other
personal detail. That covers commit author details, commit messages, PR text, build logs and the site too.
Never commit an API key or token.

## What this is

A personal weather site used as a go / no-go tool for outdoor trips. It starts as a
ski and snow forecast and will later cover rafting/kayaking, camping and climbing.
It is a port of "Snowcast Oregon" by Jordan, who agreed to the code being public
(credit him by name in the README and footer).
Keep the original forecast math unless a change is shown to be better, and explain
every change in plain terms in the commit message and the phase report.

## Architecture (decided)

- One public GitHub repo. Code, config and small state files live on `main`.
- GitHub Actions builds on a schedule, standard GitHub-hosted runners only (free for
  public repos):
  - forecast: every 3 hours, off the top of the hour (cron `35 */3 * * *`)
  - maps: hourly, off the top of the hour (cron `50 * * * *`)
- GitHub Pages serves the site, deployed with `actions/upload-pages-artifact` +
  `actions/deploy-pages`. Build output is NEVER committed to git.
  - Each deploy replaces the whole site. A forecast deploy must carry the latest maps
    and a maps deploy the latest forecast: the job that did not rebuild a part copies
    it from the live site before deploying.
  - All deploy jobs share one `concurrency` group so two deploys never race.
- Only small state files are committed back to `main` by the bot:
  `state/history.json` (accuracy scorecard). Nothing hourly, nothing large.
- Data sources are free and keyless. Read Open-Meteo through its AWS open-data mirror
  (`openmeteo.s3.amazonaws.com`) with `omfiles`. Never use `api.open-meteo.com`
  (its free quota runs out from shared cloud IPs). No API keys unless the owner
  approves one in writing.
- Emails are NOT sent from this repo. A Google Apps Script in the owner's own Google account
  sends them through the owner's Gmail. It checks the site every 15 minutes, sends the summary
  from 5:50 AM and alerts from 5:50 AM and 5:10 PM Pacific, and remembers which ids it has sent.
  This repo only publishes ready-to-send text on the site (Phase 4):
  - `emails/daily.json`: today's "where to ski" text.
  - `emails/alerts.json`: open powder alerts (8 in or more overnight). Each alert has a
    stable id (e.g. `SC-loveland-2026-12-29`) that also appears in its subject line.
    The sender skips any id it has already sent. An alert stays listed until its date passes, so a
    missed run never loses one. Recipients live only in the sender's own config.
  - Storm alerts: NWS Winter Storm, Blizzard or Ice Storm Warning (not advisories), id
    `SC-storm-<resort>-<local date the warning starts>`, listed until the warning ends.
  - Every alert has `kind` ("powder" or "storm"); they go out as separate emails because the
    recipients differ (recipients live only in the sender's config).
  - Alerts cover the Northwest only, no Colorado: the favorites (config/site.toml
    default_favorites) always, plus up to 5 other drivable resorts ranked by overnight snow,
    powder and storm ranked separately. Drivable = a last-minute weekend drive (about 5 h from
    Portland, Ashland and Baker included); resorts.toml `drivable = false` marks the ID and CA
    resorts. Once listed, an alert stays listed until it expires, even if it drops out of the
    top 5 (the previous alerts.json is read back).
  - The daily text has id `SC-daily-<Pacific date>`: favorites first, then the top 5 other
    drivable PNW resorts and the top 3 Colorado resorts. Both files are built by the forecast job
    and carried over by the maps deploy.

## Regions

Each region has its own time zone, SNOTEL state(s), map box and snow-to-liquid ratio
settings. Every resort carries `region`, `state` and `tz`; nothing defaults to Oregon
or Pacific time.

| Region | Time zone | SNOTEL states | Notes |
|---|---|---|---|
| Pacific Northwest (within ~5 h of Portland, plus the owner's ID and CA picks) | America/Los_Angeles (Boise and McCall resorts: America/Boise) | OR, WA, ID, CA | Wet maritime snow |
| Colorado I-70 corridor | America/Denver | CO | Dry continental snow |

Approved resorts (2026-12-21). Full lat/lon and elevations go in `config/resorts.toml`.
- PNW: Mt Hood Skibowl, Timberline, Mt Hood Meadows, Cooper Spur, Hoodoo, White Pass,
  Willamette Pass, Crystal Mountain, Alpental, Summit at Snoqualmie, Mt Bachelor,
  Stevens Pass, Anthony Lakes, Bluewood, Mission Ridge, Mt Ashland, Mt Baker.
  (Ashland and Baker are near the 5 h line; kept by the owner. Sun Valley dropped.)
  Added 2026-12-21 by the owner (5.7 to 7.1 h): Mt Shasta (CA); Silver Mountain, Lookout Pass,
  Schweitzer (ID, Pacific time); Bogus Basin, Brundage, Tamarack (ID, Mountain time, tz set per resort).
  The PNW resort lists are split by state.
- Colorado: Loveland, Arapahoe Basin, Keystone, Breckenridge, Copper Mountain, Vail,
  Beaver Creek, Winter Park.

## Repo layout

```
CLAUDE.md               this file
README.md               public description and data credits
config/
  site.toml             season_end date, powder threshold, site URL, default favorites
  regions.toml          per-region tz, SNOTEL states, map box, SLR settings
  resorts.toml          one block per resort (id, name, region, state, tz, lat/lon, elevations, links)
src/
  forecast/build.py     data.json builder (ported from snowcast/build.py)
  forecast/alerts.py    email text builder: emails/daily.json and emails/alerts.json
  forecast/graphics.py  email pictures (Pillow): emails/daily.png and emails/<alert id>.png; daily.json gets
                        `image` and `html`, each alert `image`. Left out if drawing fails, so the text still goes out
  maps/build_maps.py    radar and model maps, one box per region plus the lower 48 (Phase 2)
  maps/cams.py          road camera list per resort (OR, WA, CA, ID DOTs), images load live in the browser
  maps/roads.py         road and pass status: WSDOT, TripCheck, COtrip with free keys the owner approved
                        (2026-12-21), stored as Actions secrets WSDOT_ACCESS_CODE, TRIPCHECK_KEY, COTRIP_API_KEY, IDAHO511_KEY
  assemble.py           puts the whole site together for a deploy, copying the part a job did not
                        rebuild (data.json or maps/) from the live site
site/
  index.html            the page
  wxmap.js              map viewer
  sw.js                 service worker: opens offline with the last forecast
  basemap-*.json        static basemaps, one per region plus basemap-us.json (rebuild: build_maps.py --basemap)
  apple-touch-icon.png, icon-*.png, manifest.webmanifest   home-screen icon
state/
  history.json          forecast-vs-measured record, committed by the bot
.github/workflows/
  forecast.yml          every 3 h: build data.json, commit state, deploy
  maps.yml              hourly: build maps, deploy
tests/
  check_data.py         sanity checks run after every build, before deploy (also runs test_safety.py)
  test_safety.py        safety flag rules checked against made-up days
reference/
  snowcast-original/    Jordan's original code, unchanged, for comparing the forecast math (not built)
```

`_site/` is the local build output and is git-ignored.

## Status (2026-12-21)

All work is cloud-based: edit this repo from any device; nothing depends on a local folder.

- Phase 0 (setup, hosting test), Phase 1 (forecast port), Phase 2 (maps, region switcher,
  home-screen icon): done and approved.
- Phase 3 (approved, in progress):
  - Done: 32 resorts, resort lists by state (OR, WA, ID, CA, CO), favorites (global defaults
    Skibowl, Timberline, Meadows in site.toml; each device adds/removes in the browser),
    Cameras tab (OR, WA, CA DOT cameras), drag/pinch/wheel zoom on maps, iPhone safe-area fix,
    Roads and passes card (WSDOT, TripCheck, COtrip; 25 of 32 resorts covered).
  - Temperature by day: high/low, feels-like, wind and gusts at base, mid and summit. Models only
    give 10 m wind at one height, so base and summit wind scale the mid-mountain blend by how the
    GFS pressure-level wind changes with height (`fetch_aloft`, `wind_factor` in build.py; limited
    to half and double). Mid-mountain numbers are the original math. The "Wind hold" badge and the
    day ranking read the summit gust, so they now see real summit wind.
  - Day details: any day (card, temperature row, 16-day table, forecast bar) opens a sheet with all
    elevations and 3-hour blocks (`blocks` in each forecast day, parallel lists to keep it small).
  - Safety data per day (`safety`, from `fetch_extras`): visibility (NBM with HRRR, ~3 days; GFS
    visibility is far too low in the mountains, not used), thunder and freezing rain chance (NBM),
    freezing level and UV (GFS), air quality (Copernicus CAMS PM2.5, ~4 days), wind direction,
    humidity, snowfall rate, sunrise/sunset. `flags` (rules and thresholds in `safety_flags`) feed
    the "Safety check" card and day details; the go / no-go verdict should reuse them. Rules are
    tested by tests/test_safety.py, which check_data.py runs before every deploy.
  - Tap anything (owner's rule: whatever the page shows must open more detail when tapped). Elements
    carry `data-day` (opens the day sheet) or `data-i="kind:what"` made by `ti()` (opens the `#info`
    sheet, content from `infoFor()` in site/index.html). New numbers go in `METRICS`, new warnings in
    `FLAGS` (what to do, why flagged; keep the cutoffs in step with `safety_flags`), new tags in
    `DAYTAGS`. NWS alerts carry the full `description` and `instruction`.
  - Idaho roads, closures and cameras: 511 Idaho API, free key approved by the owner 2026-12-22 (secret
    `IDAHO511_KEY`, passed in by maps.yml; 10 calls a minute, we make 3 an hour).
- Last-run stamp (2026-12-22): a bar under the page header shows when the forecast was last built
  (yellow from 4 hours, red from 6), with the maps time, a "Check for a newer run" button and links
  to start a run. The emails, their pictures and each alert carry the same "Forecast last run" line.
- Lower-48 maps (2026-12-22): the map opens on the region and zooms or pans out to the whole lower 48.
  `maps/us/` is a coarser set (0.1 degree models, 0.04 degree radar; `US` in build_maps.py) that the
  browser downloads only when the view reaches past a region; the region's finer data is drawn on top
  (tiles in wxmap.js). Each source file is read once and cut to every box, so the maps job stays
  around 3 to 5 minutes. No Alaska or Hawaii: the radar, NBM and HRRR feeds used here stop at the lower 48.
- Travel notices (2026-12-22): `maps/roads.json` rows carry `lvl` (3 closed, 2 chains or traction tires
  required, 1 carry chains or a side road closed, 0 nothing) and `note`; `events` holds closures and long
  delays. `travelOf(r)` in site/index.html shows them wherever storm warnings show; storm alert emails get a
  "Travel:" line. Ignored when older than 6 h. Season closures and closures over 30 days old are left out. Caltrans chain signs cover Mt Shasta, no key.
- Go / Maybe / No-go (2026-12-22): `go_call` in build.py gives each day `call` {v, why, but, early}. It is a side
  suggestion, never a centerpiece (owner's rule: they make the call). The page adds today's road closures.
- Drive times (2026-12-22): `drive = [minutes, miles]` in resorts.toml, from downtown Portland, PNW only (no
  Colorado drive times: the start varies). OSRM times divided by 1.33. A visitor can set their own start; the
  lookup runs in their browser and only per-resort times are saved there. NEVER put a real start point in
  this repo, a commit message, a log or a URL of this site.
  Each resort page shows the drive time at the top, beside the Favorite button (`heroDrive`); tapping it opens leave-by
  times for the next 3 days. Colorado pages show none.
- Model scorecard (2026-12-22): history.json keeps each model's forecast 1, 3 and 5 days ahead; days older than 4
  days are folded into monthly totals (`_models`). data.json `model_scores` is {resort: {month: {lead: {model:
  [days, total miss, total lean]}}}}. Only days with 1" or more measured or forecast count, gauges within 15 km
  only. Page: `#scores` plus the "How accurate" card. No best model is named under 20 scored days.
- Phones (2026-12-22): at 700 px or less, cards inside `.foldable` start closed (`foldCards`); open ones are
  remembered on the device. Roads opens by itself when a closure or chain rule is in force.
- Offline (2026-12-22): `site/sw.js` keeps the page, data.json, roads and viewed region maps; the network wins
  when it answers. Bump `CACHE` in sw.js if the saved format changes. The page draws the saved forecast first.
- Colorado cameras come from the list behind COtrip's public map (`src_co` in cams.py). It is undocumented and could
  change without notice; the build then warns and carries on.
- Landing page (owner, 2026-12-22): every visit, the logo and the Today tab open on Favorites. The last list picked is
  not remembered between visits.
- Map page (owner, 2026-12-22): the button rows above and below the map are exactly as wide as the map (from 700 px;
  phones scroll the row sideways). No "add to home screen" instructions on the site.
- Resort page order (owner, 2026-12-22): main day info, Next 10 days (with its own Base / Mid / Summit
  switch), Up the mountain, Temperature and wind, Snow summary, Next 72 hours, Snow piling up, 30 days of
  snow, Safety check, then everything else. Keep this order.
- Wording rules: "Next 5 days / Days 6 to 10", ranges with "to", times as "6 AM", dates as "Wed 12/23",
  distances in miles, "mid-mountain", "Wind hold possible / likely" (45 / 60 mph) everywhere. Times shown in
  the resort's zone. No pink; bright accents on dark backgrounds use #7fd8bf.
- "Rain, don't go" (red) needs a 60% rain risk and at least 0.1" of rain at the base. Before, a trace of
  base rain painted 9" snow days red, even the day picked as best.
- GitHub starts scheduled runs late and skips some. The owner chose the visible stamp over an
  automatic backup run.
- Phase 4 (email): emails/daily.json, emails/alerts.json and their pictures are live. The
  sender is a Google Apps Script in the owner's Google account (see Architecture), outside this repo.
- Scheduled Actions runs had not fired once by 02:10 UTC on 2026-12-22. Educated guess: every
  edit to the workflow files was credited to a "claude" GitHub account. The owner edited both
  workflow files under their own account at 02:18 UTC. If schedules still don't fire, check the
  Actions tab and keep a backup trigger in mind. This repo was recreated at 17:03 UTC on 2026-12-22 to drop its
  old history; the owner edited both workflow files again at 17:13 UTC.

### Next steps

1. Later: other activities (rafting/kayaking, camping, climbing). EV range and charging ideas: do NOT build
   until the owner asks.

### Operating notes

- Leave the workflow files alone unless the owner edits them: schedules only started firing after
  the owner edited both under their own account (see Status). Put new checks inside check_data.py.
- GitHub Pages deploys sometimes fail with "No artifacts named github-pages" (GitHub glitch):
  the workflows wait 45 s and retry. Do not use "re-run failed jobs" for it (it then fails on
  a duplicate artifact).
- Only one pending run per concurrency group: a push touching both workflows can cancel one;
  dispatch it again from the Actions tab.
- The SNOTEL server sometimes hangs: the build fails it fast, keeps state/snotel_stations.json,
  and falls back to the last data.json.
- Road feeds: TripCheck RW/Reports gives segment start/end positions and Celsius temperatures,
  RW/Metadata gives what the codes mean; COtrip needs limit=1000 (default stops at 100).

## Known issues to fix while porting (from the original)

- `slr` is tuned for wet Cascade snow: make it a per-region setting (PNW keeps the
  original numbers). Same for the SNOTEL gauge-side ratio and the "dry snow" bonus in
  `powder_quality`.
- build.py switches a global `ZONE` per resort: pass the resort's tz explicitly instead
  (required for parallel builds).
- The page labels non-Pacific resorts "Mountain time", says "Pacific" for update
  times, and takes "today" from the Pacific build time: make all of it per resort.
- SNOTEL search defaults to Oregon: every resort has its state.
- Sequential build: parallelize across resorts.
- Maps cover one box: one box per region with a region switcher.
- Resort nav and weekend planner assume 5 resorts: group by region, allow favorites
  (stored in the browser only).
- Hand-drawn mountain art: generate a profile from base and summit elevation.
- Cameras embedded as base64: load images live from the source.
- "Roads and passes" card is never filled: fill it from state DOT sources.
- Remove all Rivercast code, places, `r` camera tags and the second publish target.
- Season shutoff hardcoded to 2027-04-04: one value in `config/site.toml`.
- `schedule/*.txt` (Claude scheduled tasks) are replaced by Actions workflows.

## Rules of work

- Phases 0 to 4. Stop for the owner's OK after each phase.
- After each phase, run the build and show real output for one PNW and one Colorado
  resort, with the checks run.
- The owner is new to GitHub and Claude Code: any manual step gets exact, numbered
  instructions.
- Say plainly when something can't be done for free or needs the owner's decision.
- Footer credits: Open-Meteo (CC BY 4.0) and the models it serves, NOAA/NWS, MRMS,
  USDA NRCS SNOTEL, avalanche.org and the avalanche centers, Natural Earth, and each
  camera's owner (state DOTs).
- Scheduled workflows in a public repo stop after 60 days without repo activity. The
  forecast job's state commit keeps it active; if that ever stops, re-enable in the
  Actions tab.
