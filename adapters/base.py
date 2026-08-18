"""
Adapter interface.

One adapter per platform. The runner, storage, pacing, validation and logging
are all shared — an adapter only has to answer two questions:

    1. Which URLs do I need for this (pincode, category)?
    2. Given a page's HTML, what PriceRecords are on it?

Keep it that small. When a platform changes its markup you edit ~20 lines,
not the pipeline.
"""

from __future__ import annotations

from abc import ABC, abstractmethod

from schema import PriceRecord


class BaseAdapter(ABC):
    platform_id: str = "base"

    def __init__(self, config: dict, fetcher):
        self.config = config
        self.fetcher = fetcher

    # ------------------------------------------------------------------
    @abstractmethod
    def listing_urls(self, pincode: dict, category: dict) -> list[str]:
        """URLs to visit for this pincode/category. Usually paginated."""

    @abstractmethod
    def parse_listing(self, html: str, pincode: dict, category: dict,
                      url: str, page: int) -> list[PriceRecord]:
        """Extract records from one listing page."""

    # ------------------------------------------------------------------
    def set_location(self, pincode: dict) -> bool:
        """
        Optional hook. Most quick-commerce sites need a location set before
        prices resolve to a dark store. Implement per platform if the site
        exposes this through a normal public request; return True on success.

        Return True by default so adapters that don't need it just work.
        """
        return True

    def collect(self, pincode: dict, category: dict) -> list[PriceRecord]:
        """Shared driver. Adapters rarely need to override this."""
        if not self.set_location(pincode):
            return []

        out: list[PriceRecord] = []
        for page, url in enumerate(self.listing_urls(pincode, category), start=1):
            html = self.fetcher.get(url)
            if not html:
                break                       # blocked, 404, or robots — stop this branch
            recs = self.parse_listing(html, pincode, category, url, page)
            if not recs:
                break                       # ran out of results
            out.extend(recs)
        return out
