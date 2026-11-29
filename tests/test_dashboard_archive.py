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

    def test_archive_imports_the_complete_source_window_without_notification_events(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source, target = root / "watcher.json", root / "history"
            source.write_text(json.dumps([
                {"available": False, "timestamp": "2026-11-29T10:00:00+00:00", "source": "dom/finalPrice", "confidence": "high"},
                {"event_type": "notification_sent", "timestamp": "2026-11-29T10:01:00+00:00"},
            ]), encoding="utf-8")
            archive.merge(source, target)
            rows = json.loads((target / "2026-11.json").read_text(encoding="utf-8"))
            self.assertEqual(len(rows), 1)
            self.assertFalse(rows[0]["available"])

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

    def test_dashboard_has_responsive_viewport_and_mobile_layout_rules(self):
        html = (ROOT / "dashboard" / "index.html").read_text(encoding="utf-8")
        css = (ROOT / "dashboard" / "styles.css").read_text(encoding="utf-8")
        self.assertIn('name="viewport"', html)
        self.assertIn('@media(max-width:800px)', css)
        self.assertIn('@media(max-width:540px)', css)
        for identifier in ("history-body", "status-chart", "price-chart", "activity-chart"):
            self.assertIn(f'id="{identifier}"', html)


if __name__ == "__main__":
    unittest.main()
