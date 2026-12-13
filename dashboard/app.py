"""Toronto Airbnb — SQL portfolio dashboard.

Run locally from this directory:  streamlit run app.py
Requires the project SQLite databases in ../data/.

Deploying? The app is self-contained when dashboard/data/market_summary.db
exists (built by scripts/build_dashboard_bundle.py): in that "bundle mode"
every tab works identically off the small committed bundle, no full
databases or secrets needed. See dashboard/README.md.
"""
import json
import re
import sqlite3
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd
import plotly.express as px
import plotly.graph_objects as go
import streamlit as st

# ----------------------------------------------------------------------------
# Config
# ----------------------------------------------------------------------------
BASE = Path(__file__).resolve().parent
BUNDLE_DB = BASE / "data" / "market_summary.db"
BUNDLE = BUNDLE_DB.exists()

MONTH_NAMES = ["January", "February", "March", "April", "May", "June",
               "July", "August", "September", "October", "November",
               "December"]


def _label(code: str) -> str:
    """'2026-09' -> 'September 2026'."""
    y, m = code.split("-")
    return f"{MONTH_NAMES[int(m) - 1]} {y}"


def _discover_months() -> tuple[dict, dict]:
    """(MONTHS label->db path, MONTH_CODES label->'YYYY-MM'), chronological.

    Months are discovered, not hardcoded, so a refresh that rebuilds the
    bundle (or drops a new per-month db in ../data) registers the new
    snapshot with no app edit. Bundle mode reads the month codes from
    monthly_kpis; local mode parses ../data/airbnb_toronto_YYYY_MM.db
    filenames (the legacy airbnb_toronto.db is the June 2026 snapshot).
    """
    if BUNDLE:
        conn = sqlite3.connect(f"file:{BUNDLE_DB}?mode=ro", uri=True)
        try:
            codes = [r[0] for r in conn.execute(
                "SELECT month FROM monthly_kpis ORDER BY month")]
        finally:
            conn.close()
        months = {_label(c): str(BUNDLE_DB) for c in codes}
        return months, {_label(c): c for c in codes}
    data_dir = BASE.parent / "data"
    found = {}
    legacy = data_dir / "airbnb_toronto.db"
    if legacy.exists():
        found["2026-06"] = legacy
    for db in sorted(data_dir.glob("airbnb_toronto_*.db")):
        m = re.fullmatch(r"airbnb_toronto_(\d{4})_(\d{2})\.db", db.name)
        if m:
            found[f"{m.group(1)}-{m.group(2)}"] = db
    codes = sorted(found)
    return ({_label(c): str(found[c]) for c in codes},
            {_label(c): c for c in codes})


# Bundle schema: v2 (current builder) renames the calendar-unavailability
# columns/tables to unavailability language and stamps bundle_meta.
# The deployed v1 bundle (no bundle_meta, legacy true_occ_* names) is
# still accepted — queries below pick whichever names are present — so
# app and bundle can deploy in either order. Anything else is a clear
# error page instead of wrong numbers or a KeyError traceback.
BUNDLE_SCHEMA_VERSION = 2
BUNDLE_REQUIRED_TABLES = {
    "listings_slim", "monthly_kpis", "calendar_monthly",
    "calendar_summary", "review_volume", "velocity_top",
}
BUNDLE_REQUIRED_COLUMNS = {
    "monthly_kpis": {"month", "listings", "entire_med", "private_med",
                     "no_quote_pct", "superhost_share", "never_reviewed_pct"},
    "listings_slim": {"month", "id", "name", "neighbourhood_cleansed",
                      "room_type", "price", "bedrooms",
                      "review_scores_rating", "number_of_reviews",
                      "reviews_per_month", "host_id", "host_is_superhost",
                      "calculated_host_listings_count", "availability_30",
                      "availability_60", "availability_90",
                      "availability_365"},
    "calendar_monthly": {"cal_month", "pct_available"},
    "review_volume": {"review_month", "reviews"},
    "velocity_top": {"name", "nb", "room_type", "price", "reviews_pm",
                     "reviews"},
}


