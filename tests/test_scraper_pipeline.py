from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock

from pc_scraper.catalog import load_catalog
from pc_scraper.comparator import build_comparisons
from pc_scraper.http_client import HttpResponse, PoliteHttpClient
from pc_scraper.matcher import select_best_listing
from pc_scraper.models import ComponentSpec, RawListing, ScrapeResult, ScrapeStatus
from pc_scraper.price_utils import parse_html_price, parse_ron_price
from pc_scraper.reporter import export_all_reports
from pc_scraper.scrapers.altex import AltexScraper
from pc_scraper.scrapers.emag import EmagScraper
from pc_scraper.scrapers.evomag import EvomagScraper
from pc_scraper.scrapers.forit import ForitScraper
from pc_scraper.scrapers.vexio import VexioScraper
from pc_scraper.storage import PriceDatabase


class TestCatalogIntegrity(unittest.TestCase):
    def test_catalog_has_10_components_per_5_categories(self) -> None:
        specs, global_excluded = load_catalog()
        self.assertEqual(len(specs), 50)
        self.assertGreater(len(global_excluded), 5)

        counts: dict[str, int] = {}
        ids: set[str] = set()
        for s in specs:
            counts[s.category] = counts.get(s.category, 0) + 1
            self.assertNotIn(s.id, ids, f"Duplicate component id: {s.id}")
            ids.add(s.id)
            self.assertTrue(s.name)
            self.assertTrue(s.search_query)
            self.assertTrue(s.required_tokens)

        self.assertEqual(
            counts,
            {
                "cpus": 10,
                "gpus": 10,
                "ram_sticks": 10,
                "motherboards": 10,
                "ssds": 10,
            },
        )


class TestPriceParsing(unittest.TestCase):
    def test_romanian_and_json_prices(self) -> None:
        self.assertEqual(parse_ron_price("2.499,99 Lei"), 2499.99)
        self.assertEqual(parse_ron_price("de la 1.299,90 lei"), 1299.90)
        self.assertEqual(parse_ron_price("2.499 Lei"), 2499.00)
        self.assertEqual(parse_ron_price("459,99 RON"), 459.99)
        self.assertEqual(parse_ron_price("2499.99"), 2499.99)
        self.assertEqual(parse_ron_price(1899.5), 1899.50)

    def test_split_html_superscript_and_span_prices(self) -> None:
        emag_sup = '<p class="product-new-price">2.499<sup>99</sup> <span>Lei</span></p>'
        emag_span = '<p class="product-new-price">2.499<span>,99</span> <span>Lei</span></p>'
        altex_split = '<div class="Price-current"><span class="Price-int">3.149</span><sup class="Price-dec">90</sup></div>'
        self.assertEqual(parse_html_price(emag_sup), 2499.99)
        self.assertEqual(parse_html_price(emag_span), 2499.99)
        self.assertEqual(parse_html_price(altex_split), 3149.90)


