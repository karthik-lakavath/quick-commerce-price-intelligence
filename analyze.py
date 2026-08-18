#!/usr/bin/env python3
"""
Analysis: Indian quick-commerce price dispersion.

    python analyze.py

Reads data/compact/panel.csv and data/compact/matches.csv, applies any manual
verification from matches_to_review.csv, and produces:

    reports/findings.md      the written results
    reports/*.png            charts

WHAT THIS DOES AND DOES NOT CLAIM
---------------------------------
This measures PRICES, not demand. Neither platform publishes quantities sold,
so nothing here is an elasticity and nothing here is a promotion uplift. What
it can support, and does:

    - price differences on identical SKUs sold by both platforms
    - which platform is cheaper, how often, and by how much
    - discount depth against MRP, by platform and category
    - assortment breadth and overlap
    - availability (stockout) rates

Stating that boundary plainly is the point. A price panel that claims to
measure demand is a price panel nobody should trust.
"""

from __future__ import annotations

import sys
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import pandas as pd

ROOT = Path(__file__).parent
COMPACT = ROOT / "data" / "compact"
REPORTS = ROOT / "reports"

plt.rcParams.update({
    "figure.dpi": 130, "savefig.dpi": 130, "font.size": 9,
    "axes.spines.top": False, "axes.spines.right": False,
    "axes.grid": True, "grid.alpha": 0.25, "grid.linestyle": "-",
    "figure.facecolor": "white",
})
C_A, C_B, C_MUTE = "#2E6F9E", "#D97642", "#9AA5B1"


# ---------------------------------------------------------------------------
def load():
    panel_p, match_p = COMPACT / "panel.csv", COMPACT / "matches.csv"
    if not panel_p.exists():
        sys.exit(f"{panel_p} not found — run compact.py first")
    if not match_p.exists():
        sys.exit(f"{match_p} not found — run match_products.py first")

    panel = pd.read_csv(panel_p)
    panel["scrape_ts"] = pd.to_datetime(panel["scrape_ts"], format="mixed", utc=True)
    matches = pd.read_csv(match_p)

    # Apply manual review: anything marked n is dropped, and if a pair was
    # flagged but never reviewed it is kept but counted, so the report can say
    # honestly how much of the sample is hand-checked.
    review_p = COMPACT / "matches_to_review.csv"
    reviewed = unreviewed = 0
    if review_p.exists():
        rv = pd.read_csv(review_p)
        if "verified" in rv.columns:
            rv["verified"] = rv["verified"].astype(str).str.strip().str.lower()
            bad = set(zip(rv.loc[rv["verified"] == "n", "name_a"],
                          rv.loc[rv["verified"] == "n", "name_b"]))
            reviewed = int(rv["verified"].isin(["y", "n"]).sum())
            unreviewed = int(len(rv) - reviewed)
            if bad:
                before = len(matches)
                keep = [not ((a, b) in bad)
                        for a, b in zip(matches["name_a"], matches["name_b"])]
                matches = matches[keep]
                print(f"review: dropped {before - len(matches)} rejected pairs")
    return panel, matches, reviewed, unreviewed


def latest_prices(panel: pd.DataFrame) -> pd.DataFrame:
    """Most recent observation per (platform, sku, area)."""
    p = panel[panel["selling_price"].notna()]
    return (p.sort_values("scrape_ts")
             .groupby(["platform", "sku_id", "store_label"], as_index=False)
             .last())


# ---------------------------------------------------------------------------
def cross_platform(matches: pd.DataFrame, out: list):
    """Who is cheaper on identical SKUs, how often, and by how much."""
    m = matches.dropna(subset=["price_a", "price_b"]).copy()
    if m.empty:
        out.append("No matched pairs with prices on both sides.\n")
        return None

    pa, pb = m["platform_a"].iloc[0], m["platform_b"].iloc[0]
    m["gap_pct"] = (m["price_a"] - m["price_b"]) / m["price_b"] * 100
    m["cheaper"] = pd.cut(m["gap_pct"], [-1e9, -0.5, 0.5, 1e9],
                          labels=[pa, "same", pb])

    counts = m["cheaper"].value_counts()
    n = len(m)
    med = m["gap_pct"].median()

    out.append(f"## Cross-platform price comparison\n")
    out.append(f"Based on **{n} matched SKUs** — identical brand, product and "
               f"pack size, listed by both platforms on the same day.\n")
    out.append(f"| Outcome | SKUs | Share |")
    out.append("|---|---:|---:|")
    for label in (pa, "same", pb):
        c = int(counts.get(label, 0))
        name = "identically priced" if label == "same" else f"{label} cheaper"
        out.append(f"| {name} | {c} | {c/n:.0%} |")
    out.append("")
    direction = pb if med > 0 else pa
    out.append(f"Median gap is **{abs(med):.1f}%**, with {direction} cheaper on "
               f"the median SKU. Mean absolute gap is {m['gap_pct'].abs().mean():.1f}%.\n")

    # by category
    by_cat = (m.groupby("category_a")
                .agg(skus=("gap_pct", "size"),
                     median_gap=("gap_pct", "median"),
                     a_cheaper=("cheaper", lambda s: (s == pa).mean()))
                .query("skus >= 5")
                .sort_values("median_gap"))
    if len(by_cat):
        out.append("### Where the gap is widest\n")
        out.append(f"| Category | SKUs | Median gap | {pa} cheaper |")
        out.append("|---|---:|---:|---:|")
        for cat, r in by_cat.iterrows():
            out.append(f"| {cat} | {int(r.skus)} | {r.median_gap:+.1f}% | "
                       f"{r.a_cheaper:.0%} |")
        out.append(f"\nPositive means {pa} is dearer.\n")

    _plot_gap_hist(m, pa, pb, med)
    if len(by_cat) >= 3:
        _plot_gap_by_cat(by_cat, pa, pb)
    return m


