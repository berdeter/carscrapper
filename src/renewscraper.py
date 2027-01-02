"""Renew Belgique (occasions certifiées du réseau Renault).

Chaque page de résultats embarque ses annonces complètes et sa pagination en JSON (`window.APP_STATE`) :
rien à deviner dans le HTML, et aucune fiche à ouvrir.
"""
import json
import re
import time
from typing import Any, Dict, List, Optional

import requests

from cardata import CarListing, CarScraperBase
from carhelper import CarHelper

BASE = "https://fr-be.renew.auto"
DETAIL_URL = f"{BASE}/achat-vehicules-occasions/details.html?productId="
_SEARCH = (f"{BASE}/achat-vehicules-occasions.html?battery.leasingMode.raw=B&bodyType.groupLabel.raw={{}}"
           "&energy.groupLabel.raw=electrique"
           "&location=50.63507569999999%2C5.5628874%2C50%2C4000%2CLi%C3%A8ge%2C4000%20Li%C3%A8ge")
SEARCHES = [_SEARCH.format(body) for body in ("citadine", "berline", "SUV")]


def read_results(html: str) -> Optional[Dict[str, Any]]:
    """Bloc de résultats ({currentPage, totalPages, data: [...]}) de la page, ou None s'il est illisible."""
    m = re.search(r"window\.APP_STATE\s*=\s*JSON\.parse\(", html)
    if not m:
        return None
    try:
        literal, _ = json.JSONDecoder().raw_decode(html, m.end())
        pending = [json.loads(literal)]
    except (json.JSONDecodeError, TypeError):
        return None
    # Le chemin jusqu'au bloc contient des identifiants de gabarit qui changent : on le cherche.
    while pending:
        node = pending.pop()
        if isinstance(node, dict):
            if "totalPages" in node and "currentPage" in node and isinstance(node.get("data"), list):
                return node
            pending.extend(node.values())
        elif isinstance(node, list):
            pending.extend(node)
    return None


def _label(record: Dict[str, Any], key: str) -> str:
    return str((record.get(key) or {}).get("label") or "").strip()


def _between(value: Any, low: float, high: float) -> Optional[float]:
    return value if isinstance(value, (int, float)) and low <= value <= high else None


def to_listing(record: Dict[str, Any]) -> Optional[CarListing]:
    """Annonce d'après son enregistrement JSON. None : inexploitable, ou batterie en location."""
    battery = record.get("battery") or {}
    brand, model, version = _label(record, "brand"), _label(record, "model"), _label(record, "version")
    # « L » = batterie louée : le prix affiché n'est pas comparable à celui d'une voiture complète.
    if not record.get("productId") or not brand or battery.get("leasingMode") == "L":
        return None
    # La version annonce souvent la capacité commerciale (« 52 kWh ») ; `battery.type` peut être la brute.
    kwh = re.search(r"(\d{2}(?:[.,]\d{1,2})?)\s*kwh", version, re.IGNORECASE)
    capacity = float(kwh.group(1).replace(",", ".")) if kwh else battery.get("type")
    registered = str(record.get("firstRegistrationDate") or "")[:4]
    wltp = _between(battery.get("autonomy"), 100, 700)
    soh = _between(battery.get("soh"), 50, 100)
    prices = record.get("prices") or [{}]
    address = (record.get("vehicleExhibitionSite") or {}).get("address") or {}
    return CarListing(
        source="renew",
        url=DETAIL_URL + record["productId"],
        title=" ".join(filter(None, (brand, model, version))),
        brand=brand,
        model=model or None,
        price=prices[0].get("customerDisplayPrice"),
        mileage_km=_between(record.get("mileage"), 0, 500_000),
        year=int(registered) if registered.isdigit() else None,
        power_hp=(record.get("engine") or {}).get("powerOutputHp"),
        battery_kwh=_between(capacity, 10, 160),
        range_wltp_km=int(wltp) if wltp else None,
        soh_percent=int(soh) if soh else None,
        warranty_months=(record.get("warrantyInfo") or {}).get("duration"),
        dealer_city=address.get("locality"),
        has_service_history=True,  # engagement du réseau Renew (150 points de contrôle et historique)
    )


class RenewScraper(CarScraperBase):
    TIMEOUT = 20   # secondes
    DELAY = 1.0    # pause entre deux pages, par politesse

    def __init__(self, helper: CarHelper):
        self.helper = helper

    def _get(self, url: str) -> Optional[str]:
        """HTML de la page, ou None. Les refus temporaires (429, 503) et erreurs réseau sont retentés."""
        for attempt in range(3):
            time.sleep(self.DELAY)
            try:
                response = requests.get(url, headers=self.helper.headers, timeout=self.TIMEOUT)
            except requests.RequestException as e:
                print(f"[Renew] Erreur réseau : {e}")
            else:
                if response.status_code == 200:
                    return response.text
                print(f"[Renew] HTTP {response.status_code} : {url}")
                if response.status_code not in (429, 503):
                    return None
            time.sleep(5 * (attempt + 1))
        return None

    def scrape_base_data(self, max_pages: int = 10) -> List[CarListing]:
        return self._merge_searches(SEARCHES, lambda url: self._scrape_search(url, max_pages))

    def _scrape_search(self, search_url: str, max_pages: int) -> List[CarListing]:
        listings: Dict[str, CarListing] = {}
        finished = False  # vrai seulement après la dernière page annoncée par le site
        for page in range(1, max_pages + 1):
            html = self._get(f"{search_url}&page={page}" if page > 1 else search_url)
            results = read_results(html) if html else None
            # `currentPage` part de 0 : un autre numéro signifie que le site a ignoré la pagination.
            if results is None or results["currentPage"] != page - 1:
                print(f"[Renew] Page {page} illisible, arrêt.")
                break
            cars = [car for car in map(to_listing, results["data"]) if car]
            listings.update({car.url: car for car in cars})
            print(f"[Renew] Page {page}/{results['totalPages']} : {len(cars)} annonces retenues "
                  f"sur {len(results['data'])}.")
            if page >= results["totalPages"]:
                finished = True
                break
        # Sinon (erreur, page illisible, limite de pages) --mark-missing désactiverait des annonces à tort.
        if not finished:
            self.complete = False
        return list(listings.values())

    def scrape_details(self, listing: CarListing) -> CarListing:
        return listing  # tout est déjà dans la liste