class TestHardwareMatcher(unittest.TestCase):
    def test_filters_prebuilt_pcs_and_wrong_variants(self) -> None:
        specs, global_excl = load_catalog()
        gpu_spec = next(s for s in specs if s.id == "gpu-asus-dual-rtx-4070-super-evo-oc-12gb")

        candidates = [
            RawListing(
                site="emag",
                title="Sistem Desktop PC Gaming cu ASUS Dual GeForce RTX 4070 SUPER 12GB",
                price_ron=7999.99,
                url="https://www.emag.ro/sistem/pd/1",
            ),
            RawListing(
                site="emag",
                title="Placa video ASUS Dual GeForce RTX 4070 Ti SUPER OC 16GB GDDR6X",
                price_ron=4299.99,
                url="https://www.emag.ro/4070ti/pd/2",
            ),
            RawListing(
                site="emag",
                title="Placa video ASUS Dual GeForce RTX™ 4070 SUPER EVO OC, 12GB GDDR6X, 192-bit",
                price_ron=3299.99,
                url="https://www.emag.ro/4070s/pd/3",
            ),
        ]

        best, score = select_best_listing(gpu_spec, candidates, global_excl)
        self.assertIsNotNone(best)
        assert best is not None
        self.assertEqual(best.price_ron, 3299.99)
        self.assertGreater(score, 80.0)

    def test_matches_1024gb_synonym_for_1tb_ssd(self) -> None:
        specs, global_excl = load_catalog()
        kc3000 = next(s for s in specs if s.id == "ssd-kingston-kc3000-1tb")
        candidates = [
            RawListing(
                site="evomag",
                title="SSD Kingston KC3000 2048GB PCI Express 4.0 x4 M.2 2280",
                price_ron=749.99,
                url="https://www.evomag.ro/ssd-kingston-kc3000-2048gb.html",
            ),
            RawListing(
                site="evomag",
                title="SSD Kingston KC3000 1024GB PCI Express 4.0 x4 M.2 2280",
                price_ron=429.99,
                url="https://www.evomag.ro/ssd-kingston-kc3000-1024gb.html",
            ),
        ]
        best, _ = select_best_listing(kc3000, candidates, global_excl)
        self.assertIsNotNone(best)
        assert best is not None
        self.assertEqual(best.price_ron, 429.99)


