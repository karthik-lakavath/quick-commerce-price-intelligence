#!/usr/bin/env python3
"""
Check specific URLs against robots.txt, using the exact same logic the scraper
enforces at runtime. Run this BEFORE writing an adapter.

    python tools/check_url.py https://www.zeptonow.com/cn/munchies/cid/xyz
    python tools/check_url.py <url1> <url2> <url3>

With no arguments it checks the sample URLs in SAMPLES below — edit those to
the real category URLs you plan to collect (copy them out of your browser's
address bar, don't guess at the pattern).

Note: robots.txt is one gate, not the only one. A permissive robots.txt does
not override a site's terms of use. Check both.
"""

from __future__ import annotations

import sys
from pathlib import Path

import urllib.request
from urllib.parse import urlparse

import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from fetcher import PoliteFetcher  # noqa: E402

# Replace these with the actual URLs from your browser address bar.
SAMPLES = [
    "https://www.zeptonow.com/",
    "https://blinkit.com/",
    "https://www.swiggy.com/instamart",
]


def _diagnose(url: str, fetcher) -> None:
    """
    Say WHY a URL was blocked.

    'BLOCKED' has two very different causes:
      (a) a robots.txt rule genuinely disallows the path, or
      (b) robots.txt could not be fetched at all, and the fetcher fails closed.

    (a) means pick different paths. (b) is often just the site refusing a
    non-browser User-Agent for robots.txt, and is worth knowing about because
    the remedy is different.
    """
    origin = "{0.scheme}://{0.netloc}".format(urlparse(url))
    robots_url = f"{origin}/robots.txt"

    req = urllib.request.Request(robots_url, headers={"User-Agent": fetcher.ua})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            body = r.read().decode("utf-8", "replace")
            status = r.status
    except Exception as e:
        print(f"          -> robots.txt at {robots_url} could NOT be fetched: {e}")
        print(f"          -> the fetcher fails closed, so this is why it blocked.")
        print(f"          -> open {robots_url} in a browser to see the real rules.")
        return

    path = urlparse(url).path or "/"
    print(f"          -> robots.txt fetched OK (HTTP {status}, {len(body)} bytes)")

    hits = [ln.strip() for ln in body.splitlines()
            if ln.strip().lower().startswith("disallow:")
            and _rule_matches(ln.split(":", 1)[1].strip(), path)]
    if hits:
        print(f"          -> path {path!r} is matched by: {'; '.join(hits[:3])}")
    else:
        print(f"          -> no obvious Disallow matches {path!r}; the rule may be")
        print(f"             under a different User-agent block. Read the file.")


def _rule_matches(rule: str, path: str) -> bool:
    if not rule:
        return False
    prefix = rule.split("*")[0]
    return path.startswith(prefix)


def main() -> int:
    cfg = yaml.safe_load(open(ROOT / "config.yaml", encoding="utf-8"))
    fetcher = PoliteFetcher(cfg["politeness"])

    urls = sys.argv[1:] or SAMPLES
    print(f"user-agent: {fetcher.ua}\n")

    any_blocked = False
    for url in urls:
        try:
            ok = fetcher.allowed(url)
        except Exception as e:
            print(f"  ERROR   {url}\n          ({e})")
            any_blocked = True
            continue

        print(f"  {'ALLOWED' if ok else 'BLOCKED'}  {url}")
        if not ok:
            any_blocked = True
            _diagnose(url, fetcher)

    print()
    if any_blocked:
        print("At least one URL is disallowed. The scraper will skip those paths")
        print("automatically — do not work around it. Pick different paths, or a")
        print("different platform.")
    else:
        print("All checked paths are permitted by robots.txt.")
        print("Still confirm the site's terms of use before collecting.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
