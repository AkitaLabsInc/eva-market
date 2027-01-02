# Weather Cards for Eva

Real Open-Meteo forecasts as responsive inline HTML cards for
[Eva](https://github.com/AkitaLabsInc/eva). When you ask about the weather,
the bundled skill tells the agent to fetch a real forecast and show an
inline card instead of a wall of text:

- city, current temperature, condition, feels-like, high/low, wind and humidity
- a 24-hour strip with precipitation chance and sunrise/sunset in their real positions
- five daily rows on one shared temperature scale, expandable to 10 or 14 days
- tap a day to see its high, low, condition and hours; tap Today to go back
- working °F/°C buttons that convert locally, with no network request or model turn

The card is a static snapshot. Its footer shows **Updated** with the time
the forecast was fetched. It draws no page background, so it sits on the
chat's light or dark theme. The icons are original SVG artwork; this is
not Apple Weather data or artwork, and the look intentionally differs.

This is a native Eva SDK plugin built around a skill that generates HTML,
not a native Eva weather tool. Eva does not force every weather answer
through the card.

## Install

```bash
eva plugins install weather-cards --enable
```

Or copy this directory into your Eva home's `plugins/` folder and run
`eva plugins enable weather-cards`. The plugin ships one skill,
`weather-cards:weather-cards`, and the script it runs. Start a new session
after installing so the skill shows up. No API key is needed, and the
scripts use only the Python 3.10+ standard library. It declares no tools,
hooks, settings or environment variables.

## Usage

Ask Eva the way you normally would:

> What's the weather in Philadelphia this weekend?

The agent fetches the forecast and renders the card with the skill's
script:

```bash
python3 skills/weather-cards/scripts/weather_card.py --city Philadelphia --latitude 39.97 --longitude -75.13 --days 10 \
  --raw-output forecast.json --output forecast.html
```

and replies with one line plus

```
::preview{file="/absolute/path/forecast.html"}
```

Omit both coordinates to geocode; the first match wins, so check
`resolved_location` in the raw JSON or pass coordinates for ambiguous
names. Options: `--unit C`, `--theme light|dark`, `--days 14`. Re-render a
saved response without fetching again:

```bash
python3 skills/weather-cards/scripts/weather_card.py --input forecast.json --output offline.html
```

Saved input can be direct Open-Meteo JSON, the script's own envelope or a
Printing Press `{meta, results}` envelope, with numeric Unix times, °C and
km/h. ISO local times are rejected rather than guessed across DST.

Missing values show as a dash, never a fake zero. Bad units, mismatched
arrays and provider errors fail visibly: the output becomes an error card,
the command exits nonzero and no older snapshot is substituted. Forecasts
are not guarantees, live observations or severe-weather alerts.

## What this plugin does and touches

- **Network.** Only an explicit fetch contacts Open-Meteo:
  `geocoding-api.open-meteo.com/v1/search` (city name, only when coordinates
  are omitted) and `api.open-meteo.com/v1/forecast` (coordinates and
  fields). Requests use allowlisted HTTPS hosts, a timeout and a size
  limit, and refuse redirects. No cache, polling, background refresh,
  telemetry or uploads; no credentials, cookies, hooks, subprocesses or
  background jobs.
- **The card.** No third-party scripts, remote icons, telemetry or network
  fetches. Its only message is the inline-preview size report to the
  parent frame, sent with the host's own token
  (`hermes-inline-preview-size`, the protocol identifier Eva's preview host
  expects) so the preview fits the card; outside an Eva preview nothing is
  sent. The attribution link opens Open-Meteo only if you click it.
- **Files.** The script reads its bundled template and the JSON you point
  it at, and writes the HTML and optional raw JSON you choose. Nothing is
  written by the plugin itself when Eva loads or enables it.
- **Provider terms.** No-key Open-Meteo access is non-commercial and
  subject to its [terms and rate limits](https://open-meteo.com/en/terms);
  commercial use may need a [paid plan](https://open-meteo.com/en/pricing),
  which this plugin does not set up. Weather data is under the
  [Open-Meteo licence](https://open-meteo.com/en/licence), [CC BY
  4.0](https://creativecommons.org/licenses/by/4.0/). Geocoding data comes
  from GeoNames. No provider endorsement is implied.

## Develop

The renderer is split across small standard-library modules in
`skills/weather-cards/scripts/`: `open_meteo_client.py` (allowlisted,
redirect-refusing fetches), `forecast_model.py` (validation and shaping
into a snapshot), `card_renderer.py` (HTML generation), and
`weather_card.py` (the command-line entry point above), plus the
`card.html` template.

Run the offline test suite from the Eva checkout (no network is used; HTTP
is stubbed):

```bash
VPY=$(for v in /srv/eva-home/installs/*/environments/*/venv; do "$v/bin/python3.14" -c 'import pydantic' 2>/dev/null && { echo "$v/bin/python3.14"; break; }; done); cd /srv/eva-agent && UV_CACHE_DIR=/srv/eva-home/cache/uv uv run --no-project --with pytest --python "$VPY" python -m pytest /srv/eva-market/plugins/weather-cards/tests -q
```

Validate the package:

```bash
eva plugins manifest /srv/eva-market/plugins/weather-cards
eva plugins manifest /srv/eva-market/plugins/weather-cards --check
eva plugins validate /srv/eva-market/plugins/weather-cards --require-sdk
eva plugins doctor /srv/eva-market/plugins/weather-cards
```

## License

MIT, see [LICENSE](LICENSE). Copyright © 2026 Akita Labs. The licence
covers this code and original artwork, not upstream weather data.
