"""Generate N days of mock snapshots to exercise the pipeline. Run from repo root:
    python tools/backfill_mock.py
"""
import sys, yaml, uuid
from datetime import datetime, timezone, timedelta
from unittest.mock import patch
sys.path.insert(0,'.')
import adapters.mock as M
from schema import validate
from storage import RawStore
from fetcher import PoliteFetcher

cfg = yaml.safe_load(open("config.yaml"))
store = RawStore(cfg["storage"]["raw_dir"])
plat = [p for p in cfg["platforms"] if p["id"]=="mock"][0]
ad = M.MockAdapter(plat, PoliteFetcher(cfg["politeness"]))

total=0
for back in range(14,0,-1):
    for hour in (7,19):
        ts = datetime.now(timezone.utc)-timedelta(days=back)
        ts = ts.replace(hour=hour,minute=0,second=0,microsecond=0)
        snap=f"{ts.strftime('%Y%m%dT%H%M%SZ')}-{uuid.uuid4().hex[:6]}"
        class FakeDT(datetime):
            @classmethod
            def now(cls,tz=None): return ts
        with patch.object(M,'datetime',FakeDT):
            rows=[]
            for pin in cfg["pincodes"]:
                for cat in cfg["categories"]:
                    for r in ad.parse_listing("",pin,cat,"mock://x",1):
                        d=r.to_dict(); d["snapshot_id"]=snap; d["scrape_ts"]=ts.isoformat()
                        hard,soft=validate(d)
                        if hard: continue
                        d["quality_flags"]=",".join(soft); rows.append(d)
            total+=store.append(rows)
print(f"backfilled {total} rows")
