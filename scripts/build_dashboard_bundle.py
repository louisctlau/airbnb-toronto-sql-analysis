#!/usr/bin/env python3
"""Build dashboard/data/market_summary.db — a small, self-contained SQLite
bundle for deploying the Streamlit dashboard on Streamlit Community Cloud.

The full project databases (incl. the 1.2GB August db with 8.1M calendar
rows) are gitignored and far too big to ship. This script extracts only what
the dashboard needs:

  * listings_slim — one row per listing for every monthly snapshot found
    in data/, with a `month` discriminator ('2026-06', '2026-07', …).
  * Precomputed August-only aggregates (calendar_*, review_volume,
    velocity_top) so the dashboard never touches the raw calendar/reviews
    tables at page load.
  * monthly_kpis — one row per snapshot of full-precision headline metrics.
  * bundle_meta — schema_version stamp the app validates on load
    (v2: calendar-unavailability naming; the app still reads v1 bundles).

Snapshots are discovered from data/airbnb_toronto_YYYY_MM.db filenames
(the legacy airbnb_toronto.db is June 2026), so a refresh that builds a
new month's db registers it in the bundle with no edit here. The bundle
is built to a temp file and atomically renamed over the old one, so a
failed build never destroys the working bundle.

Run from the project root:  python3 scripts/build_dashboard_bundle.py
"""
import os
import re
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
OUT = ROOT / "dashboard" / "data" / "market_summary.db"


def discover_snapshots() -> list[tuple[str, str]]:
    """[(month_code, db_filename)] for every snapshot db in data/, sorted."""
    found = {}
    if (DATA / "airbnb_toronto.db").exists():
        found["2026-06"] = "airbnb_toronto.db"
    for db in sorted(DATA.glob("airbnb_toronto_*.db")):
        m = re.fullmatch(r"airbnb_toronto_(\d{4})_(\d{2})\.db", db.name)
        if m:
            found[f"{m.group(1)}-{m.group(2)}"] = db.name
    return sorted(found.items())


SNAPSHOTS = discover_snapshots()

# Only columns the dashboard actually queries. (property_type, beds,
# accommodates, bathrooms, host_listings_count, minimum_nights,
# estimated_*_l365d, first/last_review were carried unused and dropped
# in schema v2; August aggregates read them from the source db directly.)
LISTING_COLS = [
    "id", "name", "neighbourhood_cleansed", "room_type",
    "price", "bedrooms",
    "review_scores_rating", "number_of_reviews", "reviews_per_month",
    "host_id", "host_is_superhost",
    "calculated_host_listings_count",
    "availability_30", "availability_60", "availability_90", "availability_365",
]

BUNDLE_SCHEMA_VERSION = 2

MEDIAN_SQL = """
SELECT AVG(price) FROM (
  SELECT price,
         ROW_NUMBER() OVER (ORDER BY price) AS rn,
         COUNT(*) OVER () AS cnt
  FROM listings
  WHERE price > 0 AND room_type = '{rt}'
) WHERE rn IN ((cnt + 1) / 2, (cnt + 2) / 2)
"""

KPI_SQL = """
SELECT
  (SELECT COUNT(*) FROM listings) AS listings,
  ({ent}) AS entire_med,
  ({priv}) AS private_med,
  (SELECT 100.0 * SUM(CASE WHEN price IS NULL OR price <= 0 THEN 1 ELSE 0 END)
           / COUNT(*) FROM listings) AS no_quote_pct,
  (SELECT 100.0 * SUM(CASE WHEN host_is_superhost = 1 THEN 1 ELSE 0 END)
           / COUNT(*) FROM listings WHERE price > 0) AS superhost_share,
  (SELECT 100.0 * SUM(CASE WHEN number_of_reviews = 0 OR number_of_reviews IS NULL
                      THEN 1 ELSE 0 END) / COUNT(*) FROM listings) AS never_reviewed_pct
""".format(ent=MEDIAN_SQL.format(rt="Entire home/apt"),
           priv=MEDIAN_SQL.format(rt="Private room"))


