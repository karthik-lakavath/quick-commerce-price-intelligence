#!/usr/bin/env python3
"""
Match the same product across platforms.

    python match_products.py

This is the join the whole cross-platform analysis depends on, and exact
key-matching is not enough: platforms write the same product differently.

    Zepto   "Kellogg's Multigrain Chocos | More Chocolatey | No-Maida"  1 pack (300 g)
    Blinkit "Kelloggs Chocos Multigrain"                                300 g

Same product, different strings. So matching runs in two passes:

  1. EXACT   — identical normalised pack size AND identical brand AND a strong
               token overlap in the name. High precision, low recall.
  2. FUZZY   — same brand, same pack size, and token-set similarity above a
               threshold. Recall comes from here.

Pack size is treated as a hard constraint in both passes. Two products with
the same name but different pack sizes are different products, and letting
them match would silently compare a 200g pack against a 500g one and report
the price gap as a finding.

Writes data/compact/matches.csv and prints a quality report.
"""

from __future__ import annotations

import re
import sys
from itertools import combinations
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).parent
CSV = ROOT / "data" / "compact" / "panel.csv"
OUT = ROOT / "data" / "compact" / "matches.csv"

# Marketing noise that appears on one platform and not the other.
_NOISE = re.compile(
    r"\b(combo|pack of \d+|offer|free|new|fresh|premium|value|saver|jumbo|family|"
    r"no maida|more chocolatey|india's|indias|original|classic|regular|"
    r"with|and|the|for|by)\b", re.I)
_PUNCT = re.compile(r"[^a-z0-9 ]+")

# Brand spellings differ across platforms; normalise the common cases.
_BRAND_FIX = {
    "kelloggs": "kellogg", "kellogg": "kellogg",
    "lays": "lay", "lay": "lay",
    "haldirams": "haldiram", "haldiram": "haldiram",
    "britannia": "britannia",
    "cadburys": "cadbury", "cadbury": "cadbury",
    "amul": "amul", "nestle": "nestle",
}


def norm_tokens(name: str) -> set[str]:
    if not isinstance(name, str):
        return set()
    t = name.lower().replace("|", " ").replace("-", " ")
    t = _NOISE.sub(" ", t)
    t = _PUNCT.sub(" ", t)
    return {w for w in t.split() if len(w) > 2}


def norm_brand(brand: str, name: str = "") -> str:
    b = (brand or "").lower().strip()
    b = _PUNCT.sub("", b)
    if not b and isinstance(name, str) and name:
        b = _PUNCT.sub("", name.split()[0].lower())
    return _BRAND_FIX.get(b, b)


# Words that mark a DIFFERENT variant of the same brand+size product. If one
# name carries one of these and the other does not, they are not the same
# product no matter how well the rest of the tokens overlap:
#   "Coca-Cola Zero Sugar" vs "Coca-Cola Soft Drink"
_VARIANT_MARKERS = {
    "zero", "diet", "lite", "light", "sugarfree", "unsweetened", "nosugar",
    "toned", "skimmed", "doubletoned", "fullcream", "slim",
    "spicy", "masala", "peri", "tangy", "sweet", "salted", "unsalted",
    "dark", "white", "milky", "roasted", "raw", "organic",
    "large", "small", "mini", "max", "pro", "plus", "gold", "silver",
    # species and life stage — a dog product is not a cat product
    "dog", "cat", "puppy", "kitten", "adult", "senior", "starter",
}


def _variant_conflict(a: set[str], b: set[str]) -> str:
    """Return the offending marker if one side has a variant word the other lacks."""
    for m in _VARIANT_MARKERS:
        if (m in a) != (m in b):
            return m
    return ""


def _brand_tokens(nbrand: str, tokens: set[str]) -> set[str]:
    """Tokens that are just the brand, so they can be excluded from identity."""
    if not nbrand:
        return set()
    return {t for t in tokens if t.startswith(nbrand[:4]) or nbrand.startswith(t[:4])}


def _brand_agrees(a: str, b: str) -> bool:
    """'cocacola' vs 'coca' agree; 'amul' vs 'nestle' do not."""
    if not a or not b:
        return False
    if a == b:
        return True
    short, long = sorted((a, b), key=len)
    return len(short) >= 3 and long.startswith(short)


