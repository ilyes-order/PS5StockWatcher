"""
PS5StockWatcher - Surveillant de disponibilité PS5

Surveille la disponibilité du pack PS5 Slim Digital Edition 825 Go
Fortnite Flowering Chaos
sur PlayStation.com (page vitrine France).

Stratégie de détection (par ordre de fiabilité) :
  1. DOM hydraté : sélecteur data-qa="mfeCtaMain#offer0#finalPrice"
     → Texte exact "Non disponible à l'achat" = rupture
     → Prix affiché (ex: "349,99 €") = potentiellement disponible
  2. Data-flip-key : attribut contenant "UNAVAILABLE" = rupture confirmée
  3. Présence d'un <button> dans le CTA = bouton d'achat actif
  4. JSON-LD schema.org : availability InStock/OutOfStock
     ⚠️ PEUT DONNER DES FAUX POSITIFS (InStock affiché même si page dit
     "Non disponible") → utilisé uniquement en COMPLÉMENT, jamais seul.
  5. Recherche textuelle brute en fallback.

La disponibilité réelle est confirmée UNIQUEMENT quand :
  - Le texte du finalPrice N'EST PAS "Non disponible à l'achat"
  - ET le data-flip-key ne contient PAS "UNAVAILABLE"
  - ET un bouton d'achat est présent dans le CTA

Usage:
    python ps5_watcher.py              # Surveillance continue
    python ps5_watcher.py --once       # Vérifier une seule fois
    python ps5_watcher.py --test       # Tester la connexion Telegram
    python ps5_watcher.py --dry-run    # Vérifier sans notifier
    python ps5_watcher.py --debug      # Mode verbose

Auteur: PS5StockWatcher
Licence: Usage personnel uniquement
"""

import os
import re
import sys
import json
import time
import logging
import argparse
import tempfile
import math
from time import perf_counter
from datetime import datetime, time as datetime_time, timedelta, timezone
from pathlib import Path
from typing import Optional
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

# Stabiliser les journaux Unicode aussi lors d'une utilisation importée du
# module, pas seulement quand il est lancé par son point d'entrée CLI.
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

try:
    import requests
    from bs4 import BeautifulSoup
    from dotenv import load_dotenv
except ImportError as e:
    print(f"❌ Dépendance manquante: {e}")
    print("   Installer avec: pip install -r requirements.txt")
    sys.exit(1)

# ─── Configuration ────────────────────────────────────────────────────────────

SCRIPT_DIR = Path(__file__).resolve().parent
load_dotenv(SCRIPT_DIR / ".env")

# Produit à surveiller
PRODUCT_NAME = "PS5 Slim Digital Edition 825 Go – Fortnite Flowering Chaos"
PRODUCT_ID = "PSD001-PSDE01916_79-PS5DIGITALKBNIIE"
PRODUCT_SKU = "PSD001-PSDE01916_79-PS5DIGITALKBNIIE-E000MJ6NW"
PRODUCT_MPN = "CFI-2116B01Y"
CONCEPT_ID = "191679"
ABSOLUTE_MAX_PRICE = 350.00


def _bounded_max_price(configured: str) -> float:
    """Allow a lower configured cap, but never a cap above the hard limit."""
    try:
        value = float(configured)
    except (TypeError, ValueError):
        return 0.0
    if not math.isfinite(value):
        return 0.0
    return min(max(value, 0.0), ABSOLUTE_MAX_PRICE)


MAX_PRICE = _bounded_max_price(os.getenv("MAX_PRICE", "350.00"))
TARGET_PRICE = 349.99

# URL de la page produit (site vitrine PlayStation.com)
PRODUCT_URL = (
    "https://www.playstation.com/fr-fr/ps5/"
    "digital-edition-825-gb/product/fortnite-flowering-chaos-bundle/"
)

# URL PlayStation Direct France (pour le lien d'achat dans la notif)
DIRECT_URL = "https://direct.playstation.com/fr-fr/consoles/consoles-ps5"

# Telegram
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "")
TELEGRAM_API = "https://api.telegram.org/bot{token}/sendMessage"
TELEGRAM_TEST_MESSAGE = (
    "TEST PS5StockWatcher : vérification du système de notifications Telegram. "
    "Aucune disponibilité PS5 n'est signalée par ce message."
)

# Timing
CHECK_INTERVAL = max(300, int(os.getenv("CHECK_INTERVAL", "300")))  # minimum 5 min
REQUEST_TIMEOUT = 30

# Debug
DEBUG = os.getenv("DEBUG", "False").lower() in ("true", "1", "yes")

# Headers HTTP réalistes
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": (
        "text/html,application/xhtml+xml,application/xml;"
        "q=0.9,image/webp,*/*;q=0.8"
    ),
    "Accept-Language": "fr-FR,fr;q=0.9,en-US;q=0.8,en;q=0.7",
    "Accept-Encoding": "gzip, deflate, br",
    "Cache-Control": "no-cache",
    "DNT": "1",
}

# Textes de référence (observés sur la page réelle le 2026-11-24)
UNAVAILABLE_TEXT = "non disponible à l'achat"
UNAVAILABLE_DIALOG_TITLE = "cet élément n'est pas disponible"

# ─── Logging ──────────────────────────────────────────────────────────────────

LOG_DIR = Path(os.getenv("PS5_WATCHER_DATA_DIR", SCRIPT_DIR / "logs"))
LOG_DIR.mkdir(exist_ok=True)

logging.basicConfig(
    level=logging.DEBUG if DEBUG else logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
    handlers=[
        logging.FileHandler(LOG_DIR / "ps5_watcher.log", encoding="utf-8"),
        logging.StreamHandler(sys.stdout),
    ],
)
logger = logging.getLogger("PS5StockWatcher")
# Le token Telegram est inclus dans le chemin d'API. Ne jamais laisser
# urllib3 consigner les URL de requête, même en mode DEBUG.
logging.getLogger("urllib3").disabled = True

# ─── Persistance ──────────────────────────────────────────────────────────────

HISTORY_FILE = LOG_DIR / "check_history.json"
STATE_FILE = LOG_DIR / "watcher_state.json"
REPORT_TIMEZONE = "Europe/Paris"
CHECK_COVERAGE_CADENCE = timedelta(minutes=5)
CHECK_COVERAGE_DELAY_TOLERANCE = timedelta(minutes=2)
CHECK_COVERAGE_MAX_GAP = CHECK_COVERAGE_CADENCE + CHECK_COVERAGE_DELAY_TOLERANCE


def _write_json_atomic(path: Path, data: object) -> None:
    """Écrire un document JSON par remplacement atomique du fichier cible."""
    temp_path = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as temp_file:
            temp_path = Path(temp_file.name)
            json.dump(data, temp_file, indent=2, ensure_ascii=False)
            temp_file.flush()
            os.fsync(temp_file.fileno())
        temp_path.replace(path)
    finally:
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)


def load_state() -> dict:
    """Charger l'état persistant du watcher."""
    if STATE_FILE.exists():
        try:
            state = json.loads(STATE_FILE.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError) as exc:
            raise RuntimeError("État persistant illisible ou JSON invalide; arrêt sans réinitialisation.") from exc
        if not isinstance(state, dict):
            raise RuntimeError("État persistant invalide: un objet JSON était attendu.")
        return state
    return {
        "last_notification_time": None,
        "last_status": "unknown",
        "notification_count": 0,
        "consecutive_errors": 0,
    }


def save_state(state: dict) -> None:
    """Sauvegarder l'état persistant."""
    _write_json_atomic(STATE_FILE, state)


def _state_counter(state: dict, key: str) -> int:
    value = state.get(key, 0)
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise RuntimeError(f"État persistant invalide: compteur {key} incorrect.")
    return value


