"""
Record schema + normalisation for the quick-commerce price panel.

The normalisation here is the part that saves you days later: matching the same
SKU across Blinkit / Zepto / Instamart / Amazon is the most tedious step in the
whole project, and it is much easier if you capture good join keys at scrape
time rather than fuzzy-matching product names afterwards.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, asdict, field
from datetime import datetime, timezone
from typing import Optional

# ---------------------------------------------------------------------------
# Record
# ---------------------------------------------------------------------------

FIELDS = [
    # provenance
    "scrape_ts", "snapshot_id", "platform", "city", "pincode", "store_label",
    # identity
    "sku_id", "sku_name", "brand", "category", "subcategory",
    # pack / normalisation  (join keys — do not skip these)
    "pack_text", "pack_qty", "pack_unit", "qty_base", "unit_base", "match_key",
    # price
    "mrp", "selling_price", "discount_pct", "price_per_base_unit",
    # promo & availability
    "promo_tag", "promo_flag", "in_stock",
    # demand-adjacent signals
    "listing_rank", "page", "rating", "review_count", "is_sponsored",
    # delivery
    "delivery_fee", "delivery_eta_min",
    # raw
    "product_url",
]


@dataclass
class PriceRecord:
    platform: str
    pincode: str
    sku_id: str
    sku_name: str
    selling_price: Optional[float]

    scrape_ts: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    snapshot_id: str = ""
    city: str = ""
    store_label: str = ""

    brand: str = ""
    category: str = ""
    subcategory: str = ""

    pack_text: str = ""
    pack_qty: Optional[float] = None
    pack_unit: str = ""
    qty_base: Optional[float] = None     # normalised to g / ml / piece
    unit_base: str = ""
    match_key: str = ""

    mrp: Optional[float] = None
    discount_pct: Optional[float] = None
    price_per_base_unit: Optional[float] = None   # price per 100g / 100ml / piece

    promo_tag: str = ""
    promo_flag: int = 0
    in_stock: int = 1

    listing_rank: Optional[int] = None
    page: Optional[int] = None
    rating: Optional[float] = None
    review_count: Optional[int] = None
    # Paid placement. Critical: sponsored tiles are ranked by ad spend, not
    # demand, so they must be excluded before listing_rank is used as any kind
    # of demand proxy.
    is_sponsored: int = 0

    delivery_fee: Optional[float] = None
    delivery_eta_min: Optional[int] = None

    product_url: str = ""

    def finalise(self) -> "PriceRecord":
        """Derive normalised fields. Call before writing."""
        if self.pack_text and self.pack_qty is None:
            qty, unit = parse_pack(self.pack_text)
            self.pack_qty, self.pack_unit = qty, unit

        if self.pack_qty is not None and self.pack_unit:
            self.qty_base, self.unit_base = to_base_unit(self.pack_qty, self.pack_unit)

        if self.mrp and self.selling_price and self.mrp > 0:
            self.discount_pct = round(100 * (self.mrp - self.selling_price) / self.mrp, 2)

        if self.selling_price and self.qty_base:
            per = self.selling_price / self.qty_base
            # report per 100g / 100ml, per piece for countables
            self.price_per_base_unit = round(per * (100 if self.unit_base in ("g", "ml") else 1), 4)

        if self.promo_tag and not self.promo_flag:
            self.promo_flag = 1

        self.match_key = build_match_key(self.brand, self.sku_name, self.qty_base, self.unit_base)
        return self

    def to_dict(self) -> dict:
        return asdict(self)


# ---------------------------------------------------------------------------
# Pack size parsing
# ---------------------------------------------------------------------------

_UNIT_ALIASES = {
    "kg": "kg", "kgs": "kg", "kilogram": "kg", "kilograms": "kg",
    "g": "g", "gm": "g", "gms": "g", "gram": "g", "grams": "g",
    "l": "l", "ltr": "l", "litre": "l", "liter": "l", "litres": "l", "liters": "l",
    "ml": "ml", "mls": "ml",
    "pc": "pc", "pcs": "pc", "piece": "pc", "pieces": "pc",
    "n": "pc", "u": "pc", "unit": "pc", "units": "pc",
    "pack": "pc", "packs": "pc", "count": "pc", "ct": "pc",
}

# "1 kg", "500g", "2 x 500 ml", "6 x 200ml", "1.5L", "12 pcs"
_MULTI_RE = re.compile(
    r"(?P<mult>\d+(?:\.\d+)?)\s*[x×*]\s*(?P<qty>\d+(?:\.\d+)?)\s*(?P<unit>[a-zA-Z]+)",
    re.I,
)
_SINGLE_RE = re.compile(
    r"(?P<qty>\d+(?:\.\d+)?)\s*(?P<unit>kgs?|kilograms?|gms?|grams?|g|ltrs?|litres?|liters?|l|mls?|ml|pcs?|pieces?|packs?|units?|counts?|ct|n|u)\b",
    re.I,
)


def parse_pack(text: str) -> tuple[Optional[float], str]:
    """
    Parse a pack-size string into (quantity, canonical unit).

    Quick-commerce sites wrap the real weight in parentheses behind a
    meaningless counting noun:

        '1 pack (400 g)'            -> (400.0, 'g')     NOT (1, 'pc')
        '1 pc (50 g)'               -> (50.0, 'g')
        '2 pack (200 g)'            -> (400.0, 'g')     outer count multiplies
        '1 pack (280 g or 300 g)'   -> (280.0, 'g')     first value, conservative
        '6 x 200 ml'                -> (1200.0, 'ml')
        '5 kg'                      -> (5.0, 'kg')
        '12 pcs'                    -> (12.0, 'pc')

    Parenthetical content wins, because that is where the true measure lives.
    Falling back to the outer count silently turns every packaged good into
    "1 piece" and corrupts every price-per-unit comparison downstream.
    """
    if not text:
        return None, ""
    t = text.strip().lower().replace(",", "")

    # 1. Parenthetical measure, e.g. '1 pack (400 g)'
    paren = re.search(r"\(([^)]*)\)", t)
    if paren:
        inner = paren.group(1)
        # '280 g or 300 g' -> take the first, don't average an unknown
        inner = re.split(r"\bor\b|/", inner)[0]

        qty, unit = _first_measure(inner)
        if qty is not None:
            outer = re.match(r"\s*(\d+(?:\.\d+)?)\s*(?:x|\u00d7|\*)?\s*(?:pack|pc|pcs|piece|pieces|unit|units|n)\b", t)
            if outer:
                mult = float(outer.group(1))
                if mult > 1:
                    qty *= mult
            return qty, unit

    # 2. Explicit multipack, e.g. '6 x 200 ml'
    m = _MULTI_RE.search(t)
    if m:
        unit = _UNIT_ALIASES.get(m.group("unit").lower())
        if unit:
            return float(m.group("mult")) * float(m.group("qty")), unit

    # 3. Plain measure, e.g. '5 kg'. Prefer a real mass/volume over a count.
    qty, unit = _first_measure(t, prefer_measure=True)
    return (qty, unit) if qty is not None else (None, "")


def _first_measure(text: str, prefer_measure: bool = False):
    """
    Find the first quantity+unit in a string.

    With prefer_measure, a mass/volume anywhere in the string beats a leading
    count: '1 pack 400 g' -> 400 g, not 1 pc.
    """
    matches = list(_SINGLE_RE.finditer(text))
    if not matches:
        return None, ""

    parsed = []
    for m in matches:
        unit = _UNIT_ALIASES.get(m.group("unit").lower())
        if unit:
            parsed.append((float(m.group("qty")), unit))
    if not parsed:
        return None, ""

    if prefer_measure:
        for qty, unit in parsed:
            if unit in ("g", "kg", "ml", "l"):
                return qty, unit
    return parsed[0]


def to_base_unit(qty: float, unit: str) -> tuple[float, str]:
    """Convert to base units: mass -> g, volume -> ml, count -> pc."""
    if unit == "kg":
        return qty * 1000.0, "g"
    if unit == "l":
        return qty * 1000.0, "ml"
    if unit in ("g", "ml", "pc"):
        return qty, unit
    return qty, unit


# ---------------------------------------------------------------------------
# Cross-platform match key
# ---------------------------------------------------------------------------

_NOISE = re.compile(
    r"\b(combo|pack of \d+|offer|free|new|fresh|premium|value|saver|jumbo|family)\b", re.I
)
_NONALNUM = re.compile(r"[^a-z0-9 ]+")


def build_match_key(brand: str, name: str, qty_base: Optional[float], unit_base: str) -> str:
    """
    Deterministic key for joining the same product across platforms.

    Strategy: brand + first few meaningful name tokens + normalised pack size.
    Not perfect — you will still hand-check the top SKUs — but it collapses
    most of the work, and it is stable across scrapes.
    """
    if not (brand or name):
        return ""
    raw = f"{brand} {name}".lower()
    raw = _NOISE.sub(" ", raw)
    raw = _NONALNUM.sub(" ", raw)
    tokens = [t for t in raw.split() if len(t) > 1][:6]
    size = f"{qty_base:g}{unit_base}" if qty_base and unit_base else "na"
    basis = "-".join(tokens) + "|" + size
    return hashlib.sha1(basis.encode()).hexdigest()[:16]


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------

class ValidationError(Exception):
    pass


def validate(rec: dict, price_bounds=(1.0, 25000.0)) -> tuple[list[str], list[str]]:
    """
    Returns (hard_errors, soft_flags).

    hard_errors -> the row is unusable, drop it.
    soft_flags  -> the row is odd but the price is still real. KEEP IT and record
                   the flag, so you can filter at analysis time rather than
                   silently losing observations at collection time. Throwing away
                   data you cannot get back is the expensive mistake here.
    """
    hard, soft = [], []

    for f in ("platform", "pincode", "sku_id", "scrape_ts"):
        if not rec.get(f):
            hard.append(f"missing:{f}")

    sp = rec.get("selling_price")
    if sp is None:
        # No price is fine if the item is out of stock — that IS the observation.
        if rec.get("in_stock"):
            hard.append("missing:selling_price")
    else:
        lo, hi = price_bounds
        if not (lo <= sp <= hi):
            hard.append(f"price_out_of_bounds:{sp}")

    mrp = rec.get("mrp")
    if mrp is not None and sp is not None and mrp < sp:
        # Usually a parse error, occasionally a genuine MRP update. Keep it.
        soft.append("mrp_below_selling_price")

    d = rec.get("discount_pct")
    if d is not None and not (-1 <= d <= 95):
        soft.append("implausible_discount")

    if rec.get("pack_qty") is None and rec.get("pack_text"):
        soft.append("pack_unparsed")

    return hard, soft
