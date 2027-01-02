"""Cardoen : pages rendues côté serveur, avec des données structurées (JSON-LD) sur la liste et sur la fiche.

Liste : `srp-item-list-jsonld` (URL, nom, prix), complété par le texte de la carte (km, année, WLTP) ;
la pagination suit la présence de `<link rel="next">`. Fiche : `vdp-car-jsonld` + bloc « batterie » et garantie.
"""
import json
import random
import re
import time
from typing import Any, Dict, List, Optional, Tuple

import requests
from bs4 import BeautifulSoup

from carhelper import CarHelper
from cardata import CarListing, CarScraperBase, DetailsFetchError, DetailsGoneError

BASE = "https://www.cardoen.be"
SEARCHES = [f"{BASE}/fr/achat/occasions/{body}/electrique/" for body in ("citadine", "berline-compacte", "suv")]


def _json_ld(soup: BeautifulSoup, element_id: str) -> Dict[str, Any]:
    script = soup.find("script", id=element_id)
    try:
        return json.loads(script.string) if script else {}
    except (TypeError, json.JSONDecodeError):
        return {}


def _int(pattern: str, text: str) -> Optional[int]:
    """Premier groupe de `pattern`, séparateurs de milliers retirés."""
    m = re.search(pattern, text, re.IGNORECASE)
    return int(re.sub(r"\D", "", m.group(1))) if m else None


def info_from_url(url: str) -> Tuple[Optional[str], Optional[str], Optional[float], Optional[int]]:
    """(marque, modèle, kWh, ch) lus dans « /auto/<marque>/<modèle>/<version>/<id> »."""
    m = re.search(r"/auto/([^/]+)/([^/]+)/([^/?]+)", url or "")
    if not m:
        return None, None, None, None
    brand, model, version = m.group(1).capitalize(), m.group(2).replace("-", " ").title(), m.group(3)
    batt = re.search(r"(\d+(?:-\d+)?)-kwh", version, re.IGNORECASE)
    # Puissance : unité explicite (« 118ch ») sinon nombre final (« ...-95-at »), jamais un nom (500).
    hp = (re.search(r"(?<![a-z0-9])(\d{2,3})-?(?:ch|pk|cv|hp)(?![a-z])", version, re.IGNORECASE)
          or re.search(r"-(\d{2,3})(?:-(?:at|mt|bva|bvm))?$", version, re.IGNORECASE))
    power = int(hp.group(1)) if hp and 50 <= int(hp.group(1)) and hp.group(0) != "-500" else None
    return brand, model, float(batt.group(1).replace("-", ".")) if batt else None, power


class CardoenScraper(CarScraperBase):
    TIMEOUT = 15  # secondes

    def __init__(self, helper: CarHelper):
        self.helper = helper

    def _get(self, url: str) -> requests.Response:
        return requests.get(url, headers=self.helper.headers, timeout=self.TIMEOUT)

    def scrape_base_data(self, max_pages: int = 200) -> List[CarListing]:
        return self._merge_searches(SEARCHES, lambda url: self._scrape_search(url, max_pages))

    def _scrape_search(self, base_url: str, max_pages: int) -> List[CarListing]:
        listings: Dict[str, CarListing] = {}
        finished = False  # vrai seulement après une page sans « suivante »
        for page in range(1, max_pages + 1):
            url = f"{base_url}?page={page}" if page > 1 else base_url
            try:
                response = self._get(url)
            except requests.RequestException as e:
                print(f"[Cardoen] Erreur réseau page {page} : {e}")
                break
            if response.status_code != 200:
                print(f"[Cardoen] HTTP {response.status_code} : {url}")
                break
            found, has_next = self.parse_search_page(response.text)
            if not found:
                print(f"[Cardoen] Aucune annonce lisible page {page} : {url}")
                break
            listings.update({car.url: car for car in found})
            print(f"[Cardoen] Page {page} traitée ({len(found)} véhicules).")
            if not has_next:
                finished = True
                break
            time.sleep(random.uniform(0.8, 1.6))  # politesse envers le serveur
        # Sinon (erreur, page illisible, limite de pages) --mark-missing désactiverait des annonces à tort.
        if not finished:
            self.complete = False
        print(f"[Cardoen] Total : {len(listings)} véhicules extraits.")
        return list(listings.values())

    def parse_search_page(self, html: str) -> Tuple[List[CarListing], bool]:
        """(annonces de la page, une page suivante existe ?). Fonction pure."""
        soup = BeautifulSoup(html, "html.parser")
        cards = {}
        for link in soup.find_all("a", href=re.compile(r"/auto/")):
            card = link.find_parent("li")
            if card:
                cards[BASE + link["href"] if link["href"].startswith("/") else link["href"]] = card

        found = []
        for element in _json_ld(soup, "srp-item-list-jsonld").get("itemListElement", []):
            item = element.get("item") or {}
            url = item.get("url")
            if not url:
                continue
            text = cards[url].get_text(" | ", strip=True) if url in cards else ""
            brand, model, battery, power = info_from_url(url)
            found.append(CarListing(
                source="cardoen", url=url, title=item.get("name") or f"{brand} {model}", brand=brand, model=model,
                price=(item.get("offers") or {}).get("price"),
                mileage_km=_int(r"\|\s*(\d[\d\s]*)\s*km\s*(?:\||$)", text),
                year=_int(r"\b(20\d\d)\s*•", text),
                range_wltp_km=_int(r"(\d+)\s*km\s*WLTP", text),
                battery_kwh=battery, power_hp=power))
        return found, soup.find("link", rel="next") is not None

    def scrape_details(self, listing: CarListing) -> CarListing:
        # Pas de try/except global : une erreur remonte au pipeline, qui retentera la fiche plus tard.
        response = self._get(listing.url)
        if response.status_code in (404, 410):
            raise DetailsGoneError(f"HTTP {response.status_code}")
        if response.status_code != 200:
            raise DetailsFetchError(f"HTTP {response.status_code}")
        return self.apply_detail_page(listing, response.text)

    def apply_detail_page(self, car: CarListing, html: str) -> CarListing:
        """Complète les champs manquants d'après la fiche. Fonction pure (hors `car`)."""
        soup = BeautifulSoup(html, "html.parser")
        data = _json_ld(soup, "vdp-car-jsonld")
        if not data:
            raise DetailsFetchError("fiche sans données structurées")
        text = " ".join(soup.get_text(" ", strip=True).split())
        battery = re.search(r"Capacité de la batterie\s*:?\s*(\d+(?:[.,]\d+)?)\s*kWh", text)
        # `enginePower` du JSON-LD n'est pas utilisé : tantôt des kW, tantôt des chevaux.
        values = {
            "price": (data.get("offers") or {}).get("price"),
            "mileage_km": (data.get("mileageFromOdometer") or {}).get("value"),
            "year": _int(r"^(\d{4})", data.get("dateVehicleFirstRegistered") or ""),
            "battery_kwh": float(battery.group(1).replace(",", ".")) if battery else None,
            "range_wltp_km": _int(r"Autonomie WLTP\s*(\d+)\s*km", text),
            "soh_percent": _int(r"\(SOH\)\s*(\d+)\s*%", text),
            "warranty_months": _int(r"Garantie commerciale\s*(\d+)\s*mois", text),
        }
        for name, value in values.items():
            if getattr(car, name) is None and value is not None:
                setattr(car, name, value)
        return car
