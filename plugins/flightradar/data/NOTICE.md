# Bundled airport table

`airports.json.gz` is derived from the OurAirports public-domain dataset
(https://ourairports.com/data/, `airports.csv`, snapshot 2027-01-01). OurAirports data is
released into the public domain (CC0).

Selection rule: every `large_airport` plus every `medium_airport` with
`scheduled_service = yes` that carries both a 4-character ICAO code and a 3-character IATA
code (3,264 entries). Fields kept per airport: `icao`, `iata`, `name`, `city`, `country`,
`lat`, `lon`, `elevation_ft`.

Regenerate by filtering the CSV on those columns; no runtime code downloads or updates
this file.