def _plot_gap_hist(m, pa, pb, med):
    fig, ax = plt.subplots(figsize=(7, 3.6))
    clipped = m["gap_pct"].clip(-60, 60)
    ax.hist(clipped, bins=40, color=C_A, alpha=.85, edgecolor="white", linewidth=.5)
    ax.axvline(0, color="black", lw=1)
    ax.axvline(med, color=C_B, lw=1.6, ls="--", label=f"median {med:+.1f}%")
    ax.set_xlabel(f"price gap, % ({pa} vs {pb}) — negative means {pa} cheaper")
    ax.set_ylabel("matched SKUs")
    ax.set_title(f"Price gap on {len(m)} identical SKUs", loc="left", fontsize=10)
    ax.legend(frameon=False)
    fig.tight_layout(); fig.savefig(REPORTS / "price_gap_distribution.png"); plt.close(fig)


def _plot_gap_by_cat(by_cat, pa, pb):
    fig, ax = plt.subplots(figsize=(7, max(3, .32 * len(by_cat))))
    cols = [C_A if v < 0 else C_B for v in by_cat["median_gap"]]
    ax.barh(by_cat.index, by_cat["median_gap"], color=cols)
    ax.axvline(0, color="black", lw=1)
    ax.set_xlabel(f"median price gap, %  (left = {pa} cheaper)")
    ax.set_title("Price gap by category", loc="left", fontsize=10)
    fig.tight_layout(); fig.savefig(REPORTS / "price_gap_by_category.png"); plt.close(fig)


# ---------------------------------------------------------------------------
def discounting(latest: pd.DataFrame, out: list):
    """Discount depth against MRP. This is the promo measure the data supports."""
    d = latest.dropna(subset=["mrp", "selling_price"])
    d = d[d["mrp"] > d["selling_price"]]
    if d.empty:
        out.append("## Discounting\n\nNo rows carry both MRP and a lower price.\n")
        return

    all_priced = latest.dropna(subset=["selling_price"])
    out.append("## Discount depth\n")
    out.append("Measured against printed MRP, not a promo tag: both platforms "
               "expose MRP inconsistently in their offer labels, but the "
               "struck-through price is reliable.\n")
    out.append("| Platform | SKUs priced | On discount | Median discount | Deepest 10% |")
    out.append("|---|---:|---:|---:|---:|")
    for plat, grp in d.groupby("platform"):
        total = (all_priced["platform"] == plat).sum()
        out.append(f"| {plat} | {total:,} | {len(grp)/total:.0%} | "
                   f"{grp['discount_pct'].median():.1f}% | "
                   f"{grp['discount_pct'].quantile(.9):.1f}% |")
    out.append("")

    by = (d.groupby(["platform", "category"])["discount_pct"]
            .agg(["size", "median"]).reset_index()
            .query("size >= 5"))
    if len(by):
        piv = by.pivot(index="category", columns="platform", values="median").dropna()
        if len(piv) >= 3:
            piv = piv.sort_values(piv.columns[0])
            fig, ax = plt.subplots(figsize=(7, max(3, .34 * len(piv))))
            y = range(len(piv))
            h = 0.38
            for i, (col, c) in enumerate(zip(piv.columns, (C_A, C_B))):
                ax.barh([v + (i - .5) * h for v in y], piv[col], height=h,
                        label=col, color=c)
            ax.set_yticks(list(y)); ax.set_yticklabels(piv.index)
            ax.set_xlabel("median discount off MRP, %")
            ax.set_title("Discount depth by category", loc="left", fontsize=10)
            ax.legend(frameon=False)
            fig.tight_layout(); fig.savefig(REPORTS / "discount_by_category.png")
            plt.close(fig)
            out.append("![discount by category](discount_by_category.png)\n")


