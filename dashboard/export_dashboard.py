"""Convert the watcher's real persistent history into the public dashboard feed."""
from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from pathlib import Path


def classify(entry: dict) -> str:
    if entry.get("error"):
        return "error"
    if entry.get("available") is True:
        return "available"
    if entry.get("source") in {"dom/finalPrice", "dom/flipKey"} and entry.get("confidence") == "high":
        return "unavailable"
    return "uncertain"


def export(history_path: Path, output_path: Path) -> dict:
    if history_path.is_dir():
        raw = []
        for shard in sorted(history_path.glob("*.json")):
            entries = json.loads(shard.read_text(encoding="utf-8"))
            if not isinstance(entries, list):
                raise ValueError(f"Archive invalide : {shard.name}")
            raw.extend(entries)
    else:
        raw = json.loads(history_path.read_text(encoding="utf-8"))
        if not isinstance(raw, list):
            raise ValueError("L'historique watcher-state doit être une liste JSON")
    checks = [row for row in raw if isinstance(row, dict) and "available" in row]
    events = []
    for row in raw:
        if not isinstance(row, dict) or row.get("event_type") not in {
            "notification_prepared", "notification_send_attempted",
            "notification_sent", "notification_delivery_uncertain",
            "notification_exhausted", "notification_cancelled"
        }:
            continue
        # Export only non-sensitive delivery metadata, never Telegram text.
        events.append({
            "type": row["event_type"],
            "timestamp": row.get("timestamp"),
            "attempts": row.get("attempts"),
        })
    checks.sort(key=lambda row: str(row.get("timestamp", "")))
    rows = []
    for number, entry in enumerate(checks, 1):
        run_id = entry.get("github_actions_run_id")
        evidence_json = output_path.parent / "evidence" / f"{run_id}.json" if run_id else None
        evidence_image = output_path.parent / "evidence" / f"{run_id}.jpg" if run_id else None
        rows.append({
            "attempt": number,
            "timestamp": entry.get("timestamp"),
            "status": classify(entry),
            "available": entry.get("available") is True,
            "price": entry.get("price"),
            "source": entry.get("source", "unknown"),
            "confidence": entry.get("confidence", "low"),
            "duration_ms": (entry.get("raw_indicators") or {}).get("duration_ms"),
            "status_text": entry.get("status_text", ""),
            "error": entry.get("error"),
            "signals": entry.get("raw_indicators") or {},
            "run_url": entry.get("github_actions_run_url"),
            "run_id": entry.get("github_actions_run_id"),
            "evidence_json": f"evidence/{run_id}.json" if evidence_json and evidence_json.is_file() and evidence_image and evidence_image.is_file() else None,
            "evidence_image": f"evidence/{run_id}.jpg" if evidence_json and evidence_json.is_file() and evidence_image and evidence_image.is_file() else None,
        })
    payload = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "product": "PS5 Slim Digital Edition 825 Go – Fortnite Flowering Chaos",
        "product_url": "https://www.playstation.com/fr-fr/ps5/digital-edition-825-gb/product/fortnite-flowering-chaos-bundle/",
        "price_limit": 350,
        "history_window": len(rows),
        "history_limit": None if history_path.is_dir() else 1000,
        "archived_since": rows[0].get("timestamp") if rows else None,
        "checks": rows,
        "notifications": sorted(events, key=lambda row: str(row.get("timestamp", ""))),
    }
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    return payload


if __name__ == "__main__":
    if len(sys.argv) != 3:
        raise SystemExit("Usage: export_dashboard.py check_history.json dashboard.json")
    export(Path(sys.argv[1]), Path(sys.argv[2]))
