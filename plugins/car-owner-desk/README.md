# car-owner-desk

Eva plugin `car-owner-desk` — car-ownership helpers with curated, verified links, checklists and honest no-API gaps (toolset `owner`, CLI `eva owner`). Every tool is static and makes **no network requests**. See `plugin.yaml`.

## Tools

| Tool | What it does |
|---|---|
| `owner_status` | Verified sources, coverage, free-API gaps and disclaimers (no network). |
| `owner_history_links` | Vehicle-history report links; optional VIN format check. |
| `owner_insurance` | Regulator/industry links and rate factors by province/state. |
| `owner_rentals` | Rental search links and a booking checklist (optional KAYAK pre-fill). |
| `owner_roadside` | CAA/AAA links and verified phone numbers by region. |
| `owner_forums` | Curated owner forums plus make/model Reddit search links. |

CLI: `eva owner status | history-links | insurance | rentals | roadside | forums`.

## Honest gaps

- **No free full vehicle-history API.** CARFAX/CARFAX Canada, NMVTIS providers, Ontario's UVIP ($20) and ICBC reports are paid or provider-based. NICB VINCheck (US theft/salvage, 5 searches/IP/day) and NHTSA vPIC (VIN decode only) are free but limited. CARFAX is never scraped.
- **No free insurance-quote API.** Regulators publish rate information, not quotes; actual premiums come from licensed insurers or brokers.
- **No free rental price/availability API.** Links open aggregator/partner search pages; no live prices are claimed.
- **No public roadside dispatch API.** Links and phone numbers only; nothing is called or sent.
- Nothing here is legal, insurance, financial or safety advice. In an emergency call 911.

## Verification notes (2027-01-02)

| Area | Verified live |
|---|---|
| History | carfax.ca (EN + /fr-ca), carfax.com, vehiclehistory.bja.ojp.gov NMVTIS consumer page, ontario.ca UVIP ($20), icbc.com vehicle history ($20 + GST / $100.95 + GST), nicb.org/vincheck, vpic.nhtsa.dot.gov decoder. |
| Insurance | fsrao.ca average premium + rate approvals + autorateapprovals.fsrao.ca (ON), icbc.com/insurance (BC), airbfordrivers.ca (AB), sgi.sk.ca (SK), mpi.mb.ca (MB), saaq.gouv.qc.ca + lautorite.qc.ca (QC), gov.nl.ca/gs/insurance, ibc.ca/insurance-basics/auto, content.naic.org/state-insurance-departments (US). |
| Rentals | expedia.ca/Cars, expedia.com/Cars, kayak.com/cars and `/cars/{location}/{pickup}/{dropoff}` deep links, costcotravel.ca/Rental-Cars, caa.ca member travel, caasco.com/travel/car-rentals, atlantic.caa.ca/travel/car-rentals, aaa.com/travel. |
| Roadside | caa.ca/contact-us (1-800-222-4357), caasco.com roadside, atlantic.caa.ca/automotive/roadside (+1 800-222-4357), caaquebec.com roadside, aaa.com/roadside + ace.aaa.com/cluballiance (1-800-AAA-HELP = 1-800-222-4357). |
| Forums | Reddit communities (r/MechanicAdvice, r/AskMechanics, r/Cartalk, r/cars, r/whatcarshouldIbuy, plus 34 make subreddits), toyotanation.com, bimmerfest.com, jeepforum.com, vwvortex.com. |

## Notes

- `owner_history_links`: `vin` optional; validated as 17 chars A-Z (no I/O/Q) and 0-9. No VIN-specific URL patterns are used — enter the VIN on the provider site.
- `owner_insurance`: `region` required (code/name or `canada`/`us`); optional `make`/`model`/`year` add a vehicle factor. No quotes.
- `owner_rentals`: dates `YYYY-MM-DD`; dropoff must not precede pickup; KAYAK link is pre-filled only when location and both dates are supplied.
- `owner_roadside`: region optional; unknown region returns `invalid_region`.
- `owner_forums`: unknown makes still get a Reddit search link and a note; no forum scraping.

## Tests

Offline only (no network; handlers return `ToolError` rather than raising):

```
cd /srv/eva-agent && uv run --no-project --with pytest --with pydantic --python /usr/pkg/bin/python3.14 python -m pytest /srv/eva-market/plugins/car-owner-desk/tests -q
```
