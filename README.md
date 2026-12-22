# Outcast

A personal go / no-go weather site for outdoor trips, starting with ski and snow forecasts for
the Pacific Northwest and the Colorado I-70 corridor.

Live site: https://rockritchy.github.io/outcast/

Built on Jordan's **Snowcast Oregon**, used with his permission.

## How it works

GitHub Actions runs `src/forecast/build.py` every 3 hours. It blends five weather models with the
National Weather Service forecast for every resort in `config/resorts.toml`, checks the result
(`tests/check_data.py`) and publishes `data.json` with the page to GitHub Pages.
The forecast and maps use no API keys. Road reports use free state DOT keys kept as Actions secrets.

## Data

- Open-Meteo open data (CC BY 4.0), read from its AWS mirror: NOAA NBM, HRRR, GFS, ECMWF IFS,
  Canadian GEM, and the ECMWF and GFS ensembles
- NOAA / National Weather Service (api.weather.gov)
- USDA NRCS SNOTEL
- Copernicus CAMS air quality, through the same Open-Meteo mirror
- avalanche.org and the regional avalanche centers
- Road reports and cameras: ODOT TripCheck, WSDOT, Caltrans, CDOT COtrip, 511 Idaho
- Drive times: OSRM; address lookup: Nominatim (both on OpenStreetMap data). Both are called from the visitor's
  browser, and only the resulting drive times are kept, on that device

Not affiliated with any resort or forecast company.
