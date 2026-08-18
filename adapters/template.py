"""
Template adapter — copy this per platform.

WHAT YOU DO BEFORE EDITING THIS FILE
------------------------------------
1. Open <platform>/robots.txt in a browser. Read it. If the category/listing
   paths you want are disallowed, stop — pick a different platform. The fetcher
   enforces this anyway, but knowing up front saves you an afternoon.
2. Check the site's terms of use. These platforms generally restrict automated
   collection; keep any collection modest, personal, and non-redistributed.
3. Open a category page with devtools and find the repeating product card.
   Note the class names for: name, brand, pack size, price, MRP, promo badge,
   out-of-stock state.
4. Check whether the page is server-rendered. View-source, then Ctrl-F a product
   name. Present in raw HTML -> requests + BeautifulSoup is enough. Absent ->
   the page is JS-rendered and you need Playwright (see note at the bottom).

Then fill in the three marked sections below.
"""

from __future__ import annotations

from bs4 import BeautifulSoup  # pip install beautifulsoup4

from adapters.base import BaseAdapter
from schema import PriceRecord


class TemplateAdapter(BaseAdapter):
    platform_id = "template"          # <- set to 'blinkit' / 'zepto' / etc.

    # -- 1. category slugs ------------------------------------------------
    # Map your config category ids to this platform's URL slugs.
    CATEGORY_SLUGS: dict[str, str] = {
        # "snacks": "snacks-munchies",
        # "beverages": "cold-drinks-juices",
    }

    MAX_PAGES = 3                     # keep small; you want breadth, not depth

    # -- 2. URLs ----------------------------------------------------------
    def listing_urls(self, pincode, category):
        slug = self.CATEGORY_SLUGS.get(category["id"])
        if not slug:
            return []
        base = self.config["base_url"]
        # Adjust the pattern to match the real site.
        return [f"{base}/cn/{slug}?page={p}" for p in range(1, self.MAX_PAGES + 1)]

    # -- 3. parsing -------------------------------------------------------
    def parse_listing(self, html, pincode, category, url, page):
        soup = BeautifulSoup(html, "html.parser")
        records = []

        # SELECTOR: the repeating product card
        cards = soup.select("div[data-product-id]")          # <- replace

        for i, card in enumerate(cards, start=1):
            def text(sel):
                el = card.select_one(sel)
                return el.get_text(strip=True) if el else ""

            name = text(".product-name")                     # <- replace
            if not name:
                continue

            rec = PriceRecord(
                platform=self.platform_id,
                pincode=pincode["code"],
                city=pincode.get("city", ""),
                store_label=pincode.get("label", ""),
                sku_id=card.get("data-product-id", ""),      # <- replace
                sku_name=name,
                brand=text(".product-brand"),                # <- replace
                category=category["id"],
                subcategory=category.get("label", ""),
                pack_text=text(".product-pack"),             # <- replace
                selling_price=_money(text(".price-current")),# <- replace
                mrp=_money(text(".price-mrp")),              # <- replace
                promo_tag=text(".offer-badge"),              # <- replace
                in_stock=0 if card.select_one(".sold-out") else 1,   # <- replace
                listing_rank=(page - 1) * len(cards) + i,
                page=page,
                product_url=url,
            ).finalise()

            records.append(rec)

        return records


def _money(s: str):
    """'₹1,234.50' -> 1234.5 ; '' -> None"""
    if not s:
        return None
    cleaned = "".join(ch for ch in s if ch.isdigit() or ch == ".")
    try:
        return float(cleaned) if cleaned else None
    except ValueError:
        return None


# ---------------------------------------------------------------------------
# If the site is JS-rendered
# ---------------------------------------------------------------------------
# Override collect() and use Playwright with a persistent context, keeping the
# same pacing discipline:
#
#   from playwright.sync_api import sync_playwright
#
#   def collect(self, pincode, category):
#       with sync_playwright() as pw:
#           ctx = pw.chromium.launch_persistent_context(
#               user_data_dir=".pw-profile", headless=True,
#               user_agent=self.fetcher.ua)
#           page = ctx.new_page()
#           for url in self.listing_urls(pincode, category):
#               self.fetcher._wait_turn()          # keep the rate limit
#               page.goto(url, wait_until="networkidle")
#               html = page.content()
#               ...
#           ctx.close()
#
# Same rules apply: robots.txt first, slow pacing, public pages, no login.
