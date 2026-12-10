from __future__ import annotations

import re
import unicodedata
from typing import Iterable, Optional

from pc_scraper.models import ComponentSpec, RawListing

# Cross-category tokens that indicate a full prebuilt PC rather than a single component
_CATEGORY_DISQUALIFIERS: dict[str, tuple[str, ...]] = {
    "cpus": ("ssd", "geforce rtx", "radeon rx", "ddr5-sdram", "ddr4-sdram"),
    "gpus": ("ryzen", "intel core", "core ultra", "ssd", "ddr5-sdram"),
    "ram_sticks": (
        "ryzen 3",
        "ryzen 5",
        "ryzen 7",
        "ryzen 9",
        "core i3",
        "core i5",
        "core i7",
        "core i9",
        "core ultra",
        "geforce rtx",
        "radeon rx",
        "ssd",
        "hdd",
    ),
    "motherboards": (
        "geforce rtx",
        "radeon rx",
        "ssd 1tb",
        "ssd 2tb",
        "ssd 4tb",
        "ssd 512gb",
        "ssd 500gb",
        "1tb ssd",
        "2tb ssd",
        "4tb ssd",
        "512gb ssd",
        "500gb ssd",
    ),
    "ssds": ("ryzen", "intel core", "geforce rtx", "radeon rx"),
}
_TOKEN_SYNONYMS: dict[str, tuple[str, ...]] = {
    "1tb": ("1tb", "1000gb", "1024gb"),
    "2tb": ("2tb", "2000gb", "2048gb"),
    "4tb": ("4tb", "4000gb", "4096gb"),
    "500gb": ("500gb", "512gb", "480gb"),
    "512gb": ("512gb", "500gb", "480gb"),
    "16gb": ("16gb", "2x8gb"),
    "32gb": ("32gb", "2x16gb"),
    "64gb": ("64gb", "2x32gb"),
}


def normalize_hardware_text(text: str) -> str:
    """Normalize product titles & tokens for reliable PC component matching."""
    if not text:
        return ""
    # Strip trademark symbols & quotes BEFORE NFKD decomposition (otherwise '™' decomposes to 'TM', turning 'RTX™' into 'rtxtm')
    cleaned = text
    for sym in ("™", "®", "©", '"', "'", "„", "”"):
        cleaned = cleaned.replace(sym, " ")

    # Strip diacritics (ăâîșț -> aaist)
    decomposed = unicodedata.normalize("NFKD", cleaned)
    ascii_text = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    s = ascii_text.lower()

    # Standardize common hardware compounds
    s = re.sub(r"\bwi[\s\-]?fi\b", "wifi", s)
    s = re.sub(r"\bpci[\s\-]?express\b", "pcie", s)
    s = re.sub(r"\bm\.2\b", "m2", s)
    s = re.sub(r"\b(\d+)\.0\s*(tb|gb)\b", r"\1\2", s)
    s = re.sub(r"\b([1248])\s*[x×*]\s*(\d+)\s*gb\b", r"\1x\2gb", s)
    s = re.sub(r"(\d+)\s+(tb|gb)\b", r"\1\2", s)
    s = re.sub(r"\b(\d+)\s*(?:mhz|mt/s)\b", r"\1 mhz", s)
    s = re.sub(r"\bcl[\s\-]?(\d+)\b", r"cl\1", s)

    # Collapse punctuation (except hyphens inside model codes and + in nitro+) to spaces
    s = re.sub(r"[,;/()\[\]{}:|]+", " ", s)
    s = re.sub(r"\s+", " ", s).strip()

    # Decode CAS latency embedded in RAM SKUs (e.g. 6000C30, 6000Z30, 6000J30, 6000HC30, KF560C30)
    sku_latencies = re.findall(
        r"(?:(?:3200|3600|4800|5200|5600|6000|6400|6600|7200)(?:hc|c|z|j)(\d{2})|\bkf[45]\d{2}c(\d{2}))",
        s,
    )
    for g1, g2 in sku_latencies:
        lat = g1 or g2
        if lat and not re.search(rf"(?<![a-z0-9])cl{lat}(?![a-z0-9])", s):
            s = f"{s} cl{lat}"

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

    # Reject titles starting with full-system prefixes while still allowing
    # single components whose description mentions "compatibil PC si Laptop".
    if spec.category in ("cpus", "gpus", "ram_sticks", "motherboards", "ssds"):
        if norm_title.startswith(
            ("laptop ", "notebook ", "ultrabook ", "sistem ", "calculator ", "pc gaming ", "desktop ")
        ):
            return 0.0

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

    # Base valid score + bonus for extra query word overlap, stock availability, and preferences
    score = 70.0
    query_words = normalize_hardware_text(spec.name).split()
    if query_words:
        matched_words = sum(1 for w in query_words if _token_present(norm_title, w))
        score += 25.0 * (matched_words / len(query_words))

    if listing.in_stock:
        score += 5.0

    if spec.preferred_tokens:
        pref_matches = sum(1 for pt in spec.preferred_tokens if _token_present(norm_title, pt))
        score += 6.0 * (pref_matches / len(spec.preferred_tokens))

    # Prefer retail Box CPUs over cheaper Tray/Bulk/MPK OEM units unless explicitly requested
    norm_spec_name = normalize_hardware_text(spec.name)
    if spec.category == "cpus" and not _token_present(norm_spec_name, "tray"):
        if any(_token_present(norm_title, pkg) for pkg in ("tray", "bulk", "mpk")):
            score = max(1.0, score - 12.0)

    return round(min(score, 100.0), 2)


