from __future__ import annotations

import json
from pathlib import Path
import urllib.parse
from typing import Any, Iterable, Optional

from pc_scraper.html_dom import HtmlNode, parse_html
from pc_scraper.http_client import PoliteHttpClient
from pc_scraper.models import ComponentSpec, RawListing, ScrapeStatus
from pc_scraper.price_utils import parse_ron_price
from pc_scraper.scrapers.base import (
    BaseScraper,
    deduplicate_listings,
    extract_json_ld_listings,
)


def _is_tarpit_or_reset(exc: BaseException) -> bool:
    msg = f"{type(exc).__name__}: {exc}".lower()
    return any(
        token in msg
        for token in (
            "timeout",
            "timed out",
            "10054",
            "connectionreset",
            "forcibly closed",
            "connection aborted",
            "remoteprotocolerror",
            "streamreset",
        )
    )


class AltexScraper(BaseScraper):
    """
    Scraper for https://altex.ro/home/ supporting:
    1. Session cookie warmup on `https://altex.ro/home/` over HTTP/2 (`httpx[http2]`)
    2. Altex's live Fenrir v2 catalog search endpoint (`/v2/catalog/search/{query}?size=24`)
    3. Frontend search HTML fallback (`__NEXT_DATA__`, product cards, and JSON-LD)
    4. Fail-fast Akamai tarpit detection & circuit breaker
    """

    site_name = "altex"
    base_url = "https://altex.ro"
    fenrir_search_api = "https://fenrir.altex.ro/v2/catalog/search"
    request_timeout_s = 10.0
    max_consecutive_tarpits = 2

    def __init__(
        self,
        http_client: PoliteHttpClient,
        global_excluded_phrases: Iterable[str] = (),
        snapshot_dir: Optional[Path] = None,
    ) -> None:
        super().__init__(http_client, global_excluded_phrases, snapshot_dir)
        self._warmed_up = False
        self._consecutive_tarpits = 0
        self._consecutive_blocks = 0
        self._circuit_open = False
        self._last_block_reason: Optional[str] = None

    def build_search_url(self, query: str) -> str:
        encoded = urllib.parse.quote(query.strip())
        return f"{self.base_url}/cauta/?q={encoded}"

    def build_api_url(self, query: str, size: int = 24) -> str:
        encoded = urllib.parse.quote(query.strip(), safe="")
        return f"{self.fenrir_search_api}/{encoded}?size={size}"

    def _tarpit_message(self) -> str:
        if not self.http.supports_http2:
            return (
                "Akamai CDN tarpit/timeout on HTTP/1.1 — install HTTP/2 support via "
                "`python -m pip install -r requirements.txt`"
            )
        return "Akamai CDN tarpit/timeout (automated non-browser TLS throttled by Akamai WAF)"

    def _warmup_session_once(self) -> None:
        if self._warmed_up or self._circuit_open:
            return
        self._warmed_up = True
        try:
            resp = self.http.get(
                f"{self.base_url}/home/",
                extra_headers={"Sec-Fetch-Site": "none"},
                timeout_seconds=8.0,
            )
            if resp.status_code < 500:
                self._consecutive_tarpits = 0
        except Exception as exc:
            if _is_tarpit_or_reset(exc):
                self._consecutive_tarpits += 1
                if self._consecutive_tarpits >= self.max_consecutive_tarpits:
                    self._circuit_open = True

    def fetch_listings(
        self, spec: ComponentSpec
    ) -> tuple[list[RawListing], ScrapeStatus, Optional[str]]:
        snap = self.load_local_snapshot(spec, (".json", ".html"))
        if snap is not None:
            content, ext = snap
            if ext == ".json":
                return self.parse_fenrir_json(json.loads(content)), ScrapeStatus.OK, None
            return self.parse_search_html(content), ScrapeStatus.OK, None

        if self._circuit_open:
            return (
                [],
                ScrapeStatus.BLOCKED,
                f"Skipped after repeated blocks ({self._last_block_reason or self._tarpit_message()})",
            )

        self._warmup_session_once()
        html_url = self.build_search_url(spec.search_query)

        # Attempt 1: Altex Fenrir v2 catalog search JSON endpoint (`/v2/catalog/search/{query}`)
        api_url = self.build_api_url(spec.search_query)
        api_blocked_reason: Optional[str] = None
        try:
            api_resp = self.http.get(
                api_url,
                extra_headers={
                    "Referer": html_url,
                    "Origin": "https://altex.ro",
                    "Sec-Fetch-Site": "same-site",
                },
                expect_json=True,
                timeout_seconds=self.request_timeout_s,
            )
            self._consecutive_tarpits = 0
            if api_resp.is_blocked:
                api_blocked_reason = api_resp.block_reason
            elif api_resp.status_code == 200:
                self._consecutive_blocks = 0
                payload = api_resp.json()
                listings = self.parse_fenrir_json(payload)
                return listings, ScrapeStatus.OK, None
        except Exception as exc:
            if _is_tarpit_or_reset(exc):
                self._consecutive_tarpits += 1
                if self._consecutive_tarpits >= self.max_consecutive_tarpits:
                    self._circuit_open = True
                    self._last_block_reason = self._tarpit_message()
                    return [], ScrapeStatus.BLOCKED, self._tarpit_message()

        # Attempt 2: Frontend HTML search page fallback
        try:
            html_resp = self.http.get(
                html_url,
                extra_headers={"Referer": "https://altex.ro/home/"},
                timeout_seconds=self.request_timeout_s,
            )
            self._consecutive_tarpits = 0
        except Exception as exc:
            if _is_tarpit_or_reset(exc):
                self._consecutive_tarpits += 1
                if self._consecutive_tarpits >= self.max_consecutive_tarpits:
                    self._circuit_open = True
                    self._last_block_reason = self._tarpit_message()
                return [], ScrapeStatus.BLOCKED, self._tarpit_message()
            return [], ScrapeStatus.ERROR, f"{type(exc).__name__}: {exc}"

        if html_resp.is_blocked:
            self._consecutive_blocks += 1
            self._last_block_reason = html_resp.block_reason or api_blocked_reason
            if self._consecutive_blocks >= self.max_consecutive_tarpits:
                self._circuit_open = True
            return [], ScrapeStatus.BLOCKED, self._last_block_reason
        if html_resp.status_code != 200:
            if api_blocked_reason:
                self._consecutive_blocks += 1
                self._last_block_reason = api_blocked_reason
                if self._consecutive_blocks >= self.max_consecutive_tarpits:
                    self._circuit_open = True
                return [], ScrapeStatus.BLOCKED, api_blocked_reason
            return [], ScrapeStatus.ERROR, f"HTTP {html_resp.status_code}"

        self._consecutive_blocks = 0
        listings = self.parse_search_html(html_resp.text)
        return listings, ScrapeStatus.OK, None

    @classmethod
    def parse_fenrir_json(cls, payload: Any) -> list[RawListing]:
        listings: list[RawListing] = []
        products: list[Any] = []
        if isinstance(payload, dict):
            for key in ("products", "items", "data", "results"):
                val = payload.get(key)
                if isinstance(val, list):
                    products = val
                    break
        elif isinstance(payload, list):
            products = payload

        for prod in products:
            if isinstance(prod, dict):
                item = cls._product_dict_to_listing(prod)
                if item is not None:
                    listings.append(item)

        return deduplicate_listings(listings)

    @classmethod
    def parse_search_html(cls, html_text: str) -> list[RawListing]:
        doc = parse_html(html_text)
        listings: list[RawListing] = []

        # Strategy 1: Next.js __NEXT_DATA__ JSON payload
        next_script = doc.find(tag="script", id_="__NEXT_DATA__")
        if next_script is not None:
            raw_json = next_script.raw_script_text().strip()
            if raw_json:
                try:
                    data = json.loads(raw_json)
                    cls._walk_next_data_products(data, listings)
                except json.JSONDecodeError:
                    pass

        # Strategy 2: HTML product cards (Products-item / Product / /cpd/ links)
        if not listings:
            cards = doc.find_all(tag=("li", "div"), class_=("Products-item", "Product"))
            for card in cards:
                item = cls._parse_html_card(card)
                if item is not None:
                    listings.append(item)

        # Strategy 3: JSON-LD fallback
        if not listings:
            listings.extend(extract_json_ld_listings(doc, cls.site_name, cls.base_url))

        return deduplicate_listings(listings)

    @classmethod
    def _walk_next_data_products(cls, node: Any, out: list[RawListing]) -> None:
        if isinstance(node, list):
            for elem in node:
                cls._walk_next_data_products(elem, out)
            return
        if not isinstance(node, dict):
            return

        if "name" in node and ("price" in node or "final_price" in node) and (
            "url_key" in node or "sku" in node or "url" in node
        ):
            item = cls._product_dict_to_listing(node)
            if item is not None:
                out.append(item)
                return

        for val in node.values():
            if isinstance(val, (dict, list)):
                cls._walk_next_data_products(val, out)

    @classmethod
    def _product_dict_to_listing(cls, prod: dict[str, Any]) -> Optional[RawListing]:
        # Skip resealed / open-box items
        if prod.get("filter_resealed") in (1, True, "1", "true"):
            return None

        title = str(prod.get("name") or prod.get("title") or "").strip()
        price = parse_ron_price(
            prod.get("price")
            if prod.get("price") is not None
            else (prod.get("final_price") or prod.get("special_price"))
        )
        if not title or price is None:
            return None

        old_price = parse_ron_price(prod.get("regular_price") or prod.get("old_price"))
        if old_price is not None and old_price <= price:
            old_price = None

        sku = str(prod.get("sku") or "").strip() or None
        url_key = str(prod.get("url_key") or "").strip("/")
        raw_url = str(prod.get("url") or "").strip()

        if raw_url:
            url = urllib.parse.urljoin(cls.base_url, raw_url)
        elif url_key and sku:
            url = f"{cls.base_url}/{url_key}/cpd/{sku}/"
        elif url_key:
            url = f"{cls.base_url}/{url_key}/"
        else:
            url = cls.base_url

        in_stock = True
        for stock_key in ("is_in_stock", "in_stock"):
            if stock_key in prod and prod[stock_key] is not None:
                in_stock = bool(prod[stock_key])
                break
        else:
            stock_status = prod.get("stock_status")
            if stock_status in (0, False, "0", "out_of_stock", "stoc_epuizat"):
                in_stock = False

        return RawListing(
            site=cls.site_name,
            title=title,
            price_ron=price,
            old_price_ron=old_price,
            url=url,
            in_stock=in_stock,
            sku=sku,
        )

    @classmethod
    def _parse_html_card(cls, card: HtmlNode) -> Optional[RawListing]:
        link = card.find(
            tag="a", predicate=lambda n: "/cpd/" in (n.get("href") or "")
        ) or card.find(tag="a")
        url = urllib.parse.urljoin(cls.base_url, link.get("href") or "") if link else cls.base_url

        name_node = card.find(class_=("Product-name", "Product-title")) or card.find(tag="h2")
        title = ""
        if name_node is not None:
            title = name_node.text()
        elif link is not None:
            title = (link.get("title") or link.text()).strip()

        price_node = card.find(
            predicate=lambda n: any(
                c in n.classes for c in ("Price-current", "Price", "text-red-brand")
            )
        )
        price = price_node.extract_price() if price_node is not None else None
        if price is None:
            lei_node = card.find_innermost_price_node(("lei", "ron"))
            if lei_node is not None:
                price = lei_node.extract_price()

        old_node = card.find(class_=("Price-old", "line-through"))
        old_price = old_node.extract_price() if old_node is not None else None
        if old_price is not None and price is not None and old_price <= price:
            old_price = None

        text_lower = card.text().lower()
        in_stock = not any(
            bad in text_lower for bad in ("stoc epuizat", "indisponibil", "out of stock")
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
