"""Take a real Playwright screenshot for the completed watcher attempt, if possible."""
from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from pathlib import Path

PRODUCT_URL = "https://www.playstation.com/fr-fr/ps5/digital-edition-825-gb/product/fortnite-flowering-chaos-bundle/"


def find_check(history: list, run_id: str):
    return next((row for row in reversed(history) if isinstance(row, dict)
                 and str(row.get("github_actions_run_id", "")) == str(run_id)
                 and "available" in row), None)


def capture(history_path: Path, run_id: str, output: Path) -> dict | None:
    history = json.loads(history_path.read_text(encoding="utf-8"))
    if not isinstance(history, list):
        raise ValueError("Historique invalide")
    check = find_check(history, run_id)
    if check is None:
        return None
    from playwright.sync_api import sync_playwright

    captured_at = datetime.now(timezone.utc)
    output.parent.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 1440, "height": 1000}, device_scale_factor=1)
        page.goto(PRODUCT_URL, wait_until="domcontentloaded", timeout=45000)
        page.screenshot(path=str(output), type="jpeg", quality=52, full_page=True, animations="disabled")
        browser.close()
    checked = datetime.fromisoformat(str(check["timestamp"]).replace("Z", "+00:00"))
    seconds = max(0, int((captured_at - checked.astimezone(timezone.utc)).total_seconds()))
    metadata = {
        "run_id": str(run_id),
        "check_timestamp": check.get("timestamp"),
        "captured_at": captured_at.isoformat(),
        "seconds_after_check": seconds,
        "status": "available" if check.get("available") is True else "uncertain-or-unavailable",
        "price": check.get("price"),
        "source": check.get("source"),
        "confidence": check.get("confidence"),
        "detection_info": check.get("raw_indicators", {}),
        "source_url": PRODUCT_URL,
        "image": f"./evidence/{run_id}.jpg",
        "capture_method": "Playwright Chromium page screenshot; supplementary live page request",
    }
    output.with_suffix(".json").write_text(json.dumps(metadata, ensure_ascii=False), encoding="utf-8")
    return metadata


if __name__ == "__main__":
    if len(sys.argv) != 4:
        raise SystemExit("Usage: capture_page.py check_history.json run_id output.jpg")
    try:
        result = capture(Path(sys.argv[1]), sys.argv[2], Path(sys.argv[3]))
        print(json.dumps(result, ensure_ascii=False) if result else "No matching stock check in persisted history; capture skipped.")
    except Exception as exc:
        # Evidence is optional: the persisted stock result and deployment must survive capture failure.
        print(f"Visual evidence unavailable: {type(exc).__name__}: {exc}")
        raise SystemExit(0)
