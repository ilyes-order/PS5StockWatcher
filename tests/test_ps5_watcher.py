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
        self.assertIn("Vérifications : ≥ 288 observé(s)", report)

    def test_missing_check_fields_make_every_count_a_lower_bound(self):
        paris = paris_timezone_for_test()
        now = datetime(2026, 5, 5, 18, 1, tzinfo=paris)
        start = datetime(2026, 5, 4, 16, 0, tzinfo=timezone.utc).isoformat()
        end_minus = datetime(2026, 5, 5, 15, 59, tzinfo=timezone.utc).isoformat()
        history = [
            {"timestamp": start},
            {"timestamp": end_minus, "available": False, "price": None, "confidence": "high", "error": None},
        ]
        state = {
            "notification_tracking_since": datetime(2026, 5, 1, tzinfo=timezone.utc).isoformat(),
            "notification_event_count": 0,
        }
        report = watcher.build_daily_report(history, state, now=now, paris_tz=paris)
        self.assertIn("champs manquants ou invalides", report)
        self.assertIn("Vérifications : ≥ 2 observé(s)", report)
        self.assertIn("Détections disponibles : ≥ 0 observé(s)", report)
        self.assertIn("Disponibles à ≤ 350 € : ≥ 0 observé(s)", report)
        self.assertIn("Erreurs de vérification : ≥ 0 observé(s)", report)

    def test_notification_coverage_is_independent_and_never_claims_exact_on_truncation(self):
        paris = paris_timezone_for_test()
        now = datetime(2026, 5, 5, 18, 1, tzinfo=paris)
        start = datetime(2026, 5, 4, 16, 0, tzinfo=timezone.utc).isoformat()
        middle = datetime(2026, 5, 5, 10, 0, tzinfo=timezone.utc).isoformat()
        end_minus = datetime(2026, 5, 5, 15, 59, 59, tzinfo=timezone.utc).isoformat()
        # Deliberately sparse checks make stock coverage partial, while the
        # independent notification counter and event log are complete.
        rows = [
            {"timestamp": start, "available": False, "confidence": "high"},
            {"timestamp": end_minus, "available": False, "confidence": "high"},
            {"event_type": "notification_sent", "notification_id": "n1", "timestamp": middle},
        ]
        state = {
            "notification_tracking_since": datetime(2026, 5, 1, tzinfo=timezone.utc).isoformat(),
            "notification_event_count": 1,
        }
        report = watcher.build_daily_report(rows, state, now=now, paris_tz=paris)
        self.assertIn("Couverture vérifications : PARTIELLE", report)
        self.assertIn("Couverture notifications : COMPLÈTE", report)
        self.assertIn("Notifications Telegram confirmées : 1", report)

        # The persisted counter proves an event is missing from the capped or
        # damaged history; show only an observed lower bound, never an exact 1.
        state["notification_event_count"] = 3
        truncated = watcher.build_daily_report(rows, state, now=now, paris_tz=paris)
        self.assertIn("≥ 1 observée(s); total exact indisponible", truncated)
        self.assertIn("Couverture notifications : PARTIELLE", truncated)

        # Pre-feature state has no timestamped notification coverage marker.
        untracked = watcher.build_daily_report(rows, {}, now=now, paris_tz=paris)
        self.assertIn("total inconnu", untracked)

    def test_notification_outbox_states_fail_closed_for_exact_daily_totals(self):
        paris = paris_timezone_for_test()
        now = datetime(2026, 5, 5, 18, 1, tzinfo=paris)
        marker = datetime(2026, 5, 1, tzinfo=timezone.utc).isoformat()
        uncertain_states = ("ready_to_send", "delivery_uncertain", "waiting_retry", "exhausted")
        for status in uncertain_states:
            with self.subTest(status=status):
                state = {
                    "notification_tracking_since": marker,
                    "notification_event_count": 0,
                    "pending_notification": {"status": status, "attempts": 1},
                }
                report = watcher.build_daily_report([], state, now=now, paris_tz=paris)
                self.assertIn("Couverture notifications : PARTIELLE", report)
                self.assertIn("≥ 0 observée(s); total exact indisponible", report)

        for malformed in (
            "bad-outbox",
            {},
            {"status": "mystery", "attempts": 0},
            {"status": "queued", "attempts": "0"},
            {"status": "queued", "attempts": 0, "message": "alert"},
        ):
            with self.subTest(malformed=malformed):
                state = {
                    "notification_tracking_since": marker,
                    "notification_event_count": 0,
                    "pending_notification": malformed,
                }
                report = watcher.build_daily_report([], state, now=now, paris_tz=paris)
                self.assertIn("Couverture notifications : PARTIELLE", report)
                self.assertIn("total exact indisponible", report)

        # Empty outbox and a queued, never-attempted entry are safe; a fully
        # recorded confirmed delivery remains exact after acknowledgement.
        empty_outbox = {"notification_tracking_since": marker, "notification_event_count": 0}
        empty_report = watcher.build_daily_report([], empty_outbox, now=now, paris_tz=paris)
        self.assertIn("Couverture notifications : COMPLÈTE", empty_report)
        self.assertIn("Notifications Telegram confirmées : 0", empty_report)

        queued = {
            **empty_outbox,
            "pending_notification": {
                "status": "queued",
                "attempts": 0,
                "created_at": datetime(2026, 5, 5, 9, 0, tzinfo=timezone.utc).isoformat(),
                "message": "alert content",
            },
        }
        queued_report = watcher.build_daily_report([], queued, now=now, paris_tz=paris)
        self.assertIn("Couverture notifications : COMPLÈTE", queued_report)
        self.assertIn("Notifications Telegram confirmées : 0", queued_report)

        event_time = datetime(2026, 5, 5, 10, 0, tzinfo=timezone.utc).isoformat()
        acknowledged_history = [{"event_type": "notification_sent", "notification_id": "sent-1", "timestamp": event_time}]
        acknowledged = {"notification_tracking_since": marker, "notification_event_count": 1}
        ack_report = watcher.build_daily_report(acknowledged_history, acknowledged, now=now, paris_tz=paris)
        self.assertIn("Couverture notifications : COMPLÈTE", ack_report)
        self.assertIn("Notifications Telegram confirmées : 1", ack_report)

    def test_daily_report_is_sent_even_when_no_availability_was_recorded(self):
        paris = paris_timezone_for_test()
        report_text = watcher.build_daily_report(
            [], {}, now=datetime(2026, 5, 5, 18, 1, tzinfo=paris), paris_tz=paris
        )
        with (
            mock.patch.object(watcher, "load_history", return_value=[]),
            mock.patch.object(watcher, "load_state", return_value={}),
            mock.patch.object(watcher, "build_daily_report", return_value=report_text),
            mock.patch.object(watcher, "TELEGRAM_BOT_TOKEN", "test-token"),
            mock.patch.object(watcher, "TELEGRAM_CHAT_ID", "test-chat"),
            mock.patch.object(watcher, "send_telegram", return_value=True) as send,
            mock.patch.object(watcher, "check_stock") as check,
            mock.patch.object(watcher, "save_state") as save_state,
            mock.patch.object(watcher, "append_history") as append_history,
        ):
            self.assertEqual(watcher.send_daily_report(), report_text)
        self.assertIn("Vérifications : ≥ 0 observé(s)", report_text)
        self.assertIn("Détections disponibles : ≥ 0 observé(s)", report_text)
        self.assertIn("Disponibles à ≤ 350 € : ≥ 0 observé(s)", report_text)
        self.assertIn("Erreurs de vérification : ≥ 0 observé(s)", report_text)
        self.assertIn("https://ilyes-order.github.io/PS5StockWatcher/", report_text)
        send.assert_called_once_with(report_text)
        check.assert_not_called()
        save_state.assert_not_called()
        append_history.assert_not_called()

    def test_notification_events_are_idempotent_in_persistent_history(self):
        watcher.append_notification_event("delivery-1")
        watcher.append_notification_event("delivery-1")
        events = [e for e in watcher.load_history() if e.get("event_type") == "notification_sent"]
        self.assertEqual(len(events), 1)

    def test_daily_report_window_handles_both_dst_transitions(self):
        paris = paris_timezone_for_test()
        state = {
            "notification_tracking_since": datetime(2026, 1, 1, tzinfo=timezone.utc).isoformat(),
            "notification_event_count": 0,
        }
        reports = []
        for day, expected_hours, expected_checks in (
            (datetime(2026, 3, 29), 23, 276),
            (datetime(2026, 10, 25), 25, 300),
        ):
            end_local = datetime(day.year, day.month, day.day, 18, 0, tzinfo=paris)
            start_local = end_local - timedelta(days=1)
            start_utc = start_local.astimezone(timezone.utc)
            end_utc = end_local.astimezone(timezone.utc)
            history = []
            for index in range(expected_checks):
                history.append({
                    "timestamp": (start_utc + timedelta(minutes=5 * index)).isoformat(),
                    "available": False,
                    "price": None,
                    "confidence": "high",
                    "error": None,
                })
            report = watcher.build_daily_report(
                history,
                state,
                now=end_local + timedelta(minutes=1),
                paris_tz=paris,
            )
            self.assertIn(f"durée réelle {expected_hours} h", report)
            self.assertIn("Couverture vérifications : COMPLÈTE", report)
            self.assertIn(f"Vérifications : {expected_checks}", report)
            reports.append(report)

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
            self.assertEqual(len([e for e in saved_history if e.get("event_type") != "notification_sent"]), 1)
            self.assertEqual(len([e for e in saved_history if e.get("event_type") == "notification_sent"]), 1)

            # A second invocation reloads the persisted episode state and does
            # not send another alert for the same availability episode.
            watcher.run_once()

        self.assertEqual(check.call_count, 2)
        self.assertEqual(send.call_count, 1)
        self.assertEqual(watcher.load_state()["notification_count"], 1)
        history = watcher.json.loads(watcher.HISTORY_FILE.read_text(encoding="utf-8"))
        self.assertEqual(len([e for e in history if e.get("event_type") != "notification_sent"]), 2)
        self.assertEqual(len([e for e in history if e.get("event_type") == "notification_sent"]), 1)
        self.assertFalse(list(watcher.HISTORY_FILE.parent.glob("*.tmp")))

    def test_deferred_notification_is_persisted_before_telegram_send(self):
        with (
            mock.patch.object(watcher, "check_stock", return_value=self.available_result()),
            mock.patch.object(watcher, "send_telegram", return_value=True) as send,
        ):
            watcher.run_once(defer_notification=True)
            queued = watcher.load_state()["pending_notification"]
            send.assert_not_called()
            self.assertEqual(watcher.load_history()[-1]["event_type"], "notification_prepared")

            self.assertTrue(watcher.claim_pending_notification())
            claimed = watcher.load_state()["pending_notification"]
            self.assertEqual(claimed["status"], "ready_to_send")
            self.assertEqual(claimed["attempts"], 1)
            self.assertEqual(watcher.load_history()[-1]["event_type"], "notification_send_attempted")
            self.assertTrue(watcher.send_pending_notification())

        send.assert_called_once_with(queued["message"])
        final_state = watcher.load_state()
        self.assertNotIn("pending_notification", final_state)
        self.assertEqual(final_state["last_status"], "available")
        self.assertEqual(final_state["notification_count"], 1)
        history = watcher.load_history()
        self.assertEqual(sum(e.get("event_type") == "notification_sent" for e in history), 1)

    def test_confirmed_telegram_send_acknowledges_outbox_before_history_write(self):
        with mock.patch.object(watcher, "check_stock", return_value=self.available_result()):
            watcher.run_once(defer_notification=True)
        self.assertTrue(watcher.claim_pending_notification())

        real_write = watcher._write_json_atomic

        def fail_only_history_write(path, data):
            if path == watcher.HISTORY_FILE:
                raise OSError("simulated history disk failure")
            return real_write(path, data)

        with (
            mock.patch.object(watcher, "send_telegram", return_value=True) as send,
            mock.patch.object(watcher, "_write_json_atomic", side_effect=fail_only_history_write),
            self.assertRaisesRegex(OSError, "simulated history disk failure"),
        ):
            watcher.send_pending_notification()

        send.assert_called_once()
        acknowledged = watcher.load_state()
        self.assertNotIn("pending_notification", acknowledged)
        self.assertEqual(acknowledged["notification_count"], 1)
        self.assertEqual(acknowledged["notification_event_count"], 1)
        self.assertFalse(watcher.claim_pending_notification())
        self.assertEqual(
            sum(e.get("event_type") == "notification_sent" for e in watcher.load_history()),
            0,
        )

    def test_invalid_notification_counter_fails_before_telegram_call(self):
        watcher.save_state({
            "pending_notification": {"status": "ready_to_send", "message": "alert"},
            "notification_count": 0,
            "notification_event_count": "invalid",
        })
        with mock.patch.object(watcher, "send_telegram") as send:
            with self.assertRaisesRegex(RuntimeError, "compteur notification_event_count"):
                watcher.send_pending_notification()
        send.assert_not_called()

    def test_ambiguous_delivery_waits_then_allows_only_one_retry(self):
        with (
            mock.patch.object(watcher, "check_stock", return_value=self.available_result()),
            mock.patch.object(watcher, "send_telegram", return_value=False) as send,
        ):
            watcher.run_once(defer_notification=True)
            self.assertTrue(watcher.claim_pending_notification())
            self.assertFalse(watcher.send_pending_notification())
            self.assertEqual(send.call_count, 1)
            uncertain = [e for e in watcher.load_history() if e.get("event_type") == "notification_delivery_uncertain"]
            self.assertEqual(len(uncertain), 1)
            self.assertNotIn("message", uncertain[0])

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
            source="dom/finalPrice",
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

    def test_send_telegram_accepts_only_http_200_with_ok_true(self):
        token_marker = "mock-token-value"
        chat_marker = "mock-chat-value"
        message = watcher.TELEGRAM_TEST_MESSAGE
        with (
            mock.patch.object(watcher, "TELEGRAM_BOT_TOKEN", token_marker),
            mock.patch.object(watcher, "TELEGRAM_CHAT_ID", chat_marker),
        ):
            accepted = mock.Mock(status_code=200)
            accepted.json.return_value = {"ok": True}
            with mock.patch.object(watcher.requests, "post", return_value=accepted) as post:
                self.assertTrue(watcher.send_telegram(message))
            post.assert_called_once()
            self.assertEqual(
                post.call_args.args[0],
                watcher.TELEGRAM_API.format(token=token_marker),
            )
            self.assertEqual(post.call_args.kwargs["json"]["chat_id"], chat_marker)
            self.assertEqual(post.call_args.kwargs["json"]["text"], message)

            rejected_body = mock.Mock(status_code=200)
            rejected_body.json.return_value = {"ok": False}
            server_error = mock.Mock(status_code=503)
            server_error.json.return_value = {"ok": True}
            for response in (rejected_body, server_error):
                with self.subTest(status=response.status_code):
                    with mock.patch.object(
                        watcher.requests, "post", return_value=response
                    ) as post:
                        self.assertFalse(watcher.send_telegram(message))
                    post.assert_called_once()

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
