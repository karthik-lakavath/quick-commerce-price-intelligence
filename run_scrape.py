#!/usr/bin/env python3
"""
Snapshot runner.

    python run_scrape.py                 # all enabled platforms
    python run_scrape.py --platform mock
    python run_scrape.py --dry-run       # parse and validate, write nothing

Every run appends one line to data/manifest.jsonl. Watch that file — a scraper
that silently returns zero rows for a week is the most common way this kind of
project dies.
"""

from __future__ import annotations

import argparse
import logging
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).parent))

from fetcher import PoliteFetcher
from schema import validate
from storage import RawStore

ROOT = Path(__file__).parent


def load_config(path="config.yaml") -> dict:
    with open(ROOT / path, encoding="utf-8") as f:
        return yaml.safe_load(f)


def build_adapter(platform: dict, fetcher):
    pid = platform["id"]
    if pid == "mock":
        from adapters.mock import MockAdapter
        return MockAdapter(platform, fetcher)

    if pid == "zepto":
        from adapters.zepto import ZeptoAdapter
        return ZeptoAdapter(platform, fetcher)

    if pid == "blinkit":
        from adapters.blinkit import BlinkitAdapter
        return BlinkitAdapter(platform, fetcher)

    if pid == "instamart":
        from adapters.instamart import InstamartAdapter
        return InstamartAdapter(platform, fetcher)

    logging.error("no adapter registered for platform '%s' — skipping", pid)
    return None


def setup_logging(log_dir: str) -> None:
    Path(ROOT / log_dir).mkdir(parents=True, exist_ok=True)
    day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)-7s %(name)-12s %(message)s",
        handlers=[
            logging.FileHandler(ROOT / log_dir / f"scrape-{day}.log", encoding="utf-8"),
            logging.StreamHandler(sys.stdout),
        ],
    )


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--platform", help="run a single platform id")
    ap.add_argument("--pincode", action="append",
                    help="restrict to one or more pincodes (repeatable). "
                         "Useful for re-running a single area after a failure "
                         "without re-collecting the ones that already worked.")
    ap.add_argument("--category", action="append",
                    help="restrict to one or more category ids (repeatable)")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--config", default="config.yaml")
    args = ap.parse_args()

    cfg = load_config(args.config)
    setup_logging(cfg["storage"]["log_dir"])
    log = logging.getLogger("runner")

    snapshot_id = f"{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}-{uuid.uuid4().hex[:6]}"
    log.info("snapshot %s starting", snapshot_id)

    fetcher = PoliteFetcher(cfg["politeness"])
    store = RawStore(str(ROOT / cfg["storage"]["raw_dir"]))

    platforms = [p for p in cfg["platforms"] if p.get("enabled")]
    if args.platform:
        platforms = [p for p in cfg["platforms"] if p["id"] == args.platform]
    if not platforms:
        log.error("no platforms enabled")
        return 1

    pincodes = cfg["pincodes"]
    if args.pincode:
        wanted = set(args.pincode)
        pincodes = [p for p in pincodes if p["code"] in wanted]
        if not pincodes:
            log.error("no pincode in config matches %s", args.pincode)
            return 1
        log.info("restricted to pincodes: %s", [p["code"] for p in pincodes])

    categories = cfg["categories"]
    if args.category:
        wanted = set(args.category)
        categories = [c for c in categories if c["id"] in wanted]
        if not categories:
            log.error("no category in config matches %s", args.category)
            return 1
        log.info("restricted to categories: %s", [c["id"] for c in categories])

    totals = {"collected": 0, "valid": 0, "flagged": 0, "rejected": 0, "written": 0}
    problems_seen: dict[str, int] = {}

    for platform in platforms:
        adapter = build_adapter(platform, fetcher)
        if adapter is None:
            continue

        for pincode in pincodes:
            for category in categories:
                try:
                    recs = adapter.collect(pincode, category)
                except Exception as e:
                    log.exception("adapter %s failed on %s/%s: %s",
                                  platform["id"], pincode["code"], category["id"], e)
                    continue

                rows = []
                for r in recs:
                    d = r.to_dict()
                    d["snapshot_id"] = snapshot_id
                    totals["collected"] += 1

                    hard, soft = validate(d)
                    for i in hard + soft:
                        key = i.split(":")[0]
                        problems_seen[key] = problems_seen.get(key, 0) + 1

                    if hard:
                        totals["rejected"] += 1
                        continue

                    d["quality_flags"] = ",".join(soft)
                    if soft:
                        totals["flagged"] += 1
                    totals["valid"] += 1
                    rows.append(d)

                if rows and not args.dry_run:
                    totals["written"] += store.append(rows)

                log.info("%-10s %s %-14s -> %3d rows (%d rejected)",
                         platform["id"], pincode["code"], category["id"],
                         len(rows), len(recs) - len(rows))

    manifest = {
        "snapshot_id": snapshot_id,
        "finished_at": datetime.now(timezone.utc).isoformat(),
        "platforms": [p["id"] for p in platforms],
        "pincodes": [p["code"] for p in pincodes],
        "dry_run": args.dry_run,
        **totals,
        "fetcher_stats": fetcher.stats,
        "validation_problems": problems_seen,
    }
    if not args.dry_run:
        store.write_manifest(manifest)

    log.info("snapshot %s done: %s", snapshot_id, totals)
    if problems_seen:
        log.info("validation problems: %s", problems_seen)

    # Non-zero exit if we got nothing — makes cron failures visible.
    return 0 if totals["valid"] > 0 else 2


if __name__ == "__main__":
    raise SystemExit(main())