def _bundle_schema() -> tuple[dict, list]:
    """({table: {columns}}, [problems]) for the bundle db; {} if local."""
    if not BUNDLE:
        return {}, []
    try:
        conn = sqlite3.connect(f"file:{BUNDLE_DB}?mode=ro", uri=True)
        try:
            tables = {r[0] for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type IN ('table','view')")}
            schema = {t: {r[1] for r in conn.execute(f"PRAGMA table_info({t})")}
                      for t in tables}
            problems = []
            if "bundle_meta" in tables:
                row = conn.execute(
                    "SELECT value FROM bundle_meta WHERE key = 'schema_version'"
                ).fetchone()
                version = row[0] if row else None
                if version != str(BUNDLE_SCHEMA_VERSION):
                    problems.append(
                        f"bundle schema_version is {version!r}, this app "
                        f"expects {BUNDLE_SCHEMA_VERSION} — rebuild the "
                        "bundle with scripts/build_dashboard_bundle.py")
            for t in sorted(BUNDLE_REQUIRED_TABLES - tables):
                problems.append(f"bundle is missing table {t}")
            # Calendar-unavailability aggregate: v2 name or legacy v1 name.
            if not ({"calendar_unavailability_neighbourhood",
                     "calendar_occupancy_neighbourhood"} & tables):
                problems.append(
                    "bundle is missing table "
                    "calendar_unavailability_neighbourhood")
            for t, cols in BUNDLE_REQUIRED_COLUMNS.items():
                if t in schema:
                    for c in sorted(cols - schema[t]):
                        problems.append(f"bundle table {t} is missing column {c}")
            if "calendar_summary" in schema and not (
                    {"city_unavail_pct", "city_true_occ_pct"}
                    & schema["calendar_summary"]):
                problems.append(
                    "bundle table calendar_summary is missing column "
                    "city_unavail_pct")
            if "monthly_kpis" in tables:
                n = conn.execute(
                    "SELECT COUNT(*) FROM monthly_kpis").fetchone()[0]
                if not n:
                    problems.append("bundle monthly_kpis is empty (no snapshots)")
            return schema, problems
        finally:
            conn.close()
    except Exception as e:  # unreadable/corrupt bundle file
        return {}, [f"bundle database can't be read ({e})"]


BUNDLE_SCHEMA, BUNDLE_PROBLEMS = _bundle_schema()


def _bundle_col(table: str, *names: str) -> str:
    """First of `names` present in bundle `table` (v2 name, else legacy)."""
    cols = BUNDLE_SCHEMA.get(table, set())
    for n in names:
        if n in cols:
            return n
    return names[0]


MONTHS, MONTH_CODES = ({}, {}) if BUNDLE_PROBLEMS else _discover_months()


def toronto_today() -> date:
    """Today in Toronto — never the Streamlit Cloud server's UTC date."""
    return datetime.now(ZoneInfo("America/Toronto")).date()


def snapshot_date(label: str) -> date:
    """Snapshot month as a real date ('September 2026' -> 2026-09-01).

    Trend charts plot against this, not equally-spaced categories, so a
    quarterly Sep->Dec jump spans three months of axis instead of
    drawing with the same slope as Aug->Sep.
    """
    y, m = MONTH_CODES[label].split("-")
    return date(int(y), int(m), 1)


def with_snapshot_dates(df: pd.DataFrame,
                        month_col: str = "month") -> pd.DataFrame:
    df = df.copy()
    df["snapshot_date"] = pd.to_datetime(
        df[month_col].map(lambda label: snapshot_date(label).isoformat()))
    return df.sort_values("snapshot_date")


def trend_axis(fig, labels):
    """Real-date x-axis with every snapshot labelled (completeness)."""
    fig.update_xaxes(
        title_text="Snapshot date",
        tickvals=[snapshot_date(label).isoformat() for label in labels],
        ticktext=list(labels),
        tickangle=-30 if len(labels) > 5 else 0,
    )
    return fig


def refresh_status() -> dict:
    """Last successful refresh check, stamped by scripts/refresh_month.py.

    Returns {} when unavailable — the sidebar then simply omits the
    last-checked line instead of guessing a date.
    """
    try:
        return json.loads(
            (BASE / "data" / "refresh_status.json").read_text(
                encoding="utf-8"))
    except Exception:
        return {}

def snapshot_caption(view: str) -> str:
    """Per-snapshot dating for page headers.

    The exact release date is known only for the latest snapshot (the
    refresh status stamp); older snapshots are dated by month rather
    than guessing a scrape day the bundle doesn't record.
    """
    release = refresh_status().get("latest_release") or ""
    if release[:7] == MONTH_CODES.get(view):
        return (f"Snapshot: {view} (Inside Airbnb release "
                f"{date.fromisoformat(release).strftime('%d %b %Y')}).")
    return f"Snapshot: {view} (Inside Airbnb monthly snapshot)."


st.set_page_config(
    page_title="Toronto Airbnb — SQL Analysis Dashboard",
    page_icon="🏙️",
    layout="wide",
)


def src_for(view: str) -> str:
    """SQL FROM-source for the listings table of one month's view.

    Bundle mode reads a per-month view (listings_2026_06, …) over the shared
    listings_slim table; local mode uses that month's own `listings` table.
    Every query keeps `FROM listings ...` semantics verbatim in both modes.
    """
    if BUNDLE:
        return "listings_" + MONTH_CODES[view].replace("-", "_")
    return "listings"


def median_sql(src: str, rt: str) -> str:
    return f"""
SELECT AVG(price) FROM (
  SELECT price,
         ROW_NUMBER() OVER (ORDER BY price) AS rn,
         COUNT(*) OVER () AS cnt
  FROM {src}
  WHERE price > 0 AND room_type = '{rt}'
) WHERE rn IN ((cnt + 1) / 2, (cnt + 2) / 2)
"""


def kpi_sql(src: str) -> str:
    return f"""
SELECT
  (SELECT COUNT(*) FROM {src}) AS listings,
  ({median_sql(src, 'Entire home/apt')}) AS entire_med,
  ({median_sql(src, 'Private room')}) AS private_med,
  (SELECT 100.0 * SUM(CASE WHEN price IS NULL OR price <= 0 THEN 1 ELSE 0 END)
           / COUNT(*) FROM {src}) AS no_quote_pct,
  (SELECT 100.0 * SUM(CASE WHEN host_is_superhost = 1 THEN 1 ELSE 0 END)
           / COUNT(*) FROM {src} WHERE price > 0) AS superhost_share,
  (SELECT 100.0 * SUM(CASE WHEN number_of_reviews = 0 OR number_of_reviews IS NULL
                      THEN 1 ELSE 0 END) / COUNT(*) FROM {src}) AS never_reviewed_pct
"""


# ----------------------------------------------------------------------------
# Data layer (all cached; heavy calendar queries aggregate in SQL)
# ----------------------------------------------------------------------------
def connect(db: str) -> sqlite3.Connection:
    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


@st.cache_data(ttl=3600)
def query(db: str, sql: str, params: tuple = ()) -> pd.DataFrame:
    conn = connect(db)
    try:
        return pd.read_sql_query(sql, conn, params=params)
    finally:
        conn.close()


def _first_row(df: pd.DataFrame, what: str):
    """First row of a one-row result, or a clear error instead of IndexError."""
    if df.empty:
        raise ValueError(f"No data for {what} — the snapshot is empty or "
                         "the bundle is incomplete.")
    return df.iloc[0]


def kpi_query(view: str):
    """(sql, params) producing one month's KPI row (bundle table or live SQL)."""
    if BUNDLE:
        return ("SELECT * FROM monthly_kpis WHERE month = ?",
                (MONTH_CODES[view],))
    return kpi_sql(src_for(view)), ()


@st.cache_data(ttl=3600)
def kpis(view: str) -> dict:
    db = MONTHS[view]
    sql, params = kpi_query(view)
    row = _first_row(query(db, sql, params), f"{view} KPIs")
    return {
        "listings": int(row["listings"]),
        "entire_med": round(float(row["entire_med"]), 2),
        "private_med": round(float(row["private_med"]), 2),
        "no_quote_pct": round(float(row["no_quote_pct"]), 1),
        "superhost_share": round(float(row["superhost_share"]), 1),
        "never_reviewed_pct": round(float(row["never_reviewed_pct"]), 1),
    }


@st.cache_data(ttl=3600)
def all_kpis() -> pd.DataFrame:
    rows = []
    for label in MONTHS:
        k = kpis(label)
        k["month"] = label
        rows.append(k)
    df = pd.DataFrame(rows)
    df["premium"] = (df["entire_med"] / df["private_med"]).round(2)
    return df


def neighbourhoods_sql(view: str) -> str:
    src = src_for(view)
    return f"""
    WITH med AS (
      SELECT nb, AVG(price) AS median_price FROM (
        SELECT neighbourhood_cleansed AS nb, price,
               ROW_NUMBER() OVER (PARTITION BY neighbourhood_cleansed ORDER BY price) AS rn,
               COUNT(*) OVER (PARTITION BY neighbourhood_cleansed) AS cnt
        FROM {src} WHERE price > 0)
      WHERE rn IN ((cnt + 1) / 2, (cnt + 2) / 2)
      GROUP BY nb)
    SELECT l.neighbourhood_cleansed AS nb,
           COUNT(*) AS listings,
           ROUND(AVG(l.price), 2) AS avg_price,
           ROUND(m.median_price, 2) AS median_price,
           ROUND(100.0 * COUNT(*) / SUM(COUNT(*)) OVER (), 1) AS pct_supply
    FROM {src} l JOIN med m ON m.nb = l.neighbourhood_cleansed
    WHERE l.price > 0
    GROUP BY l.neighbourhood_cleansed
    ORDER BY listings DESC
    """


@st.cache_data(ttl=3600)
def neighbourhoods(view: str) -> pd.DataFrame:
    return query(MONTHS[view], neighbourhoods_sql(view))


def superhost_stats_sql(view: str) -> str:
    src = src_for(view)
    return f"""
    SELECT CASE WHEN host_is_superhost = 1 THEN 'Superhost'
                WHEN host_is_superhost = 0 THEN 'Regular host'
                ELSE 'Unknown' END AS host_type,
           COUNT(*) AS listings,
           ROUND(AVG(price), 2) AS avg_price,
           ROUND(AVG(review_scores_rating), 2) AS avg_rating,
           ROUND(AVG(reviews_per_month), 2) AS avg_reviews_pm
    FROM {src} WHERE price > 0 GROUP BY host_is_superhost
    """


@st.cache_data(ttl=3600)
def superhost_stats(view: str) -> pd.DataFrame:
    return query(MONTHS[view], superhost_stats_sql(view))


def host_concentration_sql(view: str) -> str:
    src = src_for(view)
    return f"""
    WITH hs AS (
      SELECT host_id, COUNT(*) AS n
      FROM {src} WHERE host_id IS NOT NULL AND price > 0 GROUP BY host_id)
    SELECT CASE WHEN h.n = 1 THEN '1 listing'
                WHEN h.n <= 5 THEN '2–5 listings'
                ELSE '6+ listings' END AS band,
           COUNT(DISTINCT h.host_id) AS hosts,
           COUNT(*) AS listings,
           ROUND(100.0 * COUNT(*) / SUM(COUNT(*)) OVER (), 1) AS pct_supply,
           ROUND(AVG(l.price), 2) AS avg_price
    FROM {src} l JOIN hs h ON h.host_id = l.host_id
    WHERE l.price > 0
    GROUP BY band ORDER BY MIN(h.n)
    """


@st.cache_data(ttl=3600)
def host_concentration(view: str) -> pd.DataFrame:
    return query(MONTHS[view], host_concentration_sql(view))


def room_medians_sql(view: str) -> str:
    src = src_for(view)
    return f"""
    SELECT room_type, AVG(price) AS median_price FROM (
      SELECT room_type, price,
             ROW_NUMBER() OVER (PARTITION BY room_type ORDER BY price) AS rn,
             COUNT(*) OVER (PARTITION BY room_type) AS cnt
      FROM {src} WHERE price > 0)
    WHERE rn IN ((cnt + 1) / 2, (cnt + 2) / 2)
    GROUP BY room_type ORDER BY median_price DESC
    """


@st.cache_data(ttl=3600)
def room_medians(view: str) -> pd.DataFrame:
    return query(MONTHS[view], room_medians_sql(view))


def bedroom_curve_sql(view: str) -> str:
    src = src_for(view)
    return f"""
    SELECT CAST(bedrooms AS INTEGER) AS bedrooms,
           COUNT(*) AS listings,
           ROUND(AVG(price), 2) AS avg_price,
           ROUND(AVG(price) - LAG(AVG(price)) OVER (ORDER BY CAST(bedrooms AS INTEGER)), 2)
             AS marginal
    FROM {src}
    WHERE room_type = 'Entire home/apt' AND price > 0 AND bedrooms BETWEEN 1 AND 5
    GROUP BY bedrooms ORDER BY bedrooms
    """


@st.cache_data(ttl=3600)
def bedroom_curve(view: str) -> pd.DataFrame:
    return query(MONTHS[view], bedroom_curve_sql(view))


def rating_bands_sql(view: str) -> str:
    src = src_for(view)
    return f"""
    SELECT CASE WHEN review_scores_rating IS NULL THEN 'No rating yet'
                WHEN review_scores_rating < 4.5 THEN 'Below 4.50'
                WHEN review_scores_rating < 4.8 THEN '4.50 – 4.79'
                ELSE '4.80 – 5.00' END AS band,
           COUNT(*) AS listings,
           ROUND(AVG(price), 2) AS avg_price
    FROM {src} WHERE price > 0
    GROUP BY band
    ORDER BY CASE band WHEN 'No rating yet' THEN 0 WHEN 'Below 4.50' THEN 1
                       WHEN '4.50 – 4.79' THEN 2 ELSE 3 END
    """


@st.cache_data(ttl=3600)
def rating_bands(view: str) -> pd.DataFrame:
    return query(MONTHS[view], rating_bands_sql(view))


def calendar_unavailability_by_nb_sql(view: str) -> str:
    if BUNDLE:
        # v2 bundle names, legacy v1 names accepted (see _bundle_schema)
        table = ("calendar_unavailability_neighbourhood"
                 if "calendar_unavailability_neighbourhood" in BUNDLE_SCHEMA
                 else "calendar_occupancy_neighbourhood")
        col = _bundle_col(table, "unavail_pct", "true_occ_pct")
        return f"""
        SELECT nb, listings,
               {col} AS unavail_pct, est_occ_pct
        FROM {table}
        """
    src = src_for(view)
    return f"""
    WITH occ AS (
      SELECT l.id, l.neighbourhood_cleansed AS nb, l.estimated_occupancy_l365d,
             SUM(1 - c.available) * 100.0 / COUNT(*) AS unavail
      FROM calendar c JOIN {src} l ON l.id = c.listing_id
      GROUP BY l.id)
    SELECT nb, COUNT(*) AS listings,
           ROUND(AVG(unavail), 1) AS unavail_pct,
           ROUND(AVG(estimated_occupancy_l365d) * 100.0 / 365, 1) AS est_occ_pct
    FROM occ GROUP BY nb HAVING listings >= 20
    ORDER BY unavail_pct DESC LIMIT 10
    """


@st.cache_data(ttl=3600)
def calendar_unavailability_by_nb(view: str) -> pd.DataFrame:
    return query(MONTHS[view], calendar_unavailability_by_nb_sql(view))


def availability_curve_sql(view: str) -> str:
    if BUNDLE:
        return """
        SELECT cal_month, pct_available FROM calendar_monthly
        """
    return """
    SELECT strftime('%Y-%m', date) AS cal_month,
           ROUND(SUM(available) * 100.0 / COUNT(*), 1) AS pct_available
    FROM calendar GROUP BY cal_month ORDER BY cal_month
    """


@st.cache_data(ttl=3600)
def availability_curve(view: str) -> pd.DataFrame:
    return query(MONTHS[view], availability_curve_sql(view))


def city_calendar_unavailability_sql(view: str) -> str:
    if BUNDLE:
        col = _bundle_col("calendar_summary", "city_unavail_pct",
                          "city_true_occ_pct")
        return f"SELECT {col} AS occ FROM calendar_summary"
    return """
    SELECT SUM(1 - available) * 100.0 / COUNT(*) AS occ FROM calendar
    """


@st.cache_data(ttl=3600)
def city_calendar_unavailability(view: str) -> float:
    df = query(MONTHS[view], city_calendar_unavailability_sql(view))
    return round(float(_first_row(df, "city calendar unavailability")["occ"]), 1)


def review_volume_sql(view: str) -> str:
    if BUNDLE:
        return """
        SELECT review_month, reviews FROM review_volume
        """
    return """
    SELECT strftime('%Y-%m', date) AS review_month, COUNT(*) AS reviews
    FROM reviews GROUP BY review_month ORDER BY review_month
    """


@st.cache_data(ttl=3600)
def review_volume(view: str) -> pd.DataFrame:
    return query(MONTHS[view], review_volume_sql(view))


def review_velocity_sql(view: str) -> str:
    if BUNDLE:
        return """
        SELECT name, nb, room_type, price, reviews_pm, reviews
        FROM velocity_top
        """
    src = src_for(view)
    return f"""
    SELECT name, neighbourhood_cleansed AS nb, room_type,
           ROUND(price, 2) AS price,
           ROUND(reviews_per_month, 2) AS reviews_pm,
           number_of_reviews AS reviews
    FROM {src}
    WHERE number_of_reviews >= 20 AND reviews_per_month IS NOT NULL
    ORDER BY reviews_per_month DESC LIMIT 15
    """


@st.cache_data(ttl=3600)
def review_velocity(view: str) -> pd.DataFrame:
    return query(MONTHS[view], review_velocity_sql(view))


@st.cache_data(ttl=3600)
def neighbourhood_list(view: str) -> list:
    src = src_for(view)
    df = query(MONTHS[view], f"""
    SELECT neighbourhood_cleansed AS nb, COUNT(*) AS n
    FROM {src} WHERE neighbourhood_cleansed IS NOT NULL
    GROUP BY nb ORDER BY n DESC
    """)
    return df["nb"].tolist()


# ----------------------------------------------------------------------------
# Added Oct 2026: what-changed panel, estimated upper-bound revenue,
# professionalization trend, forward availability, neighbourhood comparator.
# ----------------------------------------------------------------------------
MONTH_ORDER = list(MONTHS)  # discovered chronologically; see _discover_months
if BUNDLE_PROBLEMS or not MONTH_ORDER:
    st.error("The dashboard data bundle doesn't match what this app "
             "expects, so no numbers are shown rather than wrong ones:")
    for _problem in BUNDLE_PROBLEMS or ["no snapshots found"]:
        st.markdown(f"- {_problem}")
    st.caption("Rebuild it with `python3 scripts/build_dashboard_bundle.py` "
               "and redeploy app + bundle together.")
    st.stop()
LATEST, PRIOR = MONTH_ORDER[-1], MONTH_ORDER[-2]


def view_sql(sql: str, note: str = None):
    """Collapsed expander showing the exact SQL behind a section."""
    with st.expander("View SQL"):
        st.code(sql.strip(), language="sql")
        if note:
            st.caption(note)


def id_delta_sql(view: str) -> str:
    return f"SELECT id FROM {src_for(view)}"


@st.cache_data(ttl=3600)
def listing_id_delta(new_view: str, old_view: str) -> tuple:
    """(added, removed) listing-id counts between two snapshots."""
    new_ids = set(query(MONTHS[new_view], id_delta_sql(new_view))["id"])
    old_ids = set(query(MONTHS[old_view], id_delta_sql(old_view))["id"])
    return len(new_ids - old_ids), len(old_ids - new_ids)


def overall_median_sql(view: str) -> str:
    src = src_for(view)
    return f"""
    SELECT AVG(price) AS median_price FROM (
      SELECT price,
             ROW_NUMBER() OVER (ORDER BY price) AS rn,
             COUNT(*) OVER () AS cnt
      FROM {src} WHERE price > 0)
    WHERE rn IN ((cnt + 1) / 2, (cnt + 2) / 2)
    """


@st.cache_data(ttl=3600)
def overall_median(view: str) -> float:
    df = query(MONTHS[view], overall_median_sql(view))
    return float(_first_row(df, f"{view} overall median")["median_price"])


def room_mix_sql(view: str) -> str:
    src = src_for(view)
    return f"""
    SELECT room_type, COUNT(*) AS listings
    FROM {src} GROUP BY room_type ORDER BY listings DESC
    """


@st.cache_data(ttl=3600)
def room_mix(view: str) -> pd.DataFrame:
    return query(MONTHS[view], room_mix_sql(view))


def nb_median_pair_sql(view: str) -> str:
    src = src_for(view)
    return f"""
    SELECT nb, AVG(price) AS median_price, MAX(cnt) AS priced_listings FROM (
      SELECT neighbourhood_cleansed AS nb, price,
             ROW_NUMBER() OVER (PARTITION BY neighbourhood_cleansed
                                ORDER BY price) AS rn,
             COUNT(*) OVER (PARTITION BY neighbourhood_cleansed) AS cnt
      FROM {src} WHERE price > 0 AND neighbourhood_cleansed IS NOT NULL)
    WHERE rn IN ((cnt + 1) / 2, (cnt + 2) / 2)
    GROUP BY nb
    """


@st.cache_data(ttl=3600)
def nb_price_movers(new_view: str, old_view: str,
                    min_listings: int = 50) -> pd.DataFrame:
    """Top-3 neighbourhood median-price movers between two snapshots."""
    new = query(MONTHS[new_view], nb_median_pair_sql(new_view)).rename(
        columns={"median_price": "med_new", "priced_listings": "n_new"})
    old = query(MONTHS[old_view], nb_median_pair_sql(old_view)).rename(
        columns={"median_price": "med_old", "priced_listings": "n_old"})
    m = new.merge(old, on="nb", how="inner")
    m = m[(m["n_new"] >= min_listings) & (m["n_old"] >= min_listings)].copy()
    m["change_pct"] = (m["med_new"] / m["med_old"] - 1) * 100
    m["abs_change"] = m["change_pct"].abs()
    return m.sort_values("abs_change", ascending=False)


def host_size_sql(view: str) -> str:
    src = src_for(view)
    return f"""
    SELECT
      ROUND(100.0 * SUM(CASE WHEN calculated_host_listings_count >= 2
                             THEN 1 ELSE 0 END) / COUNT(*), 1) AS pct_multi,
      ROUND(100.0 * SUM(CASE WHEN calculated_host_listings_count >= 5
                             THEN 1 ELSE 0 END) / COUNT(*), 1) AS pct_5plus,
      ROUND(100.0 * SUM(CASE WHEN calculated_host_listings_count = 1
                             THEN 1 ELSE 0 END) / COUNT(*), 1) AS pct_single,
      ROUND(100.0 * SUM(CASE WHEN room_type = 'Entire home/apt'
                             THEN 1 ELSE 0 END) / COUNT(*), 1) AS pct_entire
    FROM {src}
    WHERE calculated_host_listings_count IS NOT NULL
    """


@st.cache_data(ttl=3600)
def host_size_trend() -> pd.DataFrame:
    """Professionalization trend across every snapshot in the warehouse."""
    rows = []
    for label in MONTH_ORDER:
        r = _first_row(query(MONTHS[label], host_size_sql(label)), f"{label} host-size trend")
        rows.append({"month": label,
                     "pct_multi": float(r["pct_multi"]),
                     "pct_5plus": float(r["pct_5plus"]),
                     "pct_single": float(r["pct_single"]),
                     "pct_entire": float(r["pct_entire"])})
    return with_snapshot_dates(pd.DataFrame(rows))


def revenue_room_sql(view: str) -> str:
    src = src_for(view)
    return f"""
    SELECT room_type, ROUND(AVG(rev), 2) AS median_est_revenue,
           MAX(cnt) AS listings FROM (
      SELECT room_type, price * (30 - availability_30) AS rev,
             ROW_NUMBER() OVER (PARTITION BY room_type
                                ORDER BY price * (30 - availability_30)) AS rn,
             COUNT(*) OVER (PARTITION BY room_type) AS cnt
      FROM {src}
      WHERE price > 0 AND availability_30 IS NOT NULL)
    WHERE rn IN ((cnt + 1) / 2, (cnt + 2) / 2)
    GROUP BY room_type ORDER BY median_est_revenue DESC
    """


def revenue_nb_sql(view: str) -> str:
    src = src_for(view)
    return f"""
    SELECT nb, ROUND(AVG(rev), 2) AS median_est_revenue,
           MAX(cnt) AS listings FROM (
      SELECT neighbourhood_cleansed AS nb,
             price * (30 - availability_30) AS rev,
             ROW_NUMBER() OVER (PARTITION BY neighbourhood_cleansed
                                ORDER BY price * (30 - availability_30)) AS rn,
             COUNT(*) OVER (PARTITION BY neighbourhood_cleansed) AS cnt
      FROM {src}
      WHERE price > 0 AND availability_30 IS NOT NULL
        AND neighbourhood_cleansed IS NOT NULL)
    WHERE rn IN ((cnt + 1) / 2, (cnt + 2) / 2)
    GROUP BY nb ORDER BY listings DESC
    """


def revenue_exclusions_sql(view: str) -> str:
    src = src_for(view)
    return f"""
    SELECT SUM(CASE WHEN price IS NULL OR price <= 0 THEN 1 ELSE 0 END) AS no_price,
           SUM(CASE WHEN price > 0 AND availability_30 IS NULL
                    THEN 1 ELSE 0 END) AS no_avail
    FROM {src}
    """


@st.cache_data(ttl=3600)
def revenue_by_room(view: str) -> pd.DataFrame:
    return query(MONTHS[view], revenue_room_sql(view))


@st.cache_data(ttl=3600)
def revenue_by_nb(view: str) -> pd.DataFrame:
    return query(MONTHS[view], revenue_nb_sql(view))


@st.cache_data(ttl=3600)
def revenue_exclusions(view: str) -> tuple:
    r = _first_row(query(MONTHS[view], revenue_exclusions_sql(view)), f"{view} revenue exclusions")
    return int(r["no_price"]), int(r["no_avail"] or 0)


def fwd_avail_city_sql(view: str) -> str:
    src = src_for(view)
    return f"""
    SELECT
      ROUND(AVG(CASE WHEN rn30 IN ((cnt + 1) / 2, (cnt + 2) / 2)
                     THEN a30 END) * 100.0 / 30, 1) AS med_avail_30,
      ROUND(AVG(CASE WHEN rn60 IN ((cnt + 1) / 2, (cnt + 2) / 2)
                     THEN a60 END) * 100.0 / 60, 1) AS med_avail_60,
      ROUND(AVG(CASE WHEN rn90 IN ((cnt + 1) / 2, (cnt + 2) / 2)
                     THEN a90 END) * 100.0 / 90, 1) AS med_avail_90
    FROM (
      SELECT availability_30 AS a30, availability_60 AS a60,
             availability_90 AS a90,
             ROW_NUMBER() OVER (ORDER BY availability_30) AS rn30,
             ROW_NUMBER() OVER (ORDER BY availability_60) AS rn60,
             ROW_NUMBER() OVER (ORDER BY availability_90) AS rn90,
             COUNT(*) OVER () AS cnt
      FROM {src}
      WHERE availability_30 IS NOT NULL AND availability_60 IS NOT NULL
        AND availability_90 IS NOT NULL)
    """


def fwd_avail_nb_sql(view: str) -> str:
    src = src_for(view)
    return f"""
    SELECT nb, MAX(cnt) AS listings,
      ROUND(AVG(CASE WHEN rn30 IN ((cnt + 1) / 2, (cnt + 2) / 2)
                     THEN a30 END) * 100.0 / 30, 1) AS med_avail_30,
      ROUND(AVG(CASE WHEN rn60 IN ((cnt + 1) / 2, (cnt + 2) / 2)
                     THEN a60 END) * 100.0 / 60, 1) AS med_avail_60,
      ROUND(AVG(CASE WHEN rn90 IN ((cnt + 1) / 2, (cnt + 2) / 2)
                     THEN a90 END) * 100.0 / 90, 1) AS med_avail_90
    FROM (
      SELECT neighbourhood_cleansed AS nb,
             availability_30 AS a30, availability_60 AS a60,
             availability_90 AS a90,
             ROW_NUMBER() OVER (PARTITION BY neighbourhood_cleansed
                                ORDER BY availability_30) AS rn30,
             ROW_NUMBER() OVER (PARTITION BY neighbourhood_cleansed
                                ORDER BY availability_60) AS rn60,
             ROW_NUMBER() OVER (PARTITION BY neighbourhood_cleansed
                                ORDER BY availability_90) AS rn90,
             COUNT(*) OVER (PARTITION BY neighbourhood_cleansed) AS cnt
      FROM {src}
      WHERE neighbourhood_cleansed IS NOT NULL
        AND availability_30 IS NOT NULL AND availability_60 IS NOT NULL
        AND availability_90 IS NOT NULL)
    GROUP BY nb HAVING listings >= 30
    ORDER BY listings DESC
    """


@st.cache_data(ttl=3600)
def fwd_avail_city(view: str) -> pd.Series:
    return _first_row(query(MONTHS[view], fwd_avail_city_sql(view)), f"{view} forward availability")


@st.cache_data(ttl=3600)
def fwd_avail_nb(view: str) -> pd.DataFrame:
    return query(MONTHS[view], fwd_avail_nb_sql(view))


def comparator_stats_sql(view: str, nbs: list) -> str:
    src = src_for(view)
    ph = ", ".join("?" for _ in nbs)
    return f"""
    SELECT neighbourhood_cleansed AS nb,
           COUNT(*) AS listings,
           ROUND(100.0 * SUM(CASE WHEN price > 0 AND host_is_superhost = 1
                                  THEN 1 ELSE 0 END)
                 / NULLIF(SUM(CASE WHEN price > 0 THEN 1 ELSE 0 END), 0),
                 1) AS superhost_pct,
           ROUND(AVG(100.0 * (1 - availability_365 / 365.0)), 1)
             AS occ_upper_pct,
           ROUND(AVG(reviews_per_month), 2) AS reviews_pm
    FROM {src}
    WHERE neighbourhood_cleansed IN ({ph})
    GROUP BY neighbourhood_cleansed
    """


def comparator_medians_sql(view: str, nbs: list) -> str:
    src = src_for(view)
    ph = ", ".join("?" for _ in nbs)
    return f"""
    SELECT nb, room_type, ROUND(AVG(price), 2) AS median_price FROM (
      SELECT neighbourhood_cleansed AS nb, room_type, price,
             ROW_NUMBER() OVER (PARTITION BY neighbourhood_cleansed, room_type
                                ORDER BY price) AS rn,
             COUNT(*) OVER (PARTITION BY neighbourhood_cleansed, room_type)
               AS cnt
      FROM {src}
      WHERE price > 0 AND neighbourhood_cleansed IN ({ph})
        AND room_type IN ('Entire home/apt', 'Private room'))
    WHERE rn IN ((cnt + 1) / 2, (cnt + 2) / 2)
    GROUP BY nb, room_type
    """


@st.cache_data(ttl=3600)
def comparator(view: str, nbs: tuple) -> tuple:
    """(stats table with medians joined, long-form medians) for chosen nbs."""
    stats = query(MONTHS[view], comparator_stats_sql(view, list(nbs)),
                  tuple(nbs))
    meds = query(MONTHS[view], comparator_medians_sql(view, list(nbs)),
                 tuple(nbs))
    piv = meds.pivot(index="nb", columns="room_type", values="median_price")
    out = stats.set_index("nb").join(piv).reset_index()
    return out, meds

# ----------------------------------------------------------------------------
# Added Nov 2026: City of Toronto STR registry vs Inside Airbnb listings.
# FROZEN comparison (Dec 2026 decision): the page is a fixed November
# 2026 pairing — 23 Nov 2026 registry pull vs the September 2026
# listings snapshot — labelled as such, with no recurring refresh
# obligation. The prose numbers describe that pairing only, so the
# listings side is pinned to September 2026 below; do NOT point it at
# LATEST, and do NOT overwrite the CSV without rewriting the prose.
# ----------------------------------------------------------------------------
REGISTRY_CSV = BASE / "data" / "str_registrations.csv"
REGISTRY_DATE = "23 November 2026"  # frozen pull date
REGISTRY_LISTINGS_VIEW = "September 2026"  # frozen listings snapshot
REGISTRY_REQUIRED_COLUMNS = {"ward_name", "property_type", "address"}
REGISTRY_SOURCE = ("https://open.toronto.ca/dataset/"
                   "short-term-rentals-registration/")
AIRDNA_LISTINGS = 15118  # AirDNA Toronto, Oct 2026 (page updated 17 Nov 2026)
AIRDNA_OCCUPANCY = 72    # % actually booked, trailing 12 months
AIRDNA_ADR = 122         # $/night, trailing 12 months
AIRDNA_REVENUE = 28100   # $/listing/year, trailing 12 months


@st.cache_data(ttl=3600)
def load_registry() -> pd.DataFrame:
    """Frozen registry CSV, schema-checked.

    Raises ValueError with a readable message on a missing file,
    missing columns, or an empty pull, so the page can degrade to an
    explanation instead of crashing on a groupby KeyError.
    """
    if not REGISTRY_CSV.exists():
        raise ValueError(f"Registry CSV not found: {REGISTRY_CSV.name}")
    reg = pd.read_csv(REGISTRY_CSV)
    missing = REGISTRY_REQUIRED_COLUMNS - set(reg.columns)
    if missing:
        raise ValueError(
            "Registry CSV is missing expected column(s): "
            + ", ".join(sorted(missing))
            + f" (found: {', '.join(reg.columns)})")
    if reg.empty:
        raise ValueError("Registry CSV is empty.")
    return reg


@st.cache_data(ttl=3600)
def registry_wards() -> pd.DataFrame:
    reg = load_registry()
    w = (reg.groupby("ward_name").size().rename("registrations")
         .reset_index().sort_values("registrations", ascending=False))
    w["share_pct"] = (100.0 * w["registrations"] / len(reg)).round(1)
    return w


@st.cache_data(ttl=3600)
def registry_property_mix() -> pd.DataFrame:
    reg = load_registry()
    m = (reg.groupby("property_type").size().rename("registrations")
         .reset_index().sort_values("registrations", ascending=False))
    m["share_pct"] = (100.0 * m["registrations"] / len(reg)).round(1)
    return m


@st.cache_data(ttl=3600)
def registry_top_addresses(n: int = 10) -> pd.DataFrame:
    reg = load_registry()
    a = (reg.groupby("address").size().rename("registrations")
         .reset_index().sort_values("registrations", ascending=False))
    return a.head(n)

# ----------------------------------------------------------------------------
# Sidebar
# ----------------------------------------------------------------------------
st.sidebar.title("🏙️ Toronto Airbnb")
st.sidebar.caption("SQL portfolio dashboard · Inside Airbnb data")
view = st.sidebar.selectbox(
    "Snapshot",
    MONTH_ORDER + ["Trends (all months)", "Registered vs listed"],
    index=len(MONTH_ORDER) - 1,  # default to the latest snapshot
)

st.sidebar.markdown("---")
st.sidebar.markdown(
    "Source: [Inside Airbnb](https://insideairbnb.com/get-the-data/) "
    "detailed listings, Toronto. CC BY 4.0. Prices in CAD. "
    "Calendar + reviews are an **August 2026 deep-dive** (fixed "
    "snapshot; see the Occupancy and Reviews tabs)."
)

# Data-driven dating only: latest snapshot from the bundle, quarterly
# cadence, and the refresh script's last-successful-check stamp. No
# "next update" promise and no date that goes stale on its own.
_status = refresh_status()
_latest_release = _status.get("latest_release") or ""
_release_note = ""
if _latest_release[:7] == MONTH_CODES[LATEST]:
    _release_note = (f" (release "
                     f"{date.fromisoformat(_latest_release).strftime('%d %b %Y')})")
st.sidebar.caption(f"Latest snapshot: **{LATEST}**{_release_note}. "
                   "Inside Airbnb publishes **quarterly**; the refresh "
                   "checks for a new release monthly and this dashboard "
                   "updates when one lands.")
if _status.get("last_checked"):
    try:
        _checked = date.fromisoformat(_status["last_checked"])
        st.sidebar.caption(
            f"Last successful refresh check: "
            f"{_checked.strftime('%d %b %Y')} (Toronto).")
    except ValueError:
        pass

if view == "Trends (all months)":
    st.title("📈 Snapshot-over-snapshot trends")
    st.caption("Points sit at their snapshot month on a real date axis — "
               "Inside Airbnb now publishes quarterly, so wider gaps "
               "between points are wider gaps in time, and the lines "
               "connect snapshots rather than interpolating months "
               "that were never published.")
    df = with_snapshot_dates(all_kpis())
    order = list(MONTHS)

    metrics = {
        "entire_med": "Entire-home median ($/night)",
        "private_med": "Private-room median ($/night)",
        "premium": "Entire-home premium ratio",
        "no_quote_pct": "No price quote (% of all listings)",
        "superhost_share": "Superhost share of priced listings (%)",
        "never_reviewed_pct": "Never reviewed (% of all listings)",
        "listings": "Total listings",
    }
    cols = st.columns(2)
    for i, (col, label) in enumerate(metrics.items()):
        fig = px.line(df, x="snapshot_date", y=col, markers=True,
                      title=label, hover_name="month")
        trend_axis(fig, order)
        fig.update_layout(margin=dict(l=20, r=20, t=40, b=20), height=280)
        cols[i % 2].plotly_chart(fig, use_container_width=True)

    st.dataframe(df.drop(columns="snapshot_date").set_index("month"),
                 use_container_width=True)
    st.caption("Each value is recomputed live from that month's SQLite database "
               "with the same window-function median semantics as sql/03_analysis.sql. "
               "Denominators: Superhost share is of priced listings (price > 0); "
               "no-quote and never-reviewed shares are of all listings.")

    st.subheader("Overall median price — all room types")
    overall = with_snapshot_dates(pd.DataFrame(
        {"month": order,
         "median": [overall_median(m) for m in order]}))
    fig = px.line(overall, x="snapshot_date", y="median", markers=True,
                  labels={"median": "$/night"}, hover_name="month",
                  title="Overall median nightly price (all room types)")
    trend_axis(fig, order)
    fig.update_layout(margin=dict(l=20, r=20, t=40, b=20), height=280)
    st.plotly_chart(fig, use_container_width=True)

    st.subheader("Room-type mix — share of listings")
    mix_rows = []
    for m in order:
        rm = room_mix(m)
        total = rm["listings"].sum()
        for _, r in rm.iterrows():
            mix_rows.append({"month": m, "room_type": r["room_type"],
                             "share": 100.0 * r["listings"] / total})
    mix = with_snapshot_dates(pd.DataFrame(mix_rows))
    fig = px.line(mix, x="snapshot_date", y="share", color="room_type",
                  markers=True, hover_name="month",
                  labels={"share": "% of listings", "room_type": "Room type"},
                  title="Listing mix by room type")
    trend_axis(fig, order)
    fig.update_layout(margin=dict(l=20, r=20, t=40, b=20), height=280)
    st.plotly_chart(fig, use_container_width=True)

    st.subheader("Neighbourhood median trajectories")
    st.write("All-room-type median nightly price for the eight neighbourhoods "
             "with the most listings in the latest snapshot.")
    top_nbs = neighbourhoods(LATEST)["nb"].head(8).tolist()
    traj_rows = []
    for m in order:
        nb = neighbourhoods(m).set_index("nb")
        for n in top_nbs:
            if n in nb.index:
                traj_rows.append({"month": m, "neighbourhood": n,
                                  "median": float(nb.loc[n, "median_price"])})
    traj = with_snapshot_dates(pd.DataFrame(traj_rows))
    fig = px.line(traj, x="snapshot_date", y="median", color="neighbourhood",
                  markers=True, hover_name="month",
                  labels={"median": "$/night",
                          "neighbourhood": "Neighbourhood"},
                  title="Neighbourhood median price over time")
    trend_axis(fig, order)
    fig.update_layout(margin=dict(l=20, r=20, t=40, b=20), height=320)
    st.plotly_chart(fig, use_container_width=True)
    piv = traj.pivot(index="neighbourhood", columns="month", values="median")
    st.dataframe(piv, use_container_width=True)
    st.caption(f"Showing the 8 largest neighbourhoods of "
               f"{len(neighbourhoods(LATEST))} in the {LATEST} snapshot; "
               "medians are over priced listings.")
    with st.expander(f"All neighbourhoods — {LATEST} snapshot"):
        st.dataframe(neighbourhoods(LATEST).rename(columns={
            "nb": "Neighbourhood", "listings": "Priced listings",
            "avg_price": "Avg price ($)", "median_price": "Median price ($)",
            "pct_supply": "Share of priced supply %"}),
            use_container_width=True, hide_index=True)
    view_sql(room_mix_sql(LATEST) + "\n-- and overall_median_sql + "
             "neighbourhoods_sql, each run once per snapshot month.",
             "Room mix counts listings by room_type per snapshot; the overall "
             "median uses the same window-function median as sql/03_analysis.sql; "
             "neighbourhood medians come from neighbourhoods_sql.")
    view_sql(kpi_sql("listings"),
             "Run once per snapshot month against that month's listings "
             "table (bundle mode reads the precomputed monthly_kpis table "
             "instead); the trend charts are assembled from those KPI rows "
             "in pandas.")
    st.stop()

if view == "Registered vs listed":
    st.title("🏛️ Registered vs listed — November 2026 comparison")
    st.caption("How many of Toronto's short-term rentals were actually "
               "registered with the city? The City of Toronto requires every "
               "short-term rental operator to register (Municipal Code "
               "Chapter 547). This page compares that official registry "
               "against the Airbnb listings in this dashboard.")
    st.info(f"**Fixed snapshot comparison — not a live page.** Every "
            f"number below describes one pairing: the City registry as "
            f"pulled {REGISTRY_DATE} against the "
            f"{REGISTRY_LISTINGS_VIEW} Inside Airbnb snapshot (AirDNA "
            f"cross-check: Oct 2026). It is not updated as the registry "
            f"or newer snapshots change, so read it as November 2026 "
            f"evidence, not today's compliance picture.")
    try:
        reg = load_registry()
    except Exception as e:
        st.error(f"The frozen registry data can't be read ({e}). "
                 "The rest of the dashboard is unaffected.")
        st.stop()
    if REGISTRY_LISTINGS_VIEW not in MONTHS:
        st.error(f"The {REGISTRY_LISTINGS_VIEW} snapshot this frozen "
                 "comparison is pinned to is no longer in the "
                 "dashboard, so the page can't render honestly.")
        st.stop()
    n_reg = len(reg)
    n_list = kpis(REGISTRY_LISTINGS_VIEW)["listings"]
    coverage = 100.0 * n_reg / n_list
    airdna_cov = 100.0 * n_reg / AIRDNA_LISTINGS

    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Active registrations", f"{n_reg:,}",
              help=f"City of Toronto STR registry, {REGISTRY_DATE}.")
    c2.metric(f"Airbnb listings ({REGISTRY_LISTINGS_VIEW})", f"{n_list:,}")
    c3.metric("Registered share of listings", f"≤{coverage:.1f}%",
              help="Upper bound, not a compliance rate — see below.")
    c4.metric("Registered share of AirDNA active listings",
              f"{airdna_cov:.1f}%",
              help=f"AirDNA counts {AIRDNA_LISTINGS:,} active Toronto "
                   "listings (Oct 2026), de-duplicated across Airbnb, Vrbo "
                   "and Booking.com.")

    st.subheader("Three sources, three counts")
    st.dataframe(pd.DataFrame([
        {"Source": "Inside Airbnb (Sep 2026 snapshot)",
         "Universe": "Airbnb listings scraped 17–18 Sep 2026",
         "Count": f"{n_list:,}"},
        {"Source": f"City of Toronto STR registry ({REGISTRY_DATE})",
         "Universe": "Active registered operators, all platforms",
         "Count": f"{n_reg:,}"},
        {"Source": "AirDNA (Oct 2026, page updated 17 Nov 2026)",
         "Universe": "Active listings, Airbnb + Vrbo + Booking.com",
         "Count": f"{AIRDNA_LISTINGS:,}"},
    ]), use_container_width=True, hide_index=True)
    st.write(f"**At most {coverage:.1f}% of September's Airbnb listings "
             f"could be registered** ({n_reg:,} / {n_list:,}). That is an "
             "upper bound: the registry covers every platform (Airbnb, Vrbo, "
             "B&Bs), so the share of *Airbnb* listings that are registered "
             "is lower. The two counts are also two months apart, and some "
             "September listings may since have left the platform.")
    st.write(f"AirDNA's narrower active-listing count implies a "
             f"{airdna_cov:.1f}% registered share — "
             "and its occupancy figure is actual booked occupancy "
             f"({AIRDNA_OCCUPANCY}%, trailing 12 months, ${AIRDNA_ADR} ADR, "
             f"${AIRDNA_REVENUE:,} annual revenue per listing), a useful "
             "cross-check against this dashboard's modelled "
             "calendar-unavailability figures, which are an upper bound.")

    st.subheader("Where the registrations are")
    wards = registry_wards()
    top_wards = wards.head(10)
    fig = px.bar(top_wards.sort_values("registrations"),
                 x="registrations", y="ward_name", orientation="h",
                 labels={"ward_name": "", "registrations": "Registrations"},
                 title="Top 10 wards by active registrations")
    st.plotly_chart(fig, use_container_width=True)
    st.write(f"{wards.iloc[0]['ward_name']} alone holds "
             f"{int(wards.iloc[0]['registrations']):,} registrations "
             f"({wards.iloc[0]['share_pct']:.1f}% of registrations); "
             f"the top 3 wards hold "
             f"{int(wards.head(3)['registrations'].sum()):,} "
             f"({wards.head(3)['share_pct'].sum():.1f}% of registrations). "
             "The same downtown "
             "core topped Inside Airbnb in September 2026 too — "
             "Waterfront Communities-The Island was its largest "
             "neighbourhood (2,946 listings, 17.6% of priced supply) and "
             "sits inside Spadina-Fort York.")
    st.dataframe(wards.head(10).rename(columns={
        "ward_name": "Ward", "registrations": "Registrations",
        "share_pct": "Share of registrations %"}),
        use_container_width=True, hide_index=True)
    st.caption(f"Showing the top 10 of {len(wards)} wards.")
    with st.expander("All wards"):
        st.dataframe(wards.rename(columns={
            "ward_name": "Ward", "registrations": "Registrations",
            "share_pct": "Share of registrations %"}),
            use_container_width=True, hide_index=True)

    st.subheader("The tower effect")
    top_addr = registry_top_addresses(10)
    st.dataframe(top_addr.rename(columns={
        "address": "Address", "registrations": "Registrations"}),
        use_container_width=True, hide_index=True)
    st.caption(f"Showing the top 10 of {reg['address'].nunique():,} "
               "registered addresses.")
    st.write(f"The top 8 addresses hold "
             f"{int(top_addr.head(8)['registrations'].sum()):,} "
             f"registrations "
             f"({100.0 * top_addr.head(8)['registrations'].sum() / n_reg:.1f}% "
             "of the registry). In the November 2026 pull every one of "
             "those addresses is a downtown condominium tower — "
             "registration concentrates building by building, not evenly "
             "across the city.")

    st.subheader("Property mix")
    mix = registry_property_mix()
    fig = px.bar(mix, x="property_type", y="registrations", color="property_type",
                 labels={"property_type": "", "registrations": "Registrations"},
                 title="Registrations by property type")
    st.plotly_chart(fig, use_container_width=True)
    multi_unit = mix[mix["property_type"].isin(["Condominium", "Apartment"])]["share_pct"].sum()
    st.write("Condominiums plus apartments are "
             f"{multi_unit:.1f}% "
             "of registrations — the registered market is roughly half "
             "multi-unit buildings, half houses. (Inside Airbnb's cut is "
             "different — room type, not property type — so the mixes are "
             "not directly comparable: in the frozen September 2026 "
             "snapshot, 67.9% of listings were entire homes/apts and "
             "31.7% private rooms.)")
    st.dataframe(mix.rename(columns={
        "property_type": "Property type", "registrations": "Registrations",
        "share_pct": "Share of registrations %"}),
        use_container_width=True, hide_index=True)

    st.subheader(f"Reading the {coverage:.1f}% honestly")
    st.markdown(
        "- It is an **upper bound**. The registry includes Vrbo-only "
        "operators and B&Bs, and some Airbnb listings in the September "
        "snapshot may since have left the platform. The true share of "
        "Airbnb listings that are registered is below "
        f"{coverage:.1f}%.\n"
        "- The two counts are two months apart (September snapshot vs "
        f"{REGISTRY_DATE} registry). Listings turn over; the gap is not a "
        "same-day audit.\n"
        "- It is not a city compliance rate either: unregistered listings "
        "are not the same as illegal listings (some are exempt, some are "
        "inactive).\n"
        "- What it does establish: **registered operators are a minority "
        "of the listing stock under any definition**.")
    st.caption(f"Sources: [City of Toronto Open Data — Short Term Rentals "
               f"Registration]({REGISTRY_SOURCE}) (daily refresh; this pull "
               f"{REGISTRY_DATE}, CC BY-style open licence; frozen pull, "
               "not refreshed), [Inside Airbnb]"
               "(https://insideairbnb.com/get-the-data/) September 2026, "
               "[AirDNA Toronto]"
               "(https://www.airdna.co/vacation-rental-data/app/ca/ontario). "
               "Full write-up: docs/str-registry-comparison-2026-11.md.")
    with st.expander("How this page is built"):
        st.caption("No SQL runs at page load for this page: the registry is "
                   "a committed, frozen CSV "
                   "(dashboard/data/str_registrations.csv, "
                   f"{REGISTRY_DATE} pull) and the ward, property-mix and "
                   "address tables are pandas group-bys over it, cached "
                   "with @st.cache_data. The Airbnb listing count is the "
                   f"KPI query for the pinned {REGISTRY_LISTINGS_VIEW} "
                   "snapshot — deliberately not the latest snapshot, so "
                   "newer data can't silently rewrite this comparison.")
    st.stop()

