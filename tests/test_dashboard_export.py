import importlib.util
import json
import tempfile
import unittest
from pathlib import Path

MODULE = Path(__file__).parents[1] / "dashboard" / "export_dashboard.py"
spec = importlib.util.spec_from_file_location("dashboard_export", MODULE)
exporter = importlib.util.module_from_spec(spec)
spec.loader.exec_module(exporter)
CAPTURE_MODULE = Path(__file__).parents[1] / "dashboard" / "capture_page.py"
capture_spec = importlib.util.spec_from_file_location("dashboard_capture", CAPTURE_MODULE)
capture_page = importlib.util.module_from_spec(capture_spec)
capture_spec.loader.exec_module(capture_page)


class DashboardExportTests(unittest.TestCase):
    def test_exports_real_statuses_signals_and_action_links(self):
        history = [
            {"available": False, "source": "dom/finalPrice", "confidence": "high", "timestamp": "2026-11-29T10:00:00+00:00", "raw_indicators": {"duration_ms": 875, "final_price_text": "Non disponible à l'achat"}, "github_actions_run_id": "123", "github_actions_run_url": "https://github.com/ilyes-order/PS5StockWatcher/actions/runs/123"},
            {"available": False, "source": "fallback", "confidence": "low", "timestamp": "2026-11-29T10:05:00+00:00"},
            {"available": False, "source": "request", "confidence": "low", "error": "timeout", "timestamp": "2026-11-29T10:10:00+00:00"},
            {"available": True, "price": 349.99, "source": "dom/button", "confidence": "high", "timestamp": "2026-11-29T10:15:00+00:00"},
            {"event_type": "notification_sent", "timestamp": "2026-11-29T10:16:00+00:00"},
            {"event_type": "notification_prepared", "timestamp": "2026-11-29T10:17:00+00:00", "message": "must not export"},
        ]
        with tempfile.TemporaryDirectory() as d:
            src, out = Path(d) / "history.json", Path(d) / "dashboard.json"
            src.write_text(json.dumps(history), encoding="utf-8")
            data = exporter.export(src, out)
            self.assertEqual([r["status"] for r in data["checks"]], ["unavailable", "uncertain", "error", "available"])
            self.assertEqual(data["checks"][0]["signals"]["duration_ms"], 875)
            self.assertEqual(data["checks"][0]["run_url"], history[0]["github_actions_run_url"])
            self.assertIsNone(data["checks"][0]["evidence_json"])
            self.assertIsNone(data["checks"][0]["evidence_image"])
            self.assertEqual(data["checks"][3]["price"], 349.99)
            self.assertEqual(json.loads(out.read_text(encoding="utf-8"))["history_window"], 4)
            self.assertEqual([e["type"] for e in data["notifications"]], ["notification_sent", "notification_prepared"])
            self.assertNotIn("must not export", out.read_text(encoding="utf-8"))

    def test_rejects_non_list_history_without_silently_resetting(self):
        with tempfile.TemporaryDirectory() as d:
            src, out = Path(d) / "bad.json", Path(d) / "dashboard.json"
            src.write_text("{}", encoding="utf-8")
            with self.assertRaises(ValueError):
                exporter.export(src, out)
            self.assertFalse(out.exists())

    def test_visual_capture_is_matched_only_to_its_exact_actions_run(self):
        history = [
            {"available": False, "github_actions_run_id": "101"},
            {"available": True, "github_actions_run_id": "202"},
        ]
        self.assertEqual(capture_page.find_check(history, "202"), history[1])
        self.assertIsNone(capture_page.find_check(history, "303"))


if __name__ == "__main__":
    unittest.main()
