from __future__ import annotations

import argparse
import concurrent.futures
import hashlib
import sys
from pathlib import Path
from typing import Optional

from pc_scraper.catalog import CATEGORY_LABELS, DEFAULT_CATALOG_PATH, load_catalog
from pc_scraper.comparator import DEFAULT_SITES, build_comparisons
from pc_scraper.http_client import PoliteHttpClient
from pc_scraper.models import ComponentSpec, ScrapeResult, ScrapeStatus
from pc_scraper.reporter import export_all_reports, print_console_summary
from pc_scraper.scrapers import SCRAPER_REGISTRY, BaseScraper
from pc_scraper.storage import PriceDatabase


def _scrape_site_batch(
    scraper: BaseScraper,
    specs: list[ComponentSpec],
    verbose: bool = True,
) -> list[ScrapeResult]:
    results: list[ScrapeResult] = []
    total = len(specs)
    for idx, spec in enumerate(specs, start=1):
        res = scraper.scrape_component(spec)
        results.append(res)
        if verbose:
            if res.price_ron is not None:
                status_str = f"{res.price_ron:,.2f} RON"
            elif res.error_message:
                status_str = f"{res.status.value.upper()} ({res.error_message})"
            else:
                status_str = res.status.value.upper()
            print(f"[{scraper.site_name:<8}] ({idx:>2}/{total}) {spec.name:<46} -> {status_str}")
    return results


def cmd_scrape(args: argparse.Namespace) -> int:
    specs, global_excluded = load_catalog(
        path=Path(args.catalog),
        categories=args.categories,
        limit_per_category=args.limit,
    )
    if not specs:
        print("No components matched the requested category filter.", file=sys.stderr)
        return 1

    sites = [s.lower() for s in args.sites]
    snapshot_dir = Path(args.snapshot_dir) if args.snapshot_dir else None

    db = PriceDatabase(Path(args.db))
    run_id = db.start_run(
        sites=sites,
        components_count=len(specs),
        notes="CLI scrape run",
    )

    all_results: list[ScrapeResult] = []
    interrupted = False
    error_note: Optional[str] = None
    try:
        with PoliteHttpClient(
            delay_seconds=args.delay,
            timeout_seconds=args.timeout,
            proxy_url=args.proxy,
        ) as http_client:
            scrapers: list[BaseScraper] = [
                SCRAPER_REGISTRY[site](
                    http_client=http_client,
                    global_excluded_phrases=global_excluded,
                    snapshot_dir=snapshot_dir,
                )
                for site in sites
            ]

            print(
                f"Starting scrape run #{run_id}: {len(specs)} components across {', '.join(sites)} "
                f"(per-domain delay: {args.delay:.1f}s | transport: {http_client.backend_name})..."
            )
            if "altex" in sites and not http_client.supports_http2:
                print(
                    "  [tip] HTTP/2 is not active yet. Run `python -m pip install -r requirements.txt` "
                    "to enable `httpx[http2]`, which helps prevent Akamai HTTP/1.1 read timeouts on Altex."
                )

            max_workers = max(1, min(args.workers, len(scrapers)))
            if max_workers == 1:
                for sc in scrapers:
                    all_results.extend(_scrape_site_batch(sc, specs, verbose=not args.quiet))
            else:
                # Parallelize across different websites while keeping strict polite sequential delay per domain
                with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as pool:
                    futures = {
                        pool.submit(_scrape_site_batch, sc, specs, not args.quiet): sc.site_name
                        for sc in scrapers
                    }
                    for fut in concurrent.futures.as_completed(futures):
                        all_results.extend(fut.result())
    except KeyboardInterrupt:
        interrupted = True
        error_note = "CLI scrape run interrupted by user"
    except Exception as exc:
        error_note = f"CLI scrape run aborted: {type(exc).__name__}: {exc}"
        raise
    finally:
        if all_results:
            db.save_results(run_id, all_results)
        db.finish_run(run_id, notes=error_note)

    if interrupted:
        print("\nScrape run interrupted; partial progress saved.", file=sys.stderr)
        return 130

    comparisons = build_comparisons(db, specs=specs, sites=sites)
    print_console_summary(comparisons, sites=sites)

    paths = export_all_reports(comparisons, out_dir=Path(args.out_dir), sites=sites)
    print("Compiled reports written:")
    for label, p in paths.items():
        print(f"  - {label}: {p}")
    print(f"  - sqlite_db: {Path(args.db)}")
    return 0


