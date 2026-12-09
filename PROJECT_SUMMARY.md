# Project Scope & Development Summary

## 1. Repository Scope

This repository implements an end-to-end **Python PC Hardware Price Scraper, Cross-Retailer Comparator, and Historical Price-Change Monitor** targeting the Romanian retail market.

### Core Objectives
1. **Standardized 50-Component Hardware Catalog**: Track exact retail models across **5 PC part categories** (10 components per category: **CPUs**, **GPUs**, **RAM Sticks**, **Motherboards**, and **SSDs**).
2. **Multi-Retailer Price Extraction**: Scrape live pricing (in `RON`), promotional strikethrough prices, stock availability, and direct product URLs across **5 Romanian online stores**:
   - **eMAG** (`https://www.emag.ro/`)
   - **Altex** (`https://altex.ro/home/`)
   - **evoMAG** (`https://www.evomag.ro/`)
   - **Vexio** (`https://www.vexio.ro/`)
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
│   ├── http_client.py               # Polite rate-limited HTTP/2 client (httpx -> requests -> urllib)
│   ├── html_dom.py                  # Zero-dependency HTML DOM parser built on stdlib html.parser
│   ├── price_utils.py               # Romanian Lei/RON parser (handles 2.499,99 Lei & <sup>99</sup>)
│   ├── matcher.py                   # Hardware-aware title normalizer, prebuilt guard & scorer
│   ├── scrapers/
│   │   ├── __init__.py              # Active 5-store SCRAPER_REGISTRY
│   │   ├── base.py                  # BaseScraper, deduplication, JSON-LD & snapshot loader
│   │   ├── emag.py                  # eMAG HTML card-item / card-v2 & data-product scraper
│   │   ├── altex.py                 # Altex HTTP/2 Fenrir v2 catalog search + HTML fallback
│   │   ├── evomag.py                # evoMAG Nosto Search GraphQL API + HTML card fallback
│   │   ├── forit.py                 # ForIT splash-skip warmup + /cauta/ .p-card scraper
│   │   └── vexio.py                 # Vexio .product-box parser + Cloudflare 403 circuit breaker
│   ├── storage.py                   # SQLite schema & queries for runs and historical price deltas
│   ├── comparator.py                # Cross-store ranking & run-over-run price trend calculator
│   └── reporter.py                  # CSV, JSON, HTML dashboard & console summary generators
├── tests/
│   └── test_scraper_pipeline.py     # Unit & integration tests covering all parsers, DB & exports
├── main.py                          # CLI entry point (scrape, report, history, list, demo)
├── requirements.txt                 # Python dependencies (httpx[http2], requests, beautifulsoup4)
├── README.md                        # Quick-start usage guide
└── PROJECT_SUMMARY.md               # Repository scope & chronological development log
```

### Data Pipeline Flow
1. **Catalog Load (`catalog.py`)**: Reads the 50 component definitions from `data/components.json`.
2. **Concurrent Polite Scraping (`main.py`, `http_client.py`, `scrapers/`)**: Runs up to 5 concurrent store workers (one per retailer domain) while enforcing sequential per-domain polite delays (`2.0s` + random jitter).
3. **Validation & Scoring (`matcher.py`)**: Normalizes diacritics, whitespace, units (`1TB` ↔ `1000GB`/`1024GB`, `32GB` ↔ `2x16GB`), rejects prebuilt PCs and wrong model variants, enforces minimum price floors, and selects the best in-stock offer per store.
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

### Phase 4: Expansion to 5 Retailers (`ForIT` & `Vexio`) & Prebuilt-PC Guards
- **Added ForIT (`forit.py`)**:
  - Discovered ForIT's seasonal campaign splash redirect and added a one-time `/?_skip_splash=1` session warmup.
  - Built parser for ForIT's `/cauta/?q=...` server-rendered `.p-card` grids (`data-product` JSON attributes, `.p-price`, and `.p-stock` availability classes).
- **Enhanced Prebuilt Desktop Filtering (`matcher.py`, `components.json`)**:
  - Added global exclusions (`midi tower`, `mini tower`, `full tower`, `windows 11`, `windows 10`, `free dos`, `no os`) plus cross-category component disqualifiers (e.g., rejecting listings containing `ssd` or `geforce rtx` during a `cpus` search) so prebuilt gaming systems never pollute individual part prices.
- **Added Vexio (`vexio.py`)**:
  - Confirmed live automated requests to `vexio.ro` encounter a Cloudflare Turnstile challenge (`HTTP 403`, *"Just a moment..."*).
  - Implemented `VexioScraper` with `.product-box` HTML and JSON-LD parsers (supporting user-saved `--snapshot-dir` HTML pages) alongside a fail-fast circuit breaker that avoids stalling 50-item runs when Cloudflare blocks automated traffic, in strict compliance with anti-bot boundaries.

### Phase 5: Automated Testing & Live End-to-End Verification
- **Unit & Integration Tests**: Expanded `tests/test_scraper_pipeline.py` to **11 test cases** covering catalog integrity (50 items), Romanian HTML/JSON price parsing, hardware variant & prebuilt filtering, `1024GB`/`1TB` synonyms, all 5 store parsers, circuit breakers, and multi-run SQLite price-change exports — all passing.
- **Live 5-Store Verification**: Verified live scraping across all 5 stores (`python main.py scrape --categories cpus --limit 2`), confirming live RON prices on **eMAG**, **Altex**, **evoMAG**, and **ForIT**, stock-aware cheapest-retailer selection, clean `BLOCKED` reporting on **Vexio**, and real-time price-change detection between runs.

---

## 4. Current Retailer Status Overview

| Retailer | Base URL | Extraction Mechanism | Live Automated Status |
| :--- | :--- | :--- | :--- |
| **eMAG** | `https://www.emag.ro/` | SSR HTML (`.card-item` / `.card-v2` / `data-product`) | Working (`HTTP 200`) |
| **Altex** | `https://altex.ro/home/` | HTTP/2 cookie warmup + Fenrir v2 JSON (`/v2/catalog/search/{q}`) | Working (`HTTP 200`) |
| **evoMAG** | `https://www.evomag.ro/` | Nosto Search GraphQL API (`evomag-prod`) + HTML fallback | Working (`HTTP 200`) |
| **ForIT** | `https://www.forit.ro/` | `/?_skip_splash=1` warmup + SSR HTML (`/cauta/?q=` `.p-card`) | Working (`HTTP 200`) |
| **Vexio** | `https://www.vexio.ro/` | `.product-box` HTML / JSON-LD (`--snapshot-dir` supported) | Gated by Cloudflare (`HTTP 403` fast-skip) |
