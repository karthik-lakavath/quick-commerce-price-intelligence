#!/usr/bin/env python3
"""
Compact raw JSONL into an analysis-ready panel.

    python compact.py

Writes data/compact/panel.csv (and panel.parquet if pyarrow is installed).
Adds the derived columns you'll actually model on. Run this at analysis time,
not during collection — keep the raw layer untouched.
"""

from __future__ import annotations

import sys
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd
import yaml

ROOT = Path(__file__).parent
sys.path.insert(0, str(ROOT))
from schema import parse_pack, to_base_unit, build_match_key  # noqa: E402
from storage import RawStore  # noqa: E402


def build() -> pd.DataFrame:
    cfg = yaml.safe_load(open(ROOT / "config.yaml", encoding="utf-8"))
    rows = list(RawStore(str(ROOT / cfg["storage"]["raw_dir"])).iter_records())
    if not rows:
        raise SystemExit("No raw records. Run run_scrape.py first.")

    df = pd.DataFrame(rows)
    df = _rederive_pack(df)
    df["scrape_ts"] = pd.to_datetime(df["scrape_ts"], format="mixed", utc=True)
    df["date"] = df["scrape_ts"].dt.tz_convert("Asia/Kolkata").dt.date
    df["hour"] = df["scrape_ts"].dt.tz_convert("Asia/Kolkata").dt.hour
    df["dow"] = pd.to_datetime(df["date"]).dt.dayofweek
    df["daypart"] = np.where(df["hour"] < 12, "morning", "evening")

    # one row per series per date: mean of that day's snapshots
    key = ["platform", "pincode", "sku_id"]

    df = df.sort_values("scrape_ts")

    # --- derived features -------------------------------------------------
    df["log_price"] = np.log(df["selling_price"].where(df["selling_price"] > 0))

    # relative price: vs the category median that day, same platform
    med = (df.groupby(["platform", "category", "date"])["price_per_base_unit"]
             .transform("median"))
    df["rel_price"] = df["price_per_base_unit"] / med

    # price change dynamics per series
    g = df.groupby(key)["selling_price"]
    df["prev_price"] = g.shift(1)
    df["price_changed"] = (df["selling_price"] != df["prev_price"]).astype("Int64")
    df["pct_price_change"] = (df["selling_price"] / df["prev_price"] - 1).round(4)

    df["days_since_change"] = (
        df.groupby(key)["price_changed"]
          .transform(lambda s: s.eq(0).groupby(s.ne(0).cumsum()).cumcount())
    )

    # rank-based demand proxy: log q = a - b*log(rank)
    # NOTE: this is a PROXY. State the assumption explicitly in any write-up.
    df["log_rank"] = np.log(df["listing_rank"].where(df["listing_rank"] > 0))
    df["demand_proxy"] = -df["log_rank"]

    # cross-platform spread on matched SKUs
    spread = (df.groupby(["match_key", "date"])["price_per_base_unit"]
                .agg(["min", "max", "mean", "nunique"]))
    spread["price_spread_pct"] = (spread["max"] / spread["min"] - 1).round(4)
    df = df.merge(
        spread[["price_spread_pct"]].reset_index(), on=["match_key", "date"], how="left"
    )

    return df


def _rederive_pack(df: pd.DataFrame) -> pd.DataFrame:
    """
    Recompute pack size, price-per-unit and match keys from the raw pack_text.

    The raw layer stores what was OBSERVED; anything derived belongs here. That
    way a fix to parse_pack() applies retroactively to every snapshot already
    collected, with no re-scraping. Parsers always improve as you meet more
    formats, and re-collecting is impossible — the prices have moved on.
    """
    if "pack_text" not in df.columns:
        return df

    parsed = df["pack_text"].fillna("").map(parse_pack)
    df["pack_qty"] = [q for q, _ in parsed]
    df["pack_unit"] = [u for _, u in parsed]

    base = [to_base_unit(q, u) if q is not None and u else (None, "")
            for q, u in parsed]
    df["qty_base"] = [b for b, _ in base]
    df["unit_base"] = [u for _, u in base]

    per = []
    for price, qty, unit in zip(df.get("selling_price"), df["qty_base"], df["unit_base"]):
        if price and qty:
            v = price / qty
            per.append(round(v * (100 if unit in ("g", "ml") else 1), 4))
        else:
            per.append(None)
    df["price_per_base_unit"] = per

    df["match_key"] = [
        build_match_key(b or "", n or "", q, u)
        for b, n, q, u in zip(df.get("brand", ""), df.get("sku_name", ""),
                              df["qty_base"], df["unit_base"])
    ]

    unparsed = df["pack_qty"].isna() & df["pack_text"].astype(bool)
    if unparsed.any():
        print(f"note: {unparsed.sum()} rows have unparsed pack_text, e.g. "
              f"{df.loc[unparsed, 'pack_text'].head(3).tolist()}")
    return df


def _write_csv(df, path: Path) -> Path:
    """
    Write the CSV, falling back to a timestamped name if the file is locked.

    On Windows an open Excel window holds an exclusive lock, so a normal write
    raises PermissionError. Better to write somewhere than to lose the run.
    """
    try:
        df.to_csv(path, index=False)
        return path
    except PermissionError:
        stamp = datetime.now().strftime("%H%M%S")
        alt = path.with_name(f"{path.stem}-{stamp}{path.suffix}")
        df.to_csv(alt, index=False)
        print(f"!! {path.name} is locked (open in Excel?) — wrote {alt.name} instead")
        return alt


def main() -> int:
    df = build()
    cfg = yaml.safe_load(open(ROOT / "config.yaml", encoding="utf-8"))
    out = ROOT / cfg["storage"]["compact_dir"]
    out.mkdir(parents=True, exist_ok=True)

    target = _write_csv(df, out / "panel.csv")
    print(f"wrote {target}  ({len(df):,} rows x {df.shape[1]} cols)")

    try:
        df.to_parquet(out / "panel.parquet", index=False)
        print(f"wrote {out/'panel.parquet'}")
    except PermissionError:
        print("(parquet skipped — file locked)")
    except Exception:
        print("(parquet skipped — pip install pyarrow to enable)")

    matched = df[df["match_key"] != ""]
    multi = matched.groupby("match_key")["platform"].nunique()
    print(f"\nSKUs matched across 2+ platforms: {(multi > 1).sum():,}")
    if "price_spread_pct" in df:
        print(f"median cross-platform spread   : {df['price_spread_pct'].median():.2%}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