def cmd_report(args: argparse.Namespace) -> int:
    db_path = Path(args.db)
    if not db_path.is_file():
        print(f"Database not found at {db_path}. Run `python main.py scrape` first.", file=sys.stderr)
        return 1

    specs, _ = load_catalog(path=Path(args.catalog), categories=args.categories)
    sites = [s.lower() for s in args.sites]
    db = PriceDatabase(db_path)
    comparisons = build_comparisons(db, specs=specs, sites=sites)
    print_console_summary(comparisons, sites=sites)

    paths = export_all_reports(comparisons, out_dir=Path(args.out_dir), sites=sites)
    print("Regenerated reports from SQLite history:")
    for label, p in paths.items():
        print(f"  - {label}: {p}")
    return 0


def cmd_history(args: argparse.Namespace) -> int:
    db_path = Path(args.db)
    if not db_path.is_file():
        print(f"Database not found at {db_path}.", file=sys.stderr)
        return 1

    db = PriceDatabase(db_path)
    rows = db.get_component_history(args.component_id)
    if not rows:
        print(f"No recorded observations found for component '{args.component_id}'.")
        return 0

    print(f"\nPrice history for {args.component_id}:")
    print("-" * 96)
    print(f"{'Run':<5} | {'Observed At (UTC)':<25} | {'Site':<10} | {'Status':<10} | {'Price (RON)':>13} | {'In Stock'}")
    print("-" * 96)
    for r in rows:
        price = f"{r['price_ron']:,.2f}" if r["price_ron"] is not None else "—"
        stock = "Yes" if r["in_stock"] == 1 else ("No" if r["in_stock"] == 0 else "—")
        print(
            f"#{r['run_id']:<4} | {str(r['observed_at']):<25} | {r['site']:<10} | "
            f"{r['status']:<10} | {price:>13} | {stock}"
        )
    print("-" * 96 + "\n")
    return 0


def cmd_list(args: argparse.Namespace) -> int:
    specs, _ = load_catalog(path=Path(args.catalog), categories=args.categories)
    current_cat: Optional[str] = None
    idx = 0
    for spec in specs:
        if spec.category != current_cat:
            current_cat = spec.category
            idx = 0
            print(f"\n=== {CATEGORY_LABELS.get(current_cat, current_cat)} ===")
        idx += 1
        print(f"  {idx:>2}. [{spec.id}] {spec.name} (query: '{spec.search_query}')")
    print(f"\nTotal components: {len(specs)}")
    return 0


