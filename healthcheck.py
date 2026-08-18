#!/usr/bin/env python3
"""
Panel health check.

Two jobs:
  1. Tell you the scraper is still alive and the selectors haven't silently broken.
  2. Tell you whether the panel has enough PRICE VARIATION to be worth modelling.

Job 2 is the one that matters. A dataset where nothing ever changes price cannot
identify an elasticity, no matter how many rows it has. Run this weekly.

    python healthcheck.py
"""

from __future__ import annotations

import sys
from pathlib import Path

import pandas as pd
import yaml

ROOT = Path(__file__).parent
sys.path.insert(0, str(ROOT))
from storage import RawStore  # noqa: E402


def load() -> pd.DataFrame:
    cfg = yaml.safe_load(open(ROOT / "config.yaml", encoding="utf-8"))
    store = RawStore(str(ROOT / cfg["storage"]["raw_dir"]))
    rows = list(store.iter_records())
    if not rows:
        print("No records found. Has the scraper run?")
        raise SystemExit(2)
    df = pd.DataFrame(rows)
    df["scrape_ts"] = pd.to_datetime(df["scrape_ts"], format="mixed", utc=True)
    df["date"] = df["scrape_ts"].dt.date
    return df


def main() -> int:
    df = load()

    print("=" * 68)
    print("COLLECTION HEALTH")
    print("=" * 68)
    print(f"rows                : {len(df):,}")
    print(f"date range          : {df['date'].min()} -> {df['date'].max()}")
    print(f"distinct days       : {df['date'].nunique()}")
    print(f"snapshots           : {df['snapshot_id'].nunique()}")
    print(f"platforms           : {', '.join(sorted(df['platform'].unique()))}")
    print(f"pincodes            : {df['pincode'].nunique()}")
    print(f"distinct SKUs       : {df['sku_id'].nunique()}")
    print(f"in-stock rate       : {df['in_stock'].mean():.1%}")

    print("\nrows per day (last 10):")
    daily = df.groupby("date").size().tail(10)
    for d, n in daily.items():
        print(f"  {d}  {n:>6,}")

    # --- silent-failure signals ---
    print("\n" + "=" * 68)
    print("WARNINGS")
    print("=" * 68)
    warned = False
    if daily.size >= 3 and daily.iloc[-1] < 0.5 * daily.iloc[:-1].median():
        print("!! last run returned far fewer rows than usual — selectors may have broken")
        warned = True
    null_price = df["selling_price"].isna().mean()
    if null_price > 0.25:
        print(f"!! {null_price:.0%} of rows have no price — check parsing")
        warned = True
    if df["pack_qty"].isna().mean() > 0.35:
        print(f"!! {df['pack_qty'].isna().mean():.0%} of packs unparsed — extend parse_pack()")
        warned = True
    if not warned:
        print("none")

    # --- the decisive check ---
    print("\n" + "=" * 68)
    print("PRICE VARIATION  (decides whether elasticity is identifiable)")
    print("=" * 68)

    priced = df.dropna(subset=["selling_price"])
    panel = priced.groupby(["platform", "pincode", "sku_id"])["selling_price"]
    var = panel.agg(["count", "nunique", "std", "mean"]).reset_index()
    var["cv"] = var["std"] / var["mean"]

    movers = (var["nunique"] > 1).mean()
    meaningful = (var["cv"] > 0.02).mean()

    print(f"series (platform x pincode x sku) : {len(var):,}")
    print(f"median obs per series             : {var['count'].median():.0f}")
    print(f"share with ANY price change       : {movers:.1%}")
    print(f"share with CV > 2%                : {meaningful:.1%}")

    if df["date"].nunique() < 14:
        print("\n-> Too early to judge. Re-run after 2+ weeks.")
    elif meaningful < 0.30:
        print("\n-> LOW. Most SKUs are static; restrict any elasticity work to the")
        print("   movers and say so explicitly, or lean on the cross-sectional")
        print("   (price dispersion / assortment) analysis instead.")
    else:
        print("\n-> Healthy. Enough within-SKU movement to identify elasticity")
        print("   on a decent share of the panel.")

    if df["promo_flag"].sum():
        print(f"\npromo rate: {df['promo_flag'].mean():.1%}  "
              f"({int(df['promo_flag'].sum()):,} promoted rows)")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
