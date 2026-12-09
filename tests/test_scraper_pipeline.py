from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from pc_scraper.catalog import load_catalog
from pc_scraper.comparator import build_comparisons
from pc_scraper.http_client import HttpResponse, PoliteHttpClient
from pc_scraper.matcher import diagnose_rejection, normalize_hardware_text, select_best_listing
from pc_scraper.models import ComponentSpec, RawListing, ScrapeResult, ScrapeStatus
from pc_scraper.price_utils import parse_html_price, parse_ron_price
from pc_scraper.reporter import export_all_reports
from pc_scraper.scrapers.altex import AltexScraper
from pc_scraper.scrapers.emag import EmagScraper
from pc_scraper.scrapers.evomag import EvomagScraper
from pc_scraper.scrapers.forit import ForitScraper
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
            self.assertIsNotNone(s.max_price_ron, f"Missing max_price_ron for {s.id}")
            assert s.max_price_ron is not None
            self.assertGreater(s.max_price_ron, s.min_price_ron)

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
        self.assertEqual(parse_ron_price("12 rate de 208,33 Lei | 2.499,99 Lei"), 2499.99)
        self.assertEqual(parse_ron_price("TVA 19% inclus: 2.499,99 Lei"), 2499.99)
        self.assertEqual(parse_ron_price("459.990"), 459.99)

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

    def test_ram_motherboard_disqualifiers_synonyms_and_box_vs_tray(self) -> None:
        specs, global_excl = load_catalog()
        flare_x5 = next(s for s in specs if s.id == "ram-gskill-flare-x5-32gb-ddr5-6000-cl30")
        b650_tomahawk = next(s for s in specs if s.id == "mb-msi-mag-b650-tomahawk-wifi")
        ripjaws_16gb = next(s for s in specs if s.id == "ram-gskill-ripjaws-v-16gb-ddr4-3600-cl18")
        corsair_32gb = next(s for s in specs if s.id == "ram-corsair-vengeance-32gb-ddr5-6000-cl30")
        ryzen_9800x3d = next(s for s in specs if s.id == "cpu-amd-ryzen-7-9800x3d")

        # Legitimate RAM mentioning AMD Ryzen & motherboard mentioning M.2 SSD should pass;
        # full prebuilt PCs mentioning Ryzen 7 / 1TB SSD / GeForce RTX should be rejected.
        ram_best, _ = select_best_listing(
            flare_x5,
            [
                RawListing("evomag", "Sistem PC Gaming Ryzen 7 + G.Skill Flare X5 32GB DDR5 6000 CL30", 8500.0, "https://x/pc"),
                RawListing("evomag", "Memorie G.Skill Flare X5 32GB (2x16GB) DDR5 6000MHz CL30 pentru AMD Ryzen", 599.99, "https://x/ram"),
            ],
            global_excl,
        )
        self.assertIsNotNone(ram_best)
        assert ram_best is not None
        self.assertEqual(ram_best.price_ron, 599.99)

        mb_best, _ = select_best_listing(
            b650_tomahawk,
            [
                RawListing("forit", "PC Gaming MSI MAG B650 Tomahawk WiFi, GeForce RTX 4070, SSD 1TB", 7200.0, "https://x/pc"),
                RawListing("forit", "Placa de baza MSI MAG B650 Tomahawk WiFi, AM5, 3x M.2 SSD", 899.99, "https://x/mb"),
            ],
            global_excl,
        )
        self.assertIsNotNone(mb_best)
        assert mb_best is not None
        self.assertEqual(mb_best.price_ron, 899.99)

        # 16GB <-> 2x8GB synonym & 1 x 16 GB exclusion
        rip_best, _ = select_best_listing(
            ripjaws_16gb,
            [RawListing("emag", "Memorie G.Skill Ripjaws V 2 x 8 GB DDR4 3600MHz CL18", 219.99, "https://x/rip")],
            global_excl,
        )
        self.assertIsNotNone(rip_best)

        corsair_best, _ = select_best_listing(
            corsair_32gb,
            [RawListing("emag", "Memorie Corsair Vengeance 32GB (1 x 16 GB) DDR5 6000 CL30", 529.99, "https://x/1x16")],
            global_excl,
        )
        self.assertIsNone(corsair_best)

        # Box CPU should beat cheaper Tray CPU when both are available
        cpu_best, _ = select_best_listing(
            ryzen_9800x3d,
            [
                RawListing("forit", "Procesor AMD Ryzen 7 9800X3D Tray", 2150.0, "https://x/tray"),
                RawListing("forit", "Procesor AMD Ryzen 7 9800X3D Box", 2299.0, "https://x/box"),
            ],
            global_excl,
        )
        self.assertIsNotNone(cpu_best)
        assert cpu_best is not None
        self.assertEqual(cpu_best.price_ron, 2299.0)

    def test_sku_latency_decoding_laptop_prefix_and_diagnostics(self) -> None:
        self.assertIn("cl30", normalize_hardware_text("Corsair Vengeance CMK32GX5M2B6000C30"))
        self.assertIn("cl36", normalize_hardware_text("Kingston FURY Beast KF560C36BBEK2-32"))
        self.assertIn("cl30", normalize_hardware_text("G.Skill Flare X5 F5-6000J3038F16GX2-FX5"))

        specs, global_excl = load_catalog()
        corsair_ram = next(s for s in specs if s.id == "ram-corsair-vengeance-32gb-ddr5-6000-cl30")
        best_ram, _ = select_best_listing(
            corsair_ram,
            [
                RawListing("emag", "Memorie Corsair Vengeance 32GB (2x16GB) DDR5 6000MHz CMK32GX5M2E6000C36", 499.0, "https://x/c36"),
                RawListing("emag", "Memorie Corsair Vengeance 32GB (2x16GB) DDR5 6000MHz CMK32GX5M2B6000C30", 549.0, "https://x/c30"),
            ],
            global_excl,
        )
        self.assertIsNotNone(best_ram)
        assert best_ram is not None
        self.assertEqual(best_ram.price_ron, 549.0)

        kc3000 = next(s for s in specs if s.id == "ssd-kingston-kc3000-1tb")
        best_ssd, _ = select_best_listing(
            kc3000,
            [
                RawListing("emag", "Laptop Gaming ASUS ROG cu SSD Kingston KC3000 1TB", 5999.0, "https://x/laptop"),
                RawListing("emag", "SSD Kingston KC3000 1TB M.2 compatibil PC si Laptop", 449.0, "https://x/ssd"),
            ],
            global_excl,
        )
        self.assertIsNotNone(best_ssd)
        assert best_ssd is not None
        self.assertEqual(best_ssd.price_ron, 449.0)

        diag = diagnose_rejection(
            kc3000,
            [RawListing("evomag", "SSD Kingston KC3000 2048GB PCIe 4.0", 799.0, "https://x/2tb")],
            global_excl,
        )
        self.assertIn("excluded token '2tb'", diag)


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

    def test_forit_parser_and_prebuilt_rejection(self) -> None:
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

        # Benign g-recaptcha inside a valid ForIT product grid (<120 KB) must not trigger BLOCKED
        forit_ok = HttpResponse(
            url="https://www.forit.ro/cauta/?q=9800x3d",
            status_code=200,
            text="<html><body><div class='p-card'>Product</div><div class='g-recaptcha'></div></body></html>",
            headers={},
        )
        PoliteHttpClient._classify_block(forit_ok)
        self.assertFalse(forit_ok.is_blocked)

        # Plain HTTP 503 maintenance is transient error, whereas Cloudflare 503 challenge is blocked
        plain_503 = HttpResponse(
            url="https://www.forit.ro/cauta/?q=9800x3d",
            status_code=503,
            text="<html><title>503 Service Unavailable</title></html>",
            headers={},
        )
        PoliteHttpClient._classify_block(plain_503)
        self.assertFalse(plain_503.is_blocked)

        cf_503 = HttpResponse(
            url="https://www.emag.ro/search/9800x3d",
            status_code=503,
            text="<html><div class='cf-turnstile'></div></html>",
            headers={},
        )
        PoliteHttpClient._classify_block(cf_503)
        self.assertTrue(cf_503.is_blocked)

    def test_emag_resealed_handling_innermost_dom_and_altex_html_fallback(self) -> None:
        emag_html = """
        <div id="card_grid">
          <div class="card-item" data-url="/resigilate/cpu/pd/R1/">
            <a class="card-v2-title" href="/resigilate/cpu/pd/R1/">Procesor AMD Ryzen 7 9800X3D</a>
            <p class="product-new-price">1.799<sup>99</sup> <span>Lei</span></p>
          </div>
          <div class="card-item"
               data-url="/procesor-amd-ryzen-7-9800x3d/pd/D1/"
               data-product='{"price": 2499.99, "product_name": "Procesor AMD Ryzen 7 9800X3D Box"}'>
            <a class="card-v2-title" href="/procesor-amd-ryzen-7-9800x3d/pd/D1/">Procesor AMD Ryzen 7 9800X3D Box</a>
            <p class="product-new-price">de la 1.999<sup>99</sup> <span>Lei</span></p>
          </div>
        </div>
        """
        emag_listings = EmagScraper.parse_search_html(emag_html)
        self.assertEqual(len(emag_listings), 1)
        self.assertEqual(emag_listings[0].price_ron, 2499.99)

        # Outer wrapper contains title digits ("Ryzen 7"), installment banner ("12 rate"), and old price
        altex_nested = """
        <li class="Products-item">
          <div class="info-wrap">
            <h2 class="Product-name"><a href="/cpu/cpd/P1/">Procesor AMD Ryzen 7 9800X3D</a></h2>
            <p class="installments">12 rate de 208,33 Lei</p>
            <div class="price-wrap">
              <span class="Price-old">2.599,00 lei</span>
              <span class="actual-val">2.349,99 lei</span>
            </div>
          </div>
        </li>
        """
        a_listings = AltexScraper.parse_search_html(altex_nested)
        self.assertEqual(len(a_listings), 1)
        self.assertEqual(a_listings[0].price_ron, 2349.99)
        self.assertEqual(a_listings[0].old_price_ron, 2599.00)

        # Altex: warmup succeeds, Fenrir times out once -> should fall back to HTML search
        mock_http = MagicMock()
        mock_http.supports_http2 = True
        html_ok = HttpResponse(
            url="https://altex.ro/cauta/?q=9800x3d",
            status_code=200,
            text="""
            <html><body>
            <li class="Products-item">
              <a href="/ryzen-9800x3d/cpd/CPU1/">Procesor AMD Ryzen 7 9800X3D</a>
              <div class="Price-current">2.499<sup>90</sup></div>
            </li>
            </body></html>
            """,
            headers={},
        )
        warmup_ok = HttpResponse(url="https://altex.ro/home/", status_code=200, text="<html></html>", headers={})
        mock_http.get.side_effect = [warmup_ok, TimeoutError("read timed out"), html_ok]
        altex = AltexScraper(mock_http)
        spec = ComponentSpec("cpu-1", "cpus", "AMD Ryzen 7 9800X3D", "AMD Ryzen 7 9800X3D", ["9800x3d"])
        res = altex.scrape_component(spec)
        self.assertEqual(res.status, ScrapeStatus.OK)
        self.assertEqual(res.price_ron, 2499.90)
        self.assertFalse(altex._circuit_open)

        # ForIT campaign card stock & evoMAG Nosto "Nu este in stoc"
        forit_campaign = """
        <div class="clp-deal">
          <h4><a href="/deal-1">Procesor AMD Ryzen 7 9800X3D</a></h4>
          <span class="now">2.299,00 lei</span>
          <div class="p-stock p-stock-out">Stoc epuizat</div>
        </div>
        """
        fc = ForitScraper.parse_page_html(forit_campaign)
        self.assertEqual(len(fc), 1)
        self.assertFalse(fc[0].in_stock)

        evomag_oos = EvomagScraper.parse_nosto_graphql(
            {
                "data": {
                    "search": {
                        "products": {
                            "hits": [
                                {
                                    "productId": "111",
                                    "name": "Procesor AMD Ryzen 7 9800X3D Box",
                                    "url": "https://www.evomag.ro/p1.html",
                                    "price": 2399.0,
                                    "customFields": [
                                        {"key": "stock_text", "value": "Nu este în stoc"},
                                        {"key": "is_resealed", "value": "false"},
                                    ],
                                }
                            ]
                        }
                    }
                }
            }
        )
        self.assertEqual(len(evomag_oos), 1)
        self.assertFalse(evomag_oos[0].in_stock)

    def test_http_client_cookie_sync_preserves_domains_and_closes(self) -> None:
        with PoliteHttpClient(delay_seconds=0.0) as client:
            try:
                import httpx
            except ImportError:
                return
            src = httpx.Client()
            dst = httpx.Client()
            try:
                src.cookies.set("PHPSESSID", "emag-123", domain="www.emag.ro", path="/")
                src.cookies.set("PHPSESSID", "forit-456", domain="www.forit.ro", path="/")
                PoliteHttpClient._sync_httpx_cookies(src, dst)
                self.assertEqual(len(list(dst.cookies.jar)), 2)
            finally:
                src.close()
                dst.close()

    def test_fallback_queries_and_store_wide_csv_feed(self) -> None:
        mock_http = MagicMock()
        spec = ComponentSpec(
            id="ssd-kingston-kc3000-1tb",
            category="ssds",
            name="Kingston KC3000 1TB",
            search_query="Kingston KC3000 1TB",
            fallback_queries=["Kingston KC3000"],
            required_tokens=["kingston", "kc3000", "1tb"],
            excluded_tokens=["2tb", "2048gb"],
            min_price_ron=300.0,
        )
        empty_resp = HttpResponse(
            url="https://search.nosto.com/v1/graphql",
            status_code=200,
            text=json.dumps({"data": {"search": {"products": {"hits": []}}}}),
            headers={},
        )
        hit_resp = HttpResponse(
            url="https://search.nosto.com/v1/graphql",
            status_code=200,
            text=json.dumps(
                {
                    "data": {
                        "search": {
                            "products": {
                                "hits": [
                                    {
                                        "productId": "1",
                                        "name": "SSD Kingston KC3000 1024GB PCIe 4.0 M.2",
                                        "url": "https://www.evomag.ro/kc3000-1024.html",
                                        "price": 459.99,
                                        "customFields": [],
                                    }
                                ]
                            }
                        }
                    }
                }
            ),
            headers={},
        )
        mock_http.post_json.side_effect = [empty_resp, hit_resp]
        scraper = EvomagScraper(mock_http)
        res = scraper.scrape_component(spec)
        self.assertEqual(res.status, ScrapeStatus.OK)
        self.assertEqual(res.price_ron, 459.99)
        self.assertEqual(mock_http.post_json.call_count, 2)

        with tempfile.TemporaryDirectory() as tmp:
            feed_dir = Path(tmp)
            (feed_dir / "forit_feed.csv").write_text(
                "title,price_ron,url,in_stock\n"
                "SSD Kingston KC3000 1TB NVMe M.2,439.99,https://www.forit.ro/kc3000/,true\n",
                encoding="utf-8",
            )
            forit_http = MagicMock()
            f_scraper = ForitScraper(forit_http, snapshot_dir=feed_dir)
            f_res = f_scraper.scrape_component(spec)
            self.assertEqual(f_res.status, ScrapeStatus.OK)
            self.assertEqual(f_res.price_ron, 439.99)
            forit_http.get.assert_not_called()

    def test_altex_403_circuit_breaker_and_http_429_retry(self) -> None:
        mock_http = MagicMock()
        mock_http.supports_http2 = True
        blocked_403 = HttpResponse(
            url="https://altex.ro/cauta/?q=test",
            status_code=403,
            text="Access Denied",
            headers={},
            is_blocked=True,
            block_reason="HTTP 403 access/rate-limit restriction",
        )
        mock_http.get.return_value = blocked_403
        altex = AltexScraper(mock_http)
        spec = ComponentSpec("cpu-1", "cpus", "AMD Ryzen 7 9800X3D", "AMD Ryzen 7 9800X3D", ["9800x3d"])

        # Component 1: warmup (1) + Fenrir (1) + HTML (1) -> 3 calls, consecutive_blocks=1
        self.assertEqual(altex.scrape_component(spec).status, ScrapeStatus.BLOCKED)
        self.assertFalse(altex._circuit_open)
        # Component 2: Fenrir (1) + HTML (1) -> 5 calls total, consecutive_blocks=2 -> circuit opens
        self.assertEqual(altex.scrape_component(spec).status, ScrapeStatus.BLOCKED)
        self.assertTrue(altex._circuit_open)
        calls_at_open = mock_http.get.call_count
        # Component 3: skipped immediately without HTTP requests
        self.assertEqual(altex.scrape_component(spec).status, ScrapeStatus.BLOCKED)
        self.assertEqual(mock_http.get.call_count, calls_at_open)

        # PoliteHttpClient retries HTTP 429 when delay_seconds > 0 and adapts domain min delay
        with PoliteHttpClient(delay_seconds=0.1, jitter_seconds=0.0, max_retries=2) as client:
            bundle = client._get_bundle()
            resp_429 = HttpResponse("https://www.forit.ro/cauta/?q=a", 429, "Too many", {"retry-after": "4"})
            resp_200 = HttpResponse("https://www.forit.ro/cauta/?q=a", 200, "<html>OK</html>", {})
            seq = [resp_429, resp_200]

            def fake_call(*_args: object, **_kwargs: object) -> HttpResponse:
                return seq.pop(0)

            with (
                patch("pc_scraper.http_client.time.sleep") as mock_sleep,
                patch.object(client, "_get_via_curl", side_effect=fake_call),
                patch.object(client, "_get_via_httpx", side_effect=fake_call),
                patch.object(client, "_get_via_requests", side_effect=fake_call),
                patch.object(client, "_get_via_urllib", side_effect=fake_call),
            ):
                _ = bundle
                out = client.get("https://www.forit.ro/cauta/?q=a")
                self.assertEqual(out.status_code, 200)
                self.assertEqual(mock_sleep.call_count, 1)
                self.assertGreaterEqual(client._domain_min_delays.get("www.forit.ro", 0.0), 3.5)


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

            html_text = paths["html_dashboard"].read_text(encoding="utf-8")
            self.assertIn("All (1)</button>", html_text)
            self.assertNotIn("All (50)</button>", html_text)

    def test_oos_excluded_from_history_and_blocked_excluded_from_best_trend(self) -> None:
        spec = ComponentSpec(
            id="cpu-amd-ryzen-7-9800x3d",
            category="cpus",
            name="AMD Ryzen 7 9800X3D",
            search_query="AMD Ryzen 7 9800X3D",
            required_tokens=["ryzen 7", "9800x3d"],
        )
        with tempfile.TemporaryDirectory() as tmp:
            db = PriceDatabase(Path(tmp) / "prices.db")

            # Run 1: ForIT cheapest in-stock (1900), eMAG in-stock (2400), Altex out-of-stock placeholder (1500)
            r1 = db.start_run(["emag", "altex", "forit"], 1)
            db.save_results(
                r1,
                [
                    ScrapeResult(spec.id, spec.category, spec.name, "emag", ScrapeStatus.OK, "u1", spec.name, 2400.0, in_stock=True),
                    ScrapeResult(spec.id, spec.category, spec.name, "altex", ScrapeStatus.OK, "u2", spec.name, 1500.0, in_stock=False),
                    ScrapeResult(spec.id, spec.category, spec.name, "forit", ScrapeStatus.OK, "u3", spec.name, 1900.0, in_stock=True),
                ],
            )
            db.finish_run(r1)

            # Run 2: eMAG drops to 2300 (-100), Altex in-stock at 2350, ForIT BLOCKED
            r2 = db.start_run(["emag", "altex", "forit"], 1)
            db.save_results(
                r2,
                [
                    ScrapeResult(spec.id, spec.category, spec.name, "emag", ScrapeStatus.OK, "u1", spec.name, 2300.0, in_stock=True),
                    ScrapeResult(spec.id, spec.category, spec.name, "altex", ScrapeStatus.OK, "u2", spec.name, 2350.0, in_stock=True),
                    ScrapeResult(spec.id, spec.category, spec.name, "forit", ScrapeStatus.BLOCKED, "u3", error_message="HTTP 403"),
                ],
            )
            db.finish_run(r2)

            comp = build_comparisons(db, [spec], sites=["emag", "altex", "forit"])[0]
            # Altex OOS 1500.0 must NOT become historical_low_ron or prev_price_ron
            self.assertEqual(comp.offers["altex"].historical_low_ron, 2350.0)
            self.assertIsNone(comp.offers["altex"].prev_price_ron)
            self.assertEqual(comp.offers["altex"].trend, "NEW")

            # Blocked ForIT's stale 1900.0 must NOT distort best_prev_price_ron / best_trend
            self.assertEqual(comp.best_prev_price_ron, 2400.0)
            self.assertEqual(comp.best_trend, "DOWN")
            self.assertEqual(comp.best_price_change_ron, -100.0)


if __name__ == "__main__":
    unittest.main()