def diagnose_rejection(
    spec: ComponentSpec,
    listings: Iterable[RawListing],
    global_excluded_phrases: Iterable[str] = (),
) -> str:
    """Return a concise explanation of why the closest candidate was rejected."""
    best_rank: tuple[int, int] = (-1, -1)
    best_reason = "No matching component passed title/price validation"
    global_list = tuple(global_excluded_phrases)

    for item in listings:
        title = item.title or ""
        norm_title = normalize_hardware_text(title)
        req_hits = sum(1 for rt in spec.required_tokens if _token_present(norm_title, rt))
        is_prebuilt = norm_title.startswith(
            ("laptop ", "notebook ", "ultrabook ", "sistem ", "calculator ", "pc gaming ", "desktop ")
        )

        reason: Optional[str] = None
        if not title or item.price_ron is None or item.price_ron <= 0:
            reason = "missing title or price"
        elif is_prebuilt:
            reason = "prebuilt/laptop prefix"
        else:
            for phrase in global_list:
                if _token_present(norm_title, phrase):
                    reason = f"global excluded '{phrase}'"
                    break
            if reason is None:
                for cross_tok in _CATEGORY_DISQUALIFIERS.get(spec.category, ()):
                    if _token_present(norm_title, cross_tok):
                        reason = f"cross-category token '{cross_tok}'"
                        break
            if reason is None:
                for bad_tok in spec.excluded_tokens:
                    if _token_present(norm_title, bad_tok):
                        reason = f"excluded token '{bad_tok}'"
                        break
            if reason is None:
                missing = [rt for rt in spec.required_tokens if not _token_present(norm_title, rt)]
                if missing:
                    reason = f"missing token '{missing[0]}'"
            if reason is None:
                if spec.min_price_ron and item.price_ron < spec.min_price_ron:
                    reason = f"price {item.price_ron:.2f} < min {spec.min_price_ron:.0f}"
                elif spec.max_price_ron is not None and item.price_ron > spec.max_price_ron:
                    reason = f"price {item.price_ron:.2f} > max {spec.max_price_ron:.0f}"

        rank = (0 if is_prebuilt else 1, req_hits)
        if reason is not None and rank > best_rank:
            best_rank = rank
            short_title = title[:55].replace("\n", " ").strip()
            price_str = f"{item.price_ron:.2f} RON" if item.price_ron is not None else "N/A"
            best_reason = f"No match (closest: '{short_title}' @ {price_str} -> {reason})"

    return best_reason


def select_best_listing(
    spec: ComponentSpec,
    listings: Iterable[RawListing],
    global_excluded_phrases: Iterable[str] = (),
) -> tuple[Optional[RawListing], float]:
    """
    Choose the best matching product offer from a retailer's search results.
    Prefers in-stock high-confidence matches with the lowest price; falls back to lower-confidence
    or out-of-stock valid matches.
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
    # 2. High confidence tier (>= 90 in-stock / >= 85 out-of-stock, i.e. >=60% name overlap & not Tray)
    # 3. Lowest price in RON (so we compare the best legitimate price on each store)
    # 4. Higher match score tie-breaker
    scored.sort(
        key=lambda pair: (
            not pair[0].in_stock,
            pair[1] < (90.0 if pair[0].in_stock else 85.0),
            pair[0].price_ron if pair[0].price_ron is not None else float("inf"),
            -pair[1],
        )
    )
    return scored[0]