# ---------------------------------------------------------------------------
def assortment(panel: pd.DataFrame, matches: pd.DataFrame, out: list):
    prod = panel.groupby("platform")["sku_id"].nunique()
    out.append("## Assortment\n")
    out.append("| Platform | Distinct SKUs | Categories | SKUs per category |")
    out.append("|---|---:|---:|---:|")
    for plat, grp in panel.groupby("platform"):
        cats = grp["category"].nunique()
        out.append(f"| {plat} | {grp['sku_id'].nunique():,} | {cats} | "
                   f"{grp['sku_id'].nunique()/max(cats,1):.0f} |")
    out.append("")
    if len(prod) == 2 and len(matches):
        a, b = prod.index[0], prod.index[1]
        sa, sb = len(matches) / prod[a], len(matches) / prod[b]
        out.append(f"**{len(matches)} SKUs** matched across both platforms — "
                   f"{sa:.1%} of {a}'s catalogue and {sb:.1%} of {b}'s.")
        # Describe what the number actually shows rather than asserting a
        # conclusion the data may not support.
        if max(sa, sb) < 0.25:
            out.append("\nThe two assortments are largely disjoint. That is a "
                       "finding in itself: for most items a shopper cannot treat "
                       "the platforms as substitutes, because only one stocks the "
                       "product at all. Price competition is therefore confined "
                       "to a narrow overlap.\n")
        else:
            out.append("\nA substantial share of each catalogue is available on "
                       "both platforms, so direct price comparison is possible "
                       "for a meaningful part of a typical basket.\n")


def availability(latest_all: pd.DataFrame, out: list):
    a = latest_all.groupby("platform")["in_stock"].agg(["mean", "size"])
    out.append("## Availability\n")
    out.append("| Platform | Observations | In stock |")
    out.append("|---|---:|---:|")
    for plat, r in a.iterrows():
        out.append(f"| {plat} | {int(r['size']):,} | {r['mean']:.1%} |")
    out.append("")

    by = (latest_all.groupby(["platform", "category"])["in_stock"]
            .agg(["mean", "size"]).reset_index().query("size >= 10"))
    worst = by.nsmallest(5, "mean")
    if len(worst):
        out.append("Lowest availability:\n")
        for r in worst.itertuples():
            out.append(f"- {r.category} on {r.platform}: {r.mean:.0%} in stock")
        out.append("")


# ---------------------------------------------------------------------------
def main() -> int:
    REPORTS.mkdir(exist_ok=True)
    panel, matches, reviewed, unreviewed = load()
    latest = latest_prices(panel)
    latest_all = (panel.sort_values("scrape_ts")
                       .groupby(["platform", "sku_id", "store_label"], as_index=False)
                       .last())

    days = panel["scrape_ts"].dt.date.nunique()
    out = [
        "# Price dispersion in Indian quick-commerce",
        "",
        f"Original panel: **{len(panel):,} price observations**, "
        f"{panel['sku_id'].nunique():,} SKUs, "
        f"{panel['platform'].nunique()} platforms, "
        f"{panel['store_label'].nunique()} service areas in Chennai, "
        f"{days} day(s) of collection.",
        "",
        "> This dataset measures **prices**, not sales. Neither platform "
        "publishes quantities, so no elasticity or promotion-uplift claim can "
        "be made from it, and none is made here.",
        "",
    ]
    if reviewed or unreviewed:
        out += [f"Of the flagged borderline matches, {reviewed} were manually "
                f"verified and {unreviewed} remain unreviewed.", ""]

    m = cross_platform(matches, out)
    if m is not None:
        out.append("![price gap](price_gap_distribution.png)\n")
        out.append("![gap by category](price_gap_by_category.png)\n")
    discounting(latest, out)
    assortment(panel, matches, out)
    availability(latest_all, out)

    if days < 14:
        out += ["## Limitations", "",
                f"Only {days} day(s) collected so far, so nothing here describes "
                "price *movement*. Repricing frequency, promo timing and any "
                "time-series claim need several weeks of accumulation. Areas are "
                "also scraped sequentially, so a promo starting mid-run is "
                "indistinguishable from a genuine cross-area price difference — "
                "the test for that is persistence across snapshots.", ""]

    (REPORTS / "findings.md").write_text("\n".join(out), encoding="utf-8")
    print("\n".join(out[:40]))
    print(f"\n--- wrote {REPORTS/'findings.md'} and charts to {REPORTS}/ ---")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