class TestRetailerScrapers(unittest.TestCase):
    def test_emag_html_parser(self) -> None:
        sample_html = """
        <div id="card_grid">
          <div class="card-item card-standard js-product-data"
               data-name="Procesor AMD Ryzen 7 9800X3D, 5.2 GHz, Socket AM5"
               data-url="/procesor-amd-ryzen-7-9800x3d/pd/D12345MBM/">
            <div class="card-v2">
              <div class="card-v2-info">
                <a class="card-v2-title" href="/procesor-amd-ryzen-7-9800x3d/pd/D12345MBM/">
                  Procesor AMD Ryzen 7 9800X3D, 5.2 GHz, Socket AM5
                </a>
              </div>
              <div class="card-v2-pricing">
                <p class="product-old-price"><s>2.999<span>,99</span> Lei</s></p>
                <p class="product-new-price">2.699<sup>99</sup> <span>Lei</span></p>
                <span class="product-stock-status">în stoc</span>
              </div>
            </div>
          </div>
        </div>
        """
        listings = EmagScraper.parse_search_html(sample_html)
        self.assertEqual(len(listings), 1)
        self.assertEqual(listings[0].price_ron, 2699.99)
        self.assertEqual(listings[0].old_price_ron, 2999.99)
        self.assertTrue(listings[0].in_stock)
        self.assertEqual(
            listings[0].url,
            "https://www.emag.ro/procesor-amd-ryzen-7-9800x3d/pd/D12345MBM/",
        )

    def test_altex_fenrir_json_next_data_and_circuit_breaker(self) -> None:
        fenrir_payload = {
            "products": [
                {
                    "name": "Procesor AMD Ryzen 7 9800X3D, 4.7GHz - 5.2GHz, 104MB, AM5",
                    "sku": "CSA100100001084WOF",
                    "url_key": "procesor-amd-ryzen-7-9800x3d-am5",
                    "price": 2649.90,
                    "regular_price": 2799.90,
                    "stock_status": 1,
                }
            ]
        }
        json_listings = AltexScraper.parse_fenrir_json(fenrir_payload)
        self.assertEqual(len(json_listings), 1)
        self.assertEqual(json_listings[0].price_ron, 2649.90)

        next_html = f"""
        <html><body>
        <script id="__NEXT_DATA__" type="application/json">
        {json.dumps({"props": {"pageProps": {"initialState": {"catalog": fenrir_payload}}}})}
        </script>
        </body></html>
        """
        html_listings = AltexScraper.parse_search_html(next_html)
        self.assertEqual(len(html_listings), 1)
        self.assertEqual(html_listings[0].price_ron, 2649.90)

        # Verify Akamai tarpit circuit breaker trips cleanly after repeated read timeouts
        mock_http = MagicMock()
        mock_http.supports_http2 = False
        mock_http.get.side_effect = TimeoutError("The read operation timed out")
        scraper = AltexScraper(mock_http)
        spec = ComponentSpec("cpu-1", "cpus", "AMD Ryzen 7 9800X3D", "AMD Ryzen 7 9800X3D", ["9800x3d"])

        res1 = scraper.scrape_component(spec)
        self.assertEqual(res1.status, ScrapeStatus.BLOCKED)
        self.assertTrue(scraper._circuit_open)

        calls_after_open = mock_http.get.call_count
        res2 = scraper.scrape_component(spec)
        self.assertEqual(res2.status, ScrapeStatus.BLOCKED)
        # No extra HTTP calls once circuit breaker is open
        self.assertEqual(mock_http.get.call_count, calls_after_open)

    def test_evomag_nosto_graphql_and_html_parsers(self) -> None:
        nosto_payload = {
            "data": {
                "search": {
                    "products": {
                        "total": 2,
                        "hits": [
                            {
                                "productId": "4189539",
                                "name": "Procesor AMD Ryzen 7 9800X3D 4.7GHz, 96MB, 120W, AM5 (Box)",
                                "url": "https://www.evomag.ro/componente-pc-gaming-procesoare/amd-ryzen-7-9800x3d-4189539.html",
                                "price": 2209.99,
                                "listPrice": 2299.99,
                                "customFields": [
                                    {"key": "old_price", "value": "2299.99"},
                                    {"key": "stock_id", "value": "2404"},
                                    {"key": "stock_text", "value": "In stoc magazin"},
                                    {"key": "is_resealed", "value": "false"},
                                ],
                            },
                            {
                                "productId": "9999999",
                                "name": "Procesor AMD Ryzen 7 9800X3D Resigilat",
                                "url": "https://www.evomag.ro/resigilat.html",
                                "price": 1999.99,
                                "customFields": [{"key": "is_resealed", "value": "true"}],
                            },
                        ],
                    }
                }
            }
        }
        gql_listings = EvomagScraper.parse_nosto_graphql(nosto_payload)
        self.assertEqual(len(gql_listings), 1)
        self.assertEqual(gql_listings[0].price_ron, 2209.99)
        self.assertEqual(gql_listings[0].old_price_ron, 2299.99)
        self.assertTrue(gql_listings[0].in_stock)

        search_html = """
        <div class="nice_product_container">
          <div class="nice_product_item">
            <div class="npi_name">
              <h2>
                <a href="/componente-pc-gaming-procesoare/amd-procesor-amd-ryzen-7-9800x3d-4192831.html">
                  Procesor AMD Ryzen 7 9800X3D, 4.7 GHz, Socket AM5, Box
                </a>
              </h2>
            </div>
            <div class="npi_price">
              <span class="old_price">2.599,99 Lei</span>
              <span class="real_price">2.299,99 Lei</span>
            </div>
            <div class="stoc_produs">In stoc magazin</div>
          </div>
        </div>
        """
        listings = EvomagScraper.parse_page_html(search_html)
        self.assertEqual(len(listings), 1)
        self.assertEqual(listings[0].price_ron, 2299.99)
        self.assertEqual(listings[0].old_price_ron, 2599.99)
        self.assertTrue(listings[0].in_stock)
        self.assertEqual(
            listings[0].url,
            "https://www.evomag.ro/componente-pc-gaming-procesoare/amd-procesor-amd-ryzen-7-9800x3d-4192831.html",
        )

        redirect_html = """
        <html><head>
          <script type="application/ld+json">
          {
            "@context": "https://schema.org",
            "@type": "Product",
            "name": "Placa de baza MSI MAG B650 TOMAHAWK WIFI",
            "offers": {
              "@type": "Offer",
              "price": "989.99",
              "priceCurrency": "RON",
              "availability": "https://schema.org/InStock",
              "url": "https://www.evomag.ro/placi-de-baza/msi-mag-b650-tomahawk-wifi.html"
            }
          }
          </script>
        </head><body></body></html>
        """
        single = EvomagScraper.parse_page_html(redirect_html)
        self.assertEqual(len(single), 1)
        self.assertEqual(single[0].price_ron, 989.99)

    def test_forit_and_vexio_parsers_and_prebuilt_rejection(self) -> None:
        forit_html = """
        <div class="product-grid">
          <div class="p-card" data-name="AORUS PRIME 5 AP551, AMD Ryzen 7 9800X3D, 32 GB DDR5, SSD 2TB, GeForce RTX 5070 Ti 16GB">
            <div class="p-title"><a href="/aorus-pc-bp999">AORUS PRIME 5 AP551, AMD Ryzen 7 9800X3D, 32 GB DDR5, SSD 2TB, GeForce RTX 5070 Ti 16GB</a></div>
            <div class="p-stock p-stock-local">In stoc</div>
            <div class="p-price">16.999,99<span class="cur"> lei</span></div>
          </div>
          <div class="p-card" data-name="Procesor AMD Ryzen 7 9800X3D Tray">
            <div class="p-title"><a href="/procesor-amd-ryzen-7-9800x3d-tray-bp612469">Procesor AMD Ryzen 7 9800X3D Tray</a></div>
            <div class="p-stock p-stock-supplier"><span class="dot"></span>Stoc furnizor</div>
            <div class="p-price-row">
              <div class="p-price">2.392,33<span class="cur"> lei</span></div>
              <button class="p-add" data-product='{"id":612469,"title":"Procesor AMD Ryzen 7 9800X3D Tray","price":2392.33,"was":2499.99,"href":"/procesor-amd-ryzen-7-9800x3d-tray-bp612469"}'>Adaugă</button>
            </div>
          </div>
        </div>
        """
        forit_listings = ForitScraper.parse_page_html(forit_html)
        self.assertEqual(len(forit_listings), 2)

        specs, global_excl = load_catalog()
        cpu_spec = next(s for s in specs if s.id == "cpu-amd-ryzen-7-9800x3d")
        best, _ = select_best_listing(cpu_spec, forit_listings, global_excl)
        self.assertIsNotNone(best)
        assert best is not None
        self.assertEqual(best.price_ron, 2392.33)
        self.assertEqual(best.old_price_ron, 2499.99)
        self.assertTrue(best.in_stock)

        vexio_html = """
        <article class="product-box">
          <h2 class="name"><a href="https://www.vexio.ro/procesoare/amd/9800x3d_P12345/">Procesor AMD Ryzen 7 9800X3D</a></h2>
          <div class="product-price-box">
            <span class="old-price">2.550,00 lei</span>
            <span class="price">2.349,99 lei</span>
          </div>
          <span class="in-stock">În stoc</span>
        </article>
        """
        vexio_listings = VexioScraper.parse_page_html(vexio_html)
        self.assertEqual(len(vexio_listings), 1)
        self.assertEqual(vexio_listings[0].price_ron, 2349.99)
        self.assertEqual(vexio_listings[0].old_price_ron, 2550.00)

        # Verify Vexio Cloudflare 403 circuit breaker trips after 2 consecutive blocks
        mock_http = MagicMock()
        mock_http.get.return_value = HttpResponse(
            url="https://www.vexio.ro/?s=9800x3d",
            status_code=403,
            text="<html><title>Just a moment...</title></html>",
            headers={},
            is_blocked=True,
            block_reason="HTTP 403 access/rate-limit restriction",
        )
        v_scraper = VexioScraper(mock_http)
        self.assertEqual(v_scraper.scrape_component(cpu_spec).status, ScrapeStatus.BLOCKED)
        self.assertEqual(v_scraper.scrape_component(cpu_spec).status, ScrapeStatus.BLOCKED)
        self.assertTrue(v_scraper._circuit_open)
        self.assertEqual(mock_http.get.call_count, 2)
        # 3rd call skips network immediately
        self.assertEqual(v_scraper.scrape_component(cpu_spec).status, ScrapeStatus.BLOCKED)
        self.assertEqual(mock_http.get.call_count, 2)

    def test_antibot_block_classification(self) -> None:
        resp = HttpResponse(
            url="https://www.emag.ro/search/rtx",
            status_code=200,
            text="<html><title>Just a moment...</title><div class='cf-turnstile'></div></html>",
            headers={},
        )
        PoliteHttpClient._classify_block(resp)
        self.assertTrue(resp.is_blocked)
        self.assertIn("cf-turnstile", resp.block_reason or "")


