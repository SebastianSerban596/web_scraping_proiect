from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Optional


class ScrapeStatus(str, Enum):
    OK = "ok"
    NOT_FOUND = "not_found"
    BLOCKED = "blocked"
    ERROR = "error"


@dataclass(frozen=True)
class ComponentSpec:
    id: str
    category: str
    name: str
    search_query: str
    required_tokens: list[str] = field(default_factory=list)
    excluded_tokens: list[str] = field(default_factory=list)
    preferred_tokens: list[str] = field(default_factory=list)
    fallback_queries: list[str] = field(default_factory=list)
    min_price_ron: float = 0.0
    max_price_ron: Optional[float] = None


@dataclass
class RawListing:
    """A single product candidate extracted from a retailer search/product page."""

    site: str
    title: str
    price_ron: Optional[float]
    url: str
    old_price_ron: Optional[float] = None
    in_stock: bool = True
    sku: Optional[str] = None


@dataclass
class ScrapeResult:
    """Validated result for one ComponentSpec on one retailer site."""

    component_id: str
    category: str
    component_name: str
    site: str
    status: ScrapeStatus
    search_url: str
    matched_title: Optional[str] = None
    price_ron: Optional[float] = None
    old_price_ron: Optional[float] = None
    currency: str = "RON"
    in_stock: Optional[bool] = None
    product_url: Optional[str] = None
    match_score: float = 0.0
    candidates_found: int = 0
    error_message: Optional[str] = None


@dataclass
class SiteOfferComparison:
    """Current & historical price status for one site on one component."""

    site: str
    status: str
    price_ron: Optional[float]
    old_price_ron: Optional[float]
    in_stock: Optional[bool]
    matched_title: Optional[str]
    product_url: Optional[str]
    search_url: Optional[str]
    prev_price_ron: Optional[float] = None
    price_change_ron: Optional[float] = None
    price_change_pct: Optional[float] = None
    trend: str = "NEW"  # DOWN, UP, UNCHANGED, NEW, N/A
    historical_low_ron: Optional[float] = None
    historical_high_ron: Optional[float] = None


@dataclass
class ComponentComparison:
    """Compiled cross-website comparison & price change summary for one component."""

    component_id: str
    category: str
    component_name: str
    offers: dict[str, SiteOfferComparison]
    cheapest_site: Optional[str] = None
    lowest_price_ron: Optional[float] = None
    most_expensive_site: Optional[str] = None
    highest_price_ron: Optional[float] = None
    average_price_ron: Optional[float] = None
    max_savings_ron: Optional[float] = None
    max_savings_pct: Optional[float] = None
    best_prev_price_ron: Optional[float] = None
    best_price_change_ron: Optional[float] = None
    best_price_change_pct: Optional[float] = None
    best_trend: str = "N/A"
