#!/usr/bin/env python3
"""
Load the CSV panel into a relational database.

    python load_mysql.py                      # MySQL, credentials below
    python load_mysql.py --sqlite             # local file, no server needed
    python load_mysql.py --sqlite --verify    # load then run the check queries

MySQL needs:  pip install mysql-connector-python
              mysql -u root -p < sql/schema.sql

The SQLite path exists so the schema, the ETL and the queries can all be tested
without a running server. Everything except the ENUM and a couple of MySQL
functions is portable, and the loader rewrites those.

IDEMPOTENT BY DESIGN: re-running does not duplicate rows. Dimensions are
upserted, observations rely on a unique key over (product, area, timestamp).
That matters because the panel is append-only and you will re-load it many
times as new snapshots arrive.
"""

from __future__ import annotations

import argparse
import os
import re
import sys
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).parent
COMPACT = ROOT / "data" / "compact"
SCHEMA = ROOT / "sql" / "schema.sql"
SQLITE_PATH = ROOT / "data" / "qcommerce.db"

# Credentials come from the environment so they never reach the repo:
#   set MYSQL_PASSWORD=yourpassword          (Windows)
#   export MYSQL_PASSWORD=yourpassword       (macOS / Linux)
MYSQL = dict(
    host=os.environ.get("MYSQL_HOST", "localhost"),
    user=os.environ.get("MYSQL_USER", "root"),
    password=os.environ.get("MYSQL_PASSWORD", ""),
    database=os.environ.get("MYSQL_DATABASE", "qcommerce"),
)


# ---------------------------------------------------------------------------
def connect(use_sqlite: bool):
    if use_sqlite:
        import sqlite3
        SQLITE_PATH.parent.mkdir(parents=True, exist_ok=True)
        con = sqlite3.connect(SQLITE_PATH)
        con.execute("PRAGMA foreign_keys = ON")
        return con, "sqlite"
    try:
        import mysql.connector
    except ImportError:
        sys.exit("pip install mysql-connector-python  (or run with --sqlite)")
    return mysql.connector.connect(**MYSQL), "mysql"


def ensure_schema(con, flavour: str) -> None:
    """Create tables and views. For SQLite, translate the MySQL-isms."""
    sql = SCHEMA.read_text(encoding="utf-8")
    if flavour == "mysql":
        cur = con.cursor()
        for stmt in [s.strip() for s in sql.split(";") if s.strip()]:
            cur.execute(stmt)
        con.commit()
        return

    # SQLite translation. Deliberately narrow: enough to test the model and the
    # queries, not a general MySQL emulator.
    #
    # Comments are stripped FIRST. Splitting on ";" while comments are still in
    # place breaks on any comment containing an apostrophe or a semicolon, and
    # the failure looks like a syntax error in the table definition rather than
    # in the prose above it.
    s = "\n".join(
        line.split("--", 1)[0].rstrip()
        for line in sql.splitlines()
        if line.split("--", 1)[0].strip() or not line.strip().startswith("--")
    )

    s = re.sub(r"CREATE DATABASE.*?;", "", s, flags=re.S)
    s = re.sub(r"USE qcommerce;", "", s)
    s = re.sub(r"\)\s*ENGINE=InnoDB", ")", s)
    s = re.sub(r"\b(TINYINT|SMALLINT|MEDIUMINT|BIGINT|INT)\s+UNSIGNED\b", "INTEGER", s)
    s = re.sub(r"\bTINYINT\(1\)\b", "INTEGER", s)
    s = re.sub(r"\bDECIMAL\(\d+,\s*\d+\)", "REAL", s)
    s = re.sub(r"\bVARCHAR\(\d+\)", "TEXT", s)
    s = re.sub(r"\bCHAR\(\d+\)", "TEXT", s)
    s = re.sub(r"ENUM\([^)]*\)", "TEXT", s)
    s = re.sub(r"PRIMARY KEY AUTO_INCREMENT", "PRIMARY KEY AUTOINCREMENT", s)
    s = re.sub(r"CHARACTER SET \S+ COLLATE \S+", "", s)

    # SQLite has no named inline indexes: UNIQUE KEY name (a,b) -> UNIQUE (a,b),
    # and plain KEY lines are dropped entirely (they are an optimisation, not
    # part of the model).
    s = re.sub(r"UNIQUE KEY \w+\s*\(", "UNIQUE (", s)
    s = re.sub(r"^\s*KEY \w+\s*\([^)]*\),?\s*$", "", s, flags=re.M)

    s = re.sub(r"CREATE OR REPLACE VIEW", "CREATE VIEW IF NOT EXISTS", s)
    s = re.sub(r"WINDOW w AS \((.*?)\)", "", s, flags=re.S)
    s = s.replace("OVER w", "OVER (PARTITION BY o.product_id, o.area_id "
                            "ORDER BY o.observed_at)")
    s = re.sub(r"SUM\((.*?) IS NOT NULL AND (.*?)\)",
               r"SUM(CASE WHEN \1 IS NOT NULL AND \2 THEN 1 ELSE 0 END)", s)
    # a trailing comma left by a removed KEY line
    s = re.sub(r",(\s*\))", r"\1", s)

    cur = con.cursor()
    for stmt in [x.strip() for x in s.split(";") if x.strip()]:
        try:
            cur.execute(stmt)
        except Exception as e:
            head = " ".join(stmt.split())[:70]
            print(f"  skipped ({e}): {head}")
    con.commit()


