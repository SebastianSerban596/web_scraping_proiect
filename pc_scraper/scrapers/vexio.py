from __future__ import annotations

from pathlib import Path
import urllib.parse
from typing import Iterable, Optional

from pc_scraper.html_dom import HtmlNode, parse_html
from pc_scraper.http_client import PoliteHttpClient
from pc_scraper.models import ComponentSpec, RawListing, ScrapeStatus
from pc_scraper.price_utils import parse_ron_price
from pc_scraper.scrapers.base import (
    BaseScraper,
    deduplicate_listings,
    extract_json_ld_listings,
)


class VexioScraper(BaseScraper):
    """
    Scraper for https://www.vexio.ro/ supporting:
    1. `.product-box` / `<article>` search & category HTML listings, Schema.org JSON-LD,
       and single-product detail pages (including offline `--snapshot-dir` HTML files)
    2. Fail-fast Cloudflare Turnstile circuit breaker: if `vexio.ro` responds with a
       Cloudflare 403 / Turnstile challenge twice in a row, remaining items immediately
       report `BLOCKED` without hammering Cloudflare or stalling the run.
    """

    site_name = "vexio"
    base_url = "https://www.vexio.ro"
    max_consecutive_blocks = 2

    def __init__(
        self,
        http_client: PoliteHttpClient,
        global_excluded_phrases: Iterable[str] = (),
        snapshot_dir: Optional[Path] = None,
    ) -> None:
        super().__init__(http_client, global_excluded_phrases, snapshot_dir)
        self._consecutive_blocks = 0
        self._circuit_open = False
        self._last_block_reason = "Cloudflare Turnstile anti-bot challenge (HTTP 403)"

    def build_search_url(self, query: str) -> str:
        encoded = urllib.parse.quote_plus(query.strip())
        return f"{self.base_url}/?s={encoded}"

    def fetch_listings(
        self, spec: ComponentSpec
    ) -> tuple[list[RawListing], ScrapeStatus, Optional[str]]:
        snap = self.load_local_snapshot(spec, (".html",))
        if snap is not None:
            html_text, _ = snap
            return (
                self.parse_page_html(html_text, self.build_search_url(spec.search_query)),
                ScrapeStatus.OK,
                None,
            )

        if self._circuit_open:
            return (
                [],
                ScrapeStatus.BLOCKED,
                f"Skipped after repeated blocks ({self._last_block_reason})",
            )

        url = self.build_search_url(spec.search_query)
        resp = self.http.get(
            url,
            extra_headers={"Referer": "https://www.vexio.ro/"},
            timeout_seconds=10.0,
        )
        if resp.is_blocked:
            self._consecutive_blocks += 1
            self._last_block_reason = resp.block_reason or self._last_block_reason
            if self._consecutive_blocks >= self.max_consecutive_blocks:
                self._circuit_open = True
            return [], ScrapeStatus.BLOCKED, self._last_block_reason

        self._consecutive_blocks = 0
        if resp.status_code != 200:
            return [], ScrapeStatus.ERROR, f"HTTP {resp.status_code}"

        listings = self.parse_page_html(resp.text, page_url=resp.url)
        return listings, ScrapeStatus.OK, None

    @classmethod
    def parse_page_html(cls, html_text: str, page_url: str = base_url) -> list[RawListing]:
        doc = parse_html(html_text)
        listings: list[RawListing] = []

        # 1. Vexio product boxes (`article.product-box`, `div.product-box`, `li.product-item`)
        cards = doc.find_all(
            tag=("article", "div", "li"),
            class_=("product-box", "product-item", "item-container"),
        )
        for card in cards:
            item = cls._parse_product_box(card)
            if item is not None:
                listings.append(item)

        # 2. Schema.org JSON-LD fallback
        if not listings:
            listings.extend(extract_json_ld_listings(doc, cls.site_name, page_url))

        # 3. Single-product detail page fallback
        if not listings:
            single = cls._parse_single_product_page(doc, page_url)
            if single is not None:
                listings.append(single)

        return deduplicate_listings(listings)

    @classmethod
    def _parse_product_box(cls, card: HtmlNode) -> Optional[RawListing]:
        title_wrap = card.find(class_=("name", "product-title", "title")) or card.find(
            tag=("h2", "h3", "h4")
        )
        anchor = (
            (title_wrap.find(tag="a") if title_wrap is not None else None)
            or (title_wrap if title_wrap is not None and title_wrap.tag == "a" else None)
            or card.find(tag="a", predicate=lambda n: bool(n.text() or n.get("title")))
        )
        if anchor is None:
            return None

        title = (anchor.text() or anchor.get("title") or "").strip()
        href = (anchor.get("href") or "").strip()
        url = urllib.parse.urljoin(cls.base_url, href) if href else cls.base_url

        price: Optional[float] = None
        price_node = card.find(
            predicate=lambda n: (
                any(c in n.classes for c in ("price", "price-val", "current-price", "final-price"))
                and "old-price" not in n.classes
                and "price-old" not in n.classes
            )
        )
        if price_node is not None:
            price = price_node.extract_price()

        if price is None:
            lei_node = card.find(
                tag=("span", "div", "p", "strong"),
                predicate=lambda n: (
                    "old" not in " ".join(n.classes).lower()
                    and "lei" in n.text().lower()
                    and any(ch.isdigit() for ch in n.text())
                ),
            )
            if lei_node is not None:
                price = lei_node.extract_price()

        old_price: Optional[float] = None
        old_node = card.find(class_=("old-price", "price-old")) or card.find(tag=("s", "del"))
        if old_node is not None:
            cand = old_node.extract_price()
            if cand and price and cand > price:
                old_price = cand

        card_lower = card.text().lower()
        in_stock = not any(
            bad in card_lower
            for bad in ("stoc epuizat", "indisponibil", "nu este in stoc", "nu este în stoc")
        )

        if not title or price is None:
            return None

        return RawListing(
            site=cls.site_name,
            title=title,
            price_ron=price,
            old_price_ron=old_price,
            url=url,
            in_stock=in_stock,
        )

    @classmethod
    def _parse_single_product_page(cls, doc: HtmlNode, page_url: str) -> Optional[RawListing]:
        h1 = doc.find(tag="h1")
        title = h1.text() if h1 is not None else ""
        meta_price = (
            doc.find(tag="meta", attrs={"property": "product:price:amount"})
            or doc.find(tag="meta", attrs={"itemprop": "price"})
        )
        price = parse_ron_price(meta_price.get("content")) if meta_price is not None else None
        if price is None:
            p_node = doc.find(
                predicate=lambda n: "price" in n.classes and "old-price" not in n.classes
            )
            if p_node is not None:
                price = p_node.extract_price()
        if not title or price is None:
            return None
        body_lower = doc.text().lower()
        in_stock = "stoc epuizat" not in body_lower and "indisponibil" not in body_lower
        return RawListing(
            site=cls.site_name,
            title=title,
            price_ron=price,
            url=page_url,
            in_stock=in_stock,
        )
