from __future__ import annotations

import json
import urllib.parse
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any, Iterable, Optional

from pc_scraper.html_dom import HtmlNode
from pc_scraper.http_client import PoliteHttpClient
from pc_scraper.matcher import select_best_listing
from pc_scraper.models import ComponentSpec, RawListing, ScrapeResult, ScrapeStatus
from pc_scraper.price_utils import parse_ron_price


class BaseScraper(ABC):
    """Abstract base class for a Romanian PC hardware retailer scraper."""

    site_name: str = ""
    base_url: str = ""

    def __init__(
        self,
        http_client: PoliteHttpClient,
        global_excluded_phrases: Iterable[str] = (),
        snapshot_dir: Optional[Path] = None,
    ) -> None:
        self.http = http_client
        self.global_excluded_phrases = tuple(global_excluded_phrases)
        self.snapshot_dir = snapshot_dir

    @abstractmethod
    def build_search_url(self, query: str) -> str:
        """Return the human-readable search URL for a query."""

    @abstractmethod
    def fetch_listings(self, spec: ComponentSpec) -> tuple[list[RawListing], ScrapeStatus, Optional[str]]:
        """Fetch raw candidate listings for `spec`, returning (listings, status, error_message)."""

    def scrape_component(self, spec: ComponentSpec) -> ScrapeResult:
        search_url = self.build_search_url(spec.search_query)
        try:
            listings, status, err = self.fetch_listings(spec)
        except Exception as exc:
            return ScrapeResult(
                component_id=spec.id,
                category=spec.category,
                component_name=spec.name,
                site=self.site_name,
                status=ScrapeStatus.ERROR,
                search_url=search_url,
                error_message=f"{type(exc).__name__}: {exc}",
            )

        if status in (ScrapeStatus.BLOCKED, ScrapeStatus.ERROR):
            return ScrapeResult(
                component_id=spec.id,
                category=spec.category,
                component_name=spec.name,
                site=self.site_name,
                status=status,
                search_url=search_url,
                error_message=err,
            )

        best, score = select_best_listing(spec, listings, self.global_excluded_phrases)
        if best is None:
            return ScrapeResult(
                component_id=spec.id,
                category=spec.category,
                component_name=spec.name,
                site=self.site_name,
                status=ScrapeStatus.NOT_FOUND,
                search_url=search_url,
                candidates_found=len(listings),
                error_message="No matching component passed title/price validation"
                if listings
                else "Zero listings returned on search page",
            )

        return ScrapeResult(
            component_id=spec.id,
            category=spec.category,
            component_name=spec.name,
            site=self.site_name,
            status=ScrapeStatus.OK,
            search_url=search_url,
            matched_title=best.title,
            price_ron=best.price_ron,
            old_price_ron=best.old_price_ron,
            in_stock=best.in_stock,
            product_url=best.url,
            match_score=score,
            candidates_found=len(listings),
        )

    def load_local_snapshot(self, spec: ComponentSpec, extensions: tuple[str, ...] = (".html", ".json")) -> Optional[tuple[str, str]]:
        """
        Check if the user saved an offline HTML/JSON snapshot for `{site}/{component_id}.{ext}`.
        Returns (content, extension) if present.
        """
        if self.snapshot_dir is None:
            return None
        for ext in extensions:
            candidates = [
                self.snapshot_dir / self.site_name / f"{spec.id}{ext}",
                self.snapshot_dir / f"{self.site_name}_{spec.id}{ext}",
            ]
            for path in candidates:
                if path.is_file():
                    return path.read_text(encoding="utf-8", errors="replace"), ext
        return None


def deduplicate_listings(listings: Iterable[RawListing]) -> list[RawListing]:
    seen: set[tuple[str, Optional[float]]] = set()
    seen_urls: set[str] = set()
    unique: list[RawListing] = []
    for item in listings:
        clean_url = item.url.split("?")[0].rstrip("/") if item.url else ""
        key = (item.title.strip().lower(), item.price_ron)
        if clean_url and clean_url in seen_urls:
            continue
        if key in seen:
            continue
        if clean_url:
            seen_urls.add(clean_url)
        seen.add(key)
        unique.append(item)
    return unique


def extract_json_ld_listings(doc: HtmlNode, site_name: str, base_url: str) -> list[RawListing]:
    """Extract Schema.org Product / ItemList entries from `<script type='application/ld+json'>`."""
    results: list[RawListing] = []
    scripts = doc.find_all(tag="script", attrs={"type": "application/ld+json"})
    for sc in scripts:
        raw = sc.raw_script_text().strip()
        if not raw:
            continue
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError:
            continue
        _collect_schema_products(payload, site_name, base_url, results)
    return results


def _collect_schema_products(
    node: Any,
    site_name: str,
    base_url: str,
    out: list[RawListing],
) -> None:
    if isinstance(node, list):
        for elem in node:
            _collect_schema_products(elem, site_name, base_url, out)
        return

    if not isinstance(node, dict):
        return

    if "@graph" in node:
        _collect_schema_products(node["@graph"], site_name, base_url, out)

    schema_type = str(node.get("@type", "")).lower()
    if schema_type == "itemlist" and isinstance(node.get("itemListElement"), list):
        for el in node["itemListElement"]:
            if isinstance(el, dict) and "item" in el:
                _collect_schema_products(el["item"], site_name, base_url, out)
            else:
                _collect_schema_products(el, site_name, base_url, out)
        return

    if schema_type == "product":
        title = str(node.get("name", "")).strip()
        offers = node.get("offers")
        if isinstance(offers, list):
            offer = offers[0] if offers else {}
        elif isinstance(offers, dict):
            offer = offers
        else:
            offer = {}

        price = parse_ron_price(offer.get("price") or offer.get("lowPrice"))
        url = str(offer.get("url") or node.get("url") or "").strip()
        if url:
            url = urllib.parse.urljoin(base_url, url)

        availability = str(offer.get("availability", "")).lower()
        in_stock = True
        if any(bad in availability for bad in ("outofstock", "discontinued", "soldout")):
            in_stock = False

        sku = str(node.get("sku") or "").strip() or None
        if title and price is not None:
            out.append(
                RawListing(
                    site=site_name,
                    title=title,
                    price_ron=price,
                    url=url or base_url,
                    in_stock=in_stock,
                    sku=sku,
                )
            )
