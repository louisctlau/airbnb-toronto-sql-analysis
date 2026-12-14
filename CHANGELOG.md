# Changelog

## 2026-12-14

- Refresh release detection: Inside Airbnb's S3 host returns 403
  (`AccessDenied` XML, no ListBucket permission) for missing keys,
  not 404 — verified live (2026-12-01 release returns 200, absent
  dates return that 403). `url_status()` now counts that specific
  S3 response (and `NoSuchKey`) as "missing", while other 403s
  (WAF/bot gate) stay errors. Without this, the first no-release
  month after the December drop would have failed the check loudly
  every month until the next quarterly release. A known-release
  control probe guards the all-missing case so a bucket-wide access
  failure still surfaces as a failed check instead of "nothing new",
  and no-new-release status stamps now preserve `latest_release`
  (the control) instead of blanking it.

## 2026-12-12 (Tier 3)

- Denominator labels made explicit everywhere: Superhost share is of
  priced listings (41.3% in September — the number is unchanged, the
  base is now named), no-quote/never-reviewed are of all listings,
  neighbourhood/host shares are of priced supply, registry shares are
  of registrations, and the August city unavailability (share of all
  calendar days) is distinguished from the per-listing neighbourhood
  averages. No September headline number moved (22,050 listings;
  entire-home median $230; private-room median $81; overall median
  $161; premium 2.84×).
- Completeness: the neighbourhood comparator and value finder now
  offer all 140 neighbourhoods (was top 60); every top-N chart/table
  states "top N of M" and the big ones carry an all-neighbourhoods
  expander; each tab header dates its snapshot (exact release date
  for the latest, month for older snapshots).
- Fragility: bundle schema validation on load (v2 stamp; legacy v1
  bundle still accepted) with a clear error page instead of wrong
  numbers, empty-frame guards instead of IndexError, and a 1-hour
  cache TTL on all data loaders.
- Dead weight: June-only `scripts/make_charts.py` deleted (the
  parameterized month variant is the one the refresh runs); bundle
  builder drops nine unused listings columns and the unread
  min-nights bands (27 MB → 21 MB on the next rebuild) and renames
  `true_occ_*` to calendar-unavailability naming (schema v2; app
  reads either). Requirements pinned with upper bounds.
- Refresh pipeline year-rollover: canonical header reference, setup-SQL
  template, previous-metrics lookup and README structure insertions
  are all derived from the latest existing snapshot instead of
  hardcoded 2026-09 anchors — synthetic January/February 2027 runs
  verified. Occupancy wording swept in app, READMEs, chart script,
  calendar SQL and the findings template: calendar unavailability is
  an upper bound on occupancy, never "true" or "booked" occupancy
  (AirDNA's external booked figure stays labelled as AirDNA's).

## 2026-12-12 (Tier 2)

- Release detection now probes every day of the month (mid-month days
  first) instead of only days 12–18, so a quarterly drop dated outside
  that window can't be missed. Only a clean 404 counts as "no
  release": 403/network/5xx probe failures exit non-zero with a clear
  log instead of silent success. Every successful check stamps
  `dashboard/data/refresh_status.json` (Toronto date) and pushes it,
  keeping the sidebar's last-checked line honest.
- Sidebar dating is data-driven: latest snapshot + quarterly cadence +
  last successful refresh check. The "next data update: 20th" promise
  and the September-gated note are gone; nothing goes stale on its own.
- Trend charts (Trends page, Overview headline, host
  professionalization) plot against real snapshot dates with every
  snapshot labelled, retitled snapshot-over-snapshot — a quarterly
  Sep→Dec gap now spans three months of axis.
