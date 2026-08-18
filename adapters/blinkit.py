"""
Blinkit adapter (Playwright).

SELECTOR STRATEGY
-----------------
Blinkit gives us no data-testid or data-slot-id, and its classes are Tailwind
utilities (`tw-text-200`, `tw-font-semibold`) shared across hundreds of
unrelated elements. `data-pf="reset"` is on nearly every node and discriminates
nothing.

So selection is structural instead:

  card   div[role="button"][id]   — the tile carries the numeric PRODUCT ID as
                                    its `id`. The inner ADD button also has
                                    role=button but no id, so requiring [id]
                                    separates them cleanly.
  name   .tw-line-clamp-2         — the name is the only 2-line-clamped text
  pack   .tw-line-clamp-1         — pack size is the 1-line-clamped text
  mrp    .tw-line-through         — struck-through price; this is the key
                                    discriminator, since price and MRP
                                    otherwise share tw-text-200
  price  first ₹ text NOT inside .tw-line-through

The `id` attribute doubles as sku_id, which matters because Blinkit tiles are
not links — there is no product URL to parse an identifier out of.

If this adapter breaks, check whether the tile still exposes `id` before
touching anything else.
"""

from __future__ import annotations

import atexit
import logging
import re
import time

import browser
from adapters.base import BaseAdapter
from schema import PriceRecord

log = logging.getLogger("blinkit")

PROFILE_DIR = ".pw-profile-blinkit"


