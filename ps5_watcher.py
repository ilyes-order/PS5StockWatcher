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
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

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
    history.append(entry)

    if len(history) > 1000:
        history = history[-1000:]

    _write_json_atomic(HISTORY_FILE, history)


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
    if final_text and UNAVAILABLE_TEXT in final_text.lower():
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

    # Anti-spam : pas de re-notification avant 30 min
    last_notif = state.get("last_notification_time")
    if last_notif:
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
    return True


def send_pending_notification() -> bool:
    """Send only an outbox event whose attempt was already persisted."""
    state = load_state()
    pending = state.get("pending_notification")
    if not isinstance(pending, dict) or pending.get("status") != "ready_to_send":
        return False

    sent = send_telegram(str(pending.get("message", "")))
    if sent:
        state["last_status"] = "available"
        state["last_notification_time"] = datetime.now(timezone.utc).isoformat()
        state["notification_count"] = state.get("notification_count", 0) + 1
        state.pop("pending_notification", None)
    else:
        # The result can be ambiguous (for example, the HTTP response was lost).
        # Keep it for one delayed retry, not an immediate repeated alert.
        pending["status"] = "delivery_uncertain"
    save_state(state)
    return sent


def run_once(
    dry_run: bool = False,
    defer_notification: bool = False,
) -> StockCheckResult:
    """Exécuter une seule vérification."""
    state = load_state()

    logger.info("─" * 50)
    logger.info(f"🔍 Vérification — {PRODUCT_NAME}")

    result = check_stock()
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
                            "message": msg,
                        }
                    elif send_telegram(msg):
                        state["last_status"] = "available"
                        state["last_notification_time"] = datetime.now(timezone.utc).isoformat()
                        state["notification_count"] = state.get("notification_count", 0) + 1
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
    else:
        state["last_status"] = "unavailable"
        # A clear out-of-stock result ends the pending availability episode.
        # Uncertain/parser/network results do not reach this branch.
        if result.confidence in ("high", "medium"):
            state.pop("pending_notification", None)

    save_state(state)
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

    if args.test:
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
