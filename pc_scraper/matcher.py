from __future__ import annotations

import re
import unicodedata
from typing import Iterable, Optional

from pc_scraper.models import ComponentSpec, RawListing

# Cross-category tokens that indicate a full prebuilt PC rather than a single component
_CATEGORY_DISQUALIFIERS: dict[str, tuple[str, ...]] = {
    "cpus": ("ssd", "geforce rtx", "radeon rx", "ddr5-sdram", "ddr4-sdram"),
    "gpus": ("ryzen", "intel core", "core ultra", "ssd", "ddr5-sdram"),
    "ram_sticks": ("ryzen", "intel core", "geforce rtx", "radeon rx", "ssd"),
    "motherboards": ("geforce rtx", "radeon rx", "ssd"),
    "ssds": ("ryzen", "intel core", "geforce rtx", "radeon rx"),
}
_TOKEN_SYNONYMS: dict[str, tuple[str, ...]] = {
    "1tb": ("1tb", "1000gb", "1024gb"),
    "2tb": ("2tb", "2000gb", "2048gb"),
    "4tb": ("4tb", "4000gb", "4096gb"),
    "500gb": ("500gb", "512gb", "480gb"),
    "512gb": ("512gb", "500gb", "480gb"),
    "32gb": ("32gb", "2x16gb"),
    "64gb": ("64gb", "2x32gb"),
}


def normalize_hardware_text(text: str) -> str:
    """Normalize product titles & tokens for reliable PC component matching."""
    if not text:
        return ""
    # Strip diacritics (ăâîșț -> aaist)
    decomposed = unicodedata.normalize("NFKD", text)
    ascii_text = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    s = ascii_text.lower()

    # Strip trademark symbols & quotes
    for sym in ("™", "®", "©", '"', "'", "„", "”"):
        s = s.replace(sym, " ")

    # Standardize common hardware compounds
    s = re.sub(r"\bwi[\s\-]?fi\b", "wifi", s)
    s = re.sub(r"\bpci[\s\-]?express\b", "pcie", s)
    s = re.sub(r"\bm\.2\b", "m2", s)
    s = re.sub(r"\b2\s*[x×*]\s*(\d+)\s*gb\b", r"2x\1gb", s)
    s = re.sub(r"(\d+)\s+(tb|gb|mhz|mt/s)\b", r"\1\2", s)
    s = re.sub(r"\bcl[\s\-]?(\d+)\b", r"cl\1", s)

    # Collapse punctuation (except hyphens inside model codes and + in nitro+) to spaces
    s = re.sub(r"[,;/()\[\]{}:|]+", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s


def _token_present(norm_title: str, raw_token: str) -> bool:
    norm_tok = normalize_hardware_text(raw_token)
    if not norm_tok:
        return True

    candidates = _TOKEN_SYNONYMS.get(norm_tok, (norm_tok,))
    # Also create a hyphen-relaxed view of the title (e.g. "b650 plus" vs "b650-plus")
    relaxed_title = norm_title.replace("-", " ")

    for cand in candidates:
        escaped = re.escape(cand)
        pattern = rf"(?<![a-z0-9]){escaped}(?![a-z0-9])"
        if re.search(pattern, norm_title):
            return True
        cand_relaxed = cand.replace("-", " ")
        if cand_relaxed != cand:
            pattern_relaxed = rf"(?<![a-z0-9]){re.escape(cand_relaxed)}(?![a-z0-9])"
            if re.search(pattern_relaxed, relaxed_title):
                return True
    return False


def score_listing(
    spec: ComponentSpec,
    listing: RawListing,
    global_excluded_phrases: Iterable[str] = (),
) -> float:
    """
    Validate and score a RawListing against a ComponentSpec.
    Returns 0.0 if disqualified, or a score in (0.0, 100.0] if valid.
    """
    if not listing.title or listing.price_ron is None or listing.price_ron <= 0:
        return 0.0

    if spec.min_price_ron and listing.price_ron < spec.min_price_ron:
        return 0.0
    if spec.max_price_ron is not None and listing.price_ron > spec.max_price_ron:
        return 0.0

    norm_title = normalize_hardware_text(listing.title)

    for phrase in global_excluded_phrases:
        if _token_present(norm_title, phrase):
            return 0.0

    for cross_tok in _CATEGORY_DISQUALIFIERS.get(spec.category, ()):
        if _token_present(norm_title, cross_tok):
            return 0.0

    for bad_tok in spec.excluded_tokens:
        if _token_present(norm_title, bad_tok):
            return 0.0

    for req_tok in spec.required_tokens:
        if not _token_present(norm_title, req_tok):
            return 0.0

    # Base valid score + bonus for extra query word overlap and stock availability
    score = 70.0
    query_words = normalize_hardware_text(spec.name).split()
    if query_words:
        matched_words = sum(1 for w in query_words if _token_present(norm_title, w))
        score += 25.0 * (matched_words / len(query_words))

    if listing.in_stock:
        score += 5.0

    return round(min(score, 100.0), 2)


def select_best_listing(
    spec: ComponentSpec,
    listings: Iterable[RawListing],
    global_excluded_phrases: Iterable[str] = (),
) -> tuple[Optional[RawListing], float]:
    """
    Choose the best matching product offer from a retailer's search results.
    Prefers in-stock valid matches with the lowest price; falls back to out-of-stock valid matches.
    """
    scored: list[tuple[RawListing, float]] = []
    for item in listings:
        sc = score_listing(spec, item, global_excluded_phrases)
        if sc > 0:
            scored.append((item, sc))

    if not scored:
        return None, 0.0

    # Sort priority:
    # 1. In-stock first (not item.in_stock -> False < True)
    # 2. High relevance tier (score >= 75 first)
    # 3. Lowest price in RON (so we compare the best legitimate price on each store)
    # 4. Higher match score tie-breaker
    scored.sort(
        key=lambda pair: (
            not pair[0].in_stock,
            pair[1] < 75.0,
            pair[0].price_ron if pair[0].price_ron is not None else float("inf"),
            -pair[1],
        )
    )
    return scored[0]
