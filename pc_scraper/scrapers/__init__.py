from __future__ import annotations

from pc_scraper.scrapers.altex import AltexScraper
from pc_scraper.scrapers.base import BaseScraper
from pc_scraper.scrapers.emag import EmagScraper
from pc_scraper.scrapers.evomag import EvomagScraper
from pc_scraper.scrapers.forit import ForitScraper
from pc_scraper.scrapers.vexio import VexioScraper

SCRAPER_REGISTRY: dict[str, type[BaseScraper]] = {
    "emag": EmagScraper,
    "altex": AltexScraper,
    "evomag": EvomagScraper,
    "vexio": VexioScraper,
    "forit": ForitScraper,
}

__all__ = [
    "BaseScraper",
    "EmagScraper",
    "AltexScraper",
    "EvomagScraper",
    "VexioScraper",
    "ForitScraper",
    "SCRAPER_REGISTRY",
]
