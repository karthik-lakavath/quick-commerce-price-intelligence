# Quick-Commerce Price Intelligence — Zepto vs Blinkit

An original dataset and analysis of pricing across Indian quick-commerce
platforms, collected twice daily across three Chennai dark-store catchments and
twenty product categories.

**212,488 price observations · 5,593 SKUs · 2 platforms · 12 days**

> **41% of identical SKUs are priced to the exact rupee across both platforms.**
> Median cross-platform gap is 0.0%; mean absolute gap is 16.1%. Divergence is
> concentrated in impulse categories — munchies +4.3%, biscuits +3.4% — while
> packaged staples match exactly.

---

## Scope

This measures **prices**, not demand.

Neither platform publishes quantities sold, so no elasticity and no promotion
uplift can be estimated from this data, and none is claimed. What it supports:

- price differences on identical SKUs sold by both platforms
- discount depth against printed MRP
- assortment breadth and overlap
- availability and stockout patterns

A price panel that implies it measures demand is a price panel nobody should
trust, so the boundary is stated rather than left to the reader.

---

## Findings

**Platforms track each other closely on overlapping products.** Of 259 matched
SKUs, 41% are priced identically, 39% are cheaper on Zepto, 20% on Blinkit.

**Divergence is category-dependent.** Packaged staples, dairy and sweets show a
0.0% median gap. The gap widens in impulse and fresh categories: munchies
+4.3%, biscuits +3.4%, fresh produce −1.9%.

**The catalogues barely overlap.** Only 259 SKUs could be matched across
platforms out of 2,330 and 3,263 products respectively — for most items a
shopper cannot treat the two as substitutes, because only one stocks the
product at all. Price competition is confined to a narrow overlap.

---

## Data traps

Each of these produces a confident, plausible, wrong number. They are
documented rather than hidden because finding them was most of the work.

**Multipacks break price comparison.** Blinkit lists a case of 12 bottles with
`pack_text` showing only the unit size ("330 ml"), so it matches a single
bottle on Zepto and the price appears tenfold. Coolberg at ₹1092 vs ₹97,
KitKat at ₹303 vs ₹28. Left in, these moved the reported average gap from a
few per cent to **232%**. The analysis excludes gaps above 100% and reports
how many were excluded.

**Means are not robust here.** Price-gap distributions have long tails.
Medians are quoted throughout, with the mean shown alongside so the difference
is visible.

**Zepto reports ~100% in stock.** It delists unavailable items rather than
flagging them, so its availability figure is not comparable to Blinkit's.

**Zepto paginates at 32 products per URL.** Every category returned exactly 32
products — a page size, not an inventory. No amount of scrolling gets past it;
the adapter discovers sibling subcategory links and visits them, taking one
category from 32 to 126 products.

**Sequential collection confounds areas.** Areas are scraped one after another,
so a promotion starting mid-run is indistinguishable from a genuine cross-area
price difference. The test is persistence across snapshots, not one reading.

**Sponsored placements distort listing rank.** Paid positions are ranked by ad
spend, not demand, so `is_sponsored` is captured and excluded from any
rank-based analysis.

---

## Pipeline

```
run_scrape.py     collect     -> data/raw/**/records.jsonl   (append-only)
compact.py        derive      -> data/compact/panel.csv
match_products.py match SKUs  -> data/compact/matches.csv
analyze.py        findings    -> reports/findings.md + charts
load_mysql.py     warehouse   -> MySQL star schema
export_powerbi.py dashboard   -> powerbi/*.csv
```

Raw storage is append-only and never rewritten; every derived field is
recomputed in `compact.py`. That way a parser fix applies retroactively to
snapshots already collected — prices cannot be re-collected once the day has
passed.

---

## Running it

```bash
pip install pyyaml requests pandas beautifulsoup4 matplotlib
pip install playwright && playwright install chromium

cp config.example.yaml config.yaml     # then put a real contact email in it
python tools/check_url.py "https://www.zepto.com/cn/..."   # verify robots.txt

python run_scrape.py
python compact.py && python match_products.py && python analyze.py
```

Useful flags:

```bash
python run_scrape.py --platform zepto --pincode 600113 --category munchies
python run_scrape.py --dry-run
python healthcheck.py
```

### Warehouse and dashboard

```bash
python load_mysql.py --sqlite --verify    # test with no server
mysql -u root -p < sql/schema.sql
set MYSQL_PASSWORD=...                    # credentials come from the environment
python load_mysql.py --verify
python export_powerbi.py                  # then follow POWERBI_GUIDE.md
```

Power BI connects to the SQL **views**, not the base tables. Keeping join and
aggregation logic in SQL rather than DAX means the dashboard cannot silently
disagree with the written analysis.

---

## Collection ethics

`robots.txt` is fetched with the tool's own declared User-Agent and parsed with
wildcard support, because Python's stdlib parser silently ignores `Disallow:
/path/*` and would have permitted paths the sites explicitly close off. The
fetcher fails closed: an unreadable robots.txt means the URL is skipped, and a
403 or 429 stops that URL for the run rather than retrying harder.

Requests are rate-limited to roughly one every ten seconds with jitter, cached
within a run, and identified by a contact address. Only public catalogue pages
are read — no login, no personal data, no anti-bot circumvention. The dataset
is for personal academic use and is not redistributed.

---

## Layout

```
config.yaml             platforms, areas, categories, politeness
schema.py               record schema, pack parsing, match keys, validation
fetcher.py              robots.txt compliance, rate limiting, backoff
browser.py              shared Playwright instance across adapters
storage.py              append-only JSONL + run manifest
adapters/               zepto, blinkit (instamart present but disabled)
run_scrape.py           orchestrator
compact.py              raw -> analysis-ready panel
match_products.py       cross-platform SKU matching
analyze.py              findings + charts
load_mysql.py           ETL into the star schema
sql/schema.sql          tables + views
export_powerbi.py       dashboard-ready tables
POWERBI_GUIDE.md        data model, DAX measures, page specs
healthcheck.py          collection health + price-variation diagnostics
tools/                  URL checker, mock backfill, debug helpers
```