# The tab bar is created only here, for single-month views: the Trends
# branch above renders a standalone page and stops, so tabs created before
# it would sit above that page as empty, clickable shells.
TABS = ["Overview", "Neighbourhoods", "Hosts", "Pricing",
        "Occupancy", "Reviews", "Value finder"]
tab_over, tab_nb, tab_hosts, tab_price, tab_occ, tab_rev, tab_val = st.tabs(TABS)

# ----------------------------------------------------------------------------
# Overview tab
# ----------------------------------------------------------------------------
with tab_over:
    st.header(f"Overview — {view}")
    st.caption(snapshot_caption(view) + " Superhost share is of priced "
               "listings (price > 0); no-price-quote share is of all listings.")
    k = kpis(view)
    c1, c2, c3 = st.columns(3)
    c1.metric("Listings", f"{k['listings']:,}")
    c2.metric("Entire-home median", f"${k['entire_med']:,.2f}")
    c3.metric("Private-room median", f"${k['private_med']:,.2f}")
    c4, c5, c6 = st.columns(3)
    c4.metric("Entire-home premium", f"{k['entire_med'] / k['private_med']:.2f}×")
    c5.metric("Superhost share of priced listings", f"{k['superhost_share']}%")
    c6.metric("No price quote (% of all listings)", f"{k['no_quote_pct']}%")
    _ksql, _kparams = kpi_query(view)
    view_sql(_ksql + (f"\n-- bound parameter: {_kparams[0]}" if _kparams else ""))

    st.subheader(f"What changed — {LATEST} vs {PRIOR}")
    added, removed = listing_id_delta(LATEST, PRIOR)
    k_new, k_old = kpis(LATEST), kpis(PRIOR)
    med_new, med_old = overall_median(LATEST), overall_median(PRIOR)
    w1, w2, w3 = st.columns(3)
    w1.metric("Listings (net)", f"{k_new['listings'] - k_old['listings']:+,}",
              help=f"{added:,} listing IDs appear in {LATEST} that were not "
                   f"in {PRIOR}; {removed:,} disappeared.")
    w2.metric("Added / removed listings", f"+{added:,} / −{removed:,}")
    w3.metric("Overall median price",
              f"${med_new:,.2f}",
              delta=f"{(med_new / med_old - 1) * 100:+.1f}% vs {PRIOR}")
    s_delta = k_new["superhost_share"] - k_old["superhost_share"]
    st.write(f"Superhost share of priced listings: "
             f"**{k_new['superhost_share']}%** "
             f"({s_delta:+.1f} pts vs {PRIOR}).")
    movers_all = nb_price_movers(LATEST, PRIOR)
    movers = movers_all.head(3)
    st.markdown("**Biggest neighbourhood median-price movers** "
                f"(top 3 of {len(movers_all)} neighbourhoods with ≥50 "
                "priced listings in both months):")
    mv = movers.rename(columns={
        "nb": "Neighbourhood", "med_old": f"Median {PRIOR} ($)",
        "med_new": f"Median {LATEST} ($)", "change_pct": "Change %",
        "n_old": f"Listings {PRIOR}", "n_new": f"Listings {LATEST}"})
    mv[f"Median {PRIOR} ($)"] = mv[f"Median {PRIOR} ($)"].round(2)
    mv[f"Median {LATEST} ($)"] = mv[f"Median {LATEST} ($)"].round(2)
    mv["Change %"] = mv["Change %"].round(1)
    st.dataframe(mv[["Neighbourhood", f"Median {PRIOR} ($)",
                     f"Median {LATEST} ($)", "Change %",
                     f"Listings {PRIOR}", f"Listings {LATEST}"]],
                 use_container_width=True, hide_index=True)
    view_sql(id_delta_sql(LATEST) + "\n-- and the same SELECT for "
             + PRIOR + ",\n-- run once per snapshot:\n"
             + nb_median_pair_sql(LATEST),
             "Listing-ID membership and the overall median are compared "
             "across the two snapshots in pandas; neighbourhood medians use "
             "the window-function query above (bound table = the snapshot's "
             "listings view).")

    st.subheader("Snapshot-over-snapshot headline metrics")
    df = with_snapshot_dates(all_kpis())
    order = MONTH_ORDER
    melted = df.melt(id_vars=["month", "snapshot_date"],
                     value_vars=["entire_med", "private_med"])
    melted["variable"] = melted["variable"].map(
        {"entire_med": "Entire home/apt", "private_med": "Private room"})
    fig = px.line(melted,
                  x="snapshot_date", y="value", color="variable",
                  markers=True, hover_name="month",
                  labels={"value": "$/night", "variable": "Room type"},
                  title="Median nightly price by snapshot")
    trend_axis(fig, order)
    st.plotly_chart(fig, use_container_width=True)
    _ksql, _kparams = kpi_query(view)
    view_sql(_ksql + (f"\n-- bound parameter: {_kparams[0]}" if _kparams else ""),
             "The same KPI query runs for every snapshot month; the two "
             "median series are reshaped for the chart in pandas.")

