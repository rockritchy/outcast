# Snowcast Oregon, original code (reference only)

Jordan's original "Snowcast Oregon" code, kept here so changes to the forecast math can be
compared against the source. Jordan agreed to the code being public. This folder is not
built or deployed; the live site is built from `src/` and `site/`.

Included: `snowcast/build.py`, `snowcast/alerts.py`, `snowcast/index.html`, and
`maps/build_maps.py`, `maps/cams.py`, `maps/wxmap.js`, unchanged.
Left out: the Rivercast app, the Claude scheduled-task prompts (`schedule/*.txt`, replaced
by the Actions workflows), the sent-mail log and saved history, the app icons, and the
basemap (rebuilt by `src/maps/build_maps.py --basemap`). A few comments still mention
Rivercast; that code is not here.
