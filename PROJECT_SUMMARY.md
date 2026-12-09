# Project Scope & Development Summary

## 1. Repository Scope

This repository implements an end-to-end **Python PC Hardware Price Scraper, Cross-Retailer Comparator, and Historical Price-Change Monitor** targeting the Romanian retail market.

### Core Objectives
1. **Standardized 50-Component Hardware Catalog**: Track exact retail models across **5 PC part categories** (10 components per category: **CPUs**, **GPUs**, **RAM Sticks**, **Motherboards**, and **SSDs**).
2. **Multi-Retailer Price Extraction**: Scrape live pricing (in `RON`), promotional strikethrough prices, stock availability, and direct product URLs across **4 active Romanian online stores**:
   - **eMAG** (`https://www.emag.ro/`)
   - **Altex** (`https://altex.ro/home/`)
   - **evoMAG** (`https://www.evomag.ro/`)
   - **ForIT** (`https://www.forit.ro/`)
3. **Accurate Product Matching**: Prevent false positives common in PC hardware searches (such as matching prebuilt gaming desktops, laptops, resealed/open-box units, accessories, or adjacent hardware tiers like `RTX 4070 Ti` instead of `RTX 4070 SUPER`).
4. **Cross-Website Compilation & Historical Price Monitoring**: Persist every scrape run into a local **SQLite** database (`output/prices.db`), identify the cheapest in-stock retailer and maximum cross-store savings per part, and detect exact price drops (`DOWN`) and price increases (`UP`) across runs.
5. **Actionable Reporting**: Automatically export side-by-side comparison tables (`CSV` & `JSON`), a dedicated price-change alert sheet (`CSV`), and a standalone interactive dark-mode `HTML` dashboard.

---

## 2. Architecture & Repository Structure

```text
web_scraping_proiect/
├── data/
│   └── components.json              # 50 curated PC components, search queries & matching rules
├── pc_scraper/
│   ├── __init__.py
│   ├── models.py                    # Dataclasses for specs, raw listings, results & comparisons
│   ├── catalog.py                   # Loads & filters data/components.json by category/limit
│   ├── http_client.py               # Polite rate-limited HTTP/2 client (curl_cffi -> httpx -> requests -> urllib)
│   ├── html_dom.py                  # Zero-dependency HTML DOM parser built on stdlib html.parser
│   ├── price_utils.py               # Romanian Lei/RON parser (handles 2.499,99 Lei & <sup>99</sup>)
│   ├── matcher.py                   # Hardware-aware title normalizer, SKU CAS decoder, prebuilt guard & scorer
│   ├── scrapers/
│   │   ├── __init__.py              # Active 4-store SCRAPER_REGISTRY
│   │   ├── base.py                  # BaseScraper, fallback queries, deduplication, JSON-LD & snapshot/feed loader
│   │   ├── emag.py                  # eMAG HTML card-item / card-v2 & data-product scraper
│   │   ├── altex.py                 # Altex curl_cffi TLS/HTTP2 Fenrir v2 catalog search + HTML fallback
│   │   ├── evomag.py                # evoMAG Nosto Search GraphQL API + HTML card fallback
│   │   └── forit.py                 # ForIT splash-skip warmup + /cauta/ .p-card scraper
│   ├── storage.py                   # SQLite schema & queries for runs and historical price deltas
│   ├── comparator.py                # Cross-store ranking & run-over-run price trend calculator
│   └── reporter.py                  # CSV, JSON, HTML dashboard & console summary generators
├── tests/
│   └── test_scraper_pipeline.py     # Unit & integration tests covering all parsers, DB & exports
├── main.py                          # CLI entry point (scrape, report, history, list, demo)
├── requirements.txt                 # Python dependencies (curl_cffi, httpx[http2], requests)
├── README.md                        # Quick-start usage guide
└── PROJECT_SUMMARY.md               # Repository scope & chronological development log
```

### Data Pipeline Flow
1. **Catalog Load (`catalog.py`)**: Reads the 50 component definitions from `data/components.json`.
2. **Concurrent Polite Scraping (`main.py`, `http_client.py`, `scrapers/`)**: Runs up to 4 concurrent store workers (one per active retailer domain) while enforcing sequential per-domain polite delays (`2.0s` + random jitter).
3. **Validation & Scoring (`matcher.py`, `scrapers/base.py`)**: Normalizes diacritics, whitespace, units (`1TB` ↔ `1000GB`/`1024GB`, `32GB` ↔ `2x16GB`), decodes RAM SKU CAS latency tokens, retries `fallback_queries` (or local `{site}_feed` files) when a primary query yields no valid match, rejects prebuilt PCs and wrong model variants, enforces `min_price_ron` / `max_price_ron` bounds, and selects the best in-stock offer per store.
4. **Historical Persistence (`storage.py`)**: Records a new `scrape_runs` entry and inserts all `price_observations` into `output/prices.db`.
5. **Comparison & Reporting (`comparator.py`, `reporter.py`)**: Compares current prices against previous runs and historical lows/highs, then writes `latest_comparison.csv`, `price_changes.csv`, `latest_comparison.json`, and `report.html`.