with tab_nb:
    st.header(f"Neighbourhoods — {view}")
    st.caption(snapshot_caption(view) + " Counts and shares here are over "
               "priced listings (price > 0).")
    nb = neighbourhoods(view)
    top15 = nb.head(15)

    fig = px.bar(top15.sort_values("listings"), x="listings", y="nb",
                 orientation="h", color="median_price",
                 color_continuous_scale="Viridis",
                 labels={"nb": "", "listings": "Listings", "median_price": "Median $"},
                 title="Top 15 neighbourhoods by listing count (colour = median price)")
    st.plotly_chart(fig, use_container_width=True)

    fig2 = px.bar(top15.sort_values("median_price"), x="median_price", y="nb",
                  orientation="h",
                  labels={"nb": "", "median_price": "Median $/night"},
                  title="Top 15 neighbourhoods by median nightly price")
    st.plotly_chart(fig2, use_container_width=True)
    st.caption(f"Charts show the top 15 of {len(nb)} neighbourhoods.")
    with st.expander("All neighbourhoods"):
        st.dataframe(nb.rename(columns={
            "nb": "Neighbourhood", "listings": "Priced listings",
            "avg_price": "Avg price ($)", "median_price": "Median price ($)",
            "pct_supply": "Share of priced supply %"}),
            use_container_width=True, hide_index=True)
    view_sql(neighbourhoods_sql(view),
             "One query feeds both charts above (top-15 cut taken in pandas).")

    st.subheader("Mean vs median — where averages lie")
    skew_all = nb[nb["listings"] >= 50]
    skew = skew_all.copy()
    skew["skew_ratio"] = (skew["avg_price"] - skew["median_price"]) / skew["median_price"]
    skew = skew.sort_values("skew_ratio", ascending=False).head(10)
    fig3 = go.Figure()
    fig3.add_trace(go.Bar(name="Mean", x=skew["nb"], y=skew["avg_price"]))
    fig3.add_trace(go.Bar(name="Median", x=skew["nb"], y=skew["median_price"]))
    st.caption(f"Showing the 10 most skewed of {len(skew_all)} "
               "neighbourhoods with ≥50 priced listings.")
    fig3.update_layout(barmode="group", title="Mean vs median price (most skewed neighbourhoods)",
                       xaxis_tickangle=-30)
    st.plotly_chart(fig3, use_container_width=True)
    tb = nb[nb["nb"] == "Trinity-Bellwoods"]
    if not tb.empty:
        st.info(f"Example: Trinity-Bellwoods averages ${tb.iloc[0]['avg_price']:,.2f} "
                f"but its median is only ${tb.iloc[0]['median_price']:,.2f} — "
                "a few luxury listings drag the mean up. That's why this dashboard "
                "reports medians (window-function) instead of averages.")
    view_sql(neighbourhoods_sql(view),
             "Same neighbourhood query as above; the skew ratio "
             "(mean − median) / median is computed in pandas.")

    st.subheader("Neighbourhood comparator")
    all_nb = neighbourhood_list(view)
    st.caption(f"Pick 2–4 of all {len(all_nb)} neighbourhoods for a "
               "side-by-side view. Superhost % is of priced listings in "
               "the neighbourhood; occupancy upper bound = mean calendar "
               "unavailability over the next 365 days (booked + "
               "host-blocked days) across listings with availability "
               "data — an upper bound on occupancy, not booked occupancy. "
               "Reviews/month averages listings that report it.")

    picks = st.multiselect("Compare neighbourhoods", all_nb,
                           default=all_nb[:2], max_selections=4)
    if len(picks) < 2:
        st.info("Pick at least two neighbourhoods to compare.")
    else:
        comp, comp_meds = comparator(view, tuple(picks))
        comp = comp.set_index("nb").reindex(picks).reset_index()
        table = pd.DataFrame({
            "Neighbourhood": comp["nb"],
            "Listings": comp["listings"],
            "Entire-home median ($)": comp.get("Entire home/apt"),
            "Private-room median ($)": comp.get("Private room"),
            "Superhost % of priced listings": comp["superhost_pct"],
            "Occupancy upper bound %": comp["occ_upper_pct"],
            "Reviews / listing / month": comp["reviews_pm"],
        })
        st.dataframe(table, use_container_width=True, hide_index=True)
        fig = px.bar(comp_meds, x="nb", y="median_price", color="room_type",
                     barmode="group",
                     labels={"nb": "", "median_price": "Median $/night",
                             "room_type": "Room type"},
                     title="Median nightly price by room type")
        st.plotly_chart(fig, use_container_width=True)
        view_sql(comparator_stats_sql(view, picks) + "\n\n"
                 + comparator_medians_sql(view, picks),
                 "The ? placeholders are bound to the selected neighbourhood "
                 "names; the stats table and the medians are joined in pandas.")