def ph(flavour: str) -> str:
    return "%s" if flavour == "mysql" else "?"


# ---------------------------------------------------------------------------
def load(con, flavour: str) -> None:
    panel_p = COMPACT / "panel.csv"
    if not panel_p.exists():
        sys.exit(f"{panel_p} not found — run compact.py first")

    df = pd.read_csv(panel_p)
    df["scrape_ts"] = pd.to_datetime(df["scrape_ts"], format="mixed", utc=True)
    df["observed_at"] = df["scrape_ts"].dt.tz_convert("Asia/Kolkata").dt.strftime("%Y-%m-%d %H:%M:%S")
    df["observed_date"] = df["scrape_ts"].dt.tz_convert("Asia/Kolkata").dt.strftime("%Y-%m-%d")
    df["daypart"] = df["scrape_ts"].dt.tz_convert("Asia/Kolkata").dt.hour.map(
        lambda h: "morning" if h < 12 else "evening")
    df["store_label"] = df["store_label"].fillna(df["pincode"]).astype(str)

    cur = con.cursor()
    P = ph(flavour)
    ignore = "INSERT IGNORE INTO" if flavour == "mysql" else "INSERT OR IGNORE INTO"

    # platforms
    for name in sorted(df["platform"].dropna().unique()):
        cur.execute(f"{ignore} platform (name) VALUES ({P})", (name,))
    con.commit()
    plat_id = {n: i for i, n in
               [(r[0], r[1]) for r in cur.execute("SELECT platform_id, name FROM platform")
                if True]} if flavour == "sqlite" else {}
    cur.execute("SELECT platform_id, name FROM platform")
    plat_id = {name: pid for pid, name in cur.fetchall()}

    # areas
    areas = df[["platform", "pincode", "city", "store_label"]].drop_duplicates()
    for r in areas.itertuples():
        cur.execute(
            f"{ignore} store_area (platform_id, pincode, city, store_label) "
            f"VALUES ({P},{P},{P},{P})",
            (plat_id[r.platform], str(r.pincode), r.city, r.store_label))
    con.commit()
    cur.execute("SELECT area_id, platform_id, pincode, store_label FROM store_area")
    area_id = {(p, str(pc), lbl): aid for aid, p, pc, lbl in cur.fetchall()}

    # products
    prod = (df.sort_values("scrape_ts")
              .groupby(["platform", "sku_id"], as_index=False)
              .agg(sku_name=("sku_name", "last"), brand=("brand", "last"),
                   category=("category", "last"), pack_text=("pack_text", "last"),
                   qty_base=("qty_base", "last"), unit_base=("unit_base", "last")))
    for r in prod.itertuples():
        cur.execute(
            f"{ignore} product (platform_id, sku_id, sku_name, brand, category, "
            f"pack_text, qty_base, unit_base) VALUES ({P},{P},{P},{P},{P},{P},{P},{P})",
            (plat_id[r.platform], str(r.sku_id), str(r.sku_name),
             _s(r.brand), _s(r.category), _s(r.pack_text),
             _f(r.qty_base), _s(r.unit_base)))
    con.commit()
    cur.execute("SELECT product_id, platform_id, sku_id FROM product")
    prod_id = {(p, s): pid for pid, p, s in cur.fetchall()}

    # observations
    rows, skipped = [], 0
    for r in df.itertuples():
        pid = prod_id.get((plat_id[r.platform], str(r.sku_id)))
        aid = area_id.get((plat_id[r.platform], str(r.pincode), r.store_label))
        if pid is None or aid is None:
            skipped += 1
            continue
        rows.append((pid, aid, r.observed_at, r.observed_date, r.daypart,
                     _f(r.selling_price), _f(r.mrp), _f(r.discount_pct),
                     _f(getattr(r, "price_per_base_unit", None)),
                     int(r.in_stock) if pd.notna(r.in_stock) else 1,
                     int(getattr(r, "is_sponsored", 0) or 0),
                     _i(getattr(r, "listing_rank", None)),
                     _i(getattr(r, "delivery_eta_min", None))))
    cur.executemany(
        f"{ignore} price_observation (product_id, area_id, observed_at, observed_date, "
        f"daypart, selling_price, mrp, discount_pct, price_per_100, in_stock, "
        f"is_sponsored, listing_rank, eta_minutes) "
        f"VALUES ({','.join([P]*13)})", rows)
    con.commit()

    print(f"  platforms    {len(plat_id)}")
    print(f"  areas        {len(area_id)}")
    print(f"  products     {len(prod_id):,}")
    print(f"  observations {len(rows):,}" + (f"  ({skipped} skipped)" if skipped else ""))

    _load_matches(con, flavour, prod_id, plat_id)