def append_history(entry: dict) -> None:
    """Ajouter une entrée à l'historique (max 1000 entrées)."""
    history = []
    if HISTORY_FILE.exists():
        try:
            history = json.loads(HISTORY_FILE.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError) as exc:
            raise RuntimeError("Historique illisible ou JSON invalide; arrêt sans réinitialisation.") from exc
        if not isinstance(history, list):
            raise RuntimeError("Historique invalide: une liste JSON était attendue.")

    entry["timestamp"] = datetime.now(timezone.utc).isoformat()
    run_id = os.getenv("GITHUB_RUN_ID")
    run_attempt = os.getenv("GITHUB_RUN_ATTEMPT")
    server_url = os.getenv("GITHUB_SERVER_URL", "https://github.com").rstrip("/")
    repository = os.getenv("GITHUB_REPOSITORY")
    if run_id and repository:
        entry["github_actions_run_id"] = run_id
        entry["github_actions_run_url"] = f"{server_url}/{repository}/actions/runs/{run_id}"
        if run_attempt:
            entry["github_actions_attempt"] = run_attempt
    history.append(entry)

    if len(history) > 1000:
        history = history[-1000:]

    _write_json_atomic(HISTORY_FILE, history)


def load_history() -> list:
    """Lire l'historique sans le réinitialiser s'il est absent ou invalide."""
    if not HISTORY_FILE.exists():
        return []
    try:
        history = json.loads(HISTORY_FILE.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as exc:
        raise RuntimeError("Historique illisible ou JSON invalide; rapport annulé.") from exc
    if not isinstance(history, list):
        raise RuntimeError("Historique invalide: une liste JSON était attendue.")
    return history


def append_notification_event(notification_id: str, event_type: str = "notification_sent", attempts=None) -> None:
    """Enregistrer un résultat Telegram sans stocker le message envoyé."""
    history = load_history()
    if any(
        isinstance(item, dict)
        and item.get("event_type") == event_type
        and item.get("notification_id") == notification_id
        and item.get("attempts") == attempts
        for item in history
    ):
        return
    event = {
        "event_type": event_type,
        "notification_id": notification_id,
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }
    if attempts is not None:
        event["attempts"] = attempts
    history.append(event)
    if len(history) > 1000:
        history = history[-1000:]
    _write_json_atomic(HISTORY_FILE, history)


def _report_timezone():
    try:
        return ZoneInfo(REPORT_TIMEZONE)
    except ZoneInfoNotFoundError as exc:
        raise RuntimeError(
            "Base de fuseaux IANA indisponible; impossible de calculer Europe/Paris."
        ) from exc


def _parse_timestamp(value):
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(timezone.utc)


def _outbox_may_have_been_sent(state: dict) -> bool:
    """Return true unless a present outbox item is known to be unattempted."""
    if "pending_notification" not in state or state["pending_notification"] is None:
        return False
    pending = state["pending_notification"]
    return not (
        isinstance(pending, dict)
        and pending.get("status") == "queued"
        and type(pending.get("attempts")) is int
        and pending.get("attempts") == 0
        and isinstance(pending.get("message"), str)
        and bool(pending.get("message"))
        and _parse_timestamp(pending.get("created_at")) is not None
    )


def build_daily_report(history: list, state: dict, now=None, paris_tz=None) -> str:
    """Construire le rapport de la dernière frontière locale 18 h à 18 h."""
    paris_tz = paris_tz or _report_timezone()
    now = now or datetime.now(paris_tz)
    now_local = now.astimezone(paris_tz)
    end_day = now_local.date()
    end_local = datetime.combine(end_day, datetime_time(18, 0), tzinfo=paris_tz)
    if now_local < end_local:
        end_day -= timedelta(days=1)
        end_local = datetime.combine(end_day, datetime_time(18, 0), tzinfo=paris_tz)
    start_local = datetime.combine(
        end_day - timedelta(days=1), datetime_time(18, 0), tzinfo=paris_tz
    )
    start_utc = start_local.astimezone(timezone.utc)
    end_utc = end_local.astimezone(timezone.utc)

    check_rows = []
    notification_rows = []
    invalid_check_timestamps = False
    invalid_check_records = False
    invalid_notification_timestamps = False
    for item in history if isinstance(history, list) else []:
        if not isinstance(item, dict):
            invalid_check_timestamps = True
            invalid_notification_timestamps = True
            continue
        is_notification = item.get("event_type") == "notification_sent"
        timestamp = _parse_timestamp(item.get("timestamp"))
        if timestamp is None:
            if is_notification:
                invalid_notification_timestamps = True
            else:
                invalid_check_timestamps = True
            continue
        if is_notification:
            notification_rows.append((timestamp, item))
        else:
            check_rows.append((timestamp, item))
            valid_price = (
                item.get("price") is None
                or (
                    isinstance(item.get("price"), (int, float))
                    and not isinstance(item.get("price"), bool)
                    and math.isfinite(item["price"])
                )
            )
            if (
                not isinstance(item.get("available"), bool)
                or not isinstance(item.get("confidence"), str)
                or not (item.get("error") is None or isinstance(item.get("error"), str))
                or "price" not in item
                or not valid_price
            ):
                invalid_check_records = True

    in_window = [(stamp, row) for stamp, row in check_rows if start_utc <= stamp < end_utc]
    available_count = sum(
        row.get("available") is True
        and not row.get("error")
        and row.get("confidence") == "high"
        for _, row in in_window
    )
    under_cap_count = sum(
        row.get("available") is True
        and not row.get("error")
        and row.get("confidence") == "high"
        and isinstance(row.get("price"), (int, float))
        and not isinstance(row.get("price"), bool)
        and math.isfinite(row["price"])
        and row["price"] <= ABSOLUTE_MAX_PRICE
        for _, row in in_window
    )
    error_count = sum(bool(row.get("error")) for _, row in in_window)
    in_window_notifications = [
        row for stamp, row in notification_rows if start_utc <= stamp < end_utc
    ]
    notification_ids = [
        str(row["notification_id"])
        for row in in_window_notifications
        if isinstance(row.get("notification_id"), (str, int)) and row.get("notification_id")
    ]
    sent_count = len(set(notification_ids)) + sum(
        not row.get("notification_id") for row in in_window_notifications
    )

    check_rows.sort(key=lambda pair: pair[0])
    in_window.sort(key=lambda pair: pair[0])
    latest_stamp, latest = in_window[-1] if in_window else (None, None)
    check_coverage_reasons = []
    if not in_window:
        if check_rows:
            check_coverage_reasons.append("aucune vérification enregistrée dans la fenêtre")
        else:
            check_coverage_reasons.append("historique absent")
    if invalid_check_timestamps:
        check_coverage_reasons.append("certaines vérifications n'ont pas d'horodatage exploitable")
    if invalid_check_records:
        check_coverage_reasons.append("certaines vérifications ont des champs manquants ou invalides")
    if check_rows:
        if in_window and in_window[0][0] > start_utc + CHECK_COVERAGE_DELAY_TOLERANCE:
            check_coverage_reasons.append("historique incomplet au début de la fenêtre")
        last_expected_check = end_utc - CHECK_COVERAGE_CADENCE
        last_check = in_window[-1][0] if in_window else None
        if in_window and not (
            last_expected_check
            <= last_check
            <= last_expected_check + CHECK_COVERAGE_DELAY_TOLERANCE
        ):
            check_coverage_reasons.append("historique incomplet à la fin de la fenêtre")
        previous = None
        for stamp, _ in in_window:
            if previous is not None and stamp - previous > CHECK_COVERAGE_MAX_GAP:
                check_coverage_reasons.append("trou supérieur à 7 minutes dans les vérifications")
                break
            previous = stamp

    tracking_since = _parse_timestamp(state.get("notification_tracking_since"))
    expected_notification_events = state.get("notification_event_count")
    tracked_notification_rows = [
        (stamp, row) for stamp, row in notification_rows
        if tracking_since is not None and stamp >= tracking_since
    ]
    tracked_ids = [
        str(row["notification_id"])
        for _, row in tracked_notification_rows
        if isinstance(row.get("notification_id"), (str, int)) and row.get("notification_id")
    ]
    retained_notification_events = len(set(tracked_ids)) + sum(
        not row.get("notification_id") for _, row in tracked_notification_rows
    )
    notification_coverage_reasons = []
    expected_count_valid = (
        isinstance(expected_notification_events, int)
        and not isinstance(expected_notification_events, bool)
        and expected_notification_events >= 0
    )
    if tracking_since is None or not expected_count_valid:
        notifications_text = (
            f"≥ {sent_count} observée(s); total inconnu"
            if sent_count
            else "inconnu — suivi daté non initialisé"
        )
        notification_coverage_reasons.append("suivi daté ou compteur de notifications absent")
    else:
        if invalid_notification_timestamps:
            notification_coverage_reasons.append("événement(s) de notification sans horodatage exploitable")
        if retained_notification_events != expected_notification_events:
            notification_coverage_reasons.append(
                "journal de notifications tronqué ou incohérent avec le compteur persistant"
            )
        if any(
            not isinstance(row.get("notification_id"), (str, int))
            or not row.get("notification_id")
            for _, row in tracked_notification_rows
        ):
            notification_coverage_reasons.append("identifiant d'événement de notification absent")
        if tracking_since > start_utc:
            notification_coverage_reasons.append("suivi activé en cours de fenêtre")
        if _outbox_may_have_been_sent(state):
            notification_coverage_reasons.append(
                "outbox présente avec livraison possible ou état inconnu"
            )
        if notification_coverage_reasons:
            notifications_text = f"≥ {sent_count} observée(s); total exact indisponible"
        else:
            notifications_text = str(sent_count)

    if latest is None:
        latest_price = "inconnue"
        latest_status = "inconnu"
        latest_check = "aucune vérification dans la période"
        prior_rows = [(stamp, row) for stamp, row in check_rows if stamp < start_utc]
        if prior_rows:
            prior_stamp = prior_rows[-1][0]
            stale_minutes = max(0, int((end_utc - prior_stamp).total_seconds() // 60))
            monitor_status = (
                "DONNÉES ANCIENNES — aucune vérification dans la période; "
                f"dernière antérieure il y a {stale_minutes} min"
            )
        else:
            monitor_status = "NON VÉRIFIABLE — aucune vérification enregistrée dans la période"
    else:
        price = latest.get("price")
        latest_price = (
            f"{price:.2f} €"
            if isinstance(price, (int, float))
            and not isinstance(price, bool)
            and math.isfinite(price)
            else "non relevé"
        )
        if latest.get("error"):
            latest_status = "ERREUR"
        elif latest.get("available") is True:
            latest_status = "DISPONIBLE"
        elif latest.get("confidence") in ("high", "medium"):
            latest_status = "INDISPONIBLE"
        else:
            latest_status = "INCERTAIN"
        latest_check = latest_stamp.astimezone(paris_tz).strftime("%d/%m/%Y %H:%M:%S %Z")
        age = end_utc - latest_stamp
        if latest.get("error"):
            monitor_status = "ERREUR — dernière vérification de la période en erreur"
        elif age > timedelta(minutes=15):
            monitor_status = f"DONNÉES ANCIENNES — dernier contrôle il y a {max(0, int(age.total_seconds() // 60))} min"
        else:
            monitor_status = "DONNÉES RÉCENTES — dernière vérification enregistrée sans erreur"

    period_seconds = (end_utc - start_utc).total_seconds()
    period_hours = period_seconds / 3600
    period_note = ""
    if period_hours != 24:
        period_note = f" (durée réelle {period_hours:g} h au changement d'heure)"
    period = (
        f"{start_local.strftime('%d/%m %H:%M %Z')} → "
        f"{end_local.strftime('%d/%m %H:%M %Z')}{period_note}"
    )
    check_coverage = (
        "COMPLÈTE" if not check_coverage_reasons
        else "PARTIELLE — " + "; ".join(dict.fromkeys(check_coverage_reasons))
    )
    notification_coverage = (
        "COMPLÈTE" if not notification_coverage_reasons
        else "PARTIELLE — " + "; ".join(dict.fromkeys(notification_coverage_reasons))
    )
    check_counts_complete = not check_coverage_reasons
    def check_count_text(count: int) -> str:
        return str(count) if check_counts_complete else f"≥ {count} observé(s)"

    return (
        "📊 <b>Rapport quotidien PS5</b>\n"
        f"Période ({REPORT_TIMEZONE}) : {period}\n"
        f"Couverture vérifications : {check_coverage}\n"
        f"Couverture notifications : {notification_coverage}\n"
        f"Vérifications : {check_count_text(len(in_window))}\n"
        f"Détections disponibles : {check_count_text(available_count)}\n"
        f"Disponibles à ≤ {ABSOLUTE_MAX_PRICE:.0f} € : {check_count_text(under_cap_count)}\n"
        f"Notifications Telegram confirmées : {notifications_text}\n"
        f"Erreurs de vérification : {check_count_text(error_count)}\n"
        f"Dernier prix relevé : {latest_price}\n"
        f"Dernier état : {latest_status}\n"
        f"Dernière vérification : {latest_check}\n"
        f"Fonctionnement : {monitor_status}\n\n"
        "📊 Consulter le tableau de bord : https://ilyes-order.github.io/PS5StockWatcher/"
    )


def send_daily_report() -> str:
    """Envoyer le rapport sans effectuer de vérification produit."""
    history = load_history()
    state = load_state()
    report = build_daily_report(history, state)
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        raise RuntimeError("Secrets Telegram requis absents; rapport non envoyé.")
    if not send_telegram(report):
        raise RuntimeError("L'envoi du rapport Telegram a échoué.")
    return report


# ─── Telegram ─────────────────────────────────────────────────────────────────


def send_telegram(message: str, disable_preview: bool = False) -> bool:
    """Envoyer un message via Telegram."""
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        logger.warning("⚠️ Telegram non configuré (token ou chat_id manquant).")
        return False

    try:
        url = TELEGRAM_API.format(token=TELEGRAM_BOT_TOKEN)
        payload = {
            "chat_id": TELEGRAM_CHAT_ID,
            "text": message,
            "parse_mode": "HTML",
            "disable_web_page_preview": disable_preview,
        }
        resp = requests.post(url, json=payload, timeout=REQUEST_TIMEOUT)
        try:
            response_ok = resp.status_code == 200 and resp.json().get("ok") is True
        except (ValueError, AttributeError):
            response_ok = False
        if response_ok:
            logger.info("✅ Notification Telegram envoyée.")
            return True
        else:
            # Le corps distant n'est pas nécessaire au diagnostic et ne doit
            # jamais pouvoir recopier une URL ou un secret dans les journaux.
            logger.error("❌ Telegram a refusé la requête (HTTP %s).", resp.status_code)
            return False
    except requests.RequestException as e:
        logger.error("❌ Erreur réseau Telegram (%s).", type(e).__name__)
        return False


def get_telegram_chat_id() -> None:
    """Afficher les Chat IDs des messages reçus par le bot, sans afficher leur contenu."""
    if not TELEGRAM_BOT_TOKEN:
        logger.error("Token absent : renseignez TELEGRAM_BOT_TOKEN dans .env.")
        return
    try:
        response = requests.get(
            f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/getUpdates",
            timeout=REQUEST_TIMEOUT,
        )
        data = response.json()
        if response.status_code != 200 or data.get("ok") is not True:
            logger.error("Impossible de lire les mises à jour Telegram (HTTP %s).", response.status_code)
            return
        chats = {}
        for update in data.get("result", []):
            message = update.get("message") or update.get("channel_post") or {}
            chat = message.get("chat", {})
            if chat.get("id") is not None:
                chats[str(chat["id"])] = chat.get("type", "inconnu")
        if chats:
            for chat_id, kind in chats.items():
                print(f"Chat ID: {chat_id} (type: {kind})")
            print("Copiez le Chat ID voulu dans TELEGRAM_CHAT_ID de .env.")
        else:
            logger.info("Aucun message reçu. Ouvrez le bot dans Telegram et envoyez /start, puis relancez cette commande.")
    except (requests.RequestException, ValueError) as e:
        logger.error("Erreur de lecture Telegram (%s).", type(e).__name__)


def test_telegram() -> None:
    """Tester la connexion Telegram."""
    logger.info("Test de la connexion Telegram...")
    message = (
        "🧪 <b>PS5StockWatcher - Test</b>\n\n"
        "✅ La connexion Telegram fonctionne !\n"
        f"📦 Produit : {PRODUCT_NAME}\n"
        f"🔖 SKU : <code>{PRODUCT_SKU}</code>\n"
        f"💰 Prix cible : {TARGET_PRICE:.2f} € (max {MAX_PRICE:.2f} €)\n"
        f"⏱ Intervalle : {CHECK_INTERVAL}s"
    )
    if send_telegram(message):
        logger.info("✅ Test réussi !")
    else:
        logger.error("❌ Test échoué. Vérifiez token et chat_id dans .env")


def send_telegram_test() -> bool:
    """Send exactly one fixed, non-stock Telegram test message."""
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        logger.error("Secrets Telegram requis absents; message de test non envoyé.")
        return False
    return send_telegram(TELEGRAM_TEST_MESSAGE)


# ─── Résultat de vérification ─────────────────────────────────────────────────


class StockCheckResult:
    """Résultat d'une vérification de stock."""

    def __init__(
        self,
        available: bool = False,
        price: Optional[float] = None,
        status_text: str = "unknown",
        source: str = "unknown",
        confidence: str = "low",  # low, medium, high
        raw_indicators: Optional[dict] = None,
        error: Optional[str] = None,
    ):
        self.available = available
        self.price = price
        self.status_text = status_text
        self.source = source
        self.confidence = confidence
        self.raw_indicators = raw_indicators or {}
        self.error = error
        self.timestamp = datetime.now(timezone.utc).isoformat()

    def to_dict(self) -> dict:
        return {
            "available": self.available,
            "price": self.price,
            "status_text": self.status_text,
            "source": self.source,
            "confidence": self.confidence,
            "error": self.error,
            "raw_indicators": self.raw_indicators,
            "timestamp": self.timestamp,
        }

    def __repr__(self) -> str:
        icon = "✅" if self.available else "❌"
        price_str = f"{self.price:.2f} €" if self.price else "N/A"
        return (
            f"{icon} [{self.source}] "
            f"{'DISPONIBLE' if self.available else 'Indisponible'} "
            f"| Prix: {price_str} | Confiance: {self.confidence} "
            f"| {self.status_text}"
        )


# ─── Détection de stock ──────────────────────────────────────────────────────


def check_stock() -> StockCheckResult:
    """
    Vérifier la disponibilité sur la page produit PlayStation.com.

    Utilise une approche multi-signaux pour éviter les faux positifs.
    La page utilise Next.js SSR/ISR — le HTML contient les données
    pré-rendues, pas besoin d'exécuter le JS.
    """
    logger.info(f"🔍 Vérification : {PRODUCT_URL[:70]}...")

    try:
        resp = requests.get(
            PRODUCT_URL, headers=HEADERS, timeout=REQUEST_TIMEOUT
        )
        resp.raise_for_status()
    except requests.Timeout:
        return StockCheckResult(
            error="Timeout de la requête",
            source="playstation.com",
        )
    except requests.ConnectionError as e:
        return StockCheckResult(
            error=f"Erreur de connexion: {e}",
            source="playstation.com",
        )
    except requests.HTTPError as e:
        return StockCheckResult(
            error=f"HTTP {resp.status_code}: {e}",
            source="playstation.com",
        )
    except requests.RequestException as e:
        return StockCheckResult(
            error=str(e), source="playstation.com",
        )

    try:
        return _analyze_page(resp.text)
    except Exception as e:
        # A parser or markup error is a failed check, never evidence of stock.
        logger.warning("Erreur d'analyse de la page (%s).", type(e).__name__)
        return StockCheckResult(
            error=f"Erreur d'analyse ({type(e).__name__})",
            source="playstation.com",
            confidence="low",
        )


def _analyze_page(html: str) -> StockCheckResult:
    """Extract page signals and classify stock without external side effects."""
    soup = BeautifulSoup(html, "html.parser")

    # ─── Collecter tous les signaux ───

    indicators = {}

    # Signal 1 : Texte du prix/statut principal (data-qa="mfeCtaMain#offer0#finalPrice")
    final_price_elements = soup.find_all(
        attrs={"data-qa": "mfeCtaMain#offer0#finalPrice"}
    )
    final_price_text = _get_final_price_text(soup)
    indicators["finalPriceText"] = final_price_text
    indicators["finalPriceAmbiguous"] = len(final_price_elements) > 1

    # Signal 2 : Data-flip-key contenant UNAVAILABLE
    has_unavailable_flipkey = _has_unavailable_flipkey(soup)
    indicators["unavailableFlipKey"] = has_unavailable_flipkey

    # Signal 3 : Présence d'un bouton d'achat dans le CTA
    cta_elements = soup.find_all(attrs={"data-qa": "mfeCtaMain#cta"})
    indicators["ctaAmbiguous"] = len(cta_elements) > 1
    has_buy_button = _has_buy_button(soup)
    indicators["hasBuyButton"] = has_buy_button

    # Signal 4 : identité de la fiche et meta tags
    meta_data = _get_meta_tags(soup)
    indicators["meta"] = meta_data

    # Signal 5 : données structurées du produit exact. Les Products associés
    # (recommandations, dont ASTRO BOT) sont ignorés sans PRODUCT_ID attendu.
    jsonld_data = _get_jsonld_data(soup, meta_data.get("productId"))
    indicators["jsonld"] = jsonld_data

    # Signal 6 : Recherche textuelle
    text_signals = _get_text_signals(html)
    indicators["textSignals"] = text_signals

    logger.debug(f"Signaux collectés: {json.dumps(indicators, default=str, indent=2)}")

    # ─── Analyser les signaux pour déterminer la disponibilité ───

    return _analyze_signals(indicators, html)


def _get_final_price_text(soup: BeautifulSoup) -> Optional[str]:
    """
    Extraire le texte du sélecteur data-qa="mfeCtaMain#offer0#finalPrice".

    Quand indisponible : "Non disponible à l'achat"
    Quand disponible  : devrait afficher le prix (ex: "349,99 €")
    """
    el = soup.find(attrs={"data-qa": "mfeCtaMain#offer0#finalPrice"})
    if el:
        text = el.get_text(strip=True)
        logger.debug(f"  finalPrice text: '{text}'")
        return text

    # Aucun balayage global : un libellé d'une offre associée ne doit pas
    # devenir le statut de la fiche produit principale.
    return None


def _has_unavailable_flipkey(soup: BeautifulSoup) -> bool:
    """
    Vérifier si un data-flip-key contient "UNAVAILABLE".

    Exemple observé :
    data-flip-key="cta-descriptor-783-UNAVAILABLE:OPEN_ERROR_DIALOG:PSD001-..."
    """
    for el in soup.find_all(attrs={"data-flip-key": True}):
        flip_key = el.get("data-flip-key", "")
        if "UNAVAILABLE" in flip_key and PRODUCT_ID in flip_key:
            logger.debug(f"  UNAVAILABLE flip-key trouvé: {flip_key[:80]}...")
            return True
    return False


def _has_buy_button(soup: BeautifulSoup) -> bool:
    """
    Vérifier la présence d'un bouton d'achat actif dans le CTA.

    Quand disponible : un <button> apparaît dans [data-qa="mfeCtaMain#cta"]
    Quand indisponible : le slot CTA est vide (pas de <button>)
    """
    cta_container = soup.find(attrs={"data-qa": "mfeCtaMain#cta"})
    if cta_container:
        buttons = cta_container.find_all("button")
        if buttons:
            for btn in buttons:
                btn_text = btn.get_text(strip=True)
                disabled = btn.get("disabled") is not None
                logger.debug(f"  Bouton CTA: '{btn_text}' (disabled={disabled})")
                if not disabled:
                    return True
        else:
            logger.debug("  Pas de <button> dans le CTA")

    # Aucun fallback global : un bouton de navigation ou d'un autre produit
    # ne doit jamais être interprété comme un CTA d'achat de cette console.
    return False


_PRICE_TOKEN = re.compile(
    r"(?<![\d.,])"
    r"(?P<integer>\d{1,3}(?:[ \u00a0\u202f.,]\d{3})*|\d+)"
    r"(?:[.,](?P<fraction>\d{1,2}))?"
    r"(?![\d.,])"
)


def _parse_price(value) -> Optional[float]:
    """Parse a single price, including French grouped and decimal formats."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        number = float(value)
        if not math.isfinite(number):
            return None
        rounded = round(number, 2)
        return rounded if math.isclose(number, rounded, abs_tol=1e-9) else None

    text = str(value).replace("\u00a0", " ").replace("\u202f", " ")
    matches = list(_PRICE_TOKEN.finditer(text))
    # Multiple amounts in a selector are ambiguous; fail closed.
    if len(matches) != 1:
        return None

    match = matches[0]
    integer = re.sub(r"[ .,]", "", match.group("integer"))
    fraction = match.group("fraction")
    normalized = integer + (f".{fraction}" if fraction else "")
    try:
        number = float(normalized)
    except ValueError:
        return None
    return number if math.isfinite(number) else None


def _price_conflict(first: float, second: float) -> bool:
    """Compare prices at cent precision to avoid float representation noise."""
    return round(first * 100) != round(second * 100)


def _iter_jsonld_products(value):
    """Yield Product nodes from a JSON-LD graph without choosing by order."""
    if isinstance(value, list):
        for item in value:
            yield from _iter_jsonld_products(item)
        return
    if not isinstance(value, dict):
        return

    item_type = value.get("@type", ())
    if isinstance(item_type, str):
        item_type = (item_type,)
    if any(name in ("Product", "IndividualProduct") for name in item_type):
        yield value

    # Product cards can be embedded in ItemList or @graph structures. Walk
    # these nodes and match their identifiers instead of taking the first one.
    for key in ("@graph", "mainEntity", "itemListElement", "item"):
        if key in value:
            yield from _iter_jsonld_products(value[key])


def _get_jsonld_data(soup: BeautifulSoup, page_product_id: Optional[str] = None) -> dict:
    """
    Extraire les données JSON-LD schema.org.

    ⚠️ Le JSON-LD peut indiquer InStock même quand la page dit
    "Non disponible à l'achat". Ne JAMAIS utiliser seul.
    """
    result = {
        "found": False,
        "availability": None,
        "price": None,
        "price_uncertain": False,
        "parse_error": False,
        "product_id": None,
        "sku": None,
        "product_name": None,
        "identity_verified": False,
        "identity_error": None,
    }

    if page_product_id and page_product_id.strip() != PRODUCT_ID:
        result["identity_error"] = "L'identifiant meta ne correspond pas au produit attendu"
        return result

    meta = _get_meta_tags(soup)
    if meta.get("skus"):
        page_skus = set(re.split(r"[,;\s]+", meta["skus"].strip()))
        if PRODUCT_SKU not in page_skus:
            result["identity_error"] = "Le SKU meta ne correspond pas au pack Fortnite attendu"
            return result
    product_nodes = []
    malformed_target_jsonld = False
    for script in soup.find_all("script", type="application/ld+json"):
        script_text = script.string or script.get_text()
        if not script_text.strip():
            continue
        try:
            data = json.loads(script_text)
        except (json.JSONDecodeError, TypeError):
            if script.get("id") == "pdp-product-jsonld":
                malformed_target_jsonld = True
            continue
        product_nodes.extend(_iter_jsonld_products(data))

    if malformed_target_jsonld:
        result["parse_error"] = True
        return result

    identified_nodes = [
        node for node in product_nodes
        if str(node.get("productID") or "").strip() == PRODUCT_ID
    ]

    if len(identified_nodes) > 1:
        result["identity_error"] = "Plusieurs données structurées portent l'identifiant attendu"
        return result

    if not identified_nodes:
        if product_nodes:
            result["identity_error"] = "Aucune donnée structurée ne correspond à l'identifiant attendu"
        elif page_product_id and page_product_id.strip() == PRODUCT_ID:
            # La meta confirme la page; sans JSON-LD, les sélecteurs DOM propres
            # à la fiche peuvent encore être utilisés.
            result["identity_verified"] = True
        else:
            result["identity_error"] = "Identité du produit absente ou non vérifiable"
        return result

    data = identified_nodes[0]
    product_name = str(data.get("name") or "")
    if product_name and not (
        re.search(r"FORTNITE", product_name, re.I)
        and re.search(r"FLOWERING\s+CHAOS", product_name, re.I)
    ):
        result["identity_error"] = "Le nom structuré ne correspond pas au pack Fortnite Flowering Chaos"
        return result
    product_sku = str(data.get("sku") or "").strip()
    if product_sku and product_sku != PRODUCT_SKU:
        result["identity_error"] = "Le SKU structuré contredit le pack Fortnite attendu"
        return result
    product_mpn = str(data.get("mpn") or "").strip()
    if product_mpn and product_mpn != PRODUCT_MPN:
        result["identity_error"] = "Le modèle structuré contredit le pack Fortnite attendu"
        return result
    result["found"] = True
    result["identity_verified"] = True
    result["product_id"] = PRODUCT_ID
    result["sku"] = product_sku or None
    result["mpn"] = product_mpn or None
    result["product_name"] = product_name or None

    offers = data.get("offers", {})
    if isinstance(offers, list):
        if len(offers) != 1:
            result["identity_error"] = "Plusieurs offres sont liées au même produit sans identifiant de sélection"
            result["identity_verified"] = False
            return result
        offers = offers[0]
    if not isinstance(offers, dict):
        result["identity_error"] = "Offre structurée du produit invalide"
        result["identity_verified"] = False
        return result

    result["availability"] = offers.get("availability")
    price_raw = offers.get("price")
    if price_raw is not None and str(price_raw).strip():
        result["price"] = _parse_price(price_raw)
        result["price_uncertain"] = result["price"] is None

    logger.debug(
        "JSON-LD produit vérifié: id=%s, availability=%s, price=%s",
        result["product_id"], result["availability"], result["price"],
    )

    return result


def _get_meta_tags(soup: BeautifulSoup) -> dict:
    """Extraire les meta tags pertinentes."""
    meta_names = ["productId", "skus", "conceptId", "productType"]
    result = {}
    for name in meta_names:
        tag = soup.find("meta", attrs={"name": name})
        if tag:
            result[name] = tag.get("content", "")
    return result


def _get_text_signals(html: str) -> dict:
    """Rechercher des indicateurs textuels dans le HTML brut."""
    html_lower = html.lower()

    unavailable_patterns = [
        "non disponible à l'achat",
        "non disponible à l&#x27;achat",  # HTML encoded
        "cet élément n'est pas disponible",
        "rupture de stock",
        "out of stock",
        "currently unavailable",
        "épuisé",
    ]

    available_patterns = [
        "ajouter au panier",
        "add to cart",
        "acheter maintenant",
    ]

    return {
        "unavailable": [p for p in unavailable_patterns if p in html_lower],
        "available": [p for p in available_patterns if p in html_lower],
    }


def _analyze_signals(indicators: dict, html: str = "") -> StockCheckResult:
    """
    Analyser tous les signaux pour déterminer la disponibilité.

    Logique de décision :
    - Si le texte finalPrice dit "Non disponible" → INDISPONIBLE (confiance haute)
    - Si UNAVAILABLE dans flip-key → INDISPONIBLE (confiance haute)
    - Si un bouton d'achat actif est présent ET pas de signal d'indisponibilité
      → DISPONIBLE (confiance haute)
    - Si JSON-LD dit InStock MAIS page dit "Non disponible"
      → INDISPONIBLE (faux positif JSON-LD, confiance haute)
    - Si JSON-LD dit InStock ET pas de signal d'indisponibilité
      → DISPONIBLE mais confiance MOYENNE (risque de faux positif)
    """
    final_text = str(indicators.get("finalPriceText") or "")
    has_unavail_flip = indicators.get("unavailableFlipKey", False)
    has_button = indicators.get("hasBuyButton", False)
    jsonld = indicators.get("jsonld", {})
    text_signals = indicators.get("textSignals", {})

    if indicators.get("finalPriceAmbiguous"):
        return StockCheckResult(
            error="Plusieurs prix DOM candidats — offre cible ambiguë",
            status_text="Prix DOM ambigu — aucune notification",
            source="price/dom-ambiguous",
            confidence="low",
            raw_indicators=indicators,
        )

    if indicators.get("ctaAmbiguous"):
        return StockCheckResult(
            error="Plusieurs conteneurs CTA candidats — offre cible ambiguë",
            status_text="CTA ambigu — aucune notification",
            source="product/cta-ambiguous",
            confidence="low",
            raw_indicators=indicators,
        )

    if jsonld.get("identity_error") or not jsonld.get("identity_verified"):
        return StockCheckResult(
            error=jsonld.get("identity_error") or "Identité du produit non vérifiée",
            status_text="Identité du produit incertaine — aucune notification",
            source="product/identity",
            confidence="low",
            raw_indicators=indicators,
        )

    if jsonld.get("parse_error"):
        return StockCheckResult(
            error="JSON-LD impossible à analyser",
            status_text="Source structurée incertaine — aucune notification",
            source="jsonld/error",
            confidence="low",
            raw_indicators=indicators,
        )

    # Comparer les deux sources lorsqu'elles sont présentes. Un désaccord ou
    # une valeur non interprétable devient une erreur explicite, jamais une
    # estimation favorable au déclenchement d'une alerte.
    visible_price = _parse_price(final_text) if final_text else None
    visible_has_number = bool(re.search(r"\d|€|\bEUR\b", final_text, re.IGNORECASE))
    if jsonld.get("price_uncertain"):
        return StockCheckResult(
            error="Prix JSON-LD impossible à interpréter",
            status_text="Prix incertain — aucune notification",
            source="price/jsonld",
            confidence="low",
            raw_indicators=indicators,
        )

    raw_jsonld_price = jsonld.get("price")
    jsonld_price = _parse_price(raw_jsonld_price) if raw_jsonld_price is not None else None
    if visible_has_number and visible_price is None:
        return StockCheckResult(
            error="Prix visible impossible à interpréter",
            status_text="Prix incertain — aucune notification",
            source="price/dom",
            confidence="low",
            raw_indicators=indicators,
        )
    if visible_price is not None and jsonld_price is not None and _price_conflict(
        visible_price, jsonld_price
    ):
        return StockCheckResult(
            error="Prix visibles et JSON-LD contradictoires",
            status_text="Sources de prix contradictoires — aucune notification",
            source="price/conflict",
            confidence="low",
            raw_indicators=indicators,
        )

    price = visible_price if visible_price is not None else jsonld_price

    # ─── Cas 1 : Texte finalPrice explicitement "Non disponible" ───
    normalized_final_text = final_text.lower().replace("’", "'")
    if normalized_final_text and UNAVAILABLE_TEXT in normalized_final_text:
        return StockCheckResult(
            available=False,
            price=price,
            status_text=f"Page affiche: \"{final_text}\"",
            source="dom/finalPrice",
            confidence="high",
            raw_indicators=indicators,
        )

    # ─── Cas 2 : UNAVAILABLE dans flip-key ───
    if has_unavail_flip:
        return StockCheckResult(
            available=False,
            price=price,
            status_text="UNAVAILABLE dans data-flip-key",
            source="dom/flipKey",
            confidence="high",
            raw_indicators=indicators,
        )

    # ─── Cas 3 : Texte d'indisponibilité trouvé ───
    # Les signaux textuels globaux couvrent aussi les fiches associées; ils
    # restent à titre diagnostique et ne déterminent jamais le stock du produit.
    unavail_texts = []

    # ─── Cas 4 : Bouton d'achat actif + pas d'indisponibilité ───
    if has_button and not unavail_texts:
        # Une disponibilité explicite dans les données produit prime sur le
        # simple état du bouton.
        jsonld_avail = str(jsonld.get("availability") or "").lower()
        if any(kw in jsonld_avail for kw in ("outofstock", "out_of_stock", "discontinued")):
            return StockCheckResult(
                available=False, price=price,
                status_text=f"Signal contradictoire — JSON-LD: {jsonld.get('availability')}",
                source="conflict", confidence="high", raw_indicators=indicators,
            )
        return StockCheckResult(
            available=True,
            price=price,
            status_text="Bouton d'achat actif, aucun signal de rupture",
            source="dom/button",
            confidence="high",
            raw_indicators=indicators,
        )

    # ─── Cas 5 : JSON-LD dit InStock (mais pas de bouton) ───
    jsonld_avail = str(jsonld.get("availability") or "")
    jsonld_avail_lower = jsonld_avail.lower()
    jsonld_in_stock = any(
        kw in jsonld_avail_lower
        for kw in ("instock", "in_stock", "preorder")
    )
    jsonld_out_of_stock = any(
        kw in jsonld_avail_lower
        for kw in ("outofstock", "out_of_stock", "discontinued")
    )

    if jsonld_out_of_stock:
        return StockCheckResult(
            available=False,
            price=price,
            status_text=f"JSON-LD: {jsonld_avail}",
            source="jsonld",
            confidence="medium",
            raw_indicators=indicators,
        )

    if jsonld_in_stock and not has_button:
        # ⚠️ JSON-LD InStock MAIS pas de bouton → probablement faux positif
        logger.warning(
            "⚠️ JSON-LD dit InStock mais aucun bouton d'achat trouvé. "
            "Possible faux positif — marqué comme INDISPONIBLE."
        )
        return StockCheckResult(
            available=False,
            price=price,
            status_text=(
                f"JSON-LD InStock ({jsonld_avail}) MAIS pas de bouton "
                "→ faux positif probable"
            ),
            source="jsonld/suspicious",
            confidence="medium",
            raw_indicators=indicators,
        )

    if jsonld_in_stock and has_button:
        return StockCheckResult(
            available=True,
            price=price,
            status_text=f"JSON-LD InStock + bouton d'achat présent",
            source="jsonld+dom",
            confidence="high",
            raw_indicators=indicators,
        )

    # ─── Cas 6 : Aucun signal clair ───
    # Sauvegarder le HTML pour analyse manuelle
    if DEBUG:
        debug_dir = LOG_DIR / "debug"
        debug_dir.mkdir(exist_ok=True)
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        # Le HTML n'est pas accessible ici — ce debug est géré
        # au niveau de check_stock() si nécessaire
        if DEBUG and html:
            debug_dir = LOG_DIR / "debug"
            debug_dir.mkdir(exist_ok=True)
            ts = datetime.now().strftime("%Y%m%d_%H%M%S")
            (debug_dir / f"unknown_{ts}.html").write_text(html, encoding="utf-8")

    return StockCheckResult(
        available=False,
        price=price,
        status_text="Aucun signal clair — présumé indisponible",
        source="fallback",
        confidence="low",
        raw_indicators=indicators,
    )


# ─── Logique principale ──────────────────────────────────────────────────────


def should_notify(result: StockCheckResult, state: dict) -> bool:
    """
    Déterminer s'il faut envoyer une notification.

    Règles :
    1. Produit doit être disponible
    2. Confiance doit être "high" (sinon trop de faux positifs)
    3. Prix doit être ≤ MAX_PRICE (si détecté)
    4. Pas de re-notification avant 30 minutes
    5. Toujours notifier si changement d'état indisponible → disponible
    """
    if result.error or not result.available:
        return False

    if result.confidence != "high":
        logger.info(
            f"⚠️ Disponibilité détectée mais confiance {result.confidence} "
            f"— notification supprimée pour éviter faux positif."
        )
        return False

    if result.price is not None and (
        not math.isfinite(result.price) or result.price > MAX_PRICE
    ):
        logger.info(
            f"💰 Prix trop élevé: {result.price:.2f} € > {MAX_PRICE:.2f} €"
        )
        return False

    # Sans prix courant, ni prix plafond ni correspondance avec le produit
    # demandé ne peuvent être vérifiés : ne pas alerter.
    if result.price is None or result.price <= 0:
        logger.info("Notification supprimée : prix actuel non détecté.")
        return False

    # A confirmed out-of-stock result closes the previous availability episode.
    # That explicit transition permits a new eligible alert even within 30 min.
    confirmed_outage_since_notification = (
        state.get("confirmed_outage_since_notification") is True
    )

    # Anti-spam : pas de re-notification pendant un épisode continu.
    last_notif = state.get("last_notification_time")
    if last_notif and not confirmed_outage_since_notification:
        try:
            last_dt = datetime.fromisoformat(last_notif)
            elapsed = (datetime.now(timezone.utc) - last_dt).total_seconds()
            if elapsed < 1800:
                logger.info(
                    f"🔇 Notification supprimée (dernière il y a {elapsed:.0f}s, "
                    f"minimum 1800s)"
                )
                return False
        except (ValueError, TypeError):
            pass

    return True


def _is_confirmed_out_of_stock(result: StockCheckResult) -> bool:
    """Only explicit, high-confidence DOM outage signals close an episode."""
    return (
        not result.error
        and not result.available
        and result.confidence == "high"
        and result.source in {"dom/finalPrice", "dom/flipKey"}
    )


def build_alert_message(result: StockCheckResult) -> str:
    """Construire le message d'alerte Telegram."""
    price_str = f"{result.price:.2f} €" if result.price else "Non détecté"
    price_ok = ""
    if result.price:
        if result.price <= TARGET_PRICE:
            price_ok = " ✅ Prix cible atteint !"
        elif result.price <= MAX_PRICE:
            price_ok = " ⚠️ Sous le maximum"
        else:
            price_ok = " ❌ Au-dessus du maximum !"

    return (
        f"🎮 <b>PS5 DISPONIBLE !</b>\n\n"
        f"📦 {PRODUCT_NAME}\n"
        f"💰 Prix : {price_str}{price_ok}\n"
        f"🎯 Confiance : {result.confidence}\n"
        f"📊 Source : {result.source}\n"
        f"📝 {result.status_text}\n\n"
        f"🔗 <a href='{PRODUCT_URL}'>Page produit PlayStation</a>\n"
        f"🛒 <a href='{DIRECT_URL}'>PlayStation Direct France</a>\n\n"
        f"⏰ {datetime.now().strftime('%d/%m/%Y %H:%M:%S')}\n\n"
        f"<i>⚠️ Vérifiez manuellement avant d'acheter.\n"
        f"Le watcher ne fait AUCUN achat automatique.</i>"
    )


def claim_pending_notification() -> bool:
    """Durably claim an outbox alert before the workflow attempts delivery.

    The workflow persists this claim to watcher-state before calling Telegram.
    One delayed retry is allowed after an ambiguous interruption; this bounds
    duplicates while giving a pre-send runner failure a chance to deliver.
    """
    state = load_state()
    pending = state.get("pending_notification")
    if not isinstance(pending, dict):
        return False

    attempts = int(pending.get("attempts", 0) or 0)
    now = datetime.now(timezone.utc)
    if attempts >= 2:
        pending["status"] = "exhausted"
        save_state(state)
        try:
            append_notification_event(
                str(pending.get("notification_id") or pending.get("created_at") or ""),
                event_type="notification_exhausted", attempts=attempts,
            )
        except (OSError, RuntimeError):
            logger.warning("Outbox Telegram épuisée; événement impossible à archiver.")
        return False

    if attempts == 1:
        try:
            last_attempt = datetime.fromisoformat(pending["last_attempt_at"])
        except (KeyError, TypeError, ValueError):
            last_attempt = now
        if (now - last_attempt).total_seconds() < 1800:
            pending["status"] = "waiting_retry"
            save_state(state)
            return False

    pending["attempts"] = attempts + 1
    pending["last_attempt_at"] = now.isoformat()
    pending["status"] = "ready_to_send"
    save_state(state)
    try:
        append_notification_event(
            str(pending.get("notification_id") or pending.get("created_at") or ""),
            event_type="notification_send_attempted", attempts=pending["attempts"],
        )
    except (OSError, RuntimeError):
        logger.warning("Tentative Telegram persistée dans l'outbox, événement non archivé.")
    return True


def send_pending_notification() -> bool:
    """Send only an outbox event whose attempt was already persisted."""
    state = load_state()
    pending = state.get("pending_notification")
    if not isinstance(pending, dict) or pending.get("status") != "ready_to_send":
        return False
    notification_count = _state_counter(state, "notification_count")
    event_count = _state_counter(state, "notification_event_count")

    sent = send_telegram(str(pending.get("message", "")))
    if sent:
        notification_id = str(
            pending.get("notification_id") or pending.get("created_at") or ""
        )
        state.setdefault(
            "notification_tracking_since", datetime.now(timezone.utc).isoformat()
        )
        state["last_status"] = "available"
        state["last_notification_time"] = datetime.now(timezone.utc).isoformat()
        state["notification_count"] = notification_count + 1
        state["notification_event_count"] = event_count + 1
        state.pop("confirmed_outage_since_notification", None)
        state.pop("pending_notification", None)
        # Acknowledge the confirmed Telegram delivery before writing its
        # reporting event. If that secondary history write fails, the outbox
        # is already cleared and must not send this message again.
        save_state(state)
        if notification_id:
            append_notification_event(notification_id)
        return True
    else:
        # The result can be ambiguous (for example, the HTTP response was lost).
        # Keep it for one delayed retry, not an immediate repeated alert.
        pending["status"] = "delivery_uncertain"
    save_state(state)
    if not sent:
        try:
            append_notification_event(
                str(pending.get("notification_id") or pending.get("created_at") or ""),
                event_type="notification_delivery_uncertain",
                attempts=pending.get("attempts"),
            )
        except (OSError, RuntimeError):
            logger.warning("Résultat Telegram incertain; impossible de l'ajouter à l'historique public.")
    return False


def run_once(
    dry_run: bool = False,
    defer_notification: bool = False,
) -> StockCheckResult:
    """Exécuter une seule vérification."""
    state = load_state()
    state.setdefault(
        "notification_tracking_since", datetime.now(timezone.utc).isoformat()
    )
    state["notification_count"] = _state_counter(state, "notification_count")
    state["notification_event_count"] = _state_counter(state, "notification_event_count")
    prepared_notification_id = None
    cancelled_notification_id = None
    notification_event_to_append = None

    logger.info("─" * 50)
    logger.info(f"🔍 Vérification — {PRODUCT_NAME}")

    check_started = perf_counter()
    result = check_stock()
    result.raw_indicators.setdefault("duration_ms", round((perf_counter() - check_started) * 1000))
    logger.info(f"📋 {result}")

    # Enregistrer dans l'historique
    append_history(result.to_dict())

    if result.error:
        state["consecutive_errors"] = state.get("consecutive_errors", 0) + 1
        logger.warning(
            f"⚠️ Erreur ({state['consecutive_errors']} consécutives): "
            f"{result.error}"
        )
    else:
        state["consecutive_errors"] = 0

    if result.available:
        previous_status = state.get("last_status")
        if dry_run:
            logger.info("🧪 DRY-RUN: Notification NON envoyée.")
            msg = build_alert_message(result)
            logger.info(f"   Message prévu:\n{msg}")
        else:
            # Un seul envoi réussi par épisode de disponibilité.
            notification_due = previous_status != "available" or not state.get("last_notification_time")
            if notification_due and not state.get("pending_notification"):
                if should_notify(result, state):
                    msg = build_alert_message(result)
                    if defer_notification:
                        # The workflow pushes this outbox record before a
                        # separate step is allowed to contact Telegram.
                        state["pending_notification"] = {
                            "status": "queued",
                            "attempts": 0,
                            "created_at": datetime.now(timezone.utc).isoformat(),
                            "notification_id": result.timestamp,
                            "message": msg,
                        }
                        prepared_notification_id = str(result.timestamp)
                    elif send_telegram(msg):
                        state["last_status"] = "available"
                        state["last_notification_time"] = datetime.now(timezone.utc).isoformat()
                        state["notification_count"] += 1
                        state["notification_event_count"] += 1
                        state.pop("confirmed_outage_since_notification", None)
                        notification_event_to_append = result.timestamp
                    else:
                        # Autorise une nouvelle tentative au prochain contrôle.
                        state["last_status"] = previous_status
                else:
                    # Ne marque pas l'épisode comme notifié tant que le prix,
                    # la confiance ou le délai anti-spam bloque l'alerte.
                    # Le prochain contrôle pourra ainsi réévaluer l'éligibilité.
                    state["last_status"] = previous_status
            else:
                state["last_status"] = "available"
    elif result.error:
        # Une erreur de contrôle n'est pas un signal de rupture. Garder le
        # dernier statut confirmé évite de rouvrir un épisode et de renvoyer
        # une alerte après une interruption réseau temporaire.
        state["last_status"] = state.get("last_status", "unknown")
    elif _is_confirmed_out_of_stock(result):
        state["last_status"] = "unavailable"
        state["confirmed_outage_since_notification"] = True
        pending = state.pop("pending_notification", None)
        if (isinstance(pending, dict) and pending.get("status") == "queued"
                and pending.get("attempts") == 0):
            cancelled_notification_id = str(pending.get("notification_id") or pending.get("created_at") or "")
    else:
        # Fallbacks and structured-data-only signals are not confirmed stockouts.
        # Preserve the existing episode and outbox until the page confirms a change.
        state.setdefault("last_status", "unknown")

    save_state(state)
    if prepared_notification_id:
        append_notification_event(prepared_notification_id, event_type="notification_prepared")
    if cancelled_notification_id:
        append_notification_event(cancelled_notification_id, event_type="notification_cancelled")
    if notification_event_to_append:
        append_notification_event(notification_event_to_append)
    logger.info("─" * 50)
    return result


def run_continuous() -> None:
    """Surveillance en continu."""
    logger.info("🚀 PS5StockWatcher démarré en mode continu")
    logger.info(f"   📦 {PRODUCT_NAME}")
    logger.info(f"   🔖 SKU: {PRODUCT_SKU}")
    logger.info(f"   💰 Prix max: {MAX_PRICE:.2f} € | Cible: {TARGET_PRICE:.2f} €")
    logger.info(f"   ⏱  Intervalle: {CHECK_INTERVAL}s ({CHECK_INTERVAL//60} min)")
    logger.info(f"   📱 Telegram: {'✅ Configuré' if TELEGRAM_BOT_TOKEN else '❌ Non configuré'}")
    logger.info("")

    check_count = 0

    try:
        while True:
            check_count += 1

            try:
                run_once()
            except Exception as e:
                logger.error(f"❌ Erreur inattendue: {e}", exc_info=DEBUG)

                # Back-off après 10 erreurs consécutives
                state = load_state()
                consecutive = state.get("consecutive_errors", 0)
                if consecutive >= 10:
                    wait = min(CHECK_INTERVAL * 4, 3600)
                    logger.warning(
                        f"⚠️ {consecutive} erreurs consécutives. "
                        f"Attente prolongée: {wait}s"
                    )
                    time.sleep(wait)
                    continue

            logger.info(
                f"⏳ Prochaine vérification dans {CHECK_INTERVAL}s "
                f"(#{check_count + 1})..."
            )
            time.sleep(CHECK_INTERVAL)

    except KeyboardInterrupt:
        logger.info(f"\n🛑 Arrêt. Total: {check_count} vérifications.")
        sys.exit(0)


# ─── Point d'entrée ──────────────────────────────────────────────────────────


def main():
    parser = argparse.ArgumentParser(
        description="PS5StockWatcher — Surveille la disponibilité PS5",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Exemples:
  python ps5_watcher.py              # Surveillance continue
  python ps5_watcher.py --once       # Vérification unique
  python ps5_watcher.py --test       # Test Telegram
  python ps5_watcher.py --dry-run    # Vérifier sans notifier
  python ps5_watcher.py --debug      # Mode verbose
        """,
    )
    parser.add_argument("--once", action="store_true",
                        help="Vérifier une seule fois")
    parser.add_argument(
        "--daily-report",
        action="store_true",
        help="Envoyer le rapport des vérifications des dernières bornes locales 18 h",
    )
    parser.add_argument(
        "--telegram-test",
        action="store_true",
        help="Envoyer un unique message Telegram de test, sans vérifier ni modifier l'état du stock",
    )
    parser.add_argument("--test", action="store_true",
                        help="Tester la connexion Telegram")
    parser.add_argument("--get-chat-id", action="store_true",
                        help="Lire les Chat IDs des messages reçus par le bot")
    parser.add_argument("--dry-run", action="store_true",
                        help="Vérifier sans notifier")
    parser.add_argument(
        "--defer-notification",
        action="store_true",
        help="Mettre l'alerte dans l'outbox sans contacter Telegram",
    )
    parser.add_argument(
        "--claim-notification",
        action="store_true",
        help="Persister la tentative de livraison avant l'envoi Telegram",
    )
    parser.add_argument(
        "--send-pending-notification",
        action="store_true",
        help="Envoyer une alerte préalablement réclamée et persistée",
    )
    parser.add_argument("--debug", action="store_true",
                        help="Mode debug")

    args = parser.parse_args()

    if args.telegram_test and any(
        (
            args.once,
            args.daily_report,
            args.test,
            args.get_chat_id,
            args.dry_run,
            args.defer_notification,
            args.claim_notification,
            args.send_pending_notification,
        )
    ):
        parser.error("--telegram-test ne peut pas être combiné avec un autre mode.")

    # Les consoles Windows en page de codes ancienne ne savent pas toujours
    # afficher les symboles Unicode du journal et de la bannière.
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    if args.debug:
        logging.getLogger().setLevel(logging.DEBUG)
        logger.setLevel(logging.DEBUG)

    print("""
╔══════════════════════════════════════════════╗
║          🎮 PS5StockWatcher v1.0 🎮          ║
║   Surveillance PS5 Fortnite Flowering Chaos  ║
╚══════════════════════════════════════════════╝
    """)

    if args.telegram_test:
        if not send_telegram_test():
            raise SystemExit("Échec du test Telegram; aucun envoi supplémentaire tenté.")
        logger.info("Telegram a confirmé l'acceptation du message de test.")
    elif args.daily_report:
        send_daily_report()
    elif args.test:
        test_telegram()
    elif args.get_chat_id:
        get_telegram_chat_id()
    elif args.claim_notification:
        claim_pending_notification()
    elif args.send_pending_notification:
        send_pending_notification()
    elif args.once or args.dry_run:
        run_once(
            dry_run=args.dry_run,
            defer_notification=args.defer_notification,
        )
    else:
        run_continuous()


if __name__ == "__main__":
    main()
