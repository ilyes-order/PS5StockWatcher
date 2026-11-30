import importlib.util
import json
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).parents[1]


def load(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / "dashboard" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


archive = load("archive_history")
exporter = load("export_dashboard")


class DashboardArchiveTests(unittest.TestCase):
    def test_archive_is_idempotent_and_preserves_month_shards(self):
        history = [
            {"available": False, "timestamp": "2026-11-30T23:55:00+00:00", "github_actions_run_id": "100", "github_actions_attempt": "1"},
            {"available": True, "price": 349.99, "timestamp": "2026-12-01T00:00:00+00:00", "github_actions_run_id": "101", "github_actions_attempt": "1"},
        ]
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source, target = root / "watcher.json", root / "history"
            source.write_text(json.dumps(history), encoding="utf-8")
            self.assertTrue(archive.merge(source, target))
            self.assertFalse(archive.merge(source, target))
            self.assertEqual({p.name for p in target.glob("*.json")}, {"2026-11.json", "2026-12.json"})
            rows = [json.loads(p.read_text(encoding="utf-8")) for p in target.glob("*.json")]
            self.assertEqual(sum(map(len, rows)), 2)
            data = exporter.export(target, root / "dashboard.json")
            self.assertIsNone(data["history_limit"])
            self.assertEqual(data["history_window"], 2)
            self.assertEqual([row["attempt"] for row in data["checks"]], [1, 2])

    def test_archive_imports_the_complete_source_window_and_event_rows(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source, target = root / "watcher.json", root / "history"
            source.write_text(json.dumps([
                {"available": False, "timestamp": "2026-11-29T10:00:00+00:00", "source": "dom/finalPrice", "confidence": "high"},
                {"event_type": "notification_sent", "timestamp": "2026-11-29T10:01:00+00:00"},
            ]), encoding="utf-8")
            archive.merge(source, target)
            rows = json.loads((target / "2026-11.json").read_text(encoding="utf-8"))
            self.assertEqual(len(rows), 2)
            self.assertFalse(rows[0]["available"])
            self.assertEqual(rows[1]["event_type"], "notification_sent")

    def test_old_checks_survive_when_watcher_window_moves_to_a_later_month(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source, target = root / "watcher.json", root / "history"
            source.write_text(json.dumps([{"available": False, "timestamp": "2026-11-30T23:55:00+00:00", "github_actions_run_id": "old"}]), encoding="utf-8")
            archive.merge(source, target)
            source.write_text(json.dumps([{"available": True, "timestamp": "2026-12-01T00:00:00+00:00", "github_actions_run_id": "new"}]), encoding="utf-8")
            archive.merge(source, target)
            payload = exporter.export(target, root / "dashboard.json")
            self.assertEqual(payload["history_window"], 2)
            self.assertEqual([row["run_id"] for row in payload["checks"]], ["old", "new"])

    def test_confirmed_and_uncertain_telegram_events_are_archived_without_message_text(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source, target = root / "watcher.json", root / "history"
            source.write_text(json.dumps([
                {"available": False, "timestamp": "2026-11-29T10:00:00+00:00"},
                {"event_type": "notification_sent", "notification_id": "delivery-1", "timestamp": "2026-11-29T10:01:00+00:00"},
                {"event_type": "notification_delivery_uncertain", "notification_id": "delivery-2", "attempts": 1, "message": "private content", "timestamp": "2026-11-29T10:02:00+00:00"},
            ]), encoding="utf-8")
            archive.merge(source, target)
            payload = exporter.export(target, root / "dashboard.json")
            self.assertEqual([event["type"] for event in payload["notifications"]], ["notification_sent", "notification_delivery_uncertain"])
            self.assertNotIn("message", (root / "dashboard.json").read_text(encoding="utf-8"))

    def test_dashboard_has_responsive_viewport_and_mobile_layout_rules(self):
        html = (ROOT / "dashboard" / "index.html").read_text(encoding="utf-8")
        css = (ROOT / "dashboard" / "styles.css").read_text(encoding="utf-8")
        self.assertIn('name="viewport"', html)
        self.assertIn('@media(max-width:820px)', css)
        self.assertIn('@media(max-width:600px)', css)
        for identifier in ("history-body", "status-chart", "price-chart", "activity-chart", "evidence-grid", "notification-list"):
            self.assertIn(f'id="{identifier}"', html)
        for section in ("overview", "monitor", "history", "analytics", "evidence", "events", "diagnostics", "settings"):
            self.assertIn(f'data-page="{section}"', html)
        self.assertIn('data-theme="dark"', html)
        self.assertIn('prefers-reduced-motion:reduce', css)
        self.assertIn('.primary-nav .nav-item>kbd{display:none}', css)
        self.assertIn('id="mobile-more-menu"', html)
        self.assertIn('id="mobile-more-toggle"', html)
        mobile = html.split('<nav class="mobile-nav"', 1)[1].split('</nav>', 1)[0]
        self.assertIn('data-view="overview"', mobile)
        self.assertIn('data-view="history"', mobile)
        self.assertIn('data-view="analytics"', mobile)
        self.assertIn('data-view="events"', mobile)
        more = html.split('<nav class="mobile-more-menu"', 1)[1].split('</nav>', 1)[0]
        for section in ("monitor", "evidence", "diagnostics", "settings"):
            self.assertIn(f'data-view="{section}"', more)
        manifest = json.loads((ROOT / "dashboard" / "manifest.webmanifest").read_text(encoding="utf-8"))
        worker = (ROOT / "dashboard" / "sw.js").read_text(encoding="utf-8")
        self.assertEqual(manifest["display"], "standalone")
        self.assertIn('endsWith("/dashboard.json")', worker)
        self.assertIn("State and evidence are never cached", worker)
        self.assertIn('ps5stockwatcher-shell-v4', worker)
        self.assertIn('cache:"no-store"', worker)
        self.assertIn('ignoreSearch:true', worker)
        self.assertNotRegex(html, r'<kbd>[1-8]</kbd>')
        self.assertIn('styles.css?v=20261130-3', html)
        self.assertIn('app.js?v=20261130-3', html)
        app = (ROOT / "dashboard" / "app.js").read_text(encoding="utf-8")
        self.assertIn('showView(location.hash.slice(1)||"overview",false,false)', app)


if __name__ == "__main__":
    unittest.main()