def _load_matches(con, flavour, prod_id, plat_id):
    mp = COMPACT / "matches.csv"
    if not mp.exists():
        print("  matches      (matches.csv not found — skipped)")
        return
    m = pd.read_csv(mp)

    verdict = {}
    rp = COMPACT / "matches_to_review.csv"
    if rp.exists():
        rv = pd.read_csv(rp)
        if "verified" in rv.columns:
            for a, b, v in zip(rv["name_a"], rv["name_b"], rv["verified"]):
                v = str(v).strip().lower()
                if v in ("y", "n"):
                    verdict[(a, b)] = v

    cur = con.cursor()
    P = ph(flavour)
    ignore = "INSERT IGNORE INTO" if flavour == "mysql" else "INSERT OR IGNORE INTO"
    n = 0
    for r in m.itertuples():
        a = prod_id.get((plat_id.get(r.platform_a), str(r.sku_a)))
        b = prod_id.get((plat_id.get(r.platform_b), str(r.sku_b)))
        if a is None or b is None:
            continue
        cur.execute(
            f"{ignore} product_match (product_a, product_b, id_containment, "
            f"brand_agrees, verified) VALUES ({P},{P},{P},{P},{P})",
            (a, b, _f(getattr(r, "id_containment", None)),
             int(bool(getattr(r, "brand_agrees", 0))),
             verdict.get((r.name_a, r.name_b))))
        n += 1
    con.commit()
    print(f"  matches      {n:,}" + (f"  ({len(verdict)} manually reviewed)" if verdict else ""))


def _s(v):
    return None if pd.isna(v) else str(v)