class BlinkitAdapter(BaseAdapter):
    platform_id = "blinkit"

    # -- category URLs ----------------------------------------------------
    # Browse to each category once and paste the URL from the address bar.
    # Pattern: /cn/<name>/cid/<id>/<id>
    CATEGORY_URLS: dict[str, str] = {
        # Dairy, Bread & Eggs
        "dairy_bread_eggs": "https://blinkit.com/cn/null/cid/14/922",
        # Fruits & Vegetables
        "fresh_produce": "https://blinkit.com/cn/null/cid/1487/1489",
        # Cold Drinks & Juices
        "beverages": "https://blinkit.com/cn/null/cid/332/1102",
        # Snacks & Munchies
        "munchies": "https://blinkit.com/cn/null/cid/1237/940",
        # Breakfast & Instant Food
        "breakfast_sauces": "https://blinkit.com/cn/null/cid/15/954",
        # Sweet Tooth
        "sweet_cravings": "https://blinkit.com/cn/null/cid/9/944",
        # Bakery & Biscuits (broader than Zepto's Biscuits)
        "biscuits": "https://blinkit.com/cn/null/cid/888/28",
        # Tea, Coffee & Milk Drinks
        "tea_coffee": "https://blinkit.com/cn/null/cid/12/957",
        # Atta, Rice & Dal -- NOTE: Blinkit keeps oil in masala_dryfruits
        "staples_oils": "https://blinkit.com/cn/null/cid/16/1165",
        # Masala, Oil & More -- contains the oils Zepto puts in staples_oils
        "masala_dryfruits": "https://blinkit.com/cn/null/cid/1557/50",
        # Baby Care
        "baby_care": "https://blinkit.com/cn/null/cid/7/1000",
        # Cleaning Essentials
        "cleaning": "https://blinkit.com/cn/null/cid/18/986",
        # Personal Care -- much broader than Zepto's Shampoo & Conditioner
        "hair_care": "https://blinkit.com/cn/null/cid/163/696",
        # Pet Care
        "pet_care": "https://blinkit.com/cn/null/cid/5/133",
    }

    # -- selectors --------------------------------------------------------
    SEL_FEED       = '[class*="BffPlpFeedContainer"]'
    SEL_CARD       = 'div[role="button"][id]'
    SEL_NAME       = '.tw-line-clamp-2'
    SEL_PACK       = '.tw-line-clamp-1'
    SEL_MRP        = '.tw-line-through'
    SEL_ETA        = '.tw-uppercase'

    # location flow — derived from the live DOM.
    #
    # Blinkit uses styled-components, so classes look like
    #   LocationSearchList__LocationLabel-sc-93rfr7-2 FUlwF
    # The component-name PREFIX is stable across deploys; the -sc-xxxxx hash and
    # the trailing atom class are regenerated on every build. So match on the
    # prefix with [class*=...] and never on the full class string.
    SEL_LOCATION_BUTTON = ('[class*="LocationBar"], [class*="LocationDropdown"], '
                           '[class*="DownloadAppModal"] ~ div [class*="Location"]')
    SEL_LOCATION_INPUT  = ('input[placeholder*="delivery location" i], '
                           'input[placeholder*="location" i], '
                           'input[name="select-locality"]')
    SEL_LOCATION_RESULT = '[class*="LocationSearchList__LocationLabel"]'

    OOS_PATTERNS = re.compile(r"out of stock|sold out|notify", re.I)
    AD_PATTERNS = re.compile(r"^\s*ad\s*$", re.I)

    # Hard ceiling on the whole location flow. Without it a single stuck
    # element can burn several minutes per pincode, and with 3 pincodes x 2
    # platforms that is most of a snapshot window spent on nothing.
    _LOCATION_BUDGET_MS = 60000

    # A lazy feed pauses between batches; quitting on the first stall caps
    # collection far below what the page actually holds.
    SCROLL_PATIENCE = 4          # consecutive no-growth rounds before stopping
    STALL_PAUSE = 2.5            # wait longer once growth has stalled
    MAX_SCROLLS = 40
    MAX_TILES = 250        # stop; Blinkit's feed keeps loading indefinitely
    SCROLL_PAUSE = 1.5

    _resolved: dict[str, str] = {}
    _pw = _ctx = _page = None
    _current_pincode = None
    _failed_pincodes: set = set()
    _reuse_unavailable = False

    # ---------------------------------------------------------------------
    def listing_urls(self, pincode, category):
        url = self.CATEGORY_URLS.get(category["id"])
        return [url] if url else []

    def collect(self, pincode, category):
        urls = [u for u in self.listing_urls(pincode, category) if self.fetcher.allowed(u)]
        if not urls:
            return []

        page = self._get_page()
        if page is None:
            if self._reuse_unavailable:
                return self._collect_fallback(pincode, category, urls)
            return []

        if not self._ensure_location(page, pincode):
            return []

        return self._collect_with(page, pincode, category, urls)

    def _collect_with(self, page, pincode, category, urls):
        records = []
        try:
            for url in urls:
                self.fetcher._wait_turn()
                page.goto(url, wait_until="domcontentloaded", timeout=45000)
                try:
                    page.wait_for_selector(self.SEL_CARD, timeout=20000)
                except Exception:
                    log.warning("no product tiles on %s", url)
                    continue
                self._scroll(page)
                records.extend(self._parse(page, pincode, category, url))
        except Exception as e:
            log.exception("collect failed (%s/%s): %s",
                          pincode["code"], category["id"], e)
        return records

    # -- browser lifecycle -------------------------------------------------
    def _ctx_args(self) -> dict:
        return dict(
            user_data_dir=PROFILE_DIR,
            headless=True,
            user_agent=self.fetcher.ua,
            locale="en-IN",
            viewport={"width": 1440, "height": 900},
        )

    def _get_page(self):
        """
        Launch this platform's browser once, on the SHARED Playwright instance.

        Each adapter keeps its own persistent context and profile directory, so
        cookies and saved locations stay separate. Only the driver is shared,
        because Playwright's sync API permits exactly ONE instance per process:
        when Zepto starts one and Blinkit starts another, the second dies with
        "Sync API inside the asyncio loop" and that platform collects nothing.
        """
        if self._page is not None:
            return self._page
        if self._reuse_unavailable:
            return None

        ctx = browser.launch_context(**self._ctx_args())
        if ctx is None:
            log.error("no browser available for %s", self.platform_id)
            type(self)._reuse_unavailable = True
            return None

        type(self)._ctx = ctx
        type(self)._page = ctx.new_page()
        log.info("%s browser ready", self.platform_id)
        return self._page
    @classmethod
    def _shutdown(cls):
        """Contexts are closed centrally by browser.shutdown() at exit."""
        cls._ctx = cls._pw = cls._page = None
    def _collect_fallback(self, pincode, category, urls):
        """
        Intentionally a no-op. Starting a second sync_playwright() is exactly
        what broke multi-platform runs, so there is nothing to fall back TO —
        the shared instance is the only path.
        """
        log.error("no browser available for %s; skipping", self.platform_id)
        return []
    # -- location ----------------------------------------------------------
    def _ensure_location(self, page, pincode) -> bool:
        code = pincode["code"]
        if code in self._failed_pincodes:
            return False
        if self._current_pincode == code:
            return True
        if self._set_location(page, pincode):
            type(self)._current_pincode = code
            return True
        log.warning("location not confirmed for %s — skipping this pincode for the "
                    "rest of the run rather than mislabelling prices", code)
        self._failed_pincodes.add(code)
        type(self)._current_pincode = None
        return False

    def _set_location(self, page, pincode) -> bool:
        """
        Set the delivery location.

        THE SELECTORS HERE ARE UNVERIFIED. Run once with headless=False, watch
        where it stalls, and read the real selectors out of devtools — the same
        way the product selectors above were derived.
        """
        target = (pincode.get("label") or pincode["code"]).strip()
        needle = target.lower().split()[0] if target else pincode["code"]
        try:
            page.goto("https://blinkit.com/", wait_until="domcontentloaded", timeout=45000)
            page.wait_for_timeout(3000)

            before = self._current_address(page)
            if self._matches(before, needle):
                log.info("location already correct: %s", before)
                return True

            # Blinkit often opens the location modal automatically on first
            # visit, so only click the header control if the input is absent.
            box = page.query_selector(self.SEL_LOCATION_INPUT)
            if not box:
                btn = page.query_selector(self.SEL_LOCATION_BUTTON)
                if btn:
                    btn.click()
                    page.wait_for_timeout(1500)
                box = page.query_selector(self.SEL_LOCATION_INPUT)

            if not box:
                log.warning("location input not found — is the modal open? "
                            "Check SEL_LOCATION_BUTTON / SEL_LOCATION_INPUT")
                return False

            # Use a LOCATOR, not the ElementHandle we found earlier. A handle
            # points at one DOM node; if React re-renders the modal between
            # finding it and typing (which it does when switching from an
            # already-set location), the node is detached and .type() blocks
            # until timeout. Locators re-resolve on every action.
            try:
                loc = page.locator(self.SEL_LOCATION_INPUT).first
                loc.wait_for(state="visible", timeout=10000)
                loc.click(timeout=8000)
                page.wait_for_timeout(300)
                loc.fill("", timeout=8000)
                loc.type(target, delay=130, timeout=15000)
            except Exception as e:
                log.warning("could not type into location field: %s",
                            str(e).splitlines()[0][:90])
                return False

            try:
                page.wait_for_selector(self.SEL_LOCATION_RESULT, timeout=8000)
            except Exception:
                log.warning("no location suggestions for %r", target)
                return False
            page.wait_for_timeout(800)

            # Prefer an exact-ish match over the first suggestion.
            chosen = None
            for r in page.query_selector_all(self.SEL_LOCATION_RESULT):
                if self._matches(_safe_text(r), needle):
                    chosen = r
                    break
            if chosen is None:
                results = page.query_selector_all(self.SEL_LOCATION_RESULT)
                if not results:
                    return False
                log.info("no exact match for %r — taking first suggestion", target)
                chosen = results[0]

            chosen.click()
            page.wait_for_timeout(3000)

            after = self._current_address(page)
            return self._verify(pincode, before, after, needle)
        except Exception as e:
            log.warning("location flow failed for %s: %s", pincode["code"], e)
            return False

    def _current_address(self, page) -> str:
        el = page.query_selector(self.SEL_LOCATION_BUTTON)
        try:
            return el.inner_text().strip() if el else ""
        except Exception:
            return ""

    def _verify(self, pincode, before, after, needle) -> bool:
        code = pincode["code"]
        if not after:
            log.warning("no address shown after selection for %s", code)
            return False
        area = _area(after)

        if before and _area(before) == area and not self._matches(after, needle):
            log.warning("%s: address unchanged (%r) — selection did not take. "
                        "Refusing rather than labelling another store's prices.",
                        code, area)
            return False

        clash = [c for c, a in self._resolved.items() if a == area and c != code]
        if clash:
            log.warning("%s resolved to %r, same area as %s — same dark store",
                        code, area, ", ".join(clash))
            return False

        self._resolved[code] = area
        log.info("location %s -> %r (confirmed)", code, area)
        return True

    @staticmethod
    def _matches(text: str, needle: str) -> bool:
        return bool(text) and needle in text.lower()

    # -- scraping ----------------------------------------------------------
    def _scroll(self, page) -> None:
        """
        Trigger lazy loading by scrolling the LAST CARD into view.

        Every Zepto category returned exactly 32 products, which is a page size,
        not an inventory. window.scrollBy and mouse.wheel move the window, but
        the feed listens to an intersection observer on its own scroll
        container, so neither fired the next batch and collection was capped at
        page one.

        scrollIntoView on the last tile works regardless of which element
        actually scrolls, which is why it is the reliable way to drive an
        infinite feed.
        """
        sel = self.SEL_CARD
        last, stalls = 0, 0

        for _ in range(self.MAX_SCROLLS):
            try:
                page.evaluate(
                    """(sel) => {
                        const els = document.querySelectorAll(sel);
                        if (els.length) els[els.length - 1].scrollIntoView(
                            {block: 'end', behavior: 'instant'});
                        window.scrollBy(0, 600);
                    }""", sel)
            except Exception:
                page.mouse.wheel(0, 3000)

            time.sleep(self.SCROLL_PAUSE if stalls == 0 else self.STALL_PAUSE)

            try:
                n = page.evaluate("(s) => document.querySelectorAll(s).length", sel)
            except Exception:
                break

            if n > last:
                last, stalls = n, 0
            else:
                stalls += 1
                if stalls >= self.SCROLL_PATIENCE:
                    break
            if last >= self.MAX_TILES:
                log.info("hit tile cap (%d)", self.MAX_TILES)
                break

        log.info("scrolled to %d tiles", last)
    def _parse(self, page, pincode, category, url) -> list[PriceRecord]:
        try:
            raw = page.evaluate(_JS_EXTRACT)
        except Exception as e:
            log.exception("extraction failed on %s: %s", url, e)
            return []
        if not raw:
            log.warning("0 cards on %s", url)
            return []

        out, seen = [], set()
        for item in raw:
            name = (item.get("name") or "").strip()
            if not name:
                continue
            sku_id = (item.get("id") or "").strip()
            if sku_id and sku_id in seen:
                continue
            seen.add(sku_id)

            body = item.get("body") or ""
            oos = bool(self.OOS_PATTERNS.search(body))
            selling, mrp = item.get("selling"), item.get("mrp")

            # A struck-through figure below the current price is not an MRP.
            if selling is not None and mrp is not None and mrp <= selling:
                mrp = None

            rec = PriceRecord(
                platform=self.platform_id,
                pincode=pincode["code"],
                city=pincode.get("city", ""),
                store_label=self._resolved.get(pincode["code"], pincode.get("label", "")),
                sku_id=sku_id or name,
                sku_name=name,
                brand=_brand(name),
                category=category["id"],
                subcategory=category.get("label", ""),
                pack_text=item.get("pack") or "",
                selling_price=None if oos else selling,
                mrp=mrp,
                in_stock=0 if oos else 1,
                listing_rank=item.get("rank"),
                page=1,
                is_sponsored=1 if item.get("ad") else 0,
                delivery_eta_min=_eta_minutes(item.get("eta") or ""),
                product_url=url,
            ).finalise()
            out.append(rec)

        sponsored = sum(r.is_sponsored for r in out)
        log.info("%s %s -> %d tiles (%d sponsored)",
                 pincode["code"], category["id"], len(out), sponsored)
        return out

    def _prices(self, card):
        """Superseded by _JS_EXTRACT, which does this in one browser call."""
        raise NotImplementedError

    def _is_ad(self, card):
        """Superseded by _JS_EXTRACT, which does this in one browser call."""
        raise NotImplementedError

    def parse_listing(self, html, pincode, category, url, page):
        return []      # unused: parses a live DOM


