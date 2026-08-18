"""
Append-only storage.

JSONL rather than parquet for the raw layer, because a scraper appends and
parquet does not. Compaction to parquet/csv happens in compact.py at analysis
time. Nothing is ever overwritten — a bad run costs you one file, not the panel.
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path


class RawStore:
    def __init__(self, raw_dir: str):
        self.root = Path(raw_dir)
        self.root.mkdir(parents=True, exist_ok=True)

    def _path(self, platform: str, day: str) -> Path:
        d = self.root / f"dt={day}" / f"platform={platform}"
        d.mkdir(parents=True, exist_ok=True)
        return d / "records.jsonl"

    def append(self, records: list[dict]) -> int:
        """Append records, grouped by (day, platform). Returns count written."""
        if not records:
            return 0

        buckets: dict[tuple[str, str], list[dict]] = {}
        for r in records:
            day = (r.get("scrape_ts") or "")[:10] or datetime.now(timezone.utc).strftime("%Y-%m-%d")
            buckets.setdefault((r.get("platform", "unknown"), day), []).append(r)

        written = 0
        for (platform, day), rows in buckets.items():
            with open(self._path(platform, day), "a", encoding="utf-8") as f:
                for row in rows:
                    f.write(json.dumps(row, ensure_ascii=False) + "\n")
                    written += 1
        return written

    def write_manifest(self, manifest: dict) -> None:
        """One line per run — this is how you notice a silent failure."""
        p = self.root.parent / "manifest.jsonl"
        p.parent.mkdir(parents=True, exist_ok=True)
        with open(p, "a", encoding="utf-8") as f:
            f.write(json.dumps(manifest, ensure_ascii=False) + "\n")

    def iter_records(self):
        for path in sorted(self.root.rglob("records.jsonl")):
            with open(path, encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if line:
                        yield json.loads(line)
