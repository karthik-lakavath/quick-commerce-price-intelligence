#!/usr/bin/env python3
"""
Capture Instamart's location UI automatically.

    python tools/debug_instamart_location.py
    python tools/debug_instamart_location.py Velachery

Opens a visible browser, reports whatever screen Instamart actually shows, and
if it can reach the address search, types a query and dumps the suggestion DOM
while the modal is still open.

Doing this by hand is awkward: the modal closes as soon as focus moves, so
opening devtools at the right moment is a coin flip.

NOTE ON PROFILES: a fresh browser profile has no saved location, so Instamart
shows a first-visit gate instead of the normal homepage. That is the state the
scraper lands in too, which is why the adapter could not find an address bar.
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
QUERY = sys.argv[1] if len(sys.argv) > 1 else "Tharamani"

# No regex in any of the JS below — escaping it through Python's string layers
# is how the previous version broke.
JS_TESTIDS = "els => [...new Set(els.map(e => e.dataset.testid))]"

JS_CLICKABLES = """els => els
    .filter(e => e.innerText && e.offsetParent)
    .slice(0, 25)
    .map(e => (e.dataset.testid || '(no testid)') + ' | ' + e.tagName + ' | '
              + e.innerText.split('\\n').join(' / ').slice(0, 60))"""

JS_MATCHES = """(els, q) => els
    .filter(e => e.innerText
        && e.innerText.toLowerCase().includes(q.toLowerCase())
        && e.innerText.length < 150
        && e.children.length < 6)
    .slice(-6)
    .map(e => ({
        testid: e.dataset.testid || '',
        tag: e.tagName,
        cls: (e.className || '').toString().slice(0, 50),
        text: e.innerText.split('\\n').join(' / ').slice(0, 80),
        html: e.outerHTML.slice(0, 400)
    }))"""


def show(page, label, selector, js, arg=None):
    print(f"\n=== {label} ===")
    try:
        rows = (page.eval_on_selector_all(selector, js, arg) if arg is not None
                else page.eval_on_selector_all(selector, js))
    except Exception as e:
        print("   (failed:", e, ")")
        return []
    if not rows:
        print("   none")
    for r in rows:
        print("   ", r)
    return rows


def main() -> int:
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print("pip install playwright && playwright install chromium")
        return 1

    with sync_playwright() as pw:
        ctx = pw.chromium.launch_persistent_context(
            user_data_dir=".pw-profile-instamart-debug",
            headless=False,
            locale="en-IN",
            viewport={"width": 1440, "height": 900},
        )
        page = ctx.new_page()
        try:
            print("opening instamart.in ...")
            page.goto("https://instamart.in", wait_until="domcontentloaded", timeout=45000)
            page.wait_for_timeout(5000)

            show(page, "testids on first load", "[data-testid]", JS_TESTIDS)

            if not page.query_selector('[data-testid="address-bar"]'):
                print("\n!! NO ADDRESS BAR — this is the cold-start screen.")
                print("   Instamart wants a location before it shows the site.")
                show(page, "clickable things", "button, [role='button'], a", JS_CLICKABLES)
                print("\n=== inputs ===")
                for i in page.query_selector_all("input"):
                    print("   placeholder:", repr(i.get_attribute("placeholder")))
                print("\nSet a location BY HAND in this window now — the profile")
                print("keeps it, so the next run starts from the normal homepage.")
                print("Browser stays open 90s ...")
                page.wait_for_timeout(90000)
                (ROOT / "debug_instamart.html").write_text(page.content(), encoding="utf-8")
                return 0

            print("\nclicking address bar ...")
            page.click('[data-testid="address-bar"]')
            page.wait_for_timeout(2000)

            sl = page.query_selector('[data-testid="search-location"]')
            if sl:
                print("clicking search-location ...")
                sl.click()
                page.wait_for_timeout(2500)

            inputs = page.query_selector_all("input")
            print(f"\ninputs on page ({len(inputs)}):")
            for i in inputs:
                print("   placeholder:", repr(i.get_attribute("placeholder")))
            if not inputs:
                show(page, "testids with modal open", "[data-testid]", JS_TESTIDS)
                page.wait_for_timeout(60000)
                return 2

            print(f"\ntyping {QUERY!r} ...")
            inputs[-1].click()
            page.keyboard.type(QUERY, delay=120)
            page.wait_for_timeout(4000)

            show(page, "testids with suggestions showing", "[data-testid]", JS_TESTIDS)
            hits = show(page, f"elements mentioning {QUERY!r}",
                        "div, li, button", JS_MATCHES, QUERY)
            if not hits:
                print("   -> no suggestions loaded; try another area name")

            out = ROOT / "debug_instamart.html"
            out.write_text(page.content(), encoding="utf-8")
            print(f"\nfull HTML saved to {out}")
            print("browser stays open 60s ...")
            page.wait_for_timeout(60000)
        finally:
            ctx.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
