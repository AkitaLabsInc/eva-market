# Test fixture provenance

All fixtures were captured on 2027-01-01 from live public endpoints (or built from
official schedules where a key was unavailable) and trimmed to keep the repository
small. Each JSON fixture carries a `_fixture_note` key describing the trim; the
plugin's parsers ignore that extra key.

## `fomc_calendars.html`

- Source: `https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm`
- Fetched live 2027-01-01 (HTTP 200, 169,569 bytes, 2021-2027 panels).
- Trimmed to the exact live markup for the **2025, 2026 and 2027** FOMC Meetings
  panels (omitting 2021-2024) wrapped in a minimal `<html><body>`. Covers upcoming
  2027 meetings, past 2026 meetings with statement/minutes links and released dates,
  the 2025-08-22 notation vote row, SEP `*` markers and projection-material links.

## `nasdaq_earnings_2027-01-28.json`

- Source: `https://api.nasdaq.com/api/calendar/earnings?date=2027-01-28`
- Fetched 2027-01-01 with browser-like headers (HTTP 200, 2,982 bytes, 76 rows).
- Trimmed to the first 12 rows; keeps the real envelope (`data.asOf`, full `headers`,
  `rows`, `message`, `status`) including `time-pre-market` / `time-after-hours` and
  EPS forecasts.

## `nasdaq_earnings_2027-01-04.json`

- Source: `https://api.nasdaq.com/api/calendar/earnings?date=2027-01-04`
- Fetched 2027-01-01 (HTTP 200, 713 bytes, 11 rows); trimmed to the first 6 rows.
- Rows have empty `epsForecast` and `N/A` estimate counts (edge cases).

## `nasdaq_dividends_2027-01-14.json`

- Source: `https://api.nasdaq.com/api/calendar/dividends?date=2027-01-14`
- Fetched 2027-01-01 (HTTP 200, 650 bytes, 9 rows); kept in full. Includes JOUT
  ($0.33 ex 1/14/2027, pay 1/28/2027, indicated annual $1.32).

## `nasdaq_dividends_2027-01-04.json`

- Source: `https://api.nasdaq.com/api/calendar/dividends?date=2027-01-04`
- Fetched 2027-01-01 (HTTP 200, 1,216 bytes, 25 rows); trimmed to the first 12 rows.

## `nasdaq_quote_dividends_JOUT.json`

- Source: `https://api.nasdaq.com/api/quote/JOUT/dividends?assetclass=stocks`
- Fetched 2027-01-01 (HTTP 200, 1,299 bytes). Kept real `yield` ("5.12%"),
  `annualizedDividend`, `exDividendDate`, `dividendPaymentDate`, header values, and
  the first 4 dividend-history rows. This is the per-symbol endpoint the plugin uses
  to fill `yield` because Nasdaq's calendar endpoint carries no yield field.

## `fred_releases_dates_2027.json`

- **No FRED API key is available on this build host**, so this fixture is not a raw
  live response. It uses FRED's documented `fred/releases/dates` JSON envelope
  (https://fred.stlouisfed.org/docs/api/fred/releases_dates.html) with **real 2027
  release dates** from official sources:
  - Consumer Price Index (release_id 10), Producer Price Index (46), Employment
    Situation (50), U.S. Import and Export Price Indexes (188) and Job Openings and
    Labor Turnover Survey (192): BLS Schedule of Selected Releases 2027
    (`https://stats.bls.gov/schedule/2027/home.htm`, read 2027-01-01).
  - Gross Domestic Product (53) and Personal Income and Outlays (54): BEA
    machine-readable release dates (`https://apps.bea.gov/API/signup/release_dates.json`,
    read 2027-01-01).
  - FOMC Press Release (101): Federal Reserve 2027 FOMC calendar statement days
    (2027-01-27, 03-17, 04-28, 06-09, 07-28, 09-15, 10-27, 11-17).
- 92 rows, sorted by `release_date` then `release_id`, `count: 92`, `limit: 1000`.
- The FRED error envelope (`{"error_code":400,"error_message":"Bad Request. ... api_key
  ..."}`) was verified live against `api.stlouisfed.org` without a key, and tests
  build error responses inline.