def main() -> int:
    if not SNAPSHOTS:
        print(f"ERROR: no snapshot dbs found in {DATA}", file=sys.stderr)
        return 1
    if "2026-08" not in dict(SNAPSHOTS):
        print("ERROR: August 2026 snapshot missing (calendar/reviews "
              "aggregates are built from it)", file=sys.stderr)
        return 1
    print("snapshots: " + ", ".join(code for code, _ in SNAPSHOTS))
    # Build beside the live bundle and rename over it only on success, so a
    # failed build leaves the working bundle untouched.
    tmp = OUT.with_name(OUT.name + ".tmp")
    tmp.unlink(missing_ok=True)
    out = sqlite3.connect(tmp)
    cur = out.cursor()

    # --- listings_slim -------------------------------------------------------
    cols_def = "month TEXT, " + ", ".join(LISTING_COLS)
    cur.execute(f"CREATE TABLE listings_slim ({cols_def})")
    total = 0
    for code, fname in SNAPSHOTS:
        src = DATA / fname
        if not src.exists():
            print(f"ERROR: missing source db {src}", file=sys.stderr)
            out.close()
            tmp.unlink(missing_ok=True)
            return 1
        # schema check on a separate connection (avoids locking `src` for DETACH)
        chk = sqlite3.connect(f"file:{src}?mode=ro", uri=True)
        have = [r[1] for r in chk.execute("PRAGMA table_info(listings)")]
        n_rows = (chk.execute("SELECT COUNT(*) FROM listings").fetchone()[0]
                  if have else 0)
        chk.close()
        missing = [c for c in LISTING_COLS if c not in have]
        if missing or n_rows == 0:
            print(f"ERROR: {fname} listings table missing columns: {missing} "
                  f"(rows={n_rows}) — refusing to build a bundle from a "
                  f"partial snapshot; existing bundle left untouched",
                  file=sys.stderr)
            out.close()
            tmp.unlink(missing_ok=True)
            return 1
        cur.execute("ATTACH DATABASE ? AS src", (str(src),))
        cols = ", ".join(LISTING_COLS)
        before = out.total_changes
        cur.execute(
            f"INSERT INTO listings_slim (month, {cols}) "
            f"SELECT '{code}', {cols} FROM src.listings"
        )
        out.commit()
        n = out.total_changes - before
        total += n
        print(f"  {code}: {n:,} listings rows")
        cur.execute("DETACH DATABASE src")
    out.commit()

    cur.execute("CREATE INDEX idx_slim_month_nb ON listings_slim (month, neighbourhood_cleansed)")
    cur.execute("CREATE INDEX idx_slim_month_rt ON listings_slim (month, room_type)")
    cur.execute("CREATE INDEX idx_slim_month_host ON listings_slim (month, host_id)")
    # Per-month views: let dashboard queries address a plain table name in
    # both modes (bundle view vs. local per-month `listings` table).
    for code, _ in SNAPSHOTS:
        v = "listings_" + code.replace("-", "_")
        cur.execute(f"CREATE VIEW {v} AS SELECT * FROM listings_slim WHERE month = '{code}'")
    print(f"listings_slim: {total:,} rows total")

    # --- monthly_kpis (full precision; rounding happens at display) ----------
    cur.execute("""
    CREATE TABLE monthly_kpis (
      month TEXT PRIMARY KEY, listings INT,
      entire_med REAL, private_med REAL,
      no_quote_pct REAL, superhost_share REAL, never_reviewed_pct REAL)
    """)
    aug_src = None
    for code, fname in SNAPSHOTS:
        src = DATA / fname
        c = sqlite3.connect(f"file:{src}?mode=ro", uri=True)
        row = c.execute(KPI_SQL).fetchone()
        c.close()
        cur.execute(
            "INSERT INTO monthly_kpis VALUES (?,?,?,?,?,?,?)",
            (code, int(row[0]), float(row[1]), float(row[2]),
             float(row[3]), float(row[4]), float(row[5])))
        print(f"  {code}: listings={row[0]}, entire_med={row[1]:.2f}, "
              f"private_med={row[2]:.2f}, no_quote={row[3]:.1f}%")
        if code == "2026-08":
            aug_src = str(src)

    # --- August-only precomputed aggregates ----------------------------------
    aug = sqlite3.connect(f"file:{aug_src}?mode=ro", uri=True)

    cur.execute("""
    CREATE TABLE calendar_monthly (cal_month TEXT, pct_available REAL)
    """)
    cur.executemany(
        "INSERT INTO calendar_monthly VALUES (?,?)",
        aug.execute("""
        SELECT strftime('%Y-%m', date) AS cal_month,
               ROUND(SUM(available) * 100.0 / COUNT(*), 1) AS pct_available
        FROM calendar GROUP BY cal_month ORDER BY cal_month"""))

    cur.execute("""
    CREATE TABLE calendar_unavailability_neighbourhood (
      nb TEXT, listings INT, unavail_pct REAL, est_occ_pct REAL)
    """)
    cur.executemany(
        "INSERT INTO calendar_unavailability_neighbourhood VALUES (?,?,?,?)",
        aug.execute("""
        WITH occ AS (
          SELECT l.id, l.neighbourhood_cleansed AS nb, l.estimated_occupancy_l365d,
                 SUM(1 - c.available) * 100.0 / COUNT(*) AS unavail
          FROM calendar c JOIN listings l ON l.id = c.listing_id
          GROUP BY l.id)
        SELECT nb, COUNT(*) AS listings,
               ROUND(AVG(unavail), 1) AS unavail_pct,
               ROUND(AVG(estimated_occupancy_l365d) * 100.0 / 365, 1) AS est_occ_pct
        FROM occ GROUP BY nb HAVING listings >= 20
        ORDER BY unavail_pct DESC LIMIT 10"""))

    # City-wide calendar unavailability: share of all calendar days
    # unavailable — an upper bound on occupancy, not booked occupancy.
    # (The min-nights bands the v1 bundle carried here were never read
    # by the app and are dropped in schema v2.)
    unavail = aug.execute(
        "SELECT SUM(1 - available) * 100.0 / COUNT(*) FROM calendar").fetchone()[0]
    cur.execute("""
    CREATE TABLE calendar_summary (city_unavail_pct REAL)
    """)
    cur.execute("INSERT INTO calendar_summary VALUES (?)",
                (round(unavail, 1),))
    print(f"  calendar: city unavailability (upper bound) = {unavail:.1f}%")

    cur.execute("""
    CREATE TABLE review_volume (review_month TEXT, reviews INT)
    """)
    cur.executemany(
        "INSERT INTO review_volume VALUES (?,?)",
        aug.execute("""
        SELECT strftime('%Y-%m', date) AS review_month, COUNT(*) AS reviews
        FROM reviews GROUP BY review_month ORDER BY review_month"""))

    cur.execute("""
    CREATE TABLE velocity_top AS
    SELECT name, neighbourhood_cleansed AS nb, room_type,
           ROUND(price, 2) AS price,
           ROUND(reviews_per_month, 2) AS reviews_pm,
           number_of_reviews AS reviews
    FROM listings_slim
    WHERE month = '2026-08'
      AND number_of_reviews >= 20 AND reviews_per_month IS NOT NULL
    ORDER BY reviews_per_month DESC LIMIT 15
    """)
    aug.close()

    cur.execute("CREATE TABLE bundle_meta (key TEXT PRIMARY KEY, value TEXT)")
    cur.executemany("INSERT INTO bundle_meta VALUES (?,?)", [
        ("schema_version", str(BUNDLE_SCHEMA_VERSION)),
        ("snapshots", ",".join(code for code, _ in SNAPSHOTS)),
    ])

    out.commit()
    out.execute("VACUUM")
    out.close()
    os.replace(tmp, OUT)  # atomic: readers never see a half-built bundle

    size_mb = OUT.stat().st_size / 1e6
    print(f"\nBundle written: {OUT}  ({size_mb:.1f} MB)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
