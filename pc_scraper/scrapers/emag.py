from __future__ import annotations

import json
import urllib.parse
from typing import Optional

from pc_scraper.html_dom import HtmlNode, parse_html
from pc_scraper.models import ComponentSpec, RawListing, ScrapeStatus
from pc_scraper.price_utils import parse_ron_price
from pc_scraper.scrapers.base import (
    BaseScraper,
    deduplicate_listings,
    extract_json_ld_listings,
)


class EmagScraper(BaseScraper):
    """Scraper for https://www.emag.ro/ search results."""

    site_name = "emag"
    base_url = "https://www.emag.ro"

    def build_search_url(self, query: str) -> str:
        encoded = urllib.parse.quote(query.strip())
        return f"{self.base_url}/search/{encoded}"

    def fetch_listings(
        self, spec: ComponentSpec
    ) -> tuple[list[RawListing], ScrapeStatus, Optional[str]]:
        snap = self.load_local_snapshot(spec, (".html",))
        if snap is not None:
            html_text, _ = snap
            return self.parse_search_html(html_text), ScrapeStatus.OK, None

        url = self.build_search_url(spec.search_query)
        resp = self.http.get(url, extra_headers={"Referer": "https://www.emag.ro/"})
        if resp.is_blocked:
            return [], ScrapeStatus.BLOCKED, resp.block_reason
        if resp.status_code != 200:
            return [], ScrapeStatus.ERROR, f"HTTP {resp.status_code}"

        listings = self.parse_search_html(resp.text)
        return listings, ScrapeStatus.OK, None

    @classmethod
    def parse_search_html(cls, html_text: str) -> list[RawListing]:
        doc = parse_html(html_text)
        listings: list[RawListing] = []

        # Primary DOM structure: .card-item (outer wrapper) or .card-v2
        cards = doc.find_all(tag="div", class_="card-item")
        if not cards:
            cards = doc.find_all(tag="div", class_="card-v2")

        for card in cards:
            item = cls._parse_card(card)
            if item is not None:
                listings.append(item)

        # Fallback to Schema.org JSON-LD if no DOM cards matched
        if not listings:
            listings.extend(extract_json_ld_listings(doc, cls.site_name, cls.base_url))

        return deduplicate_listings(listings)

    @classmethod
    def _parse_card(cls, card: HtmlNode) -> Optional[RawListing]:
        # 1. Extract Title & URL
        title = (card.get("data-name") or "").strip()
        url = (card.get("data-url") or "").strip()

        title_anchor = (
            card.find(tag="a", class_="card-v2-title")
            or card.find(tag="a", class_="js-product-url")
            or card.find(
                tag="a",
                predicate=lambda n: "/pd/" in (n.get("href") or "") and bool(n.text()),
            )
        )
        if title_anchor is not None:
            if not title:
                title = title_anchor.text() or (title_anchor.get("title") or "").strip()
            if not url:
                url = (title_anchor.get("href") or "").strip()

        if not url:
            any_pd_link = card.find(
                tag="a", predicate=lambda n: "/pd/" in (n.get("href") or "")
            )
            if any_pd_link is not None:
                url = (any_pd_link.get("href") or "").strip()
                if not title:
                    title = (any_pd_link.get("title") or any_pd_link.text()).strip()

        if url:
            url = urllib.parse.urljoin(cls.base_url, url)

        if "/resigilate/" in url.lower() or "card-resealed" in card.classes:
            return None

        # 2. Extract Active Price & Old Price
        price: Optional[float] = None
        price_text = ""
        price_node = card.find(class_="product-new-price")
        if price_node is not None:
            price = price_node.extract_price()
            price_text = price_node.text().lower()

        # Always inspect data-product JSON so "de la ..." resealed sub-offers cannot lower primary price
        data_product_raw = card.get("data-product")
        dp_price: Optional[float] = None
        if data_product_raw:
            try:
                dp = json.loads(data_product_raw)
                dp_price = parse_ron_price(dp.get("price"))
                if not title and dp.get("product_name"):
                    title = str(dp["product_name"]).strip()
            except json.JSONDecodeError:
                pass

        if price is None:
            price = dp_price
        elif "de la" in price_text and dp_price is not None and dp_price >= price:
            price = dp_price

        old_price: Optional[float] = None
        old_node = card.find(class_=("product-old-price", "rrp-lp30d-content", "pricing-old"))
        if old_node is not None:
            candidate_old = old_node.extract_price()
            if candidate_old and price and candidate_old > price:
                old_price = candidate_old

        # 3. Extract Stock Availability
        card_text_lower = card.text().lower()
        in_stock = True
        if any(
            phrase in card_text_lower
            for phrase in ("stoc epuizat", "indisponibil", "out of stock")
        ):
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
        )
