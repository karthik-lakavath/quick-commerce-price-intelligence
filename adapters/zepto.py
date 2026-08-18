"""
Zepto adapter (Playwright).

SELECTOR STRATEGY
-----------------
Zepto's CSS classes are generated hashes (`ccJTKY`, `c9OiKy`) that change on
every deploy — useless as selectors. But the site exposes semantic
`data-slot-id` attributes, which are stable and meaningful:

    ProductImageWrapper, SponsorTag, EdlpPrice, ProductName,
    PackSize, Attributes, RatingInformation, SystemTag

Everything below is built on those. If this adapter breaks, check whether the
slot names changed before touching anything else.

Cards are located via `a[href*="/pvid/"]` — every tile links to its product
page, and the pvid UUID doubles as a stable SKU id, which is far better than
matching on product names.

Install:  pip install playwright && playwright install chromium
"""

from __future__ import annotations

import atexit
import json
import logging
import re
import time

import browser
import pathlib

from adapters.base import BaseAdapter
from schema import PriceRecord

log = logging.getLogger("zepto")

PROFILE_DIR = ".pw-profile-zepto"

# Zepto shows the resolved MUNICIPAL WARD ("Ward 180"), never the locality name
# you searched for. So "is the header already correct?" cannot be answered by
# looking for "Tharamani" in it — that check is false even when the location is
# right, which makes the adapter try to change an already-correct location,
# see nothing change, and refuse to collect.
#
# Remembering pincode -> ward across runs fixes it: on the next run we know
# 600113 means Ward 180 and can exit early.
LOCATION_MAP = pathlib.Path(__file__).resolve().parent.parent / ".location_map.json"


def _load_map() -> dict:
    try:
        return json.loads(LOCATION_MAP.read_text())
    except Exception:
        return {}


def _save_map(data: dict) -> None:
    try:
        LOCATION_MAP.write_text(json.dumps(data, indent=2))
    except Exception:
        pass