with tab_hosts:
    st.header(f"Hosts — {view}")
    st.caption(snapshot_caption(view) + " Host comparisons cover priced "
               "listings (price > 0); average rating covers priced listings "
               "with a rating, reviews/month those reporting it.")
    sh = superhost_stats(view)
    sh = sh[sh["host_type"] != "Unknown"]
    c1, c2, c3 = st.columns(3)
    m1 = sh.set_index("host_type")
    for i, (metric, title, fmt) in enumerate(
            [("avg_price", "Avg price $/night", "${:,.2f}"),
             ("avg_rating", "Avg rating", "{:.2f}"),
             ("avg_reviews_pm", "Reviews / month", "{:.2f}")]):
        fig = go.Figure(go.Bar(x=m1.index, y=m1[metric], text=m1[metric].round(2),
                               textposition="auto"))
        fig.update_layout(title=title, height=280, margin=dict(l=20, r=20, t=40, b=20))
        [c1, c2, c3][i].plotly_chart(fig, use_container_width=True)
    view_sql(superhost_stats_sql(view))

    hc = host_concentration(view)
    col1, col2 = st.columns(2)
    fig = px.pie(hc, values="pct_supply", names="band", hole=0.45,
                 title="Share of priced supply by host portfolio size")
    col1.plotly_chart(fig, use_container_width=True)
    fig = px.bar(hc, x="band", y="avg_price", color="band",
                 labels={"band": "", "avg_price": "Avg $/night"},
                 title="Avg nightly price by host portfolio size")
    col2.plotly_chart(fig, use_container_width=True)
    _top_band = hc.loc[hc["avg_price"].idxmax()]
    _band_label = {"1 listing": "single-listing",
                   "2–5 listings": "2–5-listing",
                   "6+ listings": "6+-listing"}.get(
                       _top_band["band"], _top_band["band"])
    st.caption(f"In the {view} snapshot, {_band_label} hosts have "
               f"the highest average nightly price "
               f"(${_top_band['avg_price']:,.2f}) — computed from the "
               "chart above, so it moves with the data. The self-join "
               "behind this is query A8.")
    view_sql(host_concentration_sql(view))

    st.subheader("Professionalization trend — all snapshots")
    st.caption("Share of listings run by multi-listing hosts (the "
               "\"hotel-ization\" lens), trended across every snapshot in "
               "the warehouse, independent of the snapshot selector. "
               "Denominator: listings with a known host portfolio size "
               "(calculated_host_listings_count); entire-home share uses "
               "the same base.")
    trend = host_size_trend()
    cur = trend.iloc[-1]
    t1, t2, t3, t4 = st.columns(4)
    t1.metric("Listings with multi-listing hosts (≥2)",
              f"{cur['pct_multi']:.1f}%")
    t2.metric("Listings with hosts running ≥5", f"{cur['pct_5plus']:.1f}%")
    t3.metric("Single-listing hosts", f"{cur['pct_single']:.1f}%")
    t4.metric("Entire-home share of listings", f"{cur['pct_entire']:.1f}%")
    melt = trend.melt(id_vars=["month", "snapshot_date"],
                      value_vars=["pct_multi", "pct_5plus", "pct_single",
                                  "pct_entire"])
    melt["variable"] = melt["variable"].map({
        "pct_multi": "Host has ≥2 listings",
        "pct_5plus": "Host has ≥5 listings",
        "pct_single": "Single-listing host",
        "pct_entire": "Entire home/apt"})
    fig = px.line(melt, x="snapshot_date", y="value", color="variable",
                  markers=True, hover_name="month",
                  labels={"value": "% of listings", "variable": ""},
                  title="Share of listings by host portfolio size — "
                        f"{MONTH_ORDER[0]} → {LATEST}")
    trend_axis(fig, MONTH_ORDER)
    st.plotly_chart(fig, use_container_width=True)
    view_sql(host_size_sql(LATEST),
             "Run once per snapshot month (the bound table changes per "
             "month); monthly rows are stacked for the chart in pandas. Host "
             "portfolio size is each listing's calculated_host_listings_count.")

