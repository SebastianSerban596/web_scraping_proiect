from __future__ import annotations

from typing import Iterable, Optional

from pc_scraper.models import ComponentComparison, ComponentSpec, SiteOfferComparison
from pc_scraper.storage import PriceDatabase

DEFAULT_SITES = ("emag", "altex", "evomag", "forit")


def compute_trend(
    current_price: Optional[float],
    prev_price: Optional[float],
) -> tuple[Optional[float], Optional[float], str]:
    """Return (price_change_ron, price_change_pct, trend_label)."""
    if current_price is None:
        return None, None, "N/A"
    if prev_price is None or prev_price <= 0:
        return None, None, "NEW"

    diff = round(current_price - prev_price, 2)
    pct = round((diff / prev_price) * 100.0, 2)
    if abs(diff) < 0.01:
        return 0.0, 0.0, "UNCHANGED"
    if diff < 0:
        return diff, pct, "DOWN"
    return diff, pct, "UP"


def build_comparisons(
    db: PriceDatabase,
    specs: Iterable[ComponentSpec],
    sites: Iterable[str] = DEFAULT_SITES,
    run_id: Optional[int] = None,
) -> list[ComponentComparison]:
    """
    Compile cross-store price comparisons and historical price-change metrics
    for all requested components.
    """
    site_list = list(sites)
    snapshot = db.get_latest_snapshot_with_history(run_id=run_id)
    comparisons: list[ComponentComparison] = []

    for spec in specs:
        offers: dict[str, SiteOfferComparison] = {}
        in_stock_prices: list[tuple[str, float]] = []
        any_valid_prices: list[tuple[str, float]] = []
        in_stock_prev_prices: list[float] = []
        any_valid_prev_prices: list[float] = []

        for site in site_list:
            entry = snapshot.get((spec.id, site))
            if entry is None:
                offers[site] = SiteOfferComparison(
                    site=site,
                    status="not_scraped",
                    price_ron=None,
                    old_price_ron=None,
                    in_stock=None,
                    matched_title=None,
                    product_url=None,
                    search_url=None,
                    trend="N/A",
                )
                continue

            row = entry["latest"]
            curr_price = float(row["price_ron"]) if row["price_ron"] is not None else None
            old_price = float(row["old_price_ron"]) if row["old_price_ron"] is not None else None
            in_stock = bool(row["in_stock"]) if row["in_stock"] is not None else None
            prev_price = entry["prev_price_ron"]

            diff_ron, diff_pct, trend = compute_trend(curr_price, prev_price)
            offer = SiteOfferComparison(
                site=site,
                status=str(row["status"]),
                price_ron=curr_price,
                old_price_ron=old_price,
                in_stock=in_stock,
                matched_title=row["matched_title"],
                product_url=row["product_url"],
                search_url=row["search_url"],
                prev_price_ron=prev_price,
                price_change_ron=diff_ron,
                price_change_pct=diff_pct,
                trend=trend,
                historical_low_ron=entry["historical_low_ron"],
                historical_high_ron=entry["historical_high_ron"],
            )
            offers[site] = offer

            if curr_price is not None and row["status"] == "ok":
                any_valid_prices.append((site, curr_price))
                if prev_price is not None:
                    any_valid_prev_prices.append(prev_price)
                if in_stock is not False:
                    in_stock_prices.append((site, curr_price))
                    if prev_price is not None:
                        in_stock_prev_prices.append(prev_price)

        # Rank cheapest / most expensive across retailers (preferring in-stock listings)
        pool = in_stock_prices if in_stock_prices else any_valid_prices
        cheapest_site: Optional[str] = None
        lowest_price: Optional[float] = None
        most_expensive_site: Optional[str] = None
        highest_price: Optional[float] = None
        avg_price: Optional[float] = None
        savings_ron: Optional[float] = None
        savings_pct: Optional[float] = None

        if pool:
            pool_sorted = sorted(pool, key=lambda pair: pair[1])
            cheapest_site, lowest_price = pool_sorted[0]
            most_expensive_site, highest_price = pool_sorted[-1]
            avg_price = round(sum(p for _, p in pool_sorted) / len(pool_sorted), 2)
            if len(pool_sorted) >= 2 and highest_price > 0:
                savings_ron = round(highest_price - lowest_price, 2)
                savings_pct = round((savings_ron / highest_price) * 100.0, 2)
            else:
                savings_ron = 0.0
                savings_pct = 0.0

        prev_pool = in_stock_prev_prices if in_stock_prices else any_valid_prev_prices
        best_prev = min(prev_pool) if prev_pool else None
        best_diff_ron, best_diff_pct, best_trend = compute_trend(lowest_price, best_prev)

        comparisons.append(
            ComponentComparison(
                component_id=spec.id,
                category=spec.category,
                component_name=spec.name,
                offers=offers,
                cheapest_site=cheapest_site,
                lowest_price_ron=lowest_price,
                most_expensive_site=most_expensive_site,
                highest_price_ron=highest_price,
                average_price_ron=avg_price,
                max_savings_ron=savings_ron,
                max_savings_pct=savings_pct,
                best_prev_price_ron=best_prev,
                best_price_change_ron=best_diff_ron,
                best_price_change_pct=best_diff_pct,
                best_trend=best_trend,
            )
        )

    return comparisons
