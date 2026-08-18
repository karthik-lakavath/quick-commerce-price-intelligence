"""
Shared Playwright instance.

Playwright's sync API allows exactly ONE running instance per process. With one
adapter that is invisible; with two it breaks the second one:

    Zepto starts Playwright and keeps it open for the run
    Blinkit calls sync_playwright().start()  ->  "Sync API inside the asyncio
                                                  loop" and the whole platform
                                                  collects nothing

Falling back to `with sync_playwright()` fails identically, because the problem
is the second instance, not how it was created.

So the instance lives here and every adapter borrows it. Contexts stay separate
— each platform keeps its own profile directory, cookies and saved location —
only the underlying driver is shared.
"""

from __future__ import annotations

import atexit
import logging

log = logging.getLogger("browser")

_pw = None
_contexts: list = []


def get_playwright():
    """Start Playwright once; return the same instance thereafter."""
    global _pw
    if _pw is not None:
        return _pw
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        log.error("playwright missing: pip install playwright && playwright install chromium")
        return None

    try:
        _pw = sync_playwright().start()
        atexit.register(shutdown)
        log.info("playwright started (shared across adapters)")
    except Exception as e:
        log.error("could not start playwright: %s", str(e).splitlines()[0])
        _pw = None
    return _pw


def launch_context(**kwargs):
    """
    Launch a persistent context on the shared instance.

    Returns None if Playwright is unavailable, so callers can skip cleanly
    rather than raising mid-run.
    """
    pw = get_playwright()
    if pw is None:
        return None
    try:
        ctx = pw.chromium.launch_persistent_context(**kwargs)
    except Exception as e:
        log.error("could not launch browser context: %s", str(e).splitlines()[0])
        return None
    _contexts.append(ctx)
    return ctx


def shutdown():
    """Close every context, then stop Playwright. Safe to call more than once."""
    global _pw
    while _contexts:
        ctx = _contexts.pop()
        try:
            ctx.close()
        except Exception:
            pass
    if _pw is not None:
        try:
            _pw.stop()
        except Exception:
            pass
        _pw = None
