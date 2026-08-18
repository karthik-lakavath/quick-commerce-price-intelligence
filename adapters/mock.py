"""
Mock adapter — synthetic snapshots, no network.

Purpose: let you build, test and debug the entire pipeline today, before a
single real selector exists. It produces data with the awkward properties real
data has (stockouts, missing MRP, multipack sizes, cross-platform price gaps,
pincode-level variation) so your cleaning code meets them early rather than in
week four.

Prices drift deterministically from a seed based on (sku, date, pincode), so
running it across several days gives a coherent panel rather than noise.
"""

from __future__ import annotations

import hashlib
import random
from datetime import datetime, timezone

from adapters.base import BaseAdapter
from schema import PriceRecord

CATALOGUE = {
    "staples": [
        ("Aashirvaad", "Aashirvaad Shudh Chakki Atta", "5 kg", 285),
        ("India Gate", "India Gate Basmati Rice Classic", "1 kg", 165),
        ("Tata Sampann", "Tata Sampann Toor Dal", "1 kg", 189),
        ("Fortune", "Fortune Everyday Basmati Rice", "5 kg", 545),
    ],
    "edible_oils": [
        ("Fortune", "Fortune Sunlite Refined Sunflower Oil", "1 L", 149),
        ("Saffola", "Saffola Gold Refined Oil", "1 L", 179),
        ("Amul", "Amul Pure Ghee", "500 ml", 335),
    ],
    "snacks": [
        ("Lay's", "Lay's India's Magic Masala", "52 g", 20),
        ("Haldiram's", "Haldiram's Aloo Bhujia", "200 g", 55),
        ("Kurkure", "Kurkure Masala Munch", "90 g", 20),
        ("Bingo", "Bingo Mad Angles Achaari Masti", "66 g", 20),
    ],
    "beverages": [
        ("Coca-Cola", "Coca-Cola Original Taste", "750 ml", 45),
        ("Sprite", "Sprite Lime Flavoured Drink", "2 x 750 ml", 85),
        ("Real", "Real Mixed Fruit Juice", "1 L", 120),
        ("Tropicana", "Tropicana Orange Delight", "1 L", 125),
    ],
    "dairy": [
        ("Amul", "Amul Taaza Toned Milk", "500 ml", 28),
        ("Nestle", "Nestle A+ Slim Milk", "1 L", 78),
        ("Britannia", "Britannia Brown Bread", "400 g", 45),
    ],
    "personal_care": [
        ("Dove", "Dove Cream Beauty Bathing Bar", "3 x 100 g", 165),
        ("Colgate", "Colgate Strong Teeth Toothpaste", "200 g", 115),
        ("Head & Shoulders", "Head & Shoulders Anti Dandruff Shampoo", "340 ml", 385),
    ],
}

# Platform-level positioning: multiplier on MRP-implied price.
PLATFORM_BIAS = {"mock": 1.00, "blinkit": 0.98, "zepto": 0.96, "instamart": 1.01}


def _seeded(*parts) -> random.Random:
    h = hashlib.sha1("|".join(str(p) for p in parts).encode()).hexdigest()
    return random.Random(int(h[:12], 16))


class MockAdapter(BaseAdapter):
    platform_id = "mock"

    def listing_urls(self, pincode, category):
        return [f"mock://local/{category['id']}/{pincode['code']}/p1"]

    def collect(self, pincode, category):
        # Bypass the fetcher entirely — nothing leaves the machine.
        return self.parse_listing("", pincode, category,
                                  self.listing_urls(pincode, category)[0], 1)

    def parse_listing(self, html, pincode, category, url, page):
        items = CATALOGUE.get(category["id"], [])
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        hour = datetime.now(timezone.utc).hour
        out = []

        for rank, (brand, name, pack, mrp) in enumerate(items, start=1):
            rng = _seeded(name, today, pincode["code"], self.platform_id)

            bias = PLATFORM_BIAS.get(self.platform_id, 1.0)
            # pincode-level dark-store variation
            local = 1.0 + (rng.random() - 0.5) * 0.06
            # day-to-day drift
            drift = 1.0 + (rng.random() - 0.5) * 0.10
            # evening slightly firmer
            tod = 1.02 if hour >= 12 else 1.0

            promo = rng.random() < 0.18
            promo_cut = rng.uniform(0.10, 0.32) if promo else 0.0

            price = mrp * bias * local * drift * tod * (1 - promo_cut)
            price = round(min(price, mrp), 2)   # Indian retail cannot exceed MRP

            in_stock = 0 if rng.random() < 0.07 else 1
            show_mrp = rng.random() > 0.15          # real listings often omit MRP

            rec = PriceRecord(
                platform=self.platform_id,
                pincode=pincode["code"],
                city=pincode.get("city", ""),
                store_label=pincode.get("label", ""),
                sku_id=f"{self.platform_id}-{hashlib.sha1(name.encode()).hexdigest()[:10]}",
                sku_name=name,
                brand=brand,
                category=category["id"],
                subcategory=category.get("label", ""),
                pack_text=pack,
                mrp=float(mrp) if show_mrp else None,
                selling_price=price if in_stock else None,
                promo_tag=rng.choice(["", "BOGO", "Bank Offer", "Combo Deal"]) if promo else "",
                in_stock=in_stock,
                listing_rank=rank,
                page=page,
                rating=round(rng.uniform(3.6, 4.8), 1),
                review_count=rng.randint(20, 5000),
                delivery_fee=rng.choice([0.0, 0.0, 15.0, 25.0]),
                delivery_eta_min=rng.randint(8, 22),
                product_url=url + f"#{rank}",
            ).finalise()

            out.append(rec)
        return out