class TestStorageComparisonAndReports(unittest.TestCase):
    def test_multi_run_price_change_monitoring_and_exports(self) -> None:
        spec = ComponentSpec(
            id="cpu-amd-ryzen-7-9800x3d",
            category="cpus",
            name="AMD Ryzen 7 9800X3D",
            search_query="AMD Ryzen 7 9800X3D",
            required_tokens=["ryzen 7", "9800x3d"],
        )

        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            db = PriceDatabase(tmp_dir / "prices.db")

            # Run 1
            r1 = db.start_run(["emag", "altex", "evomag"], 1)
            db.save_results(
                r1,
                [
                    ScrapeResult(spec.id, spec.category, spec.name, "emag", ScrapeStatus.OK, "u1", spec.name, 2404.90, in_stock=True, product_url="https://emag.ro/p1"),
                    ScrapeResult(spec.id, spec.category, spec.name, "altex", ScrapeStatus.OK, "u2", spec.name, 2399.90, in_stock=True, product_url="https://altex.ro/p1"),
                    ScrapeResult(spec.id, spec.category, spec.name, "evomag", ScrapeStatus.OK, "u3", spec.name, 2299.99, in_stock=True, product_url="https://evomag.ro/p1"),
                ],
            )
            db.finish_run(r1)

            # Run 2: eMAG drops price to 2249.90 (-155.00 RON), evoMAG increases to 2349.99 (+50.00 RON), Altex unchanged
            r2 = db.start_run(["emag", "altex", "evomag"], 1)
            db.save_results(
                r2,
                [
                    ScrapeResult(spec.id, spec.category, spec.name, "emag", ScrapeStatus.OK, "u1", spec.name, 2249.90, in_stock=True, product_url="https://emag.ro/p1"),
                    ScrapeResult(spec.id, spec.category, spec.name, "altex", ScrapeStatus.OK, "u2", spec.name, 2399.90, in_stock=True, product_url="https://altex.ro/p1"),
                    ScrapeResult(spec.id, spec.category, spec.name, "evomag", ScrapeStatus.OK, "u3", spec.name, 2349.99, in_stock=True, product_url="https://evomag.ro/p1"),
                ],
            )
            db.finish_run(r2)

            comparisons = build_comparisons(db, [spec])
            self.assertEqual(len(comparisons), 1)
            comp = comparisons[0]

            self.assertEqual(comp.cheapest_site, "emag")
            self.assertEqual(comp.lowest_price_ron, 2249.90)
            self.assertEqual(comp.most_expensive_site, "altex")
            self.assertEqual(comp.highest_price_ron, 2399.90)
            self.assertEqual(comp.max_savings_ron, 150.00)

            self.assertEqual(comp.offers["emag"].trend, "DOWN")
            self.assertEqual(comp.offers["emag"].price_change_ron, -155.00)
            self.assertEqual(comp.offers["emag"].historical_low_ron, 2249.90)
            self.assertEqual(comp.offers["emag"].historical_high_ron, 2404.90)

            self.assertEqual(comp.offers["altex"].trend, "UNCHANGED")
            self.assertEqual(comp.offers["evomag"].trend, "UP")
            self.assertEqual(comp.offers["evomag"].price_change_ron, 50.00)

            paths = export_all_reports(comparisons, tmp_dir / "reports")
            for p in paths.values():
                self.assertTrue(p.is_file(), f"Expected report file missing: {p}")


if __name__ == "__main__":
    unittest.main()