class ZeptoAdapter(BaseAdapter):
    platform_id = "zepto"

    # -- category URLs: browse to each one once and paste the URL here -----
    CATEGORY_URLS: dict[str, str] = {
        # fresh; genuine daily price movement
        "fresh_produce": "https://www.zepto.com/cn/fruits-vegetables/fruits-vegetables/cid/64374cfe-d06f-4a01-898e-c07c46462c36/scid/e78a8422-5f20-4e4b-9a9f-22a0e53962e3",
        # staple, frequent purchase
        "dairy_bread_eggs": "https://www.zepto.com/cn/dairy-bread-eggs/dairy-bread-eggs/cid/4b938e02-7bde-4479-bc0a-2b54cb6bd5f5/scid/22964a2b-0439-4236-9950-0d71b532b243",
        # atta/rice/dal/oil - expect INELASTIC
        "staples_oils": "https://www.zepto.com/cn/atta-rice-oil-dals/atta-rice-oil-dals/cid/2f7190d0-7c40-458b-b450-9a1006db3d95/scid/2b5e863c-9497-46ae-a7e9-85f6ef7380da",
        # mid
        "masala_dryfruits": "https://www.zepto.com/cn/masala-dry-fruits-more/masala-dry-fruits-more/cid/0c2ccf87-e32c-4438-9560-8d9488fc73e0/scid/8b44cef2-1bab-407e-aadd-29254e6778fa",
        # mid
        "breakfast_sauces": "https://www.zepto.com/cn/breakfast-sauces/breakfast-sauces/cid/f804bccc-c565-4879-b6ab-1b964bb1ed41/scid/c07e4c22-d076-45b0-9c73-92c117956810",
        # mid
        "packaged_food": "https://www.zepto.com/cn/packaged-food/packaged-food/cid/5736ad99-f589-4d58-a24b-a12222320a37/scid/dbb39a86-256b-4664-81ed-6668418a5436",
        # habitual - expect inelastic
        "tea_coffee": "https://www.zepto.com/cn/tea-coffee-more/tea-coffee-more/cid/d7e98d87-6850-4cf9-a37c-e4fa34ae302c/scid/e6763c2d-0bf3-4332-82e4-0c8df1c94cad",
        # impulse - expect ELASTIC
        "ice_cream": "https://www.zepto.com/cn/ice-creams-more/ice-creams-more/cid/65ee1b69-4e24-45b9-ac84-aace3c0854d8/scid/21c1011a-c677-4007-ac20-abc1542cb89c",
        # mid
        "frozen_food": "https://www.zepto.com/cn/frozen-food/frozen-food/cid/aae1447d-1403-4a5c-a65f-bcb3afb93b5e/scid/dd3fd11a-5ed1-40a9-8e3c-edf3b82e7d32",
        # impulse - expect ELASTIC
        "sweet_cravings": "https://www.zepto.com/cn/sweet-cravings/sweet-cravings/cid/adab2f81-7140-4fe9-b8cf-3d809f40e38a/scid/ca984d2d-70b8-464c-b182-41aa328b3d4b",
        # impulse - expect ELASTIC
        "beverages": "https://www.zepto.com/cn/cold-drinks-juices/cold-drinks-juices/cid/947a72ae-b371-45cb-ad3a-778c05b64399/scid/7dceec53-78f9-4f06-83d7-c8edd9c2f71a",
        # impulse - expect ELASTIC
        "munchies": "https://www.zepto.com/cn/munchies/munchies/cid/d2c2a144-43cd-43e5-b308-92628fa68596/scid/d648ea7c-18f0-4178-a202-4751811b086b",
        # impulse/habitual mix
        "biscuits": "https://www.zepto.com/cn/biscuits/biscuits/cid/2552acf2-2f77-4714-adc8-e505de3985db/scid/3a10723e-ba14-4e5c-bdeb-a4dce2c1bec4",
        # necessity - expect very INELASTIC
        "baby_care": "https://www.zepto.com/cn/baby-care/baby-care/cid/0118c4f5-750c-4929-a734-b4ef454e265b/scid/b998e39c-6948-42f2-84bb-947f07f2ceca",
        # planned - mid
        "cleaning": "https://www.zepto.com/cn/cleaning-essentials/cleaning-essentials/cid/1a7e46a8-e627-450f-8960-490b550eeee6/scid/3b8d9db5-1953-4593-b4ce-8593f6fbd67a",
        # necessity - inelastic
        "pet_care": "https://www.zepto.com/cn/pet-care/pet-care/cid/13831a81-e0d5-4939-9650-df2413e7aead/scid/8f39b80f-2682-4038-befa-c0001465647d",
        # brand-loyal - inelastic
        "hair_care": "https://www.zepto.com/cn/bath-body/shampoo-conditioner/cid/26e64367-19ad-4f80-a763-42599d4215ee/scid/cbc00f48-d856-4900-ad3e-859f332f199b",
        # discretionary - ELASTIC
        "makeup_beauty": "https://www.zepto.com/cn/makeup-beauty/top-picks/cid/2e5eae34-1666-4ddc-8903-76e6547f72e4/scid/e64390a2-eaaa-4f23-b1a6-422df5e2af60",
        # mid
        "home_needs": "https://www.zepto.com/cn/home-needs/top-picks/cid/ac7b3ee1-98cb-48b8-8c62-27f47b4185a2/scid/e23f3966-4135-4aa2-88ca-0baa7dce1e68",
        # necessity - inelastic
        "feminine_hygiene": "https://www.zepto.com/cn/hygiene-grooming/feminine-hygiene/cid/875671b0-ec18-42c7-9749-c2cf165509fa/scid/1774e2ec-d3e9-4387-bf8b-661bacf44f1b",
    }

    # -- selectors (data-slot-id based; stable across deploys) -------------
    SEL_CARD      = 'a[href*="/pvid/"]'
    SEL_NAME      = '[data-slot-id="ProductName"]'
    SEL_PACK      = '[data-slot-id="PackSize"]'
    SEL_PRICE_BOX = '[data-slot-id="EdlpPrice"]'
    SEL_SPONSOR   = '[data-slot-id="SponsorTag"]'
    SEL_SYSTEMTAG = '[data-slot-id="SystemTag"]'
    SEL_RATING    = '[data-slot-id="RatingInformation"]'
    SEL_ATTRS     = '[data-slot-id="Attributes"]'

    # location flow — all confirmed from the live DOM
    SEL_ADDRESS_BUTTON  = '[data-testid="user-address"]'
    SEL_ADDRESS_MODAL   = '[data-testid="address-modal"]'
    # NOTE: data-testid="address-search-input" is a WRAPPER div, not the field.
    # Target the real <input> inside it; placeholder is the sturdiest fallback.
    SEL_LOCATION_INPUT  = ('[data-testid="address-search-input"] input, '
                           'input[placeholder="Search a new address"], '
                           'input[placeholder*="address" i]')
    SEL_SAVED_LIST      = '[data-testid="saved-address-list"]'
    SEL_ADDRESS_ITEM    = '[data-testid="address-item"]'
    # Search suggestions may reuse address-item or use their own id; try both.
    SEL_SEARCH_RESULT   = '[data-testid="address-search-item"], [data-testid="address-item"]'
    # After picking a suggestion Zepto often shows a map with a confirm button.
    CONFIRM_TEXTS       = ("confirm & continue", "confirm and continue",
                           "confirm location", "confirm", "save address", "continue")

    OOS_PATTERNS = re.compile(r"out of stock|sold out|notify me", re.I)

    # Hard ceiling on the whole location flow. Without it a single stuck
    # element can burn several minutes per pincode, and with 3 pincodes x 2
    # platforms that is most of a snapshot window spent on nothing.
    _LOCATION_BUDGET_MS = 60000

    # A lazy feed pauses between batches; quitting on the first stall caps
    # collection far below what the page actually holds.
    SCROLL_PATIENCE = 4          # consecutive no-growth rounds before stopping
    STALL_PAUSE = 2.5            # wait longer once growth has stalled
    MAX_SCROLLS = 40
    SCROLL_PAUSE = 1.5
    MAX_TILES = 400

    # Zepto serves ~32 products per /scid/ URL — that is a page size, not an
    # inventory, and no amount of scrolling gets past it. Each category is
    # partitioned into subcategories (fruits-vegetables alone has 14), so real
    # coverage means visiting them.
    #
    # The subcategory links are discovered from the category page rather than
    # hardcoded: they change as Zepto reorganises, and maintaining ~100 URLs by
    # hand would rot within weeks.
    MAX_SUBCATEGORIES = 6        # per category, per run. Raise for coverage,
                                 # lower for runtime — each one is a page load.

    # pincode -> resolved Zepto service area, filled in during the run
    _resolved: dict[str, str] = {}

    # ---------------------------------------------------------------------
    def listing_urls(self, pincode, category):
        url = self.CATEGORY_URLS.get(category["id"])
        return [url] if url else []

    def collect(self, pincode, category):
        """
        Collect one (pincode, category).

        The runner calls this once per combination, but the browser and the
        chosen location are reused across calls: relaunching Chromium and
        redoing the address flow for all 60 combinations wasted most of the
        runtime and hammered Zepto's homepage 60 times for no reason. The
        browser is created once, the location is set once per pincode, and both
        persist until the process exits.
        """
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

        # Subcategories overlap ("top-picks" repeats items from elsewhere), so
        # dedupe across the whole category rather than per page — otherwise the
        # same product is written several times per snapshot.
        records, seen = [], set()
        try:
            for seed in urls:
                self.fetcher._wait_turn()
                page.goto(seed, wait_until="domcontentloaded", timeout=45000)
                try:
                    page.wait_for_selector(self.SEL_CARD, timeout=20000)
                except Exception:
                    log.warning("no product tiles on %s", seed)
                    continue

                for url in self._discover_subcategories(page, seed):
                    if url != seed:
                        self.fetcher._wait_turn()
                        page.goto(url, wait_until="domcontentloaded", timeout=45000)
                        try:
                            page.wait_for_selector(self.SEL_CARD, timeout=15000)
                        except Exception:
                            continue
                    self._scroll(page)
                    for rec in self._parse(page, pincode, category, url):
                        if rec.sku_id in seen:
                            continue
                        seen.add(rec.sku_id)
                        records.append(rec)
        except Exception as e:
            log.exception("collect failed (%s/%s): %s", pincode["code"], category["id"], e)

        if records:
            log.info("%s %s -> %d unique products across subcategories",
                     pincode["code"], category["id"], len(records))
        return records

    # -- browser lifecycle -------------------------------------------------
    _pw = None
    _ctx = None
    _page = None
    _current_pincode = None
    _failed_pincodes: set = set()

    # Set to True once the persistent-browser path is known to fail in this
    # environment; every later call then uses the per-call fallback.
    _reuse_unavailable = False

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
    def _ctx_args(self) -> dict:
        return dict(
            user_data_dir=PROFILE_DIR,
            headless=True,
            user_agent=self.fetcher.ua,
            locale="en-IN",
            viewport={"width": 1440, "height": 900},
        )

    def _collect_fallback(self, pincode, category, urls):
        """
        Intentionally a no-op. Starting a second sync_playwright() is exactly
        what broke multi-platform runs, so there is nothing to fall back TO —
        the shared instance is the only path.
        """
        log.error("no browser available for %s; skipping", self.platform_id)
        return []
    @classmethod
    def _shutdown(cls):
        """Contexts are closed centrally by browser.shutdown() at exit."""
        cls._ctx = cls._pw = cls._page = None
    def _ensure_location(self, page, pincode) -> bool:
        """Set the location only when the pincode actually changes."""
        code = pincode["code"]
        if code in self._failed_pincodes:
            return False
        if self._current_pincode == code:
            return True

        if self._set_location(page, pincode):
            type(self)._current_pincode = code
            return True

        # Remember the failure so we don't retry it for all 20 categories.
        log.warning("location not confirmed for %s — skipping this pincode for "
                    "the rest of the run rather than mislabelling prices", code)
        self._failed_pincodes.add(code)
        type(self)._current_pincode = None
        return False

    # ---------------------------------------------------------------------
    def _set_location(self, page, pincode) -> bool:
        """
        Set delivery location so prices resolve to the right dark store.

        Two strategies, in order:
          1. Click a SAVED address whose text matches the target. Most reliable —
             no typing, no autocomplete race.
          2. Type into the address search box and click the first suggestion.

        Returns True only when the header address actually CHANGED to something
        matching the target. Collecting one store's prices under four pincode
        labels would manufacture a fake dispersion finding, so this verifies.
        """
        code = pincode["code"]
        target = (pincode.get("label") or code).strip()
        needle = target.lower().split()[0] if target else code

        try:
            page.goto("https://www.zepto.com/", wait_until="domcontentloaded", timeout=45000)
            page.wait_for_timeout(3000)

            current = self._current_address(page)
            known = _load_map().get(f"{self.platform_id}:{code}")
            if known and _area(current) == known:
                log.info("location %s already set to %r (remembered)", code, known)
                self._resolved[code] = known
                return True

            if self._matches(current, needle):
                log.info("location already correct: %s", self._current_address(page))
                return True

            btn = page.query_selector(self.SEL_ADDRESS_BUTTON)
            if not btn:
                log.warning("address button not found")
                return False
            btn.click()
            page.wait_for_selector(self.SEL_ADDRESS_MODAL, timeout=10000)
            page.wait_for_timeout(1200)

            before = self._current_address(page)

            if self._click_saved(page, needle) or self._search_address(page, target, needle):
                page.wait_for_timeout(2000)
                self._confirm_if_needed(page)
                page.wait_for_timeout(3000)
                after = self._current_address(page)
                return self._verify(pincode, before, after, needle)

            log.warning("could not select an address for %r", target)
            return False

        except Exception as e:
            log.warning("location flow failed for %s: %s", pincode["code"], e)
            return False

    def _verify(self, pincode, before: str, after: str, needle: str) -> bool:
        """
        Confirm the store actually changed.

        Zepto normalises whatever you pick into a municipal ward ("Ward 184 –
        Ward 184, Chennai"), so the locality name you searched for will NOT
        appear in the header. Matching on it fails even when everything worked.

        What matters is that each pincode resolves to a DISTINCT service area —
        that area is Zepto's own dark-store catchment, and it is the real unit
        prices vary across. So we record it and check for collisions instead.
        """
        code = pincode["code"]
        if not after:
            log.warning("no address shown after selection for %s", code)
            return False

        area = _area(after)

        # If the header never changed, the click almost certainly did not
        # register and we are still looking at the PREVIOUS pincode's store.
        # A persistent browser profile makes this easy to miss: the stale
        # address is already there and looks like a valid result. Accepting it
        # would label one store's prices with another area's name, which is
        # exactly the corruption this check exists to prevent.
        known = _load_map().get(f"{self.platform_id}:{code}")
        if known and area == known:
            self._resolved[code] = area
            log.info("location %s -> %r (matches remembered ward)", code, area)
            return True

        if before and _area(before) == area and not self._matches(after, needle):
            log.warning("%s: address unchanged (%r) and does not match %r — the "
                        "selection did not take. Refusing rather than labelling "
                        "the previous store's prices as %s.",
                        code, area, needle, code)
            return False

        clash = [c for c, a in self._resolved.items() if a == area and c != code]
        if clash:
            log.warning("%s resolved to %r, same area as %s — these are the SAME "
                        "dark store; drop one or pick a more distant address",
                        code, area, ", ".join(clash))
            return False

        self._resolved[code] = area
        m = _load_map()
        m[f"{self.platform_id}:{code}"] = area
        _save_map(m)
        log.info("location %s -> %r (confirmed, remembered)", code, area)
        return True

    def _confirm_if_needed(self, page) -> None:
        """
        Dismiss the map / 'Confirm & Continue' step that follows address
        selection. Harmless when the step doesn't appear.
        """
        for _ in range(2):
            clicked = False
            for btn in page.query_selector_all("button"):
                try:
                    if not btn.is_visible():
                        continue
                    label = (btn.inner_text() or "").strip().lower()
                except Exception:
                    continue
                if label and any(t in label for t in self.CONFIRM_TEXTS):
                    log.info("clicking confirm step: %r", label[:40])
                    try:
                        btn.click()
                        page.wait_for_timeout(2000)
                        clicked = True
                        break
                    except Exception:
                        pass
            if not clicked:
                return

    @staticmethod
    def _matches(text: str, needle: str) -> bool:
        return bool(text) and needle in text.lower()

    def _click_saved(self, page, needle: str) -> bool:
        """Strategy 1: pick from already-saved addresses."""
        items = page.query_selector_all(self.SEL_ADDRESS_ITEM)
        for it in items:
            try:
                label = it.inner_text().strip()
            except Exception:
                continue
            if self._matches(label, needle):
                log.info("using saved address: %s", label.replace("\n", " / ")[:70])
                it.click()
                return True
        if items:
            log.info("%d saved addresses, none matching %r", len(items), needle)
        return False

    def _search_address(self, page, target: str, needle: str) -> bool:
        """
        Strategy 2: type and pick a suggestion.

        Uses type() with a per-keystroke delay rather than fill(). React
        autocompletes listen for key events; fill() sets the value directly and
        often never triggers the suggestion fetch.
        """
        box = page.query_selector(self.SEL_LOCATION_INPUT)
        if not box:
            log.warning("address search input not found")
            return False

        try:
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
        except Exception as e:
            log.warning("could not type into address field: %s", e)
            return False
        page.wait_for_timeout(1000)

        try:
            page.wait_for_selector(self.SEL_SEARCH_RESULT, timeout=8000)
        except Exception:
            log.warning("no suggestions for %r", target)
            return False
        page.wait_for_timeout(800)

        results = page.query_selector_all(self.SEL_SEARCH_RESULT)
        for r in results:
            try:
                if self._matches(r.inner_text(), needle):
                    r.click()
                    return True
            except Exception:
                continue

        if results:
            log.info("no exact match in %d suggestions — taking the first", len(results))
            results[0].click()
            return True
        return False

    def _current_address(self, page) -> str:
        el = page.query_selector(self.SEL_ADDRESS_BUTTON)
        return el.inner_text().strip() if el else ""

    def _discover_subcategories(self, page, seed_url: str) -> list[str]:
        """
        Find sibling /scid/ URLs under the same category id.

        Returns the seed first, then up to MAX_SUBCATEGORIES - 1 others. Links
        are filtered to the same cid so we stay inside the category, and
        deduplicated on scid because Zepto renders the same subcategory under
        several display names.
        """
        m = re.search(r"/cid/([0-9a-f-]+)/", seed_url)
        if not m:
            return [seed_url]
        cid = m.group(1)

        try:
            hrefs = page.evaluate(
                """() => [...document.querySelectorAll('a[href*="/scid/"]')]
                          .map(a => a.getAttribute('href'))""")
        except Exception:
            return [seed_url]

        seen_scid, urls = set(), []
        seed_scid = re.search(r"/scid/([0-9a-f-]+)", seed_url)
        if seed_scid:
            seen_scid.add(seed_scid.group(1))

        for h in hrefs or []:
            if not h or cid not in h:
                continue
            sc = re.search(r"/scid/([0-9a-f-]+)", h)
            if not sc or sc.group(1) in seen_scid:
                continue
            seen_scid.add(sc.group(1))
            urls.append("https://www.zepto.com" + h if h.startswith("/") else h)

        picked = [seed_url] + urls[: max(0, self.MAX_SUBCATEGORIES - 1)]
        if len(picked) > 1:
            log.info("discovered %d subcategories (of %d found)",
                     len(picked), len(urls) + 1)
        return picked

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
    # ---------------------------------------------------------------------
    def _parse(self, page, pincode, category, url) -> list[PriceRecord]:
        cards = page.query_selector_all(self.SEL_CARD)
        if not cards:
            log.warning("0 cards on %s", url)
            return []

        out, seen = [], set()
        for rank, card in enumerate(cards, start=1):
            def txt(sel):
                el = card.query_selector(sel)
                return el.inner_text().strip() if el else ""

            name = txt(self.SEL_NAME)
            if not name:
                continue

            href = card.get_attribute("href") or ""
            sku_id = _pvid(href)
            if sku_id and sku_id in seen:      # same product twice in one grid
                continue
            seen.add(sku_id)

            selling, mrp = self._prices(card)
            body = card.inner_text()
            oos = bool(self.OOS_PATTERNS.search(body)) or selling is None

            rec = PriceRecord(
                platform=self.platform_id,
                pincode=pincode["code"],
                city=pincode.get("city", ""),
                store_label=pincode.get("label", ""),
                sku_id=sku_id or name,
                sku_name=name,
                brand=_brand(name),
                category=category["id"],
                subcategory=category.get("label", ""),
                pack_text=txt(self.SEL_PACK),
                selling_price=None if oos else selling,
                mrp=mrp,
                promo_tag=txt(self.SEL_SYSTEMTAG),
                in_stock=0 if oos else 1,
                listing_rank=rank,
                page=1,
                rating=_rating(txt(self.SEL_RATING)),
                is_sponsored=1 if card.query_selector(self.SEL_SPONSOR) else 0,
                product_url=("https://www.zepto.com" + href) if href.startswith("/") else href,
            ).finalise()
            out.append(rec)

        sponsored = sum(r.is_sponsored for r in out)
        log.info("%s %s -> %d tiles (%d sponsored)",
                 pincode["code"], category["id"], len(out), sponsored)
        return out

    def _prices(self, card):
        """
        EdlpPrice holds one or two spans:
            discounted -> [selling, mrp]   e.g. ₹89, ₹99
            full price -> [selling]
        Never assume two are present.
        """
        box = card.query_selector(self.SEL_PRICE_BOX)
        if not box:
            return None, None

        vals = [_money(s.inner_text()) for s in box.query_selector_all("span")]
        vals = [v for v in vals if v is not None]

        if not vals:
            return None, None
        if len(vals) == 1:
            return vals[0], None

        # Order defensively rather than trusting DOM position.
        return min(vals[0], vals[1]), max(vals[0], vals[1])

    def parse_listing(self, html, pincode, category, url, page):
        return []      # unused: this adapter reads a live DOM


# ---------------------------------------------------------------------------
def _money(s: str):
    if not s:
        return None
    cleaned = "".join(ch for ch in s if ch.isdigit() or ch == ".")
    try:
        return float(cleaned) if cleaned else None
    except ValueError:
        return None


def _area(addr: str) -> str:
    """'Ward 184 - Ward 184, Chennai, Tamil Nadu' -> 'Ward 184'"""
    if not addr:
        return ""
    first = addr.replace("\n", " ").split("-")[0].split(",")[0]
    return " ".join(first.split()).strip()


def _pvid(href: str) -> str:
    m = re.search(r"/pvid/([0-9a-fA-F-]{8,})", href or "")
    return m.group(1) if m else ""


def _rating(s: str):
    m = re.search(r"(\d(?:\.\d)?)", s or "")
    return float(m.group(1)) if m else None


def _brand(name: str) -> str:
    """First token, minus a possessive. 'Kellogg's Chocos' -> 'Kelloggs'."""
    if not name:
        return ""
    return name.split()[0].replace("'", "").replace("\u2019", "")
