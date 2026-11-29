Warning: truncated output (original token count: 19029)
Total output lines: 1564

import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone, tzinfo
from pathlib import Path
from unittest import mock
import dotenv


# Keep import-time log setup and all test persistence outside the project tree.
_test_data_dir = tempfile.TemporaryDirectory(prefix="ps5-watcher-tests-")
os.environ["PS5_WATCHER_DATA_DIR"] = _test_data_dir.name
os.environ["MAX_PRICE"] = "500.00"
dotenv.load_dotenv = lambda *args, **kwargs: False

import ps5_watcher as watcher


class TestParisTimezone(tzinfo):
    """Small deterministic EU DST rule fixture for hosts without IANA tzdata."""

    @staticmethod
    def _last_sunday(year, month):
        if month == 12:
            first_next = datetime(year + 1, 1, 1)
        else:
            first_next = datetime(year, month + 1, 1)
        last_day = first_next.date() - timedelta(days=1)
        return last_day - timedelta(days=(last_day.weekday() + 1) % 7)

    def utcoffset(self, dt):
        if dt is None:
            return timedelta(hours=1)
        start = self._last_sunday(dt.year, 3)
        end = self._last_sunday(dt.year, 10)
        return timedelta(hours=2 if start <= dt.date() < end else 1)

    def dst(self, dt):
        return self.utcoffset(dt) - timedelta(hours=1)

    def tzname(self, dt):
        return "CEST" if self.dst(dt) else "CET"


