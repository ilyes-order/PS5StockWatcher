import os
import sys
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from unittest import mock
import dotenv


# Keep import-time log setup and all test persistence outside the project tree.
_test_data_dir = tempfile.TemporaryDirectory(prefix="ps5-watcher-tests-")
os.environ["PS5_WATCHER_DATA_DIR"] = _test_data_dir.name
os.environ["MAX_PRICE"] = "500.00"
dotenv.load_dotenv = lambda *args, **kwargs: False

import ps5_watcher as watcher


class OnceModeTests(unittest.TestCase):
    def test_data_directory_can_be_configured_for_ephemeral_runners(self):
        self.assertEqual(watcher.LOG_DIR, Path(_test_data_dir.name))

    def test_corrupt_state_and_history_fail_closed_without_resetting_files(self):
        state_bytes = "{state is broken"
        watcher.STATE_FILE.write_text(state_bytes, encoding="utf-8")
        with self.assertRaisesRegex(RuntimeError, "État persistant illisible"):
            watcher.load_state()
        self.assertEqual(watcher.STATE_FILE.read_text(encoding="utf-8"), state_bytes)

        history_bytes = "{history is broken"
        watcher.HISTORY_FILE.write_text(history_bytes, encoding="utf-8")
        with self.assertRaisesRegex(RuntimeError, "Historique illisible"):
            watcher.append_history({"available": False})
        self.assertEqual(watcher.HISTORY_FILE.read_text(encoding="utf-8"), history_bytes)

        watcher.STATE_FILE.write_text("[]", encoding="utf-8")
        with self.assertRaisesRegex(RuntimeError, "État persistant invalide"):
            watcher.load_state()
        watcher.HISTORY_FILE.write_text("{}", encoding="utf-8")
        with self.assertRaisesRegex(RuntimeError, "Historique invalide"):
            watcher.append_history({"available": False})

    def setUp(self):
        self.data_dir = tempfile.TemporaryDirectory(prefix="ps5-watcher-case-")
        data_path = Path(self.data_dir.name)
        watcher.STATE_FILE = data_path / "watcher_state.json"
        watcher.HISTORY_FILE = data_path / "check_history.json"

    def tearDown(self):
        self.data_dir.cleanup()

    @staticmethod
    def available_result():
        return watcher.StockCheckResult(
            available=True,
            price=349.99,
            status_text="Test availability",
            source="test",
            confidence="high",
        )

    def test_once_cli_dispatches_single_check(self):
        with (
            mock.patch.object(sys, "argv", ["ps5_watcher.py", "--once"]),
            mock.patch.object(watcher, "run_once") as run_once,
            mock.patch.object(watcher, "run_continuous") as run_continuous,
        ):
            watcher.main()

        run_once.assert_called_once_with(dry_run=False, defer_notification=False)
        run_continuous.assert_not_called()

    def test_outbox_cli_commands_do_not_start_the_watcher(self):
        for argv, target in (
            (["ps5_watcher.py", "--claim-notification"], "claim_pending_notification"),
            (["ps5_watcher.py", "--send-pending-notification"], "send_pending_notification"),
        ):
            with (
                mock.patch.object(sys, "argv", argv),
                mock.patch.object(watcher, target) as command,
                mock.patch.object(watcher, "run_continuous") as run_continuous,
            ):
                watcher.main()
            command.assert_called_once_with()
            run_continuous.assert_not_called()

    def test_workflow_refuses_partial_or_stale_state_persistence(self):
        workflow_path = Path(__file__).resolve().parents[1] / ".github" / "workflows" / "ps5-watcher.yml"
        workflow = workflow_path.read_text(encoding="utf-8")
        self.assertIn("workflow_dispatch:", workflow)
        self.assertNotIn("schedule:", workflow)
        self.assertIn("queue: max", workflow)
        self.assertIn("expected_files=\"$(printf '%s\\n' check_history.json watcher_state.json | sort)\"", workflow)
        self.assertIn("watcher-state must contain exactly watcher_state.json and check_history.json.", workflow)
        self.assertIn("WATCHER_STATE_BASE_SHA", workflow)
        self.assertIn("--force-with-lease=", workflow)
        self.assertIn("git add -f -- watcher_state.json check_history.json", workflow)
        self.assertIn("Watcher state is incomplete or contains unexpected files; refusing to persist.", workflow)
        self.assertIn("trap finish_run EXIT", workflow)
        self.assertIn("exit_status=1", workflow)
        self.assertNotIn("git push --force origin", workflow)

    def test_once_persists_notification_and_history_and_prevents_repeat(self):
        result = self.available_result()
        with (
            mock.patch.object(watcher, "check_stock", return_value=result) as check,
            mock.patch.object(watcher, "send_telegram", return_value=True) as send,
        ):
            watcher.run_once()

            saved_state = watcher.load_state()
            saved_history = watcher.json.loads(
                watcher.HISTORY_FILE.read_text(encoding="utf-8")
            )
            self.assertEqual(saved_state["last_status"], "available")
            self.assertEqual(saved_state["notification_count"], 1)
            self.assertIsNotNone(saved_state["last_notification_time"])
            self.assertEqual(len(saved_history), 1)

            # A second invocation reloads the persisted episode state and does
            # not send another alert for the same availability episode.
            watcher.run_once()

        self.assertEqual(check.call_count, 2)
        self.assertEqual(send.call_count, 1)
        self.assertEqual(watcher.load_state()["notification_count"], 1)
        history = watcher.json.loads(watcher.HISTORY_FILE.read_text(encoding="utf-8"))
        self.assertEqual(len(history), 2)
        self.assertFalse(list(watcher.HISTORY_FILE.parent.glob("*.tmp")))

    def test_deferred_notification_is_persisted_before_telegram_send(self):
        with (
            mock.patch.object(watcher, "check_stock", return_value=self.available_result()),
            mock.patch.object(watcher, "send_telegram", return_value=True) as send,
        ):
            watcher.run_once(defer_notification=True)
            queued = watcher.load_state()["pending_notification"]
            send.assert_not_called()

            self.assertTrue(watcher.claim_pending_notification())
            claimed = watcher.load_state()["pending_notification"]
            self.assertEqual(claimed["status"], "ready_to_send")
            self.assertEqual(claimed["attempts"], 1)
            self.assertTrue(watcher.send_pending_notification())

        send.assert_called_once_with(queued["message"])
        final_state = watcher.load_state()
        self.assertNotIn("pending_notification", final_state)
        self.assertEqual(final_state["last_status"], "available")
        self.assertEqual(final_state["notification_count"], 1)

    def test_ambiguous_delivery_waits_then_allows_only_one_retry(self):
        with (
            mock.patch.object(watcher, "check_stock", return_value=self.available_result()),
            mock.patch.object(watcher, "send_telegram", return_value=False) as send,
        ):
            watcher.run_once(defer_notification=True)
            self.assertTrue(watcher.claim_pending_notification())
            self.assertFalse(watcher.send_pending_notification())
            self.assertEqual(send.call_count, 1)

            # A subsequent runner cannot immediately repeat an ambiguous send.
            self.assertFalse(watcher.claim_pending_notification())
            self.assertEqual(watcher.load_state()["pending_notification"]["attempts"], 1)
            send.assert_called_once()

            old_time = (
                watcher.datetime.now(watcher.timezone.utc)
                - timedelta(minutes=31)
            ).isoformat()
            state = watcher.load_state()
            state["pending_notification"]["last_attempt_at"] = old_time
            watcher.save_state(state)
            self.assertTrue(watcher.claim_pending_notification())
            self.assertEqual(watcher.load_state()["pending_notification"]["attempts"], 2)

            # No third attempt is allowed even if the second outcome is uncertain.
            state = watcher.load_state()
            state["pending_notification"]["last_attempt_at"] = old_time
            watcher.save_state(state)
            self.assertFalse(watcher.claim_pending_notification())
            self.assertEqual(watcher.load_state()["pending_notification"]["status"], "exhausted")

    def test_confirmed_out_of_stock_closes_pending_episode(self):
        available = self.available_result()
        unavailable = watcher.StockCheckResult(
            available=False,
            status_text="confirmed unavailable",
            source="test",
            confidence="high",
        )
        with mock.patch.object(watcher, "check_stock", side_effect=[available, unavailable]):
            watcher.run_once(defer_notification=True)
            self.assertIn("pending_notification", watcher.load_state())
            watcher.run_once(defer_notification=True)

        final_state = watcher.load_state()
        self.assertNotIn("pending_notification", final_state)
        self.assertEqual(final_state["last_status"], "unavailable")

    def test_outbox_and_logs_do_not_store_telegram_credentials(self):
        token_marker = "unit-test-token-marker"
        chat_marker = "unit-test-chat-marker"
        with (
            mock.patch.object(watcher, "check_stock", return_value=self.available_result()),
            mock.patch.object(watcher, "TELEGRAM_BOT_TOKEN", token_marker),
            mock.patch.object(watcher, "TELEGRAM_CHAT_ID", chat_marker),
        ):
            watcher.run_once(defer_notification=True)
        persisted = (
            watcher.STATE_FILE.read_text(encoding="utf-8")
            + watcher.HISTORY_FILE.read_text(encoding="utf-8")
        )
        self.assertNotIn(token_marker, persisted)
        self.assertNotIn(chat_marker, persisted)

        with (
            mock.patch.object(watcher, "TELEGRAM_BOT_TOKEN", token_marker),
            mock.patch.object(watcher, "TELEGRAM_CHAT_ID", chat_marker),
            mock.patch.object(
                watcher.requests,
                "post",
                side_effect=watcher.requests.RequestException(token_marker),
            ),
            self.assertLogs("PS5StockWatcher", level="ERROR") as captured,
        ):
            watcher.send_telegram("test message")
        output = "\n".join(captured.output)
        self.assertNotIn(token_marker, output)
        self.assertNotIn(chat_marker, output)

    def analyze_html(self, html, include_product_id=True):
        if include_product_id and 'name="productId"' not in html:
            html = (
                f'<meta name="productId" content="{watcher.PRODUCT_ID}">' + html
            )
        return watcher._analyze_page(html)

    def test_prices_parse_french_and_grouped_formats(self):
        cases = {
            "349,99 €": 349.99,
            "349.99 €": 349.99,
            "350 €": 350.0,
            "1 350,00 €": 1350.0,
            "1\u00a0350,00 €": 1350.0,
            "1\u202f350,00 €": 1350.0,
            "1.350,00 €": 1350.0,
            "1,350.00 €": 1350.0,
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertEqual(watcher._parse_price(text), expected)
        self.assertIsNone(watcher._parse_price(349.999))

    def test_absolute_cap_cannot_be_raised_by_configuration(self):
        self.assertEqual(watcher._bounded_max_price("999.00"), 350.0)
        self.assertEqual(watcher._bounded_max_price("500.00"), 350.0)
        self.assertEqual(watcher._bounded_max_price("350.00"), 350.0)
        self.assertEqual(watcher._bounded_max_price("300.00"), 300.0)
        self.assertEqual(watcher._bounded_max_price("nan"), 0.0)
        self.assertEqual(watcher._bounded_max_price("invalid"), 0.0)
        self.assertEqual(watcher.ABSOLUTE_MAX_PRICE, 350.0)
        self.assertEqual(watcher.MAX_PRICE, 350.0)

    def test_product_configuration_targets_only_fortnite_flowering_chaos(self):
        self.assertEqual(
            watcher.PRODUCT_URL,
            "https://www.playstation.com/fr-fr/ps5/"
            "digital-edition-825-gb/product/fortnite-flowering-chaos-bundle/",
        )
        self.assertEqual(
            watcher.PRODUCT_NAME,
            "PS5 Slim Digital Edition 825 Go – Fortnite Flowering Chaos",
        )
        self.assertEqual(watcher.PRODUCT_ID, "PSD001-PSDE01916_79-PS5DIGITALKBNIIE")
        self.assertEqual(
            watcher.PRODUCT_SKU,
            "PSD001-PSDE01916_79-PS5DIGITALKBNIIE-E000MJ6NW",
        )
        self.assertEqual(watcher.PRODUCT_MPN, "CFI-2116B01Y")
        self.assertEqual(watcher.CONCEPT_ID, "191679")
        self.assertEqual(watcher.TARGET_PRICE, 349.99)
        self.assertIn("fortnite", watcher.PRODUCT_NAME.lower())
        self.assertIn("flowering-chaos", watcher.PRODUCT_URL.lower())
        self.assertNotIn("astro-bot", watcher.PRODUCT_URL.lower())

    def test_product_identity_missing_or_contradictory_blocks_notification(self):
        astro_jsonld = watcher.json.dumps(
            {
                "@type": "Product",
                "name": "Pack console PlayStation 5 - ASTRO BOT",
                "productID": "PSD001-PSDE01835_51-PS5ASTROBO5LQOTE",
                "offers": {
                    "price": "499.99",
                    "availability": "https://schema.org/InStock",
                },
            }
        )
        html_without_identity = (
            "<h1>Pack Console édition numérique PlayStation 5 825 Go - "
            "Fortnite Flowering Chaos</h1>"
            f'<script type="application/ld+json">{astro_jsonld}</script>'
        )
        missing = self.analyze_html(html_without_identity, include_product_id=False)
        self.assertIsNotNone(missing.error)
        self.assertEqual(missing.source, "product/identity")
        self.assertFalse(watcher.should_notify(missing, {}))

        fortnite_jsonld = watcher.json.dumps(
            {
                "@type": "Product",
                "productID": watcher.PRODUCT_ID,
                "sku": watcher.PRODUCT_SKU,
                "name": "Pack console Fortnite Flowering Chaos",
                "offers": {"price": "349.99", "availability": "https://schema.org/OutOfStock"},
            }
        )
        contradictory = self.analyze_html(
            '<meta name="productId" content="PSD001-PSDE01835_51-PS5ASTROBO5LQOTE">'
            f'<script type="application/ld+json">{fortnite_jsonld}</script>'
        )
        self.assertIsNotNone(contradictory.error)
        self.assertEqual(contradictory.source, "product/identity")
        self.assertFalse(watcher.should_notify(contradictory, {}))

        wrong_structured_name = self.analyze_html(
            f'<script type="application/ld+json">{watcher.json.dumps({"@type": "Product", "productID": watcher.PRODUCT_ID, "name": "Pack console PlayStation 5 - ASTRO BOT", "offers": {"price": "499.99", "availability": "https://schema.org/InStock"}})}</script>',
            include_product_id=False,
        )
        self.assertIsNotNone(wrong_structured_name.error)
        self.assertEqual(wrong_structured_name.source, "product/identity")
        self.assertFalse(watcher.should_notify(wrong_structured_name, {}))

        for field, wrong_value in (("sku", "ASTRO-SKU"), ("mpn", "CFI-ASTRO")):
            with self.subTest(field=field):
                structured = {
                    "@type": "Product",
                    "productID": watcher.PRODUCT_ID,
                    "name": "Fortnite Flowering Chaos",
                    "sku": watcher.PRODUCT_SKU,
                    "mpn": watcher.PRODUCT_MPN,
                    "offers": {
                        "price": "349.99",
                        "availability": "https://schema.org/InStock",
                    },
                }
                structured[field] = wrong_value
                html = (
                    f'<meta name="productId" content="{watcher.PRODUCT_ID}">'
                    f'<script type="application/ld+json">{watcher.json.dumps(structured)}</script>'
                )
                mismatched = self.analyze_html(html)
                self.assertIsNotNone(mismatched.error)
                self.assertEqual(mismatched.source, "product/identity")
                self.assertFalse(watcher.should_notify(mismatched, {}))

    def test_associated_product_order_never_selects_astro_bot_offer(self):
        fortnite = {
            "@type": "Product",
            "name": "Pack console Fortnite Flowering Chaos",
            "productID": watcher.PRODUCT_ID,
            "sku": watcher.PRODUCT_SKU,
            "mpn": watcher.PRODUCT_MPN,
            "offers": {
                "price": "349.99",
                "availability": "https://schema.org/OutOfStock",
            },
        }
        astro = {
            "@type": "Product",
            "name": "Pack console PlayStation 5 - ASTRO BOT",
            "productID": "PSD001-PSDE01835_51-PS5ASTROBO5LQOTE",
            "sku": "PS5ASTROBO5LQOTE",
            "offers": {
                "price": "499.99",
                "availability": "https://schema.org/InStock",
            },
        }
        for products in ([fortnite, astro], [astro, fortnite]):
            with self.subTest(product_order=[p["name"] for p in products]):
                html = (
                    f'<meta name="productId" content="{watcher.PRODUCT_ID}">'
                    f'<meta name="skus" content="{watcher.PRODUCT_SKU}">'
                    '<h1>Pack Console édition numérique PlayStation 5 825 Go - Fortnite Flowering Chaos</h1>'
                    '<span data-qa="mfeCtaMain#offer0#finalPrice">Non disponible à l’achat</span>'
                    '<aside class="related-offer">ASTRO BOT — 499,99 €</aside>'
                    f'<script type="application/ld+json">{watcher.json.dumps(products)}</script>'
                )
                result = self.analyze_html(html)
                self.assertFalse(result.available)
                self.assertIsNone(result.error)
                self.assertEqual(result.price, 349.99)
                self.assertEqual(result.raw_indicators["jsonld"]["product_id"], watcher.PRODUCT_ID)
                self.assertEqual(result.raw_indicators["jsonld"]["sku"], watcher.PRODUCT_SKU)
                self.assertEqual(
                    result.raw_indicators["jsonld"]["availability"],
                    "https://schema.org/OutOfStock",
                )
                self.assertFalse(watcher.should_notify(result, {}))

    def test_duplicate_matching_structured_products_are_ambiguous(self):
        product = {
            "@type": "Product",
            "productID": watcher.PRODUCT_ID,
            "name": "Fortnite Flowering Chaos",
            "offers": {"price": "349.99", "availability": "https://schema.org/OutOfStock"},
        }
        html = (
            f'<meta name="productId" content="{watcher.PRODUCT_ID}">'
            f'<script type="application/ld+json">{watcher.json.dumps([product, product])}</script>'
        )
        result = self.analyze_html(html)
        self.assertIsNotNone(result.error)
        self.assertEqual(result.source, "product/identity")
        self.assertFalse(watcher.should_notify(result, {}))

    def test_multiple_dom_offer_prices_fail_closed(self):
        html = (
            f'<meta name="productId" content="{watcher.PRODUCT_ID}">'
            '<span data-qa="mfeCtaMain#offer0#finalPrice">349,99 €</span>'
            '<aside><span data-qa="mfeCtaMain#offer0#finalPrice">499,99 €</span></aside>'
            f'<script type="application/ld+json">{watcher.json.dumps({"@type": "Product", "productID": watcher.PRODUCT_ID, "name": "Fortnite Flowering Chaos", "offers": {"price": "349.99", "availability": "https://schema.org/OutOfStock"}})}</script>'
        )
        result = self.analyze_html(html)
        self.assertIsNotNone(result.error)
        self.assertEqual(result.source, "price/dom-ambiguous")
        self.assertFalse(watcher.should_notify(result, {}))

    def test_multiple_product_ctas_fail_closed(self):
        html = (
            f'<meta name="productId" content="{watcher.PRODUCT_ID}">'
            '<div data-qa="mfeCtaMain#cta"><button>Acheter Fortnite</button></div>'
            '<div data-qa="mfeCtaMain#cta"><button>Acheter ASTRO BOT</button></div>'
        )
        result = self.analyze_html(html)
        self.assertIsNotNone(result.error)
        self.assertEqual(result.source, "product/cta-ambiguous")
        self.assertFalse(watcher.should_notify(result, {}))

    def test_cap_boundaries_and_grouped_high_price(self):
        expected = {
            "349,99 €": True,
            "350,00 €": True,
            "350,01 €": False,
            "1 350,00 €": False,
        }
        for price_text, notify in expected.items():
            with self.subTest(price_text=price_text):
                html = (
                    f'<span data-qa="mfeCtaMain#offer0#finalPrice">{price_text}</span>'
                    '<div data-qa="mfeCtaMain#cta"><button>Acheter</button></div>'
                )
                result = self.analyze_html(html)
                self.assertTrue(result.available)
                self.assertEqual(watcher.should_notify(result, {}), notify)

    def test_available_page_without_jsonld_uses_dom_and_cta(self):
        html = (
            '<span data-qa="mfeCtaMain#offer0#finalPrice">349,99 €</span>'
            '<div data-qa="mfeCtaMain#cta"><button>Ajouter au panier</button></div>'
        )
        result = self.analyze_html(html)
        self.assertTrue(result.available)
        self.assertIsNone(result.error)
        self.assertEqual(result.price, 349.99)
        self.assertTrue(watcher.should_notify(result, {}))

    def test_uncertain_page_without_jsonld_never_notifies(self):
        result = self.analyze_html("<html><body>Page produit</body></html>")
        self.assertFalse(result.available)
        self.assertFalse(watcher.should_notify(result, {}))

    def test_active_cta_without_a_price_never_notifies(self):
        html = '<div data-qa="mfeCtaMain#cta"><button>Acheter</button></div>'
        result = self.analyze_html(html)
        self.assertTrue(result.available)
        self.assertIsNone(result.price)
        self.assertFalse(watcher.should_notify(result, {}))

    def test_global_unavailable_text_is_not_used_for_related_offers(self):
        html = "<html><body><p>Non disponible à l'achat</p></body></html>"
        result = self.analyze_html(html)
        self.assertFalse(result.available)
        self.assertFalse(result.error)
        self.assertEqual(result.source, "fallback")
        self.assertEqual(result.confidence, "low")
        self.assertFalse(watcher.should_notify(result, {}))

    def test_jsonld_in_stock_without_active_cta_is_not_available(self):
        html = (
            '<script id="pdp-product-jsonld" type="application/ld+json">'
            '{"@type":"Product","productID":"PSD001-PSDE01916_79-PS5DIGITALKBNIIE",'
            '"offers":{"availability":"https://schema.org/InStock",'
            '"price":349.99}}</script>'
        )
        result = self.analyze_html(html)
        self.assertFalse(result.available)
        self.assertEqual(result.confidence, "medium")
        self.assertFalse(watcher.should_notify(result, {}))

    def test_price_sources_disagree_returns_error_and_blocks_notification(self):
        html = (
            '<span data-qa="mfeCtaMain#offer0#finalPrice">350,01 €</span>'
            '<div data-qa="mfeCtaMain#cta"><button>Acheter</button></div>'
            '<script id="pdp-product-jsonld" type="application/ld+json">'
            '{"@type":"Product","productID":"PSD001-PSDE01916_79-PS5DIGITALKBNIIE",'
            '"offers":{"price":349.99}}'
            '</script>'
        )
        result = self.analyze_html(html)
        self.assertIsNotNone(result.error)
        self.assertFalse(result.available)
        self.assertFalse(watcher.should_notify(result, {}))

    def test_price_with_multiple_amounts_is_uncertain(self):
        self.assertIsNone(watcher._parse_price("3 paiements de 116,66 € soit 349,98 €"))
        html = (
            '<span data-qa="mfeCtaMain#offer0#finalPrice">'
            '3 paiements de 116,66 € soit 349,98 €</span>'
            '<div data-qa="mfeCtaMain#cta"><button>Acheter</button></div>'
        )
        result = self.analyze_html(html)
        self.assertIsNotNone(result.error)
        self.assertFalse(watcher.should_notify(result, {}))

    def test_unparseable_jsonld_price_is_an_error(self):
        html = (
            '<span data-qa="mfeCtaMain#offer0#finalPrice">349,99 €</span>'
            '<div data-qa="mfeCtaMain#cta"><button>Acheter</button></div>'
            '<script id="pdp-product-jsonld" type="application/ld+json">'
            '{"@type":"Product","productID":"PSD001-PSDE01916_79-PS5DIGITALKBNIIE",'
            '"offers":{"price":"prix inconnu"}}'
            '</script>'
        )
        result = self.analyze_html(html)
        self.assertIsNotNone(result.error)
        self.assertFalse(watcher.should_notify(result, {}))

    def test_malformed_product_jsonld_is_error_not_available(self):
        html = (
            '<span data-qa="mfeCtaMain#offer0#finalPrice">349,99 €</span>'
            '<div data-qa="mfeCtaMain#cta"><button>Acheter</button></div>'
            '<script id="pdp-product-jsonld" type="application/ld+json">{broken</script>'
        )
        result = self.analyze_html(html)
        self.assertIsNotNone(result.error)
        self.assertFalse(result.available)
        self.assertFalse(watcher.should_notify(result, {}))

    def test_http_error_and_timeout_are_errors_not_stock_signals(self):
        http_response = mock.Mock(status_code=503)
        http_response.raise_for_status.side_effect = watcher.requests.HTTPError("HTTP 503")
        with mock.patch.object(watcher.requests, "get", return_value=http_response):
            http_result = watcher.check_stock()
        self.assertIsNotNone(http_result.error)
        self.assertFalse(http_result.available)

        with mock.patch.object(
            watcher.requests, "get", side_effect=watcher.requests.Timeout
        ):
            timeout_result = watcher.check_stock()
        self.assertIsNotNone(timeout_result.error)
        self.assertFalse(timeout_result.available)

    def test_parser_exception_is_returned_as_error_not_availability(self):
        html_response = mock.Mock(
            status_code=200,
            text=(
                f'<meta name="productId" content="{watcher.PRODUCT_ID}">'
                '<html></html>'
            ),
        )
        html_response.raise_for_status.return_value = None
        with (
            mock.patch.object(watcher.requests, "get", return_value=html_response),
            mock.patch.object(
                watcher, "_get_final_price_text", side_effect=ValueError("bad markup")
            ),
        ):
            result = watcher.check_stock()
        self.assertFalse(result.available)
        self.assertIsNotNone(result.error)
        self.assertFalse(watcher.should_notify(result, {}))

    def test_availability_changes_send_once_and_error_preserves_antispam_state(self):
        unavailable = watcher.StockCheckResult(available=False, confidence="high")
        available = self.available_result()
        with (
            mock.patch.object(
                watcher,
                "check_stock",
                side_effect=[unavailable, available, available],
            ),
            mock.patch.object(watcher, "send_telegram", return_value=True) as send,
        ):
            watcher.run_once()
            self.assertEqual(watcher.load_state()["last_status"], "unavailable")
            watcher.run_once()
            notified_state = watcher.load_state()
            watcher.run_once()

        self.assertEqual(send.call_count, 1)
        self.assertEqual(watcher.load_state()["notification_count"], 1)
        self.assertEqual(notified_state["last_status"], "available")

        before = watcher.load_state().copy()
        error_result = watcher.StockCheckResult(error="temporary network failure")
        with (
            mock.patch.object(watcher, "check_stock", return_value=error_result),
            mock.patch.object(watcher, "send_telegram") as send_after_error,
        ):
            watcher.run_once()
        after = watcher.load_state()
        self.assertEqual(after["last_status"], before["last_status"])
        self.assertEqual(after["last_notification_time"], before["last_notification_time"])
        self.assertEqual(after["notification_count"], before["notification_count"])
        send_after_error.assert_not_called()
        history = watcher.json.loads(watcher.HISTORY_FILE.read_text(encoding="utf-8"))
        self.assertEqual(len(history), 4)

    def test_transient_check_error_does_not_reset_notified_episode(self):
        watcher.save_state(
            {
                "last_notification_time": "2020-01-01T00:00:00+00:00",
                "last_status": "available",
                "notification_count": 1,
                "consecutive_errors": 0,
            }
        )
        with (
            mock.patch.object(
                watcher,
                "check_stock",
                side_effect=[
                    watcher.StockCheckResult(error="temporary network failure"),
                    self.available_result(),
                ],
            ),
            mock.patch.object(watcher, "send_telegram", return_value=True) as send,
        ):
            watcher.run_once()
            self.assertEqual(watcher.load_state()["last_status"], "available")
            watcher.run_once()

        send.assert_not_called()
        self.assertEqual(watcher.load_state()["notification_count"], 1)


def tearDownModule():
    # Release the import-time FileHandler before TemporaryDirectory cleanup on
    # Windows, where open log files cannot be removed.
    root_logger = watcher.logging.getLogger()
    for handler in root_logger.handlers[:]:
        handler.close()
        root_logger.removeHandler(handler)
    _test_data_dir.cleanup()


if __name__ == "__main__":
    unittest.main()
