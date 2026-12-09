from __future__ import annotations

from pc_scraper.scrapers.altex import AltexScraper
from pc_scraper.scrapers.base import BaseScraper
from pc_scraper.scrapers.emag import EmagScraper
from pc_scraper.scrapers.evomag import EvomagScraper

SCRAPER_REGISTRY: dict[str, type[BaseScraper]] = {
    "emag": EmagScraper,
    "altex": AltexScraper,
    "evomag": EvomagScraper,
}

__all__ = [
    "BaseScraper",
    "EmagScraper",
    "AltexScraper",
    "EvomagScraper",
    "SCRAPER_REGISTRY",
]