with tab_price:
    st.header(f"Pricing — {view}")
    st.caption(snapshot_caption(view))

    st.subheader("Estimated upper-bound revenue")
    st.caption("Estimated monthly revenue per listing = nightly price × "
               "unavailable nights in the next 30 days. Unavailable days mix "
               "bookings with host blocks, so every figure here is an "
               "**estimated upper bound**, not actual earnings.")
    rev_room = revenue_by_room(view)
    rr = rev_room.set_index("room_type")
    r1, r2 = st.columns(2)
    if "Entire home/apt" in rr.index:
        r1.metric("Entire-home median estimated monthly revenue (upper bound)",
                  f"${rr.loc['Entire home/apt', 'median_est_revenue']:,.2f}")
    if "Private room" in rr.index:
        r2.metric("Private-room median estimated monthly revenue (upper bound)",
                  f"${rr.loc['Private room', 'median_est_revenue']:,.2f}")
    rev_nb = revenue_by_nb(view)
    st.markdown("**Median estimated monthly revenue (upper bound) by "
                "neighbourhood — top 15 by priced listings**")
    _rev_cols = {
        "nb": "Neighbourhood",
        "median_est_revenue": "Median estimated monthly revenue — upper bound ($)",
        "listings": "Priced listings"}
    st.dataframe(rev_nb.head(15).rename(columns=_rev_cols),
                 use_container_width=True, hide_index=True)
    st.caption(f"Showing the top 15 of {len(rev_nb)} neighbourhoods.")
    with st.expander("All neighbourhoods — estimated revenue (upper bound)"):
        st.dataframe(rev_nb.rename(columns=_rev_cols),
                     use_container_width=True, hide_index=True)
    no_price, no_avail = revenue_exclusions(view)
    st.caption(f"Excludes {no_price:,} listings with no price quote"
               + (f" and {no_avail:,} with no availability data"
                  if no_avail else "")
               + ". Revenue uses availability_30 from the listing's calendar "
                 "summary (scrape date + 30 days).")
    view_sql(revenue_room_sql(view) + "\n\n" + revenue_nb_sql(view))

    rm = room_medians(view)
    fig = px.bar(rm, x="room_type", y="median_price", color="room_type",
                 labels={"room_type": "", "median_price": "Median $/night"},
                 title="Median nightly price by room type")
    st.plotly_chart(fig, use_container_width=True)
    view_sql(room_medians_sql(view))

    bc = bedroom_curve(view)
    fig = go.Figure()
    fig.add_trace(go.Bar(name="Avg price", x=bc["bedrooms"], y=bc["avg_price"],
                         text=bc["avg_price"], textposition="outside"))
    fig.add_trace(go.Scatter(name="Marginal cost of extra bedroom", x=bc["bedrooms"],
                             y=bc["marginal"], mode="lines+markers",
                             yaxis="y2", line=dict(color="orange", width=3)))
    fig.update_layout(title="Bedroom economics — avg price & marginal cost per extra bedroom",
                      yaxis=dict(title="$/night"), yaxis2=dict(title="Marginal $",
                      overlaying="y", side="right"), legend=dict(x=0.05, y=0.95))
    st.plotly_chart(fig, use_container_width=True)
    view_sql(bedroom_curve_sql(view),
             "Average price is grouped in SQL; the marginal-cost line is the "
             "SQL LAG() difference between adjacent bedroom counts.")

    rb = rating_bands(view)
    fig = px.bar(rb, x="band", y="avg_price", color="band",
                 labels={"band": "Rating band", "avg_price": "Avg $/night"},
                 title="Average price by rating band")
    st.plotly_chart(fig, use_container_width=True)
    view_sql(rating_bands_sql(view))

