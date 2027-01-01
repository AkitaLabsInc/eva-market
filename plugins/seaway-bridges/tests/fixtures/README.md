# Test fixtures — saved official HTML captures

These fixtures are **actual saved captures** of the official St. Lawrence Seaway Management
Corporation bridge-status pages, retrieved on **2027-01-01 (UTC)** with a plain `GET` and a
browser User-Agent. They are stored verbatim (CRLF line endings preserved) so the parser is
tested against the real markup the site serves, including the two layouts currently in use.

| Fixture | Group id | Source URL |
|---|---|---|
| `st_catharines_thorold.html` | `st-catharines-thorold` | `https://seaway-greatlakes.com/bridgestatus/detailsnai?key=BridgeSCT` |
| `port_colborne.html` | `port-colborne` | `https://seaway-greatlakes.com/bridgestatus/detailsnai?key=BridgePC` |
| `salaberry_beauharnois_suroit.html` | `salaberry-beauharnois-suroit` | `https://seaway-greatlakes.com/bridgestatus/detailsmai2?key=BridgeSBS` |
| `montreal_south_shore.html` | `montreal-south-shore` | `https://seaway-greatlakes.com/bridgestatus/detailsmai?key=BridgeM` |
| `kahnawake.html` | `kahnawake` | `https://seaway-greatlakes.com/bridgestatus/detailsmai?key=BridgeK` |

## What each capture covers

- **`st_catharines_thorold.html`** — legacy table layout (`table#grey_box`,
  `span.lgtextblack` names, `span#status`, `img` green signal). 5 bridges, all
  `Available`, plus one planned closure block
  (`Queenston St. (Bridge 4) Closure. JAN 6, 2027 - JAN 6, 2027, 09:00 - 16:00.`) linking
  to `/bridgestatus/detailsclosure/16903`.
- **`port_colborne.html`** — legacy table layout. Page title is `Colborne`. 3 bridges:
  two `Available`, and `Clarence St. (Bridge 21)` as `Unavailable (raised since 17:40)`
  (red signal, `Next Arrival: ----`).
- **`salaberry_beauharnois_suroit.html`** — card layout (`div.bridge-item`, `h3` names,
  `h1.status-title`, `p.item-data` lift forecasts). 2 bridges, both `Available` with
  `No anticipated bridge lifts`; no closures.
- **`montreal_south_shore.html`** — legacy table layout. 3 bridges: two
  `Available (raising soon)` (yellow signal, `Next Arrival: 17:48`), and
  `Sainte-Catherine/RécréoParc Bridge` (`Available`, HTML entity `&#xE9;` decoded to `é`,
  `Next Arrival: ----`).
- **`kahnawake.html`** — legacy table layout. 2 bridges, both
  `Unavailable (raised since 16:31)` (red signal, `Next Arrival: 17:53`); no closures.

The pages contain no server timestamp: the "Last refreshed at" line is filled in by
client-side JavaScript (`sysTime()`), so the parser never reads a time from the HTML.

These are snapshots, not live data — the site's real statuses change continuously. Tests
assert against the values in these captures only; do not re-download over them without
updating expectations. Edge cases not present in the captures (missing status, unlinked
closure notices, unparseable pages, duplicate names) are exercised with small synthetic
HTML snippets inside `tests/test_sources.py`.