def _f(v):
    try:
        return None if v is None or pd.isna(v) else float(v)
    except (TypeError, ValueError):
        return None


def _i(v):
    f = _f(v)
    return None if f is None else int(f)


# ---------------------------------------------------------------------------
VERIFY = [
    ("rows per table", """
        SELECT 'platform' t, COUNT(*) n FROM platform
        UNION ALL SELECT 'store_area', COUNT(*) FROM store_area
        UNION ALL SELECT 'product', COUNT(*) FROM product
        UNION ALL SELECT 'price_observation', COUNT(*) FROM price_observation
        UNION ALL SELECT 'product_match', COUNT(*) FROM product_match"""),

    # Areas should be (pincodes x platforms) at most. More than that means a
    # platform reported a different address string between runs, which would
    # fragment the same dark store across several rows.
    ("store areas — expect one row per pincode per platform", """
        SELECT pl.name platform, a.pincode, a.store_label, COUNT(o.obs_id) obs
        FROM store_area a
        JOIN platform pl ON pl.platform_id = a.platform_id
        LEFT JOIN price_observation o ON o.area_id = a.area_id
        GROUP BY pl.name, a.pincode, a.store_label
        ORDER BY pl.name, a.pincode"""),

    # Report the MEDIAN, not the mean. A handful of bad matches with 10x price
    # differences drag a mean into nonsense: an average gap of 232% would mean
    # matched products differ threefold, which no real market does.
    ("cheaper platform on matched SKUs", """
        SELECT cheaper_platform, COUNT(*) n
        FROM v_price_gap GROUP BY cheaper_platform ORDER BY n DESC"""),

    ("gap distribution — how many are implausible", """
        SELECT
          SUM(CASE WHEN ABS(gap_pct) <= 10  THEN 1 ELSE 0 END) AS within_10pct,
          SUM(CASE WHEN ABS(gap_pct) > 10 AND ABS(gap_pct) <= 30 THEN 1 ELSE 0 END) AS pct_10_30,
          SUM(CASE WHEN ABS(gap_pct) > 30 AND ABS(gap_pct) <= 100 THEN 1 ELSE 0 END) AS pct_30_100,
          SUM(CASE WHEN ABS(gap_pct) > 100 THEN 1 ELSE 0 END) AS over_100pct_SUSPECT,
          COUNT(*) AS total
        FROM v_price_gap"""),

    # These are the rows to look at by hand: a >100% gap on a supposedly
    # identical product is a matching error far more often than a price war.
    ("worst gaps — inspect these, they are probably bad matches", """
        SELECT category, ROUND(gap_pct) gap_pct,
               ROUND(price_a) price_a, ROUND(price_b) price_b,
               SUBSTR(name_a, 1, 32) name_a, SUBSTR(name_b, 1, 32) name_b
        FROM v_price_gap
        WHERE ABS(gap_pct) > 100
        ORDER BY ABS(gap_pct) DESC LIMIT 10"""),

    ("availability by platform", """
        SELECT platform,
               ROUND(AVG(in_stock_pct), 1) in_stock_pct,
               SUM(observations) observations
        FROM v_availability GROUP BY platform"""),
]


def verify(con):
    cur = con.cursor()
    for title, q in VERIFY:
        print(f"\n--- {title} ---")
        try:
            cur.execute(q)
            rows = cur.fetchall()
            for r in rows[:12]:
                print("   ", "  ".join("" if v is None else str(v) for v in r))
            if not rows:
                print("    (no rows)")
        except Exception as e:
            print(f"    query failed: {e}")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--sqlite", action="store_true",
                    help="use a local SQLite file instead of MySQL")
    ap.add_argument("--verify", action="store_true", help="run check queries after loading")
    args = ap.parse_args()

    con, flavour = connect(args.sqlite)
    print(f"connected: {flavour}")
    ensure_schema(con, flavour)
    load(con, flavour)
    if args.verify:
        verify(con)
    con.close()
    print("\ndone")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