with tab_occ:
    st.header(f"Occupancy — {view}")
    st.caption(snapshot_caption(view))

    st.subheader(f"Forward availability — {view} snapshot")
    st.caption("Median share of days still bookable over the next 30 / 60 / "
               "90 days from the snapshot's scrape date, from each listing's "
               "calendar summary fields (availability_30 / 60 / 90). The raw "
               "day-by-day calendar exists only for the August snapshot, so "
               "this panel uses the per-listing availability windows the "
               "warehouse stores for every month. Low forward availability "
               "means calendars are filling — booked or host-blocked. "
               "Medians cover listings reporting all three availability "
               "windows.")
    fc = fwd_avail_city(view)
    f1, f2, f3 = st.columns(3)
    f1.metric("Median available — next 30 days", f"{fc['med_avail_30']}%")
    f2.metric("Median available — next 60 days", f"{fc['med_avail_60']}%")
    f3.metric("Median available — next 90 days", f"{fc['med_avail_90']}%")
    fnb = fwd_avail_nb(view)
    fm = fnb.head(15).melt(id_vars=["nb", "listings"],
                  value_vars=["med_avail_30", "med_avail_60", "med_avail_90"])
    fm["variable"] = fm["variable"].map({
        "med_avail_30": "Next 30 days", "med_avail_60": "Next 60 days",
        "med_avail_90": "Next 90 days"})
    fig = px.bar(fm, x="nb", y="value", color="variable", barmode="group",
                 labels={"nb": "", "value": "Median % of days available",
                         "variable": "Window"},
                 title="Forward availability by neighbourhood (top 15, ≥30 listings)")
    fig.update_layout(xaxis_tickangle=-30)
    st.plotly_chart(fig, use_container_width=True)
    st.caption(f"Chart shows the top 15 of {len(fnb)} neighbourhoods "
               "with ≥30 listings reporting availability.")
    with st.expander("All neighbourhoods — forward availability"):
        st.dataframe(fnb.rename(columns={
            "nb": "Neighbourhood", "listings": "Listings",
            "med_avail_30": "Median % available — next 30 days",
            "med_avail_60": "Median % available — next 60 days",
            "med_avail_90": "Median % available — next 90 days"}),
            use_container_width=True, hide_index=True)
    view_sql(fwd_avail_city_sql(view) + "\n\n" + fwd_avail_nb_sql(view),
             "Medians use the window-function pattern: each window's "
             "ROW_NUMBER ordering picks the middle listing(s) per group.")

    st.subheader("August 2026 deep-dive — calendar-derived unavailability")
    st.caption("Fixed August 2026 snapshot analysis. The refresh "
               "downloads listings only, so this calendar deep-dive does "
               "not update with newer snapshots — it is kept as a "
               "labelled, dated study, not current data.")
    if view != "August 2026":
        st.warning("📅 The calendar deep-dive exists for the **August 2026** "
                   "snapshot only. Switch the snapshot selector to "
                   "August 2026 to see it.")
    else:
        unavail = city_calendar_unavailability(view)
        st.metric("City-wide calendar unavailability (upper bound on occupancy, next 365 days)",
                  f"{unavail}%")
        st.caption("In the August 2026 snapshot, Inside Airbnb's "
                   "`estimated_occupancy_l365d` field puts this at "
                   "~20% — the calendar shows roughly **2.4×** more unavailable "
                   "days. Unavailable days mix bookings with host blocks (seasonal "
                   "closures, owner use), so this is calendar unavailability — "
                   "an upper bound on occupancy, not booked occupancy. "
                   "City figure is the share of all calendar days "
                   "unavailable; neighbourhood bars average each "
                   "listing's unavailable share (neighbourhoods with "
                   "≥20 listings in the calendar, top 10 by "
                   "unavailability).")
        view_sql(city_calendar_unavailability_sql(view))
        occ = calendar_unavailability_by_nb(view)
        fig = go.Figure()
        fig.add_trace(go.Bar(name="Unavailable %", x=occ["nb"], y=occ["unavail_pct"]))
        fig.add_trace(go.Bar(name="Inside Airbnb estimate %", x=occ["nb"],
                             y=occ["est_occ_pct"]))
        fig.update_layout(barmode="group", xaxis_tickangle=-30,
                          title="Calendar unavailability vs estimated occupancy — top 10 neighbourhoods",
                          yaxis_title="%")
        st.plotly_chart(fig, use_container_width=True)
        view_sql(calendar_unavailability_by_nb_sql(view),
                 "Bundle mode reads the precomputed calendar-"
                 "unavailability neighbourhood table, built from this "
                 "query at bundle time.")
        av = availability_curve(view)
        fig = px.line(av, x="cal_month", y="pct_available", markers=True,
                      labels={"cal_month": "", "pct_available": "% available"},
                      title="Share of calendar days still bookable, by month")
        st.plotly_chart(fig, use_container_width=True)
        view_sql(availability_curve_sql(view),
                 "Bundle mode reads the precomputed calendar_monthly table, "
                 "built from this query at bundle time.")