---

## 3. Summary of Work Completed So Far

### Phase 1: Curated 50-Component PC Hardware Catalog
- Defined 50 specific retail models in `data/components.json` (10 each for **CPUs**, **GPUs**, **RAM Sticks**, **Motherboards**, and **SSDs**).
- Configured each component with a high-recall `search_query`, `required_tokens`, variant `excluded_tokens` (e.g., separating `RTX 4070 SUPER` from `RTX 4070 Ti SUPER`, `RX 7600` from `RX 7600 XT`, `B650` from `B650M`/`B650E`, and `1TB` from `2TB`), and `min_price_ron` thresholds.

### Phase 2: Core Scraper Engine, SQLite Tracker & Reporting Suite
- **Romanian Price Parser (`price_utils.py`)**: Built parser handling thousands dots, decimal commas (`2.499,99 Lei`), HTML superscript decimals (`2.499<sup>99</sup>`), split decimal spans (`<span>2.499</span><span>,99</span>`), and raw JSON floats.
- **Zero-Dependency DOM & Matcher (`html_dom.py`, `matcher.py`)**: Built a lightweight DOM tree wrapper over Python's `html.parser` and a hardware title matcher with capacity equivalence classes.
- **SQLite History & Reports (`storage.py`, `comparator.py`, `reporter.py`, `main.py`)**: Implemented multi-run price tracking (fixing Windows SQLite file-handle closing via context managers), console summary tables, CSV/JSON exports, an interactive filterable HTML dashboard (`output/report.html`), and a 2-run `demo` generator.

### Phase 3: Live Troubleshooting, HTTP/2 Transport Upgrade & Retailer Swap (`PC Garage` → `evoMAG`)
- **PC Garage Cloudflare Block → Swapped to evoMAG**:
  - Live testing showed `pcgarage.ro` blocks automated HTTP clients via Cloudflare WAF (`HTTP 403`).
  - Replaced `pcgarage` with `evomag` (`https://www.evomag.ro/`) across the entire codebase.
- **Fixed Altex Timeouts (`ReadTimeout` / `WinError 10054`)**:
  - Diagnosed that `altex.ro` (behind Akamai Edge CDN) stalls `HTTP/1.1` connections sent by `requests`/`urllib`.
  - Upgraded `PoliteHttpClient` (`http_client.py`) and `requirements.txt` to use **`httpx[http2]`** (native RFC 9113 HTTP/2 negotiation, proper `Sec-Fetch-*` headers without illegal HTTP/2 `Connection` headers, and automatic IPv4 fallback on dual-stack timeouts).
  - Added `/home/` cookie warmup and a fail-fast Akamai tarpit circuit breaker in `altex.py`.
- **Resolved Client-Side Search (`NOT_FOUND`) on Altex & evoMAG**:
  - Inspected Altex's live Next.js `/cauta/` payload and updated `AltexScraper` to query Altex's live Fenrir v2 catalog search route (`https://fenrir.altex.ro/v2/catalog/search/{query}?size=24`) directly over HTTP/2 while excluding resealed items (`filter_resealed`).
  - Inspected evoMAG's webpack search bundle (`20.nosto-search.js`), added `post_json()` to `PoliteHttpClient`, and updated `EvomagScraper` to query evoMAG's live Nosto Search GraphQL API (`POST https://search.nosto.com/v1/graphql`, `accountId: "evomag-prod"`) while filtering out resealed items (`is_resealed`).

### Phase 4: Expansion to `ForIT`, Prebuilt-PC Guards & Initial `Vexio` Integration
- **Added ForIT (`forit.py`)**:
  - Discovered ForIT's seasonal campaign splash redirect and added a one-time `/?_skip_splash=1` session warmup.
  - Built parser for ForIT's `/cauta/?q=...` server-rendered `.p-card` grids (`data-product` JSON attributes, `.p-price`, and `.p-stock` availability classes).
- **Enhanced Prebuilt Desktop Filtering (`matcher.py`, `components.json`)**:
  - Added global exclusions (`midi tower`, `mini tower`, `full tower`, `windows 11`, `windows 10`, `free dos`, `no os`) plus cross-category component disqualifiers (e.g., rejecting listings containing `ssd` or `geforce rtx` during a `cpus` search) so prebuilt gaming systems never pollute individual part prices.
- **Initial Vexio Prototype (`vexio.py`, later removed in Phase 7)**:
  - Confirmed live automated requests to `vexio.ro` encounter a permanent Cloudflare Turnstile challenge (`HTTP 403`, *"Just a moment..."*), so `VexioScraper` was prototyped with a fail-fast circuit breaker and `--snapshot-dir` fallback before being dropped completely in Phase 7.

