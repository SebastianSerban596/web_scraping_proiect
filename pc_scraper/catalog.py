from __future__ import annotations

import json
from pathlib import Path
from typing import Iterable, Optional

from pc_scraper.models import ComponentSpec

DEFAULT_CATALOG_PATH = Path(__file__).resolve().parent.parent / "data" / "components.json"

CATEGORY_LABELS = {
    "cpus": "CPUs",
    "gpus": "GPUs",
    "ram_sticks": "RAM Sticks",
    "motherboards": "Motherboards",
    "ssds": "SSDs",
}


def load_catalog(
    path: Path = DEFAULT_CATALOG_PATH,
    categories: Optional[Iterable[str]] = None,
    limit_per_category: Optional[int] = None,
) -> tuple[list[ComponentSpec], list[str]]:
    """Load component specifications and global excluded phrases from JSON."""
    raw = json.loads(path.read_text(encoding="utf-8"))
    global_excluded = list(raw.get("metadata", {}).get("global_excluded_phrases", []))

    allowed_categories = {c.lower().strip() for c in categories} if categories else None
    per_cat_counts: dict[str, int] = {}
    specs: list[ComponentSpec] = []

    for item in raw.get("components", []):
        cat = item["category"].lower().strip()
        if allowed_categories and cat not in allowed_categories:
            continue
        count = per_cat_counts.get(cat, 0)
        if limit_per_category is not None and count >= limit_per_category:
            continue
        per_cat_counts[cat] = count + 1
        specs.append(
            ComponentSpec(
                id=item["id"],
                category=cat,
                name=item["name"],
                search_query=item["search_query"],
                required_tokens=list(item.get("required_tokens", [])),
                excluded_tokens=list(item.get("excluded_tokens", [])),
                preferred_tokens=list(item.get("preferred_tokens", [])),
                fallback_queries=list(item.get("fallback_queries", [])),
                min_price_ron=float(item.get("min_price_ron", 0.0)),
                max_price_ron=(
                    float(item["max_price_ron"])
                    if item.get("max_price_ron") is not None
                    else None
                ),
            )
        )

    return specs, global_excluded