def jaccard(a: set, b: set) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def containment(a: set, b: set) -> float:
    """Overlap relative to the SHORTER name — one platform is often terser."""
    if not a or not b:
        return 0.0
    return len(a & b) / min(len(a), len(b))


def build_products(df: pd.DataFrame) -> pd.DataFrame:
    """One row per (platform, sku_id) with its latest observation."""
    df = df[df["sku_name"].notna()].copy()
    prod = (df.sort_values("scrape_ts")
              .groupby(["platform", "sku_id"], as_index=False)
              .agg(sku_name=("sku_name", "last"),
                   brand=("brand", "last"),
                   category=("category", "last"),
                   pack_text=("pack_text", "last"),
                   qty_base=("qty_base", "last"),
                   unit_base=("unit_base", "last"),
                   price=("selling_price", "median"),
                   ppu=("price_per_base_unit", "median")))
    prod["tokens"] = prod["sku_name"].map(norm_tokens)
    prod["nbrand"] = [norm_brand(b, n) for b, n in zip(prod["brand"], prod["sku_name"])]
    prod["size"] = [f"{q:g}{u}" if pd.notna(q) and u else ""
                    for q, u in zip(prod["qty_base"], prod["unit_base"])]
    return prod


def match(prod: pd.DataFrame, fuzzy_threshold: float = 0.55) -> pd.DataFrame:
    platforms = sorted(prod["platform"].unique())
    if len(platforms) < 2:
        print(f"Only one platform present ({platforms}) — nothing to match.")
        return pd.DataFrame()

    rows = []
    for pa, pb in combinations(platforms, 2):
        A = prod[prod["platform"] == pa]
        B = prod[prod["platform"] == pb]

        # Block on SIZE only, not (brand, size).
        #
        # Brand strings disagree across platforms in ways normalisation cannot
        # fully fix: Zepto writes "Coca-Cola", Blinkit writes "Coca". Requiring
        # equal brands drops those pairs entirely. Pack size stays a hard
        # constraint because a 500ml and a 1L product are genuinely different,
        # and it still blocks tightly enough to keep this fast.
        b_index: dict[str, list] = {}
        for r in B.itertuples():
            if not r.size:
                continue
            b_index.setdefault(r.size, []).append(r)

        for a in A.itertuples():
            if not a.size:
                continue
            for b in b_index.get(a.size, []):
                cont = containment(a.tokens, b.tokens)
                jac = jaccard(a.tokens, b.tokens)

                # Brand agreement is now evidence rather than a gate: either
                # brand matches (one being a prefix of the other counts), or
                # the names must overlap more strongly to compensate.
                # Containment computed WITHOUT brand tokens.
                #
                # The brand inflates overlap before product identity is
                # considered: "Royal Canin Maxi Starter Dry DOG Food" and
                # "Royal Canin Persian Kitten CAT Dry Food" share two brand
                # words plus "dry food" and sail past any ratio test. Strip the
                # brand and what remains must still agree, which is the part
                # that actually identifies the product.
                a_id = a.tokens - _brand_tokens(a.nbrand, a.tokens)
                b_id = b.tokens - _brand_tokens(b.nbrand, b.tokens)
                id_cont = containment(a_id, b_id)
                if id_cont < 0.5:
                    continue

                brand_ok = _brand_agrees(a.nbrand, b.nbrand)
                need = fuzzy_threshold if brand_ok else 0.80
                if cont < need:
                    continue

                # Category must agree. "Amul Gold Milk" and "Amul Gold King
                # Alphonso Ice Cream Tub" share 2 of 3 tokens and pass any
                # ratio test, but one is dairy and the other is ice cream.
                # Both platforms use the same category ids, so this is a cheap
                # and very effective guard.
                if a.category != b.category:
                    continue

                # Same brand and size, but a variant word on one side only.
                conflict = _variant_conflict(a.tokens, b.tokens)
                if conflict:
                    continue
                rows.append({
                    "platform_a": pa, "sku_a": a.sku_id, "name_a": a.sku_name,
                    "platform_b": pb, "sku_b": b.sku_id, "name_b": b.sku_name,
                    "brand": a.nbrand, "size": a.size,
                    "category_a": a.category, "category_b": b.category,
                    "price_a": a.price, "price_b": b.price,
                    "ppu_a": a.ppu, "ppu_b": b.ppu,
                    "containment": round(cont, 3), "jaccard": round(jac, 3),
                    "brand_agrees": brand_ok,
                    "shared_tokens": len(a.tokens & b.tokens),
                    "id_containment": round(id_cont, 3),
                    "exact": cont >= 0.999 and brand_ok,
                })

    m = pd.DataFrame(rows)
    if m.empty:
        return m

    # Keep the single best partner per product on each side, so one Zepto SKU
    # cannot inflate the sample by matching five Blinkit variants.
    m = m.sort_values("containment", ascending=False)
    m = m.drop_duplicates(subset=["platform_a", "sku_a", "platform_b"])
    m = m.drop_duplicates(subset=["platform_b", "sku_b", "platform_a"])
    return m