def paris_timezone_for_test():
    try:
        return watcher._report_timezone()
    except RuntimeError:
        # This Windows workstation has no IANA tzdata package; GitHub's
        # Ubuntu runner uses its system zone database in the same tests.
        return TestParisTimezone()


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

    def test_telegram_test_cli_sends_one_fixed_message_without_touching_watcher_data(self):
        state_bytes = b'{"last_status":"available","confirmed_outage_since_notification":true,"pending_notification":{"status":"waiting_retry"}}'
        history_bytes = b'[{"event_type":"notification_sent","notification_id":"kept"}]'
        watcher.STATE_FILE.write_bytes(state_bytes)
        watcher.HISTORY_FILE.write_bytes(history_bytes)

        with (
            mock.patch.object(sys, "argv", ["ps5_watcher.py", "--telegram-test"]),
            mock.patch.object(watcher, "TELEGRAM_BOT_TOKEN", "test-token"),
            mock.patch.object(watcher, "TELEGRAM_CHAT_ID", "test-chat"),
            mock.patch.object(watcher, "send_telegram", return_value=True) as send,
            mock.patch.object(watcher, "run_once") as run_once,
            mock.patch.object(watcher, "run_continuous") as run_continuous,
            mock.patch.object(watcher, "send_daily_report") as report,
            mock.patch.object(watcher, "claim_pending_notification") as claim,
            mock.patch.object(watcher, "send_pending_notification") as pending,
        ):
            watcher.main()

        send.assert_called_once_with(watcher.TELEGRAM_TEST_MESSAGE)
        run_once.assert_not_called()
        run_continuous.assert_not_called()
        report.assert_not_called()
        claim.assert_not_called()
        pending.assert_not_called()
        self.assertEqual(watcher.STATE_FILE.read_bytes(), state_bytes)
        self.assertEqual(watcher.HISTORY_FILE.read_bytes(), history_bytes)

    def test_telegram_test_cli_fails_without_secrets_without_sending(self):
        with (
            mock.patch.object(sys, "argv", ["ps5_watcher.py", "--telegram-test"]),
            mock.patch.object(watcher, "TELEGRAM_BOT_TOKEN", ""),
            mock.patch.object(watcher, "TELEGRAM_CHAT_ID", "test-chat"),
            mock.patch.object(watcher, "send_telegram") as send,
            self.assertRaisesRegex(SystemExit, "Échec du test Telegram"),
        ):
            watcher.main()
        send.assert_not_called()

    def test_telegram_test_cli_fails_once_when_telegram_does_not_confirm(self):
        with (
            mock.patch.object(sys, "argv", ["ps5_watcher.py", "--telegram-test"]),
            mock.patch.object(watcher, "TELEGRAM_BOT_TOKEN", "test-token"),
            mock.patch.object(watcher, "TELEGRAM_CHAT_ID", "test-chat"),
            mock.patch.object(watcher, "send_telegram", return_value=False) as send,
            self.assertRaisesRegex(SystemExit, "Échec du test Telegram"),
        ):
            watcher.main()
        send.assert_called_once_with(watcher.TELEGRAM_TEST_MESSAGE)

    def test_telegram_test_cli_rejects_combination_with_another_mode(self):
        with (
            mock.patch.object(
                sys, "argv", ["ps5_watcher.py", "--telegram-test", "--once"]
            ),
            mock.patch.object(watcher, "send_telegram") as send,
            mock.patch.object(watcher, "run_once") as run_once,
            self.assertRaises(SystemExit) as raised,
        ):
            watcher.main()
        self.assertEqual(raised.exception.code, 2)
        send.assert_not_called()
        run_once.assert_not_called()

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
        self.assertNotIn("  schedule:", workflow)
        self.assertIn("paris_now.minute == 10", workflow)
        self.assertIn("WATCHER_MODE", workflow)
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
        self.assertIn("group: ps5-stock-watcher", workflow)
        self.assertIn("cancel-in-progress: false", workflow)
        self.assertIn("type: choice", workflow)
        self.assertIn("- daily_report", workflow)
        self.assertIn(
            "if: ${{ inputs.mode != 'daily_report' }}",
            workflow,
        )
        self.assertIn(
            "if: ${{ always() && ((github.event_name == 'workflow_dispatch' && inputs.mode == 'daily_report') || (github.event_name == 'workflow_dispatch' && inputs.mode != 'daily_report' && needs.schedule-gate.outputs.run_daily_report == 'true')) }}",
            workflow,
        )
        self.assertIn("    needs: [schedule-gate, check-stock]", workflow)
        self.assertIn('ZoneInfo("Europe/Paris")', workflow)
        self.assertIn("should_run = paris_now.hour == 18 and paris_now.minute == 10", workflow)
        self.assertIn("Wait until 18:13 Paris time", workflow)
        self.assertIn("contents: read", workflow)
        self.assertIn("python ps5_watcher.py --daily-report", workflow)
        self.assertIn(
            "watcher-state branch does not exist; refusing to send an unverified report.",
            workflow,
        )

    def test_telegram_test_workflow_is_manual_isolated_and_read_only(self):
        workflow_path = (
            Path(__file__).resolve().parents[1]
            / ".github"
            / "workflows"
            / "telegram-test.yml"
        )
        workflow = workflow_path.read_text(encoding="utf-8")
        self.assertIn("workflow_dispatch:", workflow)
        self.assertNotIn("schedule:", workflow)
        self.assertNotIn("cron:", workflow)
        self.assertIn("contents: read", workflow)
        self.assertNotIn("contents: write", workflow)
        self.assertIn("secrets.TELEGRAM_BOT_TOKEN", workflow)
        self.assertIn("secrets.TELEGRAM_CHAT_ID", workflow)
        self.assertIn("PYTHON_DOTENV_DISABLED: \"1\"", workflow)
        self.assertIn('PS5_WATCHER_DATA_DIR="$RUNNER_TEMP/', workflow)
        self.assertIn("python ps5_watcher.py --telegram-test", workflow)
        self.assertNotIn("watcher-state", workflow)

    def test_daily_report_scheduled_utc_hour_maps_to_18_in_paris_summer(self):
        utc = datetime(2026, 7, 15, 16, 13, tzinfo=timezone.utc)
        paris = utc.astimezone(paris_timezone_for_test())
        self.assertEqual((paris.hour, paris.minute, paris.utcoffset().total_seconds()), (18, 13, 7200))

    def test_daily_report_scheduled_utc_hour_maps_to_18_in_paris_winter(self):
        utc = datetime(2026, 1, 15, 17, 13, tzinfo=timezone.utc)
        paris = utc.astimezone(paris_timezone_for_test())
        self.assertEqual((paris.hour, paris.minute, paris.utcoffset().total_seconds()), (18, 13, 3600))

    def test_other_scheduled_utc_hour_conversions_are_ignored(self):
        other_schedules = (
            datetime(2026, 7, 15, 17, 13, tzinfo=timezone.utc),
            datetime(2026, 1, 15, 16, 13, tzinfo=timezone.utc),
        )
        self.assertEqual(
            [
                (dt.astimezone(paris_timezone_for_test()).hour,
                 dt.astimezone(paris_timezone_for_test()).minute)
                for dt in other_schedules
            ],
            [(19, 13), (17, 13)],
        )

    def test_daily_report_cli_does_not_run_stock_check_or_continuous_watcher(self):
        with (
            mock.patch.object(sys, "argv", ["ps5_watcher.py", "--daily-report"]),
            mock.patch.object(watcher, "send_daily_report") as report,
            mock.patch.object(watcher, "run_once") as run_once,
            mock.patch.object(watcher, "run_continuous") as run_continuous,
        ):
            watcher.main()
        report.assert_called_once_with()
        run_once.assert_not_called()
        run_continuous.assert_not_called()

    def test_daily_report_counts_only_the_half_open_18_to_18_window(self):
        paris = paris_timezone_for_test()
        now = datetime(2026, 5, 5, 18, 1, tzinfo=paris)
        start = datetime(2026, 5, 4, 16, 0, tzinfo=timezone.utc).isoformat()
        end = datetime(2026, 5, 5, 16, 0, tzinfo=timezone.utc).isoformat()
        history = [
            {"timestamp": start, "available": True, "price": 349.99, "confidence": "high"},
            {"timestamp": datetime(2026, 5, 5, 4, 0, tzinfo=timezone.utc).isoformat(), "available": True, "price": 351.0, "confidence": "high"},
            {"timestamp": datetime(2026, 5, 5, 12, 0, tzinfo=timezone.utc).isoformat(), "error": "network", "available": False},
            {"timestamp": datetime(2026, 5, 5, 15, 59, 59, tzinfo=timezone.utc).isoformat(), "available": True, "price": 340.0, "confidence": "high"},
            {"timestamp": end, "available": True, "price": 200.0, "confidence": "high"},
            {"event_type": "notification_sent", "notification_id": "in-window", "timestamp": datetime(2026, 5, 5, 10, 0, tzinfo=timezone.utc).isoformat()},
            {"event_type": "notification_sent", "notification_id": "at-end", "timestamp": end},
        ]
        state = {"notification_tracking_since": datetime(2026, 5, 1, tzinfo=timezone.utc).isoformat(), "notification_event_count": 2}
        report = watcher.build_daily_report(history, state, now=now, paris_tz=paris)
        self.assertIn("Vérifications : ≥ 4 observé(s)", report)
        self.assertIn("Détections disponibles : ≥ 3 observé(s)", report)
        self.assertIn("Disponibles à ≤ 350 € : ≥ 2 observé(s)", report)
        self.assertIn("Notifications Telegram confirmées : 1", report)
        self.assertIn("Erreurs de vérification : ≥ 1 observé(s)", report)
        self.assertIn("Dernier prix relevé : 340.00 €", report)
        self.assertIn("Dernier état : DISPONIBLE", report)
        self.assertIn("Dernière vérification : 05/05/2026 17:59:59", report)
        self.assertNotIn("200.00 €", report)
        self.assertIn("18:00", report)

    def test_daily_report_marks_missing_and_old_data_incomplete(self):
        paris = paris_timezone_for_test()
        now = datetime(2026, 5, 5, 18, 1, tzinfo=paris)
        report = watcher.build_daily_report([], {}, now=now, paris_tz=paris)
        self.assertIn("Couverture vérifications : PARTIELLE", report)
        self.assertIn("Couverture notifications : PARTIELLE", report)
        self.assertIn("Vérifications : ≥ 0 observé(s)", report)
        self.assertIn("Détections disponibles : ≥ 0 observé(s)", report)
        self.assertIn("Disponibles à ≤ 350 € : ≥ 0 observé(s)", report)
        self.assertIn("Erreurs de vérification : ≥ 0 observé(s)", report)
        self.assertIn("historique absent", report)
        self.assertIn("Dernier état : inconnu", report)
        self.assertIn("notifications", report.lower())

        old_history = [{"timestamp": "2026-01-01T00:00:00+00:00", "available": False, "confidence": "high"}]
        old_report = watcher.build_daily_report(old_history, {}, now=now, paris_tz=paris)
        self.assertIn("DONNÉES ANCIENNES", old_report)
        self.assertIn("aucune vérification enregistrée dans la fenêtre", old_report)

    def test_complete_check_coverage_keeps_exact_counts(self):
        paris = paris_timezone_for_test()
        now = datetime(2026, 5, 5, 18, 1, tzinfo=paris)
        start = datetime(2026, 5, 4, 16, 0, tzinfo=timezone.utc)
        history = []
        for index in range(288):
            timestamp = (start + timedelta(minutes=5 * index)).isoformat()
            if index == 0:
                row = {"available": True, "price": 349.99, "confidence": "high", "error": None}
            elif index == 1:
                row = {"available": False, "price": None, "confidence": "low", "error": "network"}
            else:
                row = {"available": False, "price": None, "confidence": "high", "error": None}
            history.append({"timestamp": timestamp, **row})
        state = {
            "notification_tracking_since": datetime(2026, 5, 1, tzinfo=timezone.utc).isoformat(),
            "notification_event_count": 0,
        }
        report = watcher.build_daily_report(history, state, now=now, paris_tz=paris)
        self.assertIn("Couverture vérifications : COMPLÈTE", report)
        self.assertIn("Vérifications : 288", report)
        self.assertIn("Détections disponibles : 1", report)
        self.assertIn("Disponibles à ≤ 350 € : 1", report)
        self.assertIn("Erreurs de vérification : 1", report)
        self.assertNotIn("≥", report.split("Vérifications :", 1)[1].split("\n", 1)[0])

    def test_check_coverage_tolerates_two_minute_delay_but_rejects_10_or_15_minute_gaps(self):
        paris = paris_timezone_for_test()
        now = datetime(2026, 5, 5, 18, 1, tzinfo=paris)
        start = datetime(2026, 5, 4, 16, 0, tzinfo=timezone.utc)
        state = {
            "notification_tracking_since": datetime(2026, 5, 1, tzinfo=timezone.utc).isoformat(),
            "notification_event_count": 0,
        }
        regular_history = []
        for index in range(288):
            timestamp = start + timedelta(minutes=5 * index)
            if index == 100:
                timestamp += timedelta(minutes=2)
            regular_history.append({
                "timestamp": timestamp.isoformat(),
                "available": False,
                "price": None,
                "confidence": "high",
                "error": None,
            })

        delayed_report = watcher.build_daily_report(
            regular_history, state, now=now, paris_tz=paris
        )
        self.assertIn("Couverture vérifications : COMPLÈTE", delayed_report)
        self.assertIn("Vérifications : 288", delayed_report)

        for missing_indices, expected_gap in (({100}, 10), ({100, 101}, 15)):
            with self.subTest(expected_gap=expected_gap):
                history = [
                    row for index, row in enumerate(regular_history)
                    if index not in missing_indices
                ]
                report = watcher.build_daily_report(history, state, now=now, paris_tz=paris)
                self.assertIn("Couverture vérifications : PARTIELLE", report)
                self.assertIn(
                    f"Vérifications : ≥ {len(history)} observé(s)", report
                )
                self.assertIn("trou supérieur à 7 minutes", report)

    def test_check_coverage_requires_checks_near_both_window_boundaries(self):
        paris = paris_timezone_for_test()
        now = datetime(2026, 5, 5, 18, 1, tzinfo=paris)
        start = datetime(2026, 5, 4, 16, 0, tzinfo=timezone.utc)
        state = {
            "notification_tracking_since": datetime(2026, 5, 1, tzinfo=timezone.utc).isoformat(),
            "notification_event_count": 0,
        }
        history = [
            {
                "timestamp": (start + timedelta(minutes=5 * index)).isoformat(),
                "available": False,
                "price": None,
                "confidence": "high",
                "error": None,
            }
            for index in range(288)
        ]
        complete = watcher.build_daily_report(history, state, now=now, paris_tz=paris)
        self.assertIn("Couverture vérifications : COMPLÈTE", complete)

        end = datetime(2026, 5, 5, 18, 0, tzinfo=paris).astimezone(timezone.utc)
        scheduled_last_slot = datetime(2026, 5, 5, 17, 55, tzinfo=paris).astimezone(timezone.utc)
        for minute, expected_partial in (
            (55, False),
            (53, True),
            (50, True),
            (48, True),
            (57, False),  # créneau 17:55 enregistré avec deux minutes de retard
        ):
            with self.subTest(last_check_minute=minute):
                target = datetime(2026, 5, 5, 17, minute, tzinfo=paris).astimezone(timezone.utc)
                cutoff = min(target, scheduled_last_slot)
                adjusted_history = [
                    row for row in history
                    if datetime.fromisoformat(row["timestamp"]) < cutoff
                ]
                adjusted_history.append({
                    "timestamp": target.isoformat(),
                    "available": False,
                    "price": None,
                    "confidence": "high",
                    "error": None,
                })
                report = watcher.build_daily_report(
                    adjusted_history, state, now=now, paris_tz=paris
                )
                if expected_partial:
                    self.assertIn("historique incomplet à la fin", report)
                    self.assertIn("Couverture vérifications : PARTIELLE", report)
                else:
                    self.assertIn("Couverture vérifications : COMPLÈTE", report)
                self.assertLess(target, end)

        missing_start = watcher.build_daily_report(
            history[1:], state, now=now, paris_tz=paris
        )
        self.assertIn("historique incomplet au début", missing_start)
        self.assertIn("Couverture vérifications : PARTIELLE", missing_start)

        missing_end = watcher.build_daily_report(
            history[:-1], state, now=now, paris_tz=paris
        )
        self.assertIn("historique incomplet à la fin", missing_end)
        self.assertIn("Couverture vérifications : PARTIELLE", missing_end)

    def test_malformed_check_history_never_has_complete_coverage(self):
        paris = paris_timezone_for_test()
        now = datetime(2026, 5, 5, 18, 1, tzinfo=paris)
        start = datetime(2026, 5, 4, 16, 0, tzinfo=timezone.utc)
        history = [
            {
                "timestamp": (start + timedelta(minutes=5 * index)).isoformat(),
                "available": False,
                "price": None,
                "confidence": "high",
                "error": None,
            }
            for index in range(288)
        ]
        history.append({
            "timestamp": "not-a-timestamp",
            "available": False,
            "price": None,
            "confidence": "high",
            "error": None,
        })
        state = {
            "notification_tracking_since": datetime(2026, 5, 1, tzinfo=timezone.utc).isoformat(),
            "notification_event_count": 0,
        }
        report = watcher.build_daily_report(history, state, now=now, paris_tz=paris)
        self.assertIn("Couverture vérifications : PARTIELLE", report)
        self.assertIn("horodatage exploitable", report)