# ---------------------------------------------------------------------------
# Extract every tile in ONE JavaScript call.
#
# The previous version walked each card with query_selector_all and read text
# element by element. Every one of those is an IPC round-trip to the browser,
# and Blinkit loads 200+ tiles per category, so a single category took minutes
# and looked like a hang. This does the whole page in one call.
_JS_EXTRACT = r"""
() => {
  const NBSP = String.fromCharCode(160);
  const txt = el => el ? (el.innerText || '').replace(new RegExp(NBSP, 'g'), ' ').trim() : '';
  const money = s => {
    if (!s) return null;
    const m = s.replace(/,/g, '').match(/[0-9]+(\.[0-9]+)?/);
    return m ? parseFloat(m[0]) : null;
  };

  return [...document.querySelectorAll('div[role="button"][id]')].map((card, i) => {
    const nameEl = card.querySelector('.tw-line-clamp-2');
    const packEl = card.querySelector('.tw-line-clamp-1');
    const mrpEl  = card.querySelector('.tw-line-through');
    const etaEl  = card.querySelector('.tw-uppercase');

    // Selling price: first rupee figure NOT inside the struck-through block.
    let selling = null;
    for (const el of card.querySelectorAll('div, span')) {
      const t = txt(el);
      if (!t.startsWith('\u20B9')) continue;
      if (el.querySelector('.tw-line-through')) continue;
      if ((el.className || '').toString().includes('line-through')) continue;
      if (el.closest('.tw-line-through')) continue;
      selling = money(t);
      if (selling !== null) break;
    }

    const body = (card.innerText || '');
    return {
      id: card.id || '',
      name: txt(nameEl),
      pack: txt(packEl),
      selling: selling,
      mrp: money(txt(mrpEl)),
      eta: txt(etaEl),
      body: body.slice(0, 300),
      ad: /(^|\s)(ad|sponsored)(\s|$)/i.test(body.slice(0, 60)),
      rank: i + 1
    };
  });
}
"""


def _safe_text(el) -> str:
    try:
        return el.inner_text().strip() if el else ""
    except Exception:
        return ""


def _money(s: str):
    if not s:
        return None
    cleaned = "".join(ch for ch in s if ch.isdigit() or ch == ".")
    try:
        return float(cleaned) if cleaned else None
    except ValueError:
        return None


def _eta_minutes(s: str):
    """'14 mins' -> 14. Blinkit shows a per-product ETA; Zepto does not."""
    m = re.search(r"(\d+)\s*min", s or "", re.I)
    return int(m.group(1)) if m else None


def _area(addr: str) -> str:
    if not addr:
        return ""
    first = addr.replace("\n", " ").split("-")[0].split(",")[0]
    return " ".join(first.split()).strip()


def _brand(name: str) -> str:
    if not name:
        return ""
    return name.split()[0].replace("'", "").replace("\u2019", "")
