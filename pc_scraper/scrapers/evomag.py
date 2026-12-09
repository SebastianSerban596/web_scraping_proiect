from __future__ import annotations

import json
import urllib.parse
from typing import Any, Optional

from pc_scraper.html_dom import HtmlNode, parse_html
from pc_scraper.models import ComponentSpec, RawListing, ScrapeStatus
from pc_scraper.price_utils import parse_ron_price
from pc_scraper.scrapers.base import (
    BaseScraper,
    deduplicate_listings,
    extract_json_ld_listings,
)

_NOSTO_SEARCH_GQL = """
query Search($accountId: String!, $query: String!, $size: Int!) {
  search(
    accountId: $accountId
    query: $query
    products: {
      size: $size
      from: 0
    }
  ) {
    products {
      total
      hits {
        productId
        name
        url
        price
        listPrice
        customFields {
          key
          value
        }
      }
    }
  }
}
"""


class EvomagScraper(BaseScraper):
    """
    Scraper for https://www.evomag.ro/ supporting:
    1. evoMAG's live Nosto Search GraphQL API (`https://search.nosto.com/v1/graphql`, account `evomag-prod`)
    2. HTML product listing grids (`.nice_product_container`), JSON-LD, and single-product pages
    """

    site_name = "evomag"
    base_url = "https://www.evomag.ro"
    nosto_graphql_url = "https://search.nosto.com/v1/graphql"
    nosto_account_id = "evomag-prod"

    def build_search_url(self, query: str) -> str:
        encoded = urllib.parse.quote_plus(query.strip())
        return f"{self.base_url}/?sn.q={encoded}"

    def fetch_listings(
        self, spec: ComponentSpec
    ) -> tuple[list[RawListing], ScrapeStatus, Optional[str]]:
        snap = self.load_local_snapshot(spec, (".json", ".html"))
        if snap is not None:
            content, ext = snap
            if ext == ".json":
                return self.parse_nosto_graphql(json.loads(content)), ScrapeStatus.OK, None
            return (
                self.parse_page_html(content, self.build_search_url(spec.search_query)),
                ScrapeStatus.OK,
                None,
            )

        search_url = self.build_search_url(spec.search_query)

        # Primary path: evoMAG's frontend Nosto Search GraphQL API
        gql_payload = {
            "query": _NOSTO_SEARCH_GQL,
            "variables": {
                "accountId": self.nosto_account_id,
                "query": spec.search_query,
                "size": 24,
            },
        }
        gql_resp = self.http.post_json(
            self.nosto_graphql_url,
            payload=gql_payload,
            extra_headers={
                "Origin": self.base_url,
                "Referer": search_url,
            },
        )
        if gql_resp.is_blocked:
            return [], ScrapeStatus.BLOCKED, gql_resp.block_reason
        if gql_resp.status_code == 200:
            try:
                listings = self.parse_nosto_graphql(gql_resp.json())
                return listings, ScrapeStatus.OK, None
            except json.JSONDecodeError:
                pass

        # Fallback path: direct HTML page parsing
        resp = self.http.get(search_url, extra_headers={"Referer": "https://www.evomag.ro/"})
        if resp.is_blocked:
            return [], ScrapeStatus.BLOCKED, resp.block_reason
        if resp.status_code != 200:
            return [], ScrapeStatus.ERROR, f"HTTP {resp.status_code}"

        listings = self.parse_page_html(resp.text, page_url=resp.url)
        return listings, ScrapeStatus.OK, None

    @classmethod
    def parse_nosto_graphql(cls, payload: Any) -> list[RawListing]:
        if not isinstance(payload, dict):
            return []
        hits = (
            payload.get("data", {})
            .get("search", {})
            .get("products", {})
            .get("hits", [])
        )
        if not isinstance(hits, list):
            return []

        listings: list[RawListing] = []
        for hit in hits:
            if not isinstance(hit, dict):
                continue

            custom_fields: dict[str, str] = {}
            for cf in hit.get("customFields") or []:
                if isinstance(cf, dict) and cf.get("key"):
                    custom_fields[str(cf["key"])] = str(cf.get("value") or "")

            # Skip resealed / open-box listings
            if custom_fields.get("is_resealed", "").lower() in ("1", "true"):
                continue

            title = str(hit.get("name") or "").strip()
            price = parse_ron_price(hit.get("price"))
            if not title or price is None:
                continue

            old_price = parse_ron_price(
                custom_fields.get("old_price") or hit.get("listPrice")
            )
            if old_price is not None and old_price <= price:
                old_price = None

            raw_url = str(hit.get("url") or "").strip()
            url = urllib.parse.urljoin(cls.base_url, raw_url) if raw_url else cls.base_url

            stock_text = custom_fields.get("stock_text", "").lower()
            stock_id = custom_fields.get("stock_id", "")
            in_stock = True
            if stock_id == "2408" or any(
                bad in stock_text
                for bad in (
                    "stoc epuizat",
                    "indisponibil",
                    "lipsa stoc",
                    "nu este in stoc",
                    "nu mai face parte",
                )
            ):
                in_stock = False

            sku = str(hit.get("productId") or "").strip() or None
            listings.append(
                RawListing(
                    site=cls.site_name,
                    title=title,
                    price_ron=price,
                    old_price_ron=old_price,
                    url=url,
                    in_stock=in_stock,
                    sku=sku,
                )
            )

        return deduplicate_listings(listings)

    @classmethod
    def parse_page_html(cls, html_text: str, page_url: str = base_url) -> list[RawListing]:
        doc = parse_html(html_text)
        listings: list[RawListing] = []

        # 1. Primary evoMAG product cards: .nice_product_container (outer) or .nice_product_item
        cards = doc.find_all(
            tag=("div", "li"),
            predicate=lambda n: any(
                "nice_product_container" in c for c in n.classes
            ),
        )
        if not cards:
            cards = doc.find_all(
                tag=("div", "li"),
                predicate=lambda n: any(
                    c in n.classes
                    for c in ("nice_product_item", "product_grid_item", "card-product")
                ),
            )

        for card in cards:
            item = cls._parse_product_card(card)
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
    def _parse_product_card(cls, card: HtmlNode) -> Optional[RawListing]:
        name_wrap = card.find(
            predicate=lambda n: any(
                c in n.classes for c in ("npi_name", "prod_list_det", "product-title")
            )
        )
        anchor = (
            (name_wrap.find(tag="a") if name_wrap is not None else None)
            or (card.find(tag="h2").find(tag="a") if card.find(tag="h2") else None)
            or card.find(
                tag="a",
                predicate=lambda n: (n.get("href") or "").endswith(".html")
                and bool(n.text() or n.get("title")),
            )
            or card.find(tag="a", predicate=lambda n: bool(n.get("title") or n.text()))
        )
        if anchor is None:
            return None

        title = (anchor.text() or anchor.get("title") or "").strip()
        href = (anchor.get("href") or "").strip()
        url = urllib.parse.urljoin(cls.base_url, href) if href else cls.base_url

        price: Optional[float] = None
        price_node = card.find(
            predicate=lambda n: any(
                c in n.classes
                for c in ("real_price", "pret_rons", "final_price", "product-new-price")
            )
        )
        if price_node is not None:
            price = price_node.extract_price()

        if price is None:
            price_area = card.find(
                predicate=lambda n: any("npi_price" in c or "price" in c for c in n.classes)
            )
            if price_area is not None:
                lei_el = price_area.find(
                    tag=("span", "div", "p"),
                    predicate=lambda n: (
                        "old" not in " ".join(n.classes).lower()
                        and any(w in n.text().lower() for w in ("lei", "ron"))
                        and any(ch.isdigit() for ch in n.text())
                    ),
                )
                price = (lei_el or price_area).extract_price()

        old_price: Optional[float] = None
        old_node = card.find(
            predicate=lambda n: any(
                c in n.classes for c in ("old_price", "regular_price", "pret_vechi")
            )
        ) or card.find(tag=("s", "del"))
        if old_node is not None:
            cand = old_node.extract_price()
            if cand and price and cand > price:
                old_price = cand

        card_text_lower = card.text().lower()
        in_stock = not any(
            bad in card_text_lower
            for bad in (
                "stoc epuizat",
                "indisponibil",
                "lipsa stoc",
                "nu este in stoc",
                "nu este în stoc",
                "nu mai face parte",
            )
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
        h1 = doc.find(tag="h1", class_="product_name") or doc.find(tag="h1")
        title = h1.text() if h1 is not None else ""

        price: Optional[float] = None
        meta_price = (
            doc.find(tag="meta", attrs={"property": "product:price:amount"})
            or doc.find(tag="meta", attrs={"itemprop": "price"})
        )
        if meta_price is not None:
            price = parse_ron_price(meta_price.get("content"))

        if price is None:
            price_node = doc.find(class_=("pret_rons", "real_price", "final_price"))
            if price_node is not None:
                price = price_node.extract_price()

        if not title or price is None:
            return None

        body_lower = doc.text().lower()
        in_stock = not any(
            bad in body_lower
            for bad in ("stoc epuizat", "indisponibil", "lipsa stoc", "nu mai face parte")
        )

        return RawListing(
            site=cls.site_name,
            title=title,
            price_ron=price,
            url=page_url,
            in_stock=in_stock,
        )