- "Registered vs listed" is frozen and labelled as a fixed November
  2026 comparison (23 Nov 2026 registry vs September 2026 listings,
  pinned — newer snapshots can't rewrite it). Registry CSV is
  schema-validated and tracked in the push lists.
- August 2026 calendar/reviews content is labelled an August 2026
  deep-dive (fixed snapshot) wherever it appears.
- Interpretive captions that new data could flip (host price ranking,
  review volume, top-words overlap) are now computed from the
  displayed data. September 2026 headline numbers unchanged (22,050
  listings; entire-home median $230; private-room median $81; overall
  median $161). Occupancy framing unchanged: calendar unavailability
  is an upper bound on occupancy.

## 2026-12-12

- Refresh pipeline hardened ahead of the December quarterly drop. The
  local git commit no longer dies on the gitignored
  `docs/metrics-<month>.json` (local-only; read only for report diffs —
  dropped from the commit and push lists, ignored paths filtered
  defensively). A state file (`logs/refresh-<month>.state.json`) now
  distinguishes complete months (skip) from partial/failed runs
  (retried on the next invocation, failures exit non-zero) — previously
  any partial artifact made every later run exit 0 silently, so a
  failed December refresh would never have retried.
- The refresh now rebuilds the dashboard bundle
  (`dashboard/data/market_summary.db`, written atomically) and pushes it
  with `dashboard/app.py`; both the bundle builder and the app discover
  snapshot months instead of using hardcoded lists, so the live
  dashboard shows a new snapshot with no manual multi-file edit.
  September 2026 headline numbers unchanged (22,050 listings;
  entire-home median $230; private-room median $81; overall median
  $161). Occupancy framing unchanged: calendar unavailability is an
  upper bound on occupancy.

## 2026-11-23

- New "Registered vs listed" dashboard page (sidebar): the City of Toronto
  STR registry (8,576 active registrations, pulled 23 Nov 2026) against the
  September Airbnb snapshot (22,050 listings) — at most 38.9% of listings
  could be registered (an upper bound, not a compliance rate). Ward chart,
  property mix, top addresses, and an AirDNA cross-check (15,118 active
  listings, 72% booked occupancy). Registry CSV committed at
  `dashboard/data/str_registrations.csv`; full write-up in
  `docs/str-registry-comparison-2026-11.md`.
- Sidebar note corrected: Inside Airbnb now publishes **quarterly**
  ("generally quarterly data for the last 12 months"), so the next Toronto
  release is likely mid-December — no October or November release was ever
  coming.

## 2026-11-20

- Sidebar note (20 Nov 2026): the scheduled monthly refresh found no new Inside Airbnb Toronto release — the latest is still 16 Sep 2026, already in the dashboard (September snapshot); October appears to have no Toronto release at all, so the dashboard is unchanged. The note is gated on the September snapshot and disappears automatically when the next release is processed.

## 2026-11-04

- Sidebar now shows the next scheduled data update (the 20th of each month, rolling forward automatically).

## 2026-10-30

Trends view extension (the "Trends (all months)" page itself predates this
change; these are new sections on it):

- **Overall median price:** all-room-type median nightly price, June–September
  2026 ($184.96 → $177.00 → $175.26 → $161.00), alongside the existing
  entire-home and private-room median series.
- **Room-type mix:** share of listings by room type over time — entire-home
  share eased from 68.6% to 67.9% while private rooms rose from 31.1% to
  31.7%; hotel and shared rooms stay under 1% combined.
- **Neighbourhood median trajectories:** all-room-type median price over time
  for the eight neighbourhoods with the most listings in the latest snapshot,
  with a neighbourhood × month table of the same values.
- **Future-proof month order:** the Trends page now derives its month list
  from the snapshot set instead of a hardcoded list, so the next monthly
  snapshot appears automatically once the refresh adds it.

## 2026-10-22

Dashboard content and functionality update (all figures recomputed live in
SQL from the committed bundle; September 2026 headline metrics unchanged):

- **Overview — "What changed" panel:** September 2026 vs August 2026
  deltas — listings added/removed (listing-ID membership), net listings,
  overall median price change, Superhost share delta, and the top-3
  neighbourhood median-price movers (with listing counts for both months).
- **Pricing — estimated upper-bound revenue:** per-listing estimated
  monthly revenue (nightly price × unavailable nights in the next 30 days;
  unavailable days mix bookings with host blocks, so this is an estimated
  upper bound, not actual earnings). Citywide medians for entire homes and
  private rooms, plus a top-15 neighbourhood table, with no-price listings
  excluded and counted in a footnote.
- **Hosts — professionalization trend:** share of listings run by
  multi-listing hosts (≥2 and ≥5 listings), single-listing-host share and
  entire-home share, trended across all four snapshots (Jun–Sep 2026).
- **Occupancy — forward availability panel:** median share of days still
  bookable over the next 30/60/90 days, citywide and by neighbourhood,
  from each listing's availability-window fields (the day-by-day calendar
  exists only for the August snapshot). Occupancy elsewhere in the app
  remains framed as calendar unavailability — an upper bound on occupancy.
- **Neighbourhoods — comparator:** pick 2–4 neighbourhoods for a
  side-by-side table (listings, entire-home and private-room medians,
  Superhost share, occupancy upper bound, reviews per listing per month)
  plus a grouped median-price chart by room type.
- **View SQL everywhere:** every chart and table section now carries a
  collapsed "View SQL" expander showing the exact query the app runs for
  it; pandas-aggregated visuals say so, and the one precomputed section
  (review word counts) states plainly that no query runs at page load.
- **Trends view:** the tab bar no longer renders in "Trends (all months)"
  view. Trends is a standalone page; previously the seven tabs were drawn
  above it but left empty (the script stops after the trend charts), so
  they looked broken. The tab bar now appears only in single-month views.

## 2026-09-30

- Keep-alive GitHub Actions workflow removed; keep-alive moved to
  scheduled real-browser visits instead.

## 2026-09-28

- Overview legend now uses human-readable room-type labels.
- Keep-alive workflow added (later removed, see 2026-09-30).

## 2026-09-25

- Occupancy framing corrected throughout: calendar unavailability is an
  upper bound on occupancy, never "true" or "booked" occupancy.

## 2026-09-23 — first deployment

- End-to-end SQL analysis of Toronto Airbnb listings, published with the
  Streamlit dashboard: monthly snapshots June–September 2026, seven tabs
  (Overview, Neighbourhoods, Hosts, Pricing, Occupancy, Reviews, Value
  finder), a month-over-month Trends page, and a self-contained data bundle
  so the deployed app needs no external database.
- Monthly refresh automation set up (20th of each month) to add each new
  snapshot and rewrite the findings prose.
