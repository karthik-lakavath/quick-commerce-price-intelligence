#!/usr/bin/env python3
"""
Did the location switching actually produce price variation?

    python check_variation.py

Pivots each SKU's price across service areas (wards) and reports how many
products differ. This is the check that decides whether your dispersion
analysis is real or an artifact of the scraper collecting one store four times.
"""

from __future__ import annotations

from pathlib import Path

import pandas as pd

ROOT = Path(__file__).parent
CSV = ROOT / "data" / "compact" / "panel.csv"


def main() -> int:
    if not CSV.exists():
        print(f"{CSV} not found. Run:  python run_scrape.py --platform zepto"
              f"  then  python compact.py")
        return 2

    df = pd.read_csv(CSV)
    df = df[df["selling_price"].notna()]

    area = "store_label" if df["store_label"].notna().any() else "pincode"
    print(f"comparing across: {area}")
    print(f"areas found     : {sorted(df[area].dropna().unique())}\n")

    # latest observation per (sku, area) in case of multiple snapshots
    df = df.sort_values("scrape_ts").groupby(["sku_id", area], as_index=False).last()

    # Pivot on sku_id, NOT sku_name. Distinct products often share a display
    # name ("999 Pure Silver Coin", different sellers; "Little Joys Nutrimix",
    # different variants). Grouping by name merges them and turns a product
    # difference into a fake cross-area price gap — which looks like a dramatic
    # finding and is entirely an artifact.
    pivot = df.pivot_table(index="sku_id", columns=area,
                           values="selling_price", aggfunc="last")

    labels = (df.groupby("sku_id")
                .agg(name=("sku_name", "last"), pack=("pack_text", "last")))

    # Warn where one name maps to several SKUs — that is where the old bug bit.
    dupe_names = labels.groupby("name").size()
    dupe_names = dupe_names[dupe_names > 1]
    if len(dupe_names):
        print(f"note: {len(dupe_names)} product names map to multiple SKU ids "
              f"(e.g. {dupe_names.index[0][:45]!r}) — compared separately, "
              f"as they should be.\n")

    comparable = pivot[pivot.notna().sum(axis=1) >= 2]
    if comparable.empty:
        print("No SKU appears in 2+ areas — cannot compare. Check that the same")
        print("category ran for every pincode.")
        return 1

    spread = (comparable.max(axis=1) - comparable.min(axis=1))
    pct = spread / comparable.min(axis=1)
    varies = spread > 0

    print(f"products in 2+ areas : {len(comparable)}")
    print(f"priced identically   : {(~varies).sum()}  ({(~varies).mean():.0%})")
    print(f"priced differently   : {varies.sum()}  ({varies.mean():.0%})")
    print(f"median spread (Rs)   : {spread.median():.2f}")
    print(f"median spread (%)    : {pct.median():.1%}")
    print(f"max spread (Rs)      : {spread.max():.2f}\n")

    if varies.any():
        print("=== biggest cross-area gaps ===")
        idx = spread.sort_values(ascending=False).index[:10]
        top = comparable.loc[idx].join(labels)
        top["spread_%"] = (pct.loc[idx] * 100).round(1)
        cols = [c for c in top.columns if c not in ("name", "pack", "spread_%")]
        top = top[["name", "pack"] + cols + ["spread_%"]]
        top["name"] = top["name"].str.slice(0, 42)
        print(top.to_string(index=False))
        print("\nLarge gaps deserve a manual check: open the same SKU in two")
        print("areas in a browser before treating them as a finding.")
        print("\nTIMING CAVEAT: areas are scraped sequentially, so the same")
        print("category is captured several minutes apart across areas. A promo")
        print("starting mid-run looks identical to a dark-store price difference.")
        print("The test is PERSISTENCE: a real store-level difference repeats")
        print("across snapshots; a timing artifact does not. Re-run this after a")
        print("few days and keep only the gaps that recur.")
    print()

    # ---- per-category breakdown ----------------------------------------
    cat = df.groupby("sku_id")["category"].last()
    tbl = pd.DataFrame({"category": cat.reindex(comparable.index),
                        "varies": varies, "pct": pct})
    # Gap statistics are computed over the VARYING SKUs only. Taking the median
    # across all SKUs makes it structurally 0 whenever fewer than half vary,
    # which contradicts the share column sitting next to it.
    varying_only = tbl[tbl["varies"]]
    gaps = varying_only.groupby("category")["pct"].agg(
        med_gap_varying="median", max_gap="max")

    by_cat = (tbl.groupby("category")
                 .agg(skus=("varies", "size"),
                      varying=("varies", "sum"),
                      share=("varies", "mean"))
                 .join(gaps)
                 .sort_values("share", ascending=False))
    by_cat = by_cat[by_cat["skus"] >= 3].fillna(0)

    if len(by_cat):
        print("=== variation by category ===")
        out = by_cat.copy()
        out["share"] = (out["share"] * 100).round(0).astype(int).astype(str) + "%"
        out["med_gap_varying"] = (out["med_gap_varying"] * 100).round(1)
        out["max_gap"] = (out["max_gap"] * 100).round(1)
        print(out.to_string())
        print()

        top3 = by_cat.head(3).index.tolist()
        bot = by_cat[by_cat["share"] < 0.05].index.tolist()
        if top3:
            print(f"most variable : {', '.join(top3)}")
        if bot:
            print(f"fully uniform : {', '.join(bot[:6])}")
        print()

    if varies.mean() < 0.05:
        print(">> WARNING: almost nothing varies. Either Zepto prices uniformly")
        print("   across these wards, or the store isn't really switching.")
        print("   Verify by hand: open two wards in a browser and compare one SKU.")
    elif varies.mean() < 0.25:
        print(">> Modest variation. Plausible — quick-commerce often prices")
        print("   uniformly within a city, with exceptions. Worth reporting as a")
        print("   finding in its own right.")
    else:
        print(">> Healthy variation. The dispersion analysis has something to work with.")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
