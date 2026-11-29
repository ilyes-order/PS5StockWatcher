"""Merge watcher checks and safe notification events into a durable archive."""
from __future__ import annotations

import json
import sys
from pathlib import Path


def key(row: dict) -> str:
    run_id = row.get("github_actions_run_id")
    if run_id:
        return f"run:{run_id}:{row.get('github_actions_attempt', '1')}"
    # Legacy checks lack Actions metadata; their persisted UTC timestamp is stable.
    return f"timestamp:{row.get('timestamp', '')}"


def month(row: dict) -> str:
    value = str(row.get("timestamp", ""))
    return value[:7] if len(value) >= 7 else "unknown"


def is_dashboard_event(row: object) -> bool:
    return isinstance(row, dict) and (
        "available" in row or row.get("event_type") in {
        "notification_prepared", "notification_send_attempted",
        "notification_sent", "notification_delivery_uncertain",
        "notification_exhausted", "notification_cancelled"
        }
    )


def merge(source: Path, archive_dir: Path) -> bool:
    current = json.loads(source.read_text(encoding="utf-8"))
    if not isinstance(current, list):
        raise ValueError("L'historique watcher-state doit être une liste JSON")
    archive_dir.mkdir(parents=True, exist_ok=True)
    grouped: dict[str, dict[str, dict]] = {}
    for path in sorted(archive_dir.glob("*.json")):
        entries = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(entries, list):
            raise ValueError(f"Archive invalide : {path.name}")
        for row in entries:
            if is_dashboard_event(row):
                grouped.setdefault(month(row), {})[key(row)] = row
    for row in current:
        if is_dashboard_event(row):
            grouped.setdefault(month(row), {}).setdefault(key(row), row)

    changed = False
    for bucket, entries in grouped.items():
        path = archive_dir / f"{bucket}.json"
        content = json.dumps(sorted(entries.values(), key=lambda row: str(row.get("timestamp", ""))), ensure_ascii=False, separators=(",", ":"))
        if not path.exists() or path.read_text(encoding="utf-8") != content:
            path.write_text(content, encoding="utf-8")
            changed = True
    return changed


if __name__ == "__main__":
    if len(sys.argv) != 3:
        raise SystemExit("Usage: archive_history.py check_history.json history_directory")
    print("changed" if merge(Path(sys.argv[1]), Path(sys.argv[2])) else "unchanged")