def cmd_demo(args: argparse.Namespace) -> int:
    """
    Populate a separate demo database with two sequential snapshots across all 50 components
    to demonstrate cross-store compilation, cheapest-store detection, and price change alerts.
    """
    specs, _ = load_catalog(path=Path(args.catalog))
    sites = list(DEFAULT_SITES)
    demo_dir = Path(args.out_dir) / "demo"
    demo_db_path = demo_dir / "demo_prices.db"
    if demo_db_path.exists():
        demo_db_path.unlink()

    db = PriceDatabase(demo_db_path)

    def synth_price(comp_id: str, site: str, base_floor: float, run_idx: int) -> float:
        digest = hashlib.sha256(f"{comp_id}:{site}".encode("utf-8")).digest()
        base = max(base_floor * 1.22, 450.0)
        spread = (digest[0] / 255.0) * (base * 0.14)
        price = round(base + spread, 2)
        if run_idx == 2:
            # Introduce realistic price drops and increases on ~35% of offers
            mod = digest[1] % 10
            if mod in (0, 1, 2):
                price = round(price * 0.94, 2)  # 6% price drop
            elif mod == 3:
                price = round(price * 1.04, 2)  # 4% price increase
        return round(int(price) + 0.99, 2)

    for run_num, ts in ((1, "2026-12-08T09:00:00+00:00"), (2, "2026-12-09T09:00:00+00:00")):
        rid = db.start_run(sites=sites, components_count=len(specs), notes=f"Demo snapshot {run_num}", started_at=ts)
        batch: list[ScrapeResult] = []
        for spec in specs:
            for site in sites:
                sc_cls = SCRAPER_REGISTRY[site]
                p = synth_price(spec.id, site, spec.min_price_ron or 350.0, run_num)
                search_url = f"{sc_cls.base_url}/search/{spec.id}"
                batch.append(
                    ScrapeResult(
                        component_id=spec.id,
                        category=spec.category,
                        component_name=spec.name,
                        site=site,
                        status=ScrapeStatus.OK,
                        search_url=search_url,
                        matched_title=spec.name,
                        price_ron=p,
                        in_stock=True,
                        product_url=search_url,
                        match_score=95.0,
                        candidates_found=8,
                    )
                )
        db.save_results(rid, batch, observed_at=ts)
        db.finish_run(rid, finished_at=ts)

    comparisons = build_comparisons(db, specs=specs, sites=sites)
    print_console_summary(comparisons, sites=sites)
    paths = export_all_reports(comparisons, out_dir=demo_dir, sites=sites)
    print("Demo database & comparison reports generated:")
    for label, p in paths.items():
        print(f"  - {label}: {p}")
    print(f"  - sqlite_db: {demo_db_path}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Scrape, compile, and monitor PC component prices across eMAG, Altex, evoMAG, and ForIT."
    )
    sub = parser.add_subparsers(dest="command")

    # `scrape` subcommand
    p_scrape = sub.add_parser("scrape", help="Scrape live prices, update SQLite history, and export comparison reports.")
    _add_common_args(p_scrape)
    p_scrape.add_argument("--limit", type=int, default=None, help="Max components per category (useful for quick tests).")
    p_scrape.add_argument("--delay", type=float, default=2.0, help="Polite per-domain delay in seconds (default: 2.0).")
    p_scrape.add_argument("--timeout", type=float, default=20.0, help="HTTP request timeout in seconds (default: 20.0).")
    p_scrape.add_argument("--workers", type=int, default=4, help="Concurrent site workers (default: 4, one per store).")
    p_scrape.add_argument("--proxy", type=str, default=None, help="Optional HTTP/HTTPS proxy URL.")
    p_scrape.add_argument("--snapshot-dir", type=str, default=None, help="Optional local folder of saved HTML/JSON pages.")
    p_scrape.add_argument("--quiet", action="store_true", help="Suppress per-item progress lines.")
    p_scrape.set_defaults(func=cmd_scrape)

    # `report` subcommand
    p_report = sub.add_parser("report", help="Regenerate CSV/JSON/HTML comparison reports from existing SQLite DB.")
    _add_common_args(p_report)
    p_report.set_defaults(func=cmd_report)

    # `history` subcommand
    p_hist = sub.add_parser("history", help="Show historical price timeline for a specific component ID.")
    p_hist.add_argument("component_id", help="Component ID from data/components.json (e.g. cpu-amd-ryzen-7-9800x3d).")
    p_hist.add_argument("--db", default="output/prices.db", help="Path to SQLite database.")
    p_hist.set_defaults(func=cmd_history)

    # `list` subcommand
    p_list = sub.add_parser("list", help="List all 50 tracked PC components.")
    p_list.add_argument("--catalog", default=str(DEFAULT_CATALOG_PATH), help="Path to components.json.")
    p_list.add_argument(
        "--categories",
        nargs="+",
        choices=list(CATEGORY_LABELS.keys()),
        default=None,
        help="Filter by categories.",
    )
    p_list.set_defaults(func=cmd_list)

    # `demo` subcommand
    p_demo = sub.add_parser("demo", help="Generate a 2-run simulated dataset in output/demo/ to preview price tracking.")
    p_demo.add_argument("--catalog", default=str(DEFAULT_CATALOG_PATH), help="Path to components.json.")
    p_demo.add_argument("--out-dir", default="output", help="Base output directory.")
    p_demo.set_defaults(func=cmd_demo)

    return parser


def _add_common_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("--catalog", default=str(DEFAULT_CATALOG_PATH), help="Path to components.json.")
    p.add_argument("--db", default="output/prices.db", help="Path to SQLite history database.")
    p.add_argument("--out-dir", default="output", help="Directory for CSV, JSON, and HTML reports.")
    p.add_argument(
        "--categories",
        nargs="+",
        choices=list(CATEGORY_LABELS.keys()),
        default=None,
        help="Filter categories (cpus, gpus, ram_sticks, motherboards, ssds).",
    )
    p.add_argument(
        "--sites",
        nargs="+",
        choices=list(SCRAPER_REGISTRY.keys()),
        default=list(DEFAULT_SITES),
        help="Retailers to include (emag, altex, evomag, forit).",
    )


def main(argv: Optional[list[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "command", None):
        parser.print_help()
        return 0
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
