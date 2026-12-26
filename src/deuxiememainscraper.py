"""Scraper 2ememain.be (Marktplaats Belgique) : annonces de voitures électriques.

Source grand public (particuliers et professionnels). Les données sont souvent moins
complètes que sur les sites pros : le scraper n'extrait que les faits exposés, sans
déduction (batterie/variante -> SpecHints + resolve).

Collecte via l'API JSON publique du site (lrp/api/search), paginée par offset.
Filtre par défaut : électrique, rayon 50 km autour de Liège (4000) pour limiter le volume.
"""
from __future__ import annotations

import json
import re
import time
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urljoin

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from cardata import CarListing, CarScraperBase, DetailsFetchError, DetailsGoneError
from carhelper import CarHelper


class DeuxiemeMainScraper(CarScraperBase):
    SOURCE_NAME = "2ememain"
    BASE_URL = "https://www.2ememain.be"
    SEARCH_API = BASE_URL + "/lrp/api/search"
    L1_CATEGORY_CARS = 91
    ATTR_ELECTRIC = 11756  # carburant = électrique

    def __init__(
        self,
        helper: CarHelper,
        postcode: int = 4000,
        distance_meters: int = 50000,
        page_size: int = 30,
        delay_sec: float = 0.8,
        detail_delay_sec: float = 1.0,
        timeout_sec: int = 20,
        min_price: int = 5000,
        min_year: int = 2015,
    ) -> None:
        self.helper = helper
        self.postcode = postcode
        self.distance_meters = distance_meters
        self.page_size = page_size
        self.delay_sec = delay_sec
        self.detail_delay_sec = detail_delay_sec
        self.timeout_sec = timeout_sec
        self.min_price = min_price
        self.min_year = min_year
        self._last_request = 0.0
        self.session = self._build_session()

    def _build_session(self) -> requests.Session:
        session = requests.Session()
        retry = Retry(
            total=4,
            backoff_factor=1.0,
            status_forcelist=(403, 429, 500, 502, 503, 504),
            allowed_methods=("GET",),
            raise_on_status=False,
        )
        adapter = HTTPAdapter(max_retries=retry)
        session.mount("https://", adapter)
        session.mount("http://", adapter)
        session.headers.update(self.helper.headers)
        session.headers.update({"Accept": "application/json, text/plain, */*"})
        return session

    def _get(self, url: str, delay: Optional[float] = None, **kwargs: Any) -> requests.Response:
        """Toutes les requêtes passent par ici : délai minimal garanti entre deux GET (liste comme fiches),
        pour ne pas déclencher le rate limiting de 2ememain (HTTP 403) lors d'un full.bat."""
        interval = self.delay_sec if delay is None else delay
        if interval > 0 and self._last_request:
            wait = interval - (time.monotonic() - self._last_request)
            if wait > 0:
                time.sleep(wait)
        self._last_request = time.monotonic()
        return self.session.get(url, timeout=self.timeout_sec, **kwargs)

    # ------------------------------------------------------------------
    # Liste
    # ------------------------------------------------------------------
    def scrape_base_data(self, max_pages: int = 200) -> List[CarListing]:
        self.complete = True
        listings: List[CarListing] = []
        seen_urls: set[str] = set()
        offset = 0
        total: Optional[int] = None

        for page_idx in range(max_pages):
            params = {
                "attributesById[]": [str(self.ATTR_ELECTRIC)],
                "l1CategoryId": str(self.L1_CATEGORY_CARS),
                "postcode": str(self.postcode),
                "distanceMeters": str(self.distance_meters),
                "limit": str(self.page_size),
                "offset": str(offset),
            }
            try:
                resp = self._get(self.SEARCH_API, params=params)
            except requests.RequestException as e:
                print(f"[2ememain] Erreur réseau page offset {offset} : {e} ({len(listings)} annonces conservées)")
                self.complete = False
                break
            if resp.status_code != 200:
                print(f"[2ememain] HTTP {resp.status_code} offset {offset} ({len(listings)} annonces conservées)")
                self.complete = False
                break
            try:
                payload = resp.json()
            except ValueError as e:
                print(f"[2ememain] JSON invalide offset {offset} : {e}")
                self.complete = False
                break

            items = payload.get("listings") or []
            if total is None:
                total = payload.get("totalResultCount")
                print(f"[2ememain] {total} annonces électriques dans {self.distance_meters // 1000} km de {self.postcode}.")

            if not items:
                break

            for item in items:
                listing = self._item_to_listing(item)
                if listing is None or not listing.url:
                    continue
                if not self._keep_listing(listing, item):
                    continue
                if listing.url in seen_urls:
                    continue
                seen_urls.add(listing.url)
                listings.append(listing)

            offset += len(items)
            if total is not None and offset >= int(total):
                break
            if len(items) < self.page_size:
                break
        else:
            # max_pages atteint alors qu'il reste peut-être des résultats
            if total is None or offset < int(total):
                self.complete = False

        print(f"[2ememain] Total : {len(listings)} véhicules extraits.")
        return listings

    def _keep_listing(self, listing: CarListing, item: Dict[str, Any]) -> bool:
        # Filtre client doux (l'API n'a pas renvoyé de résultats fiables avec les filtres année/prix testés).
        attrs = self._attrs_map(item.get("attributes") or [])
        fuel = (attrs.get("fuel") or "").lower()
        if fuel and "lectri" not in fuel:
            return False  # annonce mal classée (ex. thermique étiquetée électrique)
        if listing.price is not None and listing.price < self.min_price:
            return False
        if listing.year is not None and listing.year < self.min_year:
            return False
        return True

    @staticmethod
    def _attrs_map(attrs: List[Dict[str, Any]]) -> Dict[str, str]:
        out: Dict[str, str] = {}
        for a in attrs:
            key = a.get("key")
            if not key:
                continue
            val = a.get("value")
            if val is None:
                vals = a.get("values") or []
                val = vals[0] if vals else None
            if val is not None:
                out[str(key)] = str(val)
        return out

    @staticmethod
    def _brand_from_vip_url(vip_url: str) -> Optional[str]:
        # /v/autos/ford/m2449...-slug  -> ford
        m = re.search(r"/v/autos/([^/]+)/m\d+", vip_url or "")
        if not m:
            return None
        slug = m.group(1).replace("-", " ").strip()
        return slug.title() if slug else None

    def _item_to_listing(self, item: Dict[str, Any]) -> Optional[CarListing]:
        vip_url = item.get("vipUrl") or ""
        if not vip_url:
            return None
        url = vip_url if vip_url.startswith("http") else urljoin(self.BASE_URL + "/", vip_url.lstrip("/"))

        attrs = self._attrs_map(item.get("attributes") or [])
        ext = self._attrs_map(item.get("extendedAttributes") or [])

        title = (item.get("title") or "").strip() or "Annonce 2ememain"
        model = (attrs.get("model") or ext.get("model") or "").strip() or None
        brand = self._brand_from_vip_url(vip_url)
        if not brand:
            # repli : premier mot du titre si plausible
            first = re.split(r"\s+", title)[0].strip(",-")
            brand = first.title() if len(first) >= 2 else None

        price_info = item.get("priceInfo") or {}
        price_cents = price_info.get("priceCents")
        price = (float(price_cents) / 100.0) if isinstance(price_cents, (int, float)) and price_cents > 0 else None
        # certaines annonces n'ont pas de prix numérique exploitable
        if price is None:
            price = self.helper._parse_price(title)

        mileage = None
        raw_km = attrs.get("mileage")
        if raw_km is not None:
            try:
                mileage = int(re.sub(r"\D", "", raw_km))
            except ValueError:
                mileage = None
        year = None
        raw_year = attrs.get("constructionYear")
        if raw_year is not None:
            try:
                year = int(raw_year)
            except ValueError:
                year = self.helper._extract_year(str(raw_year))

        location = item.get("location") or {}
        dealer_city = (location.get("cityName") or "").strip() or None

        seller = item.get("sellerInformation") or {}
        advertiser = (ext.get("advertiser") or "").strip() or None
        # advertiser: "Particulier" / "Entreprise" (quand présent) ; sinon on ne sait pas.
        seller_type = advertiser

        return CarListing(
            source=self.SOURCE_NAME,
            title=title,
            brand=brand,
            model=model,
            price=price,
            mileage_km=mileage,
            year=year,
            dealer_city=dealer_city,
            seller_type=seller_type,
            url=url,
        )

    # ------------------------------------------------------------------
    # Détail
    # ------------------------------------------------------------------
    def scrape_details(self, listing: CarListing) -> CarListing:
        car_obj = listing.listing if hasattr(listing, "listing") else listing
        if not car_obj.url:
            raise DetailsFetchError("URL manquante")

        try:
            resp = self._get(car_obj.url, delay=self.detail_delay_sec)
        except requests.RequestException as e:
            raise DetailsFetchError(f"réseau : {e}") from e

        if resp.status_code in (404, 410):
            raise DetailsGoneError(f"HTTP {resp.status_code}")
        if resp.status_code != 200:
            raise DetailsFetchError(f"HTTP {resp.status_code}")

        data = self._extract_config(resp.text)
        if not data:
            raise DetailsFetchError("bloc __CONFIG__ introuvable ou illisible")
        lst = data.get("listing") or {}
        if not lst:
            raise DetailsFetchError("objet listing absent du __CONFIG__")

        self._apply_detail(car_obj, lst, resp.text)
        return car_obj

    @staticmethod
    def _extract_config(html: str) -> Optional[Dict[str, Any]]:
        m = re.search(r"window\.__CONFIG__\s*=\s*(\{.+?\});\s*</script>", html, re.DOTALL)
        if not m:
            return None
        try:
            return json.loads(m.group(1))
        except json.JSONDecodeError:
            return None

    def _apply_detail(self, car: CarListing, lst: Dict[str, Any], html: str) -> None:
        attrs = self._attrs_from_listing(lst)
        title = (lst.get("title") or car.title or "").strip()
        if title:
            car.title = title

        if not car.brand:
            cat = ((lst.get("category") or {}).get("fullName") or "").strip()
            if cat:
                car.brand = cat.title()
        if not car.brand:
            car.brand = self._brand_from_vip_url(lst.get("vipUrl") or car.url or "")
        if not car.model:
            car.model = attrs.get("model") or None

        # prix
        if car.price is None:
            cents = ((lst.get("priceInfo") or {}).get("priceCents"))
            if isinstance(cents, (int, float)) and cents > 0:
                car.price = float(cents) / 100.0
        if car.price is None:
            car.price = self.helper._parse_price(html)

        # année / km depuis attributs structurés
        if car.year is None:
            car.year = self._int_attr(attrs, "constructionYear") or self.helper._extract_year(html)
        if car.mileage_km is None:
            car.mileage_km = self._int_attr(attrs, "mileage") or self.helper._extract_mileage(html)

        # ville / type vendeur
        seller = lst.get("seller") or {}
        loc = seller.get("location") or {}
        if not car.dealer_city:
            car.dealer_city = (loc.get("cityName") or "").strip() or None
        seller_type = (seller.get("sellerType") or "").strip() or None
        if seller_type and not car.seller_type:
            car.seller_type = seller_type

        # description = source la plus riche (texte libre P2P)
        desc = str(lst.get("description") or "")
        # aussi récupérer les attributs du groupe carAttributes (puissance, etc.)
        car_attrs_text = self._car_attributes_text(lst)
        blob = "\n".join([title, desc, car_attrs_text])

        if car.battery_kwh is None:
            car.battery_kwh = self.helper._extract_battery(blob)
        if car.range_wltp_km is None:
            car.range_wltp_km = self.helper._extract_wltp(blob)
        if car.power_hp is None:
            car.power_hp = self._extract_power_hp(attrs, blob)

        # garantie / historique : rarement structurés, on tente sur le texte
        if car.warranty_months is None:
            m = re.search(r"garantie\s+(\d+)\s+mois", blob, re.IGNORECASE)
            if m:
                car.warranty_months = int(m.group(1))
        if car.has_service_history is None and re.search(r"carnet d.?entretien|onderhoudsboekje|service history", blob, re.IGNORECASE):
            car.has_service_history = True

    @staticmethod
    def _attrs_from_listing(lst: Dict[str, Any]) -> Dict[str, str]:
        out: Dict[str, str] = {}
        for a in lst.get("attributes") or []:
            key, val = a.get("key"), a.get("value")
            if key and val is not None:
                out[str(key)] = str(val)
        # carAttributes.groupedWithIcons[].attributes[] (détail)
        for group in ((lst.get("carAttributes") or {}).get("groupedWithIcons") or []):
            for a in group.get("attributes") or []:
                key, val = a.get("key"), a.get("value")
                if key and val is not None and str(key) not in out:
                    out[str(key)] = str(val)
        return out

    @staticmethod
    def _car_attributes_text(lst: Dict[str, Any]) -> str:
        parts: List[str] = []
        for group in ((lst.get("carAttributes") or {}).get("groupedWithIcons") or []):
            for a in group.get("attributes") or []:
                label = a.get("label") or a.get("key") or ""
                val = a.get("value")
                unit = a.get("unit") or ""
                if val is not None:
                    parts.append(f"{label}: {val} {unit}".strip())
        return "\n".join(parts)

    @staticmethod
    def _int_attr(attrs: Dict[str, str], key: str) -> Optional[int]:
        raw = attrs.get(key)
        if raw is None:
            return None
        try:
            return int(re.sub(r"[^\d]", "", raw))
        except ValueError:
            return None

    @staticmethod
    def _extract_power_hp(attrs: Dict[str, str], text: str) -> Optional[int]:
        # attributs structurés éventuels
        for key in ("horsePower", "power", "pk", "ch"):
            raw = attrs.get(key)
            if raw:
                m = re.search(r"(\d{2,4})", raw)
                if m:
                    val = int(m.group(1))
                    if 30 <= val <= 800:
                        return val
        # texte libre : "136 ch" / "100 kW" (kW converti)
        m = re.search(r"(\d{2,4})\s*(?:ch|pk|hp|cv)\b", text, re.IGNORECASE)
        if m:
            val = int(m.group(1))
            if 30 <= val <= 800:
                return val
        m = re.search(r"(\d{2,4})\s*kw\b", text, re.IGNORECASE)
        if m:
            kw = int(m.group(1))
            hp = round(kw * 1.35962)
            if 30 <= hp <= 800:
                return hp
        return None


if __name__ == "__main__":
    from market_estimator import MarketEstimator
    from pipeline import CarPipeline

    max_pages = 2
    helper = CarHelper(enrich_details=True, headless=True)
    scraper = DeuxiemeMainScraper(helper=helper)
    pipeline = CarPipeline(scrapers=[scraper], helper=helper)

    print("=== TEST DU PIPELINE : 2ememain ===")
    resolved_cars = pipeline.run_single(scraper, max_pages=max_pages, verbose=True)

    if resolved_cars:
        estimator = MarketEstimator(output_filename="opportunities_2ememain")
        estimator.process_and_export(resolved_cars, verbose=True)
    else:
        print("Aucun véhicule extrait pour 2ememain.")