…7029 tokens truncated…ayStation 5 825 Go - Fortnite Flowering Chaos</h1>'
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

    def test_only_explicit_dom_signals_are_confirmed_stockouts(self):
        final_price = self.analyze_html(
            '<span data-qa="mfeCtaMain#offer0#finalPrice">Non disponible à l\'achat</span>'
        )
        flip_key = self.analyze_html(
            f'<div data-flip-key="cta-descriptor-783-UNAVAILABLE:OPEN_ERROR_DIALOG:{watcher.PRODUCT_ID}"></div>'
        )
        no_price = self.analyze_html(
            '<div data-qa="mfeCtaMain#cta"><button>Acheter</button></div>'
        )
        typographic_apostrophe = self.analyze_html(
            '<span data-qa="mfeCtaMain#offer0#finalPrice">Non disponible à l’achat</span>'
        )
        unclear = self.analyze_html("<html><body>Fiche produit</body></html>")
        ambiguous_text = self.analyze_html(
            '<span data-qa="mfeCtaMain#offer0#finalPrice">Disponibilité non confirmée</span>'
        )
        jsonld_out_of_stock = {
            "@type": "Product",
            "productID": watcher.PRODUCT_ID,
            "name": "Fortnite Flowering Chaos",
            "offers": {
                "price": "349.99",
                "availability": "https://schema.org/OutOfStock",
            },
        }
        structured_only = self.analyze_html(
            '<script type="application/ld+json">'
            + watcher.json.dumps(jsonld_out_of_stock)
            + "</script>",
            include_product_id=False,
        )

        self.assertEqual((final_price.source, final_price.confidence), ("dom/finalPrice", "high"))
        self.assertEqual((flip_key.source, flip_key.confidence), ("dom/flipKey", "high"))
        self.assertEqual(
            (typographic_apostrophe.source, typographic_apostrophe.confidence),
            (final_price.source, final_price.confidence),
        )
        self.assertTrue(watcher._is_confirmed_out_of_stock(final_price))
        self.assertTrue(watcher._is_confirmed_out_of_stock(typographic_apostrophe))
        self.assertTrue(watcher._is_confirmed_out_of_stock(flip_key))
        for result in (no_price, unclear, ambiguous_text, structured_only):
            with self.subTest(source=result.source, status=result.status_text):
                self.assertFalse(watcher._is_confirmed_out_of_stock(result))

        with mock.patch.object(
            watcher.requests, "get", side_effect=watcher.requests.Timeout
        ):
            network_error = watcher.check_stock()
        self.assertIsNotNone(network_error.error)
        self.assertFalse(watcher._is_confirmed_out_of_stock(network_error))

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
        unavailable = watcher.StockCheckResult(
            available=False,
            confidence="high",
            source="dom/finalPrice",
        )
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
        self.assertEqual(sum(e.get("event_type") != "notification_sent" for e in history), 4)
        self.assertEqual(sum(e.get("event_type") == "notification_sent" for e in history), 1)

    def test_confirmed_restock_after_ten_minutes_bypasses_spam_cooldown(self):
        last_alert = datetime.now(timezone.utc) - timedelta(minutes=20)
        watcher.save_state(
            {
                "last_status": "available",
                "last_notification_time": last_alert.isoformat(),
                "notification_count": 1,
                "notification_event_count": 1,
            }
        )

        class MutableClock(datetime):
            current = None

            @classmethod
            def now(cls, tz=None):
                if tz is None:
                    return cls.current.replace(tzinfo=None)
                return cls.current.astimezone(tz)

        outage = watcher.StockCheckResult(
            available=False,
            status_text="confirmed product-page outage",
            source="dom/finalPrice",
            confidence="high",
        )
        available = self.available_result()
        with (
            mock.patch.object(watcher, "check_stock", side_effect=[outage, available]),
            mock.patch.object(watcher, "send_telegram", return_value=True) as send,
            mock.patch.object(watcher, "datetime", MutableClock),
        ):
            MutableClock.current = last_alert + timedelta(minutes=10)
            watcher.run_once(defer_notification=True)
            after_outage = watcher.load_state()
            self.assertEqual(after_outage["last_status"], "unavailable")
            self.assertIs(after_outage["confirmed_outage_since_notification"], True)

            # The next check is 10 minutes after the confirmed outage and still
            # within 30 minutes of the preceding notification.
            MutableClock.current = last_alert + timedelta(minutes=20)
            watcher.run_once(defer_notification=True)
            self.assertTrue(watcher.claim_pending_notification())
            self.assertTrue(watcher.send_pending_notification())

        send.assert_called_once()
        final_state = watcher.load_state()
        self.assertEqual(final_state["last_status"], "available")
        self.assertEqual(final_state["notification_count"], 2)
        self.assertNotIn("confirmed_outage_since_notification", final_state)
        self.assertNotIn("pending_notification", final_state)

    def test_error_between_available_checks_does_not_reset_antispam_episode(self):
        recent_alert = datetime.now(timezone.utc) - timedelta(minutes=10)
        watcher.save_state(
            {
                "last_status": "available",
                "last_notification_time": recent_alert.isoformat(),
                "notification_count": 1,
                "notification_event_count": 1,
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
            mock.patch.object(watcher, "send_telegram") as send,
        ):
            watcher.run_once()
            watcher.run_once()

        state = watcher.load_state()
        send.assert_not_called()
        self.assertEqual(state["last_status"], "available")
        self.assertEqual(state["last_notification_time"], recent_alert.isoformat())
        self.assertNotIn("confirmed_outage_since_notification", state)

    def test_uncertain_outage_does_not_close_episode_or_clear_outbox(self):
        recent_alert = datetime.now(timezone.utc) - timedelta(minutes=10)
        pending = {"status": "waiting_retry", "attempts": 1, "message": "alert"}
        watcher.save_state(
            {
                "last_status": "available",
                "last_notification_time": recent_alert.isoformat(),
                "notification_count": 1,
                "notification_event_count": 1,
                "pending_notification": pending,
            }
        )
        uncertain = watcher.StockCheckResult(
            available=False,
            status_text="JSON-LD out of stock without a confirmed DOM signal",
            source="jsonld",
            confidence="medium",
        )
        with (
            mock.patch.object(watcher, "check_stock", return_value=uncertain),
            mock.patch.object(watcher, "send_telegram") as send,
        ):
            watcher.run_once()

        state = watcher.load_state()
        send.assert_not_called()
        self.assertEqual(state["last_status"], "available")
        self.assertEqual(state["pending_notification"], pending)
        self.assertNotIn("confirmed_outage_since_notification", state)

    def test_only_confirmed_outage_clears_a_pending_notification(self):
        pending = {"status": "waiting_retry", "attempts": 1, "message": "alert"}
        cases = (
            (
                "confirmed DOM outage",
                watcher.StockCheckResult(
                    available=False,
                    source="dom/finalPrice",
                    confidence="high",
                ),
                True,
            ),
            (
                "uncertain structured-data outage",
                watcher.StockCheckResult(
                    available=False,
                    source="jsonld",
                    confidence="medium",
                ),
                False,
            ),
        )
        for label, result, should_clear in cases:
            with self.subTest(label=label):
                watcher.save_state(
                    {
                        "last_status": "available",
                        "last_notification_time": datetime.now(timezone.utc).isoformat(),
                        "notification_count": 1,
                        "notification_event_count": 1,
                        "pending_notification": pending,
                    }
                )
                with (
                    mock.patch.object(watcher, "check_stock", return_value=result),
                    mock.patch.object(watcher, "send_telegram") as send,
                ):
                    watcher.run_once()

                state = watcher.load_state()
                send.assert_not_called()
                if should_clear:
                    self.assertNotIn("pending_notification", state)
                    self.assertEqual(state["last_status"], "unavailable")
                    self.assertIs(state["confirmed_outage_since_notification"], True)
                else:
                    self.assertEqual(state["pending_notification"], pending)
                    self.assertEqual(state["last_status"], "available")
                    self.assertNotIn("confirmed_outage_since_notification", state)

    def test_high_price_missing_price_and_uncertain_results_never_notify(self):
        watcher.save_state(
            {
                "last_status": "unavailable",
                "last_notification_time": datetime.now(timezone.utc).isoformat(),
                "notification_count": 1,
                "notification_event_count": 1,
                "confirmed_outage_since_notification": True,
            }
        )
        results = (
            watcher.StockCheckResult(
                available=True, price=350.01, confidence="high", source="dom/button"
            ),
            watcher.StockCheckResult(
                available=True, price=None, confidence="high", source="dom/button"
            ),
            watcher.StockCheckResult(
                available=False, confidence="low", source="fallback"
            ),
        )
        with (
            mock.patch.object(watcher, "check_stock", side_effect=results),
            mock.patch.object(watcher, "send_telegram") as send,
        ):
            for _ in results:
                watcher.run_once()

        state = watcher.load_state()
        send.assert_not_called()
        self.assertEqual(state["last_status"], "unavailable")
        self.assertIs(state["confirmed_outage_since_notification"], True)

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
