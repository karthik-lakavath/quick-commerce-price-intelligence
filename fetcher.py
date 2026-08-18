"""
Polite HTTP fetching.

Design rules baked in here on purpose:
  - robots.txt is consulted and obeyed. If it disallows a path, we do not fetch it.
  - Hard rate limit, plus random jitter, so traffic never looks like a flood.
  - Within-run cache, so the same URL is never fetched twice in one snapshot.
  - Identifiable User-Agent with a contact address.
  - No login, no auth, no anti-bot circumvention. Public pages only.

If a platform blocks you, treat that as an answer, not an obstacle: swap it for
one with an accessible public catalogue. A fragile scraper is worth less than a
clean dataset from a cooperative source.
"""

from __future__ import annotations

import fnmatch
import logging
import random
import re
import time
import urllib.robotparser as robotparser
from typing import Optional
from urllib.parse import urlparse

import requests

log = logging.getLogger("fetcher")


class PoliteFetcher:
    def __init__(self, politeness: dict):
        p = politeness
        self.rpm = int(p.get("requests_per_minute", 6))
        self.min_interval = 60.0 / max(self.rpm, 1)
        self.jitter = tuple(p.get("jitter_seconds", [2.0, 6.0]))
        self.max_retries = int(p.get("max_retries", 2))
        self.backoff = float(p.get("backoff_seconds", 30))
        self.respect_robots = bool(p.get("respect_robots", True))
        self.ua = p.get("user_agent", "academic-price-research/0.1")

        self._last_request_at = 0.0
        self._cache: dict[str, str] = {}
        self._robots: dict[str, Optional[robotparser.RobotFileParser]] = {}
        self._wildcard_rules: dict[str, list[str]] = {}
        self._blocked: set[str] = set()

        self.session = requests.Session()
        self.session.headers.update({
            "User-Agent": self.ua,
            "Accept-Language": "en-IN,en;q=0.9",
        })

        self.stats = {"fetched": 0, "cached": 0, "blocked": 0, "failed": 0}

    # -- robots ------------------------------------------------------------

    def _robots_for(self, url: str) -> Optional[robotparser.RobotFileParser]:
        parts = urlparse(url)
        origin = f"{parts.scheme}://{parts.netloc}"
        if origin in self._robots:
            return self._robots[origin]

        rp = robotparser.RobotFileParser()
        rp.set_url(f"{origin}/robots.txt")

        # Fetch through our own session rather than rp.read().
        #
        # rp.read() uses urllib's default "Python-urllib/3.x" user agent, which
        # some sites reject outright. The file then looks unreadable, we fail
        # closed, and a perfectly permitted path gets skipped. Fetching with our
        # own declared, identifiable UA is both more accurate and more honest:
        # we are checking the rules as the client we actually are.
        try:
            r = self.session.get(f"{origin}/robots.txt", timeout=20)
            if r.status_code == 200:
                rp.parse(r.text.splitlines())
                self._wildcard_rules[origin] = _disallow_patterns(r.text)
                log.info("robots.txt loaded for %s (%d bytes, %d wildcard rules)",
                         origin, len(r.text), len(self._wildcard_rules[origin]))
            elif r.status_code in (401, 403):
                # Deliberately withheld -> treat as fully disallowed.
                log.warning("robots.txt returned %s for %s — treating as disallowed",
                            r.status_code, origin)
                rp = None
            elif 400 <= r.status_code < 500:
                # No robots.txt published; the standard says everything is allowed.
                log.info("no robots.txt at %s (HTTP %s) — treating as allowed",
                         origin, r.status_code)
                rp.parse([])
            else:
                log.warning("robots.txt HTTP %s for %s — treating as disallowed",
                            r.status_code, origin)
                rp = None
        except Exception as e:
            log.warning("robots.txt unreachable for %s (%s) — treating as disallowed",
                        origin, e)
            rp = None

        self._robots[origin] = rp
        return rp

    def allowed(self, url: str) -> bool:
        """
        Two independent checks; a URL must pass BOTH.

        Python's stdlib robotparser does not honour wildcards: it reads
        'Disallow: /s/*' as a literal path and happily allows /s/search. Relying
        on it alone would fetch paths a site has explicitly closed off. So the
        stdlib result is combined with our own wildcard matcher, and anything
        either one disallows is skipped.
        """
        if not self.respect_robots:
            return True

        rp = self._robots_for(url)
        if rp is None:
            return False                             # fail closed, deliberately
        if not rp.can_fetch(self.ua, url):
            return False

        origin = "{0.scheme}://{0.netloc}".format(urlparse(url))
        path = urlparse(url).path or "/"
        if urlparse(url).query:
            path += "?" + urlparse(url).query

        for pattern in self._wildcard_rules.get(origin, []):
            if _path_matches(pattern, path):
                log.warning("robots.txt rule %r disallows %s", pattern, path)
                return False
        return True

    # -- pacing ------------------------------------------------------------

    def _wait_turn(self) -> None:
        elapsed = time.time() - self._last_request_at
        gap = self.min_interval - elapsed
        if gap > 0:
            time.sleep(gap)
        time.sleep(random.uniform(*self.jitter))
        self._last_request_at = time.time()

    # -- fetch -------------------------------------------------------------

    def get(self, url: str) -> Optional[str]:
        if url in self._cache:
            self.stats["cached"] += 1
            return self._cache[url]

        if url in self._blocked:
            return None

        if not self.allowed(url):
            log.warning("robots.txt disallows %s — skipping", url)
            self._blocked.add(url)
            self.stats["blocked"] += 1
            return None

        for attempt in range(self.max_retries + 1):
            self._wait_turn()
            try:
                r = self.session.get(url, timeout=25)
            except requests.RequestException as e:
                log.warning("request error %s (%s/%s): %s", url, attempt + 1, self.max_retries + 1, e)
                time.sleep(self.backoff)
                continue

            if r.status_code == 200:
                self._cache[url] = r.text
                self.stats["fetched"] += 1
                return r.text

            if r.status_code in (403, 429):
                # Being asked to stop. Stop.
                log.warning("status %s on %s — backing off and giving up on this URL",
                            r.status_code, url)
                self._blocked.add(url)
                self.stats["blocked"] += 1
                time.sleep(self.backoff)
                return None

            log.warning("status %s on %s", r.status_code, url)
            time.sleep(self.backoff)

        self.stats["failed"] += 1
        return None


# ---------------------------------------------------------------------------
# Wildcard-aware robots.txt matching
# ---------------------------------------------------------------------------

def _disallow_patterns(body: str) -> list[str]:
    """
    Collect Disallow patterns that apply to '*' (any) user agent.

    Only the wildcard agent block is read: that is the one that governs a
    general-purpose client like this one.
    """
    patterns, in_star_block = [], False
    for raw in body.splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line or ":" not in line:
            continue
        field, _, value = line.partition(":")
        field, value = field.strip().lower(), value.strip()

        if field == "user-agent":
            in_star_block = (value == "*")
        elif field == "disallow" and in_star_block and value:
            patterns.append(value)
    return patterns


def _path_matches(pattern: str, path: str) -> bool:
    """
    Match a robots.txt path pattern, honouring '*' (any run of characters) and
    '$' (end of URL), per the widely-followed Google specification.
    """
    anchored_end = pattern.endswith("$")
    if anchored_end:
        pattern = pattern[:-1]

    regex = "".join(".*" if ch == "*" else re.escape(ch) for ch in pattern)
    regex = "^" + regex + ("$" if anchored_end else "")
    try:
        return re.search(regex, path) is not None
    except re.error:
        return path.startswith(pattern.split("*")[0])
