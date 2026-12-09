from __future__ import annotations

import html
import re
from typing import Any, Optional

# Matches a numeric price token such as 12.345,67 or 2.499 or 2499.99 or 459,99
_PRICE_TOKEN_RE = re.compile(r"\d[\d.,]*\d|\d+")

# Converts e.g. 2.499<sup>99</sup> or <span>2.499</span><sup class="Price-dec">99</sup> into 2.499,99
_SUP_DECIMALS_RE = re.compile(
    r"(\d)(?:\s*</\w+>)*\s*<sup\b[^>]*>\s*[,.]?(\d{2})\s*</sup>",
    re.IGNORECASE,
)
_TAG_RE = re.compile(r"<[^>]+>")


def parse_html_price(raw_html: str) -> Optional[float]:
    """Parse a Romanian retail price from an HTML fragment (handling <sup>99</sup> and <span>,99</span>)."""
    if not raw_html:
        return None
    normalized = _SUP_DECIMALS_RE.sub(r"\1,\2", raw_html)
    text = html.unescape(_TAG_RE.sub(" ", normalized))
    # Rejoin split decimal spans like "2.499 ,99 Lei" -> "2.499,99 Lei"
    text = re.sub(r"(\d)\s*,\s*(\d{1,2})\b", r"\1,\2", text)
    return parse_ron_price(text)


def parse_ron_price(value: Any) -> Optional[float]:
    """Parse a price value (float, int, JSON string, or Romanian '2.499,99 Lei' text) into RON float."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        val = float(value)
        return round(val, 2) if val > 0 else None

    text = html.unescape(str(value)).strip()
    if not text:
        return None

    # Normalize non-breaking spaces and thin spaces inside numbers (e.g. "2 499,99 Lei")
    text = text.replace("\xa0", " ").replace("\u202f", " ")
    text = re.sub(r"(\d)\s+(\d{3}\b)", r"\1.\2", text)

    matches = _PRICE_TOKEN_RE.findall(text)
    if not matches:
        return None

    # Pick the first plausible price token
    for token in matches:
        parsed = _parse_number_token(token)
        if parsed is not None and parsed > 0:
            return round(parsed, 2)
    return None


def _parse_number_token(token: str) -> Optional[float]:
    token = token.strip(".,")
    if not token:
        return None

    has_dot = "." in token
    has_comma = "," in token

    try:
        if has_dot and has_comma:
            # Whichever separator appears last is the decimal separator
            if token.rfind(",") > token.rfind("."):
                # Romanian format: 2.499,99
                cleaned = token.replace(".", "").replace(",", ".")
            else:
                # US format: 2,499.99
                cleaned = token.replace(",", "")
            return float(cleaned)

        if has_comma:
            parts = token.split(",")
            if len(parts) == 2 and len(parts[1]) in (1, 2):
                # Decimal comma: 459,99
                return float(f"{parts[0]}.{parts[1]}")
            # Thousands comma: 2,499
            return float(token.replace(",", ""))

        if has_dot:
            parts = token.split(".")
            if len(parts) > 2:
                # Multiple dots -> thousands separators: 12.345.678
                return float(token.replace(".", ""))
            int_part, frac_part = parts
            if len(frac_part) in (1, 2):
                # Decimal dot (JSON / schema.org): 2499.99
                return float(token)
            if len(frac_part) == 3 and 1 <= len(int_part) <= 3:
                # Romanian thousands dot without decimals: 2.499 Lei -> 2499.0
                return float(int_part + frac_part)
            return float(token)

        return float(token)
    except ValueError:
        return None