def main() -> int:
    if not CSV.exists():
        print(f"{CSV} not found. Run run_scrape.py then compact.py first.")
        return 2

    df = pd.read_csv(CSV)
    prod = build_products(df)

    print("=" * 66)
    print("PRODUCT INVENTORY")
    print("=" * 66)
    for plat, grp in prod.groupby("platform"):
        sized = (grp["size"] != "").mean()
        print(f"  {plat:10} {len(grp):>6,} products   "
              f"{sized:.0%} with a parsed pack size")
    unsized = prod[prod["size"] == ""]
    if len(unsized):
        print(f"\n  {len(unsized):,} products have no parsed pack size and CANNOT")
        print("  be matched. Sample pack_text:",
              unsized["pack_text"].dropna().unique()[:4].tolist())

    m = match(prod)
    if m.empty:
        print("\nNo cross-platform matches found.")
        print("Most likely causes, in order:")
        print("  - only one platform has data")
        print("  - pack sizes unparsed on one side (see above)")
        print("  - brand strings differ (extend _BRAND_FIX)")
        return 1

    # Flag borderline pairs for human review instead of adding more rules.
    #
    # Automated matching has a floor: "Kellogg's Double Chocolaty Fills" and
    # "Kellogg's Multigrain Chocos" are different products that no token rule
    # separates cleanly. Reviewing ~20 flagged pairs by hand takes ten minutes
    # and gets precision to 100%, which is worth more than a cleverer heuristic
    # -- and hand-verified matches are a defensible thing to state in a writeup.
    m["needs_review"] = (m["id_containment"] < 0.7) | (~m["brand_agrees"])
    m["verified"] = ""          # fill with y/n by hand in the review file

    OUT.parent.mkdir(parents=True, exist_ok=True)
    m.to_csv(OUT, index=False)

    review = m[m["needs_review"]].sort_values("id_containment")
    if len(review):
        rp = OUT.parent / "matches_to_review.csv"
        review[["name_a", "name_b", "brand", "size", "category_a",
                "id_containment", "price_a", "price_b", "verified"]].to_csv(rp, index=False)
        print(f"\n  {len(review)} pairs flagged for review -> {rp.name}")
        print("  Open it, put y or n in the `verified` column, and the analysis")
        print("  step will drop the ones you mark n.")

    print("\n" + "=" * 66)
    print("MATCH QUALITY")
    print("=" * 66)
    print(f"  matched pairs      : {len(m):,}")
    print(f"  exact name overlap : {m['exact'].sum():,}")
    print(f"  fuzzy              : {(~m['exact']).sum():,}")
    print(f"  median containment : {m['containment'].median():.2f}")

    for (pa, pb), grp in m.groupby(["platform_a", "platform_b"]):
        a_total = (prod["platform"] == pa).sum()
        b_total = (prod["platform"] == pb).sum()
        print(f"\n  {pa} <-> {pb}: {len(grp):,} pairs "
              f"({len(grp)/a_total:.1%} of {pa}, {len(grp)/b_total:.1%} of {pb})")

    print("\n  weakest 5 matches — check these are really the same product:")
    for r in m.nsmallest(5, "containment").itertuples():
        print(f"    [{r.containment}] {str(r.name_a)[:38]:40} <-> {str(r.name_b)[:38]}")

    print(f"\nwrote {OUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