with tab_rev:
    st.header(f"Reviews — {view}")
    st.caption(snapshot_caption(view))
    st.subheader("August 2026 deep-dive — review-level analysis")
    st.caption("Fixed August 2026 snapshot analysis. The refresh "
               "downloads listings only, so this review deep-dive does "
               "not update with newer snapshots — it is kept as a "
               "labelled, dated study, not current data.")
    if view != "August 2026":
        st.warning("💬 The review deep-dive exists for the **August 2026** "
                   "snapshot only. Switch the snapshot selector to "
                   "August 2026 to explore it.")
    else:
        rv = review_volume(view)
        fig = px.line(rv, x="review_month", y="reviews", markers=True,
                      labels={"review_month": "", "reviews": "Reviews"},
                      title="Review volume by month (Jan 2023 → Aug 2026)")
        st.plotly_chart(fig, use_container_width=True)
        _rv = rv.copy()
        _rv["year"] = _rv["review_month"].str[:4].astype(int)
        _rv["mon"] = _rv["review_month"].str[5:7].astype(int)
        _jan_aug = (_rv[_rv["mon"] <= 8].groupby("year")["reviews"].sum())
        _y2026 = int(_jan_aug.get(2026, 0))
        _prior = _jan_aug.drop(index=2026, errors="ignore")
        if len(_prior) and _y2026:
            _best_prior_year = int(_prior.idxmax())
            st.caption(
                f"August 2026 snapshot: January–August 2026 saw "
                f"{_y2026:,} reviews, vs {_prior.max():,.0f} in the "
                f"strongest prior Jan–Aug ({_best_prior_year}) in this "
                f"series — computed from the chart data above. Summer "
                f"peaks are visible each year.")
        else:
            st.caption("August 2026 snapshot review volume by month.")
        view_sql(review_volume_sql(view),
                 "Bundle mode reads the precomputed review_volume table, "
                 "built from this query at bundle time.")

        st.subheader("August 2026 deep-dive: what do guests talk about? "
                     "2023 vs 2026")
        tw = pd.read_csv(BASE / "data" / "top_words.csv")
        t23 = tw[tw["year"] == 2023].head(20).sort_values("count")
        t26 = tw[tw["year"] == 2026].head(20).sort_values("count")
        c1, c2 = st.columns(2)
        c1.plotly_chart(px.bar(t23, x="count", y="word", orientation="h",
                               title="Top review words — 2023"), use_container_width=True)
        c2.plotly_chart(px.bar(t26, x="count", y="word", orientation="h",
                               title="Top review words — 2026"), use_container_width=True)
        _overlap = len(set(t23["word"]) & set(t26["word"]))
        st.caption(f"August 2026 deep-dive: {_overlap} of the top 20 "
                   "review words appear in both 2023 and 2026 (computed "
                   "from the charts above). Precomputed once into "
                   "`dashboard/data/top_words.csv` — the 447k-comment scan never "
                   "runs at page load.")
        with st.expander("View SQL"):
            st.caption("No query runs at page load for this section: the word "
                       "counts were precomputed once from the August "
                       "snapshot's reviews table into "
                       "`dashboard/data/top_words.csv`. There is no live SQL "
                       "to show.")

        st.subheader("Fastest review velocity (August 2026 snapshot)")
        st.caption("Top 15 listings by reviews/month among listings with "
                   "≥20 reviews.")
        st.dataframe(review_velocity(view), use_container_width=True)
        view_sql(review_velocity_sql(view),
                 "Bundle mode reads the precomputed velocity_top table, built "
                 "from this query at bundle time.")

with tab_val:
    st.header(f"Value finder — {view}")
    st.caption(snapshot_caption(view))
    st.caption("The A11 query, interactive: highly-rated entire homes priced "
               "below their neighbourhood median.")
    col1, col2, col3 = st.columns(3)
    nb_choice = col1.selectbox("Neighbourhood", neighbourhood_list(view))
    max_price = col2.number_input("Max price ($/night)", min_value=20,
                                  max_value=5000, value=300, step=10)
    min_rating = col3.slider("Min rating", 4.0, 5.0, 4.8, 0.05)
    src = src_for(view)
    value_sql = f"""
        WITH nb_median AS (
          SELECT neighbourhood_cleansed AS nb, AVG(price) AS median_price FROM (
            SELECT neighbourhood_cleansed, price,
                   ROW_NUMBER() OVER (PARTITION BY neighbourhood_cleansed ORDER BY price) AS rn,
                   COUNT(*) OVER (PARTITION BY neighbourhood_cleansed) AS cnt
            FROM {src} WHERE price > 0 AND room_type = 'Entire home/apt')
          WHERE rn IN ((cnt + 1) / 2, (cnt + 2) / 2) GROUP BY neighbourhood_cleansed)
        SELECT l.name, ROUND(l.price, 2) AS price,
               ROUND(m.median_price, 2) AS nb_median_price,
               l.review_scores_rating AS rating,
               l.number_of_reviews AS reviews
        FROM {src} l JOIN nb_median m ON m.nb = l.neighbourhood_cleansed
        WHERE l.room_type = 'Entire home/apt' AND l.price > 0
          AND l.neighbourhood_cleansed = ?
          AND l.price <= ?
          AND l.review_scores_rating >= ?
          AND l.number_of_reviews >= 10
          AND l.price < m.median_price
        ORDER BY l.review_scores_rating DESC, l.number_of_reviews DESC
        LIMIT 25
        """
    view_sql(value_sql,
             "The three ? placeholders are bound, in order, to the "
             "neighbourhood, max price and minimum rating chosen above.")
    if st.button("Find value picks"):
        vals = query(MONTHS[view], value_sql,
                     params=(nb_choice, float(max_price), float(min_rating)))
        if vals.empty:
            st.info("No listings match — try a higher max price or lower min rating.")
        else:
            st.success(f"Found {len(vals)} value picks in {nb_choice}"
                       + (" (capped at 25 — narrow the filters to see "
                          "the rest)." if len(vals) == 25 else "."))
            st.dataframe(vals, use_container_width=True)
