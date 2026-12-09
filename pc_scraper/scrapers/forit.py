from __future__ import annotations

import json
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


class ForitScraper(BaseScraper):
    """
    Scraper for https://www.forit.ro/ supporting:
    1. Campaign splash bypass cookie warmup (`/?_skip_splash=1`)
    2. `/cauta/?q=...` server-rendered `.p-card` grids (`data-product` JSON + DOM price/stock)
    3. Schema.org JSON-LD and single-product page fallback
    """

    site_name = "forit"
    base_url = "https://www.forit.ro"

    def __init__(
        self,
        http_client: PoliteHttpClient,
        global_excluded_phrases: Iterable[str] = (),
        snapshot_dir: Optional[Path] = None,
    ) -> None:
        super().__init__(http_client, global_excluded_phrases, snapshot_dir)
        self._warmed_up = False

    def build_search_url(self, query: str) -> str:
        encoded = urllib.parse.quote_plus(query.strip())
        return f"{self.base_url}/cauta/?q={encoded}"

    def _warmup_once(self) -> None:
        if self._warmed_up:
            return
        self._warmed_up = True
        try:
            self.http.get(
                f"{self.base_url}/?_skip_splash=1",
                extra_headers={"Sec-Fetch-Site": "none"},
                timeout_seconds=10.0,
            )
        except Exception:
            pass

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

        self._warmup_once()
        url = self.build_search_url(spec.search_query)
        resp = self.http.get(url, extra_headers={"Referer": "https://www.forit.ro/"})
        if resp.is_blocked:
            return [], ScrapeStatus.BLOCKED, resp.block_reason
        if resp.status_code != 200:
            return [], ScrapeStatus.ERROR, f"HTTP {resp.status_code}"

        listings = self.parse_page_html(resp.text, page_url=resp.url)
        return listings, ScrapeStatus.OK, None

    @classmethod
    def parse_page_html(cls, html_text: str, page_url: str = base_url) -> list[RawListing]:
        doc = parse_html(html_text)
        listings: list[RawListing] = []

        # 1. Primary ForIT search & category product cards (`div.p-card`)
        cards = doc.find_all(tag="div", class_="p-card")
        for card in cards:
            item = cls._parse_p_card(card)
            if item is not None:
                listings.append(item)

        # 2. Campaign deal cards (`div.clp-deal-meta` / `.clp-card`)
        if not listings:
            deal_cards = doc.find_all(
                tag=("div", "article"),
                predicate=lambda n: any(
                    c in n.classes for c in ("clp-deal", "clp-card", "clp-deal-meta")
                ),
            )
            for dc in deal_cards:
                item = cls._parse_campaign_card(dc)
                if item is not None:
                    listings.append(item)

        # 3. Schema.org JSON-LD fallback
        if not listings:
            listings.extend(extract_json_ld_listings(doc, cls.site_name, page_url))

        # 4. Single-product detail page fallback
        if not listings:
            single = cls._parse_single_product_page(doc, page_url)
            if single is not None:
                listings.append(single)

        return deduplicate_listings(listings)

    @classmethod
    def _parse_p_card(cls, card: HtmlNode) -> Optional[RawListing]:
        title = (card.get("data-name") or "").strip()
        url = ""
        price: Optional[float] = None
        old_price: Optional[float] = None
        sku: Optional[str] = None

        # Check structured `data-product` JSON on the add-to-cart button first
        add_btn = card.find(
            tag="button",
            predicate=lambda n: n.get("data-product") is not None,
        )
        if add_btn is not None:
            raw_dp = add_btn.get("data-product") or ""
            try:
                dp = json.loads(raw_dp)
                if not title and dp.get("title"):
                    title = str(dp["title"]).strip()
                price = parse_ron_price(dp.get("price"))
                old_price = parse_ron_price(dp.get("was"))
                if dp.get("href"):
                    url = urllib.parse.urljoin(cls.base_url, str(dp["href"]).strip())
                if dp.get("id") is not None:
                    sku = str(dp["id"])
            except json.JSONDecodeError:
                pass

        # DOM fallbacks (also needed for out-of-stock cards without an add button)
        title_wrap = card.find(class_="p-title")
        anchor = (
            (title_wrap.find(tag="a") if title_wrap is not None else None)
            or card.find(tag="a", class_="p-img")
            or card.find(tag="a", predicate=lambda n: bool(n.get("href")))
        )
        if anchor is not None:
            if not title:
                title = (anchor.text() or anchor.get("title") or "").strip()
            if not url and anchor.get("href"):
                url = urllib.parse.urljoin(cls.base_url, anchor.get("href") or "")

        if price is None:
            price_node = card.find(class_="p-price")
            if price_node is not None:
                price = price_node.extract_price()

        if old_price is None:
            old_node = card.find(class_=("p-was", "p-price-old", "was", "old-price"))
            if old_node is not None:
                old_price = old_node.extract_price()

        if old_price is not None and price is not None and old_price <= price:
            old_price = None

        # Stock availability (`p-stock-out` or `Stoc epuizat` -> False)
        stock_node = card.find(class_="p-stock")
        in_stock = True
        if stock_node is not None:
            st_text = stock_node.text().lower()
            if "p-stock-out" in stock_node.classes or any(
                bad in st_text for bad in ("stoc epuizat", "indisponibil", "lipsa stoc")
            ):
                in_stock = False
        else:
            card_lower = card.text().lower()
            if "stoc epuizat" in card_lower or "indisponibil" in card_lower:
                in_stock = False

        if not title or price is None:
            return None

        return RawListing(
            site=cls.site_name,
            title=title,
            price_ron=price,
            old_price_ron=old_price,
            url=url or cls.base_url,
            in_stock=in_stock,
            sku=sku,
        )

    @classmethod
    def _parse_campaign_card(cls, card: HtmlNode) -> Optional[RawListing]:
        h4 = card.find(tag=("h4", "h3", "h2"))
        anchor = (h4.find(tag="a") if h4 is not None else None) or card.find(tag="a")
        if anchor is None:
            return None
        title = anchor.text()
        url = urllib.parse.urljoin(cls.base_url, anchor.get("href") or "")
        now_node = card.find(class_="now")
        was_node = card.find(class_="was")
        price = now_node.extract_price() if now_node is not None else None
        old_price = was_node.extract_price() if was_node is not None else None
        if old_price is not None and price is not None and old_price <= price:
            old_price = None
        if not title or price is None:
            return None
        stock_node = card.find(class_="p-stock")
        card_lower = card.text().lower()
        in_stock = True
        if stock_node is not None and "p-stock-out" in stock_node.classes:
            in_stock = False
        elif any(bad in card_lower for bad in ("stoc epuizat", "indisponibil", "lipsa stoc")):
            in_stock = False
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
            p_node = doc.find(class_="p-price")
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