### Phase 5: Initial Automated Testing & End-to-End Verification
- **Unit & Integration Tests**: Built the initial suite in `tests/test_scraper_pipeline.py` covering catalog integrity (50 items), Romanian HTML/JSON price parsing, hardware variant & prebuilt filtering, `1024GB`/`1TB` synonyms, store parsers, circuit breakers, and multi-run SQLite price-change exports.
- **Live Verification**: Verified live scraping across active stores (**eMAG**, **Altex**, **evoMAG**, and **ForIT**), confirming live RON prices, stock-aware cheapest-retailer selection, and real-time price-change detection between runs.

### Phase 6: Technical Audit & Core Reliability Fixes (`P1`–`P8`)
- **Architectural & Risk Audit**: Identified and documented 8 engineering issues (`P1`–`P8`) across parsers, DOM extraction, matching guardrails, HTTP transport, historical trend aggregation, and documentation encoding.
- **Parser & DOM Hardening (`emag.py`, `html_dom.py`)**:
  - Filtered `/resigilate/` open-box URLs and prioritized structured `data-product` JSON prices over lower `"de la ..."` marketplace promo banners on eMAG.
  - Added `find_innermost_price_node()` in `html_dom.py` to avoid matching outer wrappers, strikethrough old prices, or monthly installment (`rate`) text.
- **Matcher & Spec Guardrails (`models.py`, `matcher.py`)**: Added optional `max_price_ron` ceilings, stronger RAM/Motherboard prebuilt disqualifiers, laptop model prefix guards, and strict CPU `box`/`tray` token handling.
- **HTTP & Fallback Robustness (`http_client.py`, `altex.py`)**: Preserved per-domain cookie scoping during session sync, closed underlying HTTP sessions cleanly, allowed benign `g-recaptcha` widgets inside valid product grids, distinguished Cloudflare Turnstile `HTTP 503` challenges from plain `503` maintenance responses, and added `/cauta/` HTML fallback when Altex Fenrir API calls time out.
- **Clean Historical Trends & Documentation (`storage.py`, `comparator.py`, `README.md`)**: Excluded out-of-stock (`in_stock=False`) and `BLOCKED` rows from `historical_low_ron`, `historical_high_ron`, and `best_trend`, and converted `README.md` from UTF-16 LE BOM to clean UTF-8.

### Phase 7: Akamai TLS Impersonation (`curl_cffi`), `NOT_FOUND` Reduction, Catalog Refresh & `Vexio` Removal
- **Akamai Chrome TLS/HTTP2 Impersonation (`http_client.py`, `requirements.txt`, `altex.py`)**:
  - Added `curl_cffi` (`Chrome` TLS/HTTP2 impersonation) as the primary transport in `PoliteHttpClient` ahead of `httpx[http2]`, unblocking `altex.ro` and `fenrir.altex.ro` (`HTTP 200`).
  - Added `HTTP 429` exponential backoff with `Retry-After` handling and an `AltexScraper` `HTTP 403` circuit breaker.
- **Reducing `NOT_FOUND` & Catalog Modernization (`scrapers/base.py`, `matcher.py`, `data/components.json`)**:
  - Added multi-query `fallback_queries` orchestration and optional `{site}_feed.csv` / `{site}_feed.json` offline feed loading in `BaseScraper`.
  - Added SKU CAS latency decoding (Corsair/Kingston/G.Skill part codes) and `diagnose_rejection()` diagnostics in `matcher.py`.
  - Refreshed `data/components.json` to actively stocked models (e.g., `RTX 50xx` / `RX 9070` GPUs), added fallback queries, and calibrated `min_price_ron` / `max_price_ron` bounds.
- **Complete `Vexio` Removal & 18-Test Verification**:
  - Removed `pc_scraper/scrapers/vexio.py` and all `vexio` references across `pc_scraper/`, `main.py`, `data/components.json`, `README.md`, `PROJECT_SUMMARY.md`, and `tests/test_scraper_pipeline.py`, standardizing on **4 active stores** (`--workers 4`).
  - Expanded and verified `tests/test_scraper_pipeline.py` to **18 passing unit & integration tests** alongside regenerated 4-store reports.

---

## 4. Current Retailer Status Overview

| Retailer | Base URL | Extraction Mechanism | Live Automated Status |
| :--- | :--- | :--- | :--- |
| **eMAG** | `https://www.emag.ro/` | SSR HTML (`.card-item` / `.card-v2` / `data-product`) | Working (`HTTP 200`) |
| **Altex** | `https://altex.ro/home/` | `curl_cffi` Chrome TLS/HTTP2 warmup + Fenrir v2 JSON (`/v2/catalog/search/{q}`) + HTML fallback | Working (`HTTP 200`) |
| **evoMAG** | `https://www.evomag.ro/` | Nosto Search GraphQL API (`evomag-prod`) + HTML fallback | Working (`HTTP 200`) |
| **ForIT** | `https://www.forit.ro/` | `/?_skip_splash=1` warmup + SSR HTML (`/cauta/?q=` `.p-card`) | Working (`HTTP 200`) |
