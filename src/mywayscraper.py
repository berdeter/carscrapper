"""MyWay (occasions certifiées D'Ieteren) : API GraphQL paginée par curseur.

Les champs arrivent structurés : aucune page à lire, aucune fiche à ouvrir. Seuls des faits annoncés sont
repris ; les déductions (batterie, WLTP) reviennent à spec_hints.py, à l'étape resolve.
"""
import re
import time
from typing import Any, Dict, List, Optional

import requests

from cardata import CarListing, CarScraperBase
from carhelper import CarHelper

BASE_URL = "https://www.myway.be"
GRAPHQL_URL = f"{BASE_URL}/graphql"
PAGE_SIZE = 50

QUERY = """
query Vehicles($first: Int, $after: String, $orderBy: [String], $fuels: String, $sold: Boolean,
               $reserved: Boolean, $settings: VehicleSearchSettings) {
  vehiclesV3(first: $first, after: $after, orderBy: $orderBy, fuels: $fuels, sold: $sold,
             reserved: $reserved, settings: $settings) {
    totalCount
    pageInfo { hasNextPage endCursor }
    edges { node {
      url make model version firstRegistrationYear mileage price wltpKmRange batteryCapacity kw hp warranty
      dealer { city }
    } }
  }
}
"""

VARIABLES = {
    "first": PAGE_SIZE,
    "orderBy": ["-publicationDate"],
    "fuels": "electric",
    "sold": False,
    "reserved": False,
    "settings": {"vehicleDetailPageTypeName": "vehicleDetail",
                 "initialFilters": [{"type": "not_labels", "value": "only_lease"}]},
}


def _int(value: Any) -> Optional[int]:
    return None if value is None else int(value)


def _stated(pattern: str, text: str) -> Optional[float]:
    m = re.search(pattern, text, re.IGNORECASE)
    return float(m.group(1).replace(",", ".")) if m else None


def to_listing(node: Dict[str, Any]) -> CarListing:
    """Annonce d'après un nœud de l'API. Batterie et WLTP absents : repris du libellé de version."""
    brand = (node.get("make") or "").strip().title() or None  # casse et accents : voir le référentiel
    model = (node.get("model") or "").strip() or None
    version = (node.get("version") or "").strip()

    battery = node.get("batteryCapacity")
    if battery is None:
        stated = _stated(r"(\d+(?:[.,]\d+)?)\s*(?:kwh|khw|kw/h)\b", version)
        battery = stated if stated is not None and 15 <= stated <= 130 else None
    wltp = node.get("wltpKmRange")
    if wltp is None:
        wltp = _stated(r"\b(\d{3})\s*km\s*wltp\b", version)
    power = node.get("hp")
    if power is None and node.get("kw") is not None:
        power = round(float(node["kw"]) * 1.35962)

    url = (node.get("url") or "").strip()
    price, warranty_years = node.get("price"), node.get("warranty")
    return CarListing(
        source="myway.be",
        url=BASE_URL + url if url.startswith("/") else url or None,
        title=" | ".join(filter(None, (brand, model, version))) or "Véhicule MyWay",
        brand=brand,
        model=model,
        price=None if price is None else float(price),
        mileage_km=_int(node.get("mileage")),
        year=_int(node.get("firstRegistrationYear")),
        battery_kwh=None if battery is None else float(battery),
        range_wltp_km=_int(wltp),
        power_hp=_int(power),
        warranty_months=None if warranty_years is None else int(warranty_years) * 12,
        dealer_city=((node.get("dealer") or {}).get("city") or "").strip() or None,
        has_service_history=True,  # réseau certifié MyWay / D'Ieteren
    )


class MyWayScraper(CarScraperBase):
    TIMEOUT = 20   # secondes
    DELAY = 0.4    # pause entre deux pages, par politesse

    def __init__(self, helper: CarHelper):
        self.helper = helper

    def _post(self, after: Optional[str]) -> Dict[str, Any]:
        """Une page de résultats. Les refus temporaires et erreurs réseau sont retentés."""
        variables = {**VARIABLES, "after": after} if after else VARIABLES
        headers = {**self.helper.headers, "accept-language": "fr", "origin": BASE_URL,
                   "referer": f"{BASE_URL}/fr/offre-voitures-occasion/"}
        for attempt in range(4):
            try:
                response = requests.post(GRAPHQL_URL, json={"query": QUERY, "variables": variables},
                                         headers=headers, timeout=self.TIMEOUT)
                if response.status_code not in (429, 500, 502, 503, 504):
                    break
                error: Exception = requests.HTTPError(f"HTTP {response.status_code}")
            except requests.RequestException as e:
                error = e
            if attempt == 3:
                raise error
            time.sleep(2 ** attempt)
        response.raise_for_status()
        payload = response.json()
        if "errors" in payload:
            raise RuntimeError(f"Erreur GraphQL : {payload['errors']}")
        return payload["data"]["vehiclesV3"]

    def scrape_base_data(self, max_pages: int = 200) -> List[CarListing]:
        listings: List[CarListing] = []
        after: Optional[str] = None
        finished = False  # vrai seulement quand l'API annonce qu'il n'y a plus de page
        for page in range(1, max_pages + 1):
            try:
                results = self._post(after)
                listings += [to_listing(edge["node"]) for edge in results["edges"]]
                info = results["pageInfo"]
            except (requests.RequestException, RuntimeError, ValueError, KeyError, TypeError) as e:
                print(f"[MyWay] Erreur page {page} : {e}")
                break
            if page == 1:
                print(f"[MyWay] {results.get('totalCount', 0)} annonces disponibles sur l'API.")
            if not info["hasNextPage"]:
                finished = True
                break
            after = info.get("endCursor")
            if not after:
                break
            time.sleep(self.DELAY)
        # Sinon (erreur, curseur absent, limite de pages) --mark-missing désactiverait des annonces à tort.
        if not (finished and listings):
            self.complete = False
        print(f"[MyWay] Total : {len(listings)} véhicules extraits.")
        return listings

    def scrape_details(self, listing: CarListing) -> CarListing:
        return listing  # tout est déjà dans la liste
