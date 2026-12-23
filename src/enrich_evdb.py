"""Complète models.json avec les données d'EV Database pour les variantes pas encore sourcées.

Principe
  - Les variantes qui portent déjà `verification_donnees` ne sont JAMAIS touchées (sauf --force).
  - Pour les autres : on cherche la fiche EV Database la plus plausible (marque, modèle, batterie, puissance, années),
    on lit ses données, et on propose ce qui diffère du catalogue.
  - Règle : le constructeur prime. On ne reprend que (a) le WLTP officiel et (b) la recharge « Claimed Specifications »
    du constructeur. Les mesures Fastned ne sont jamais écrites dans le catalogue.
  - En cas de doute (plusieurs fiches plausibles, batterie qui diffère), RIEN n'est écrit : les candidats sont listés
    dans output/evdb_propositions.md. Vous tranchez dans data/evdb_decisions.json (variante_id -> adresse de la fiche).
  - Par défaut c'est un essai à blanc : seul un rapport est produit. --apply écrit models.json.

Usage
  python src/enrich_evdb.py                      # rapport pour les variantes du segment C non sourcées
  python src/enrich_evdb.py --segment A,B,C
  python src/enrich_evdb.py --variants audi_q4_45,mb_eqa_250
  python src/enrich_evdb.py --apply              # écrit les propositions « sûres » dans models.json
  python src/enrich_evdb.py --top 5              # lot de 5 variantes interrogeant le site (défaut 10, 0 = sans limite)
  python src/enrich_evdb.py --llm                # Ollama : complète/contrôle l'extraction quand les motifs échouent
  python src/enrich_evdb.py --debug-page https://ev-database.org/car/3149/Audi-Q4-Sportback-e-tron-40
  python src/enrich_evdb.py --selftest           # tests hors réseau

Politesse : robots.txt est lu, les pages sont mises en cache (data/evdb_cache), 3 s entre deux requêtes, arrêt au premier
refus (403/429), et au plus --top variantes (défaut 10) interrogent le site par lot. Les variantes dont toutes les fiches
sont déjà en cache ne comptent pas : chaque relance avance donc d'un nouveau lot.
Les conditions d'EV Database s'appliquent : usage personnel, pas de redistribution des données.
"""
import argparse
import copy
import json
import math
import os
import re
import sys
import time
import unicodedata
import urllib.robotparser
from datetime import date, datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import requests
from bs4 import BeautifulSoup

import paths

BASE = "https://ev-database.org"
USER_AGENT = "carscrapper-catalogue/1.0 (usage personnel ; verification de fiches techniques)"
DELAY_S = 3.0
TOP_DEFAULT = 10   # variantes interrogeant le site par lot
CACHE_DIR = paths.DATA_DIR / "evdb_cache"
REPORT_JSON = paths.OUTPUT_DIR / "evdb_propositions.json"
REPORT_MD = paths.OUTPUT_DIR / "evdb_propositions.md"
DECISIONS = paths.DATA_DIR / "evdb_decisions.json"
MI_TO_KM = 1.609344
OLLAMA_URL = os.environ.get("OLLAMA_BASE_URL", "http://localhost:11434").rstrip("/")
OLLAMA_MODEL = os.environ.get("CARSCRAPPER_REVIEW_MODEL", "gemma4:12b")


# --------------------------------------------------------------------------- #
# Outils de texte
# --------------------------------------------------------------------------- #
def norm(s: str) -> str:
  """Minuscules sans accents ni ponctuation : 'Škoda Enyaq Coupé' -> 'skodaenyaqcoupe'."""
  s = unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode()
  return re.sub(r"[^a-z0-9]", "", s.lower())


def to_float(x: Any) -> Optional[float]:
  try:
    return float(x)
  except (TypeError, ValueError):
    return None


def to_km(value: str, unit: str) -> float:
  v = float(value)
  return round(v * MI_TO_KM) if unit.lower() == "mi" else round(v)


def page_text(html: str) -> str:
  soup = BeautifulSoup(html, "html.parser")
  for t in soup(["script", "style", "noscript"]):
    t.decompose()
  return re.sub(r"[ \t\r\f\v]+", " ", soup.get_text("\n")).strip()


def flat(text: str) -> str:
  return re.sub(r"\s+", " ", text)


# --------------------------------------------------------------------------- #
# Lecture d'une fiche EV Database
# --------------------------------------------------------------------------- #
def parse_page(html: str) -> Dict[str, Any]:
  """Extraction par motifs. Les valeurs absentes restent None. Tolère l'ordre « valeur libellé » et « libellé valeur »."""
  text = page_text(html)
  t = flat(text)
  out: Dict[str, Any] = {}
  h1 = BeautifulSoup(html, "html.parser").find("h1")
  out["titre"] = flat(h1.get_text(" ")) if h1 else (re.search(r"^(.{5,90}?)(?: price and specifications)", t) or [None, None])[1]

  def first(patterns: List[str], cast=to_float) -> Optional[float]:
    for p in patterns:
      m = re.search(p, t, re.I)
      if m:
        return cast(m.group(1))
    return None

  out["batterie_utile_kwh"] = first([r"(\d+(?:\.\d+)?)\s*kWh\s*Useable Battery", r"Useable (?:Battery|Capacity)[^0-9]{0,25}(\d+(?:\.\d+)?)\s*kWh"])
  out["batterie_nominale_kwh"] = first([r"Nominal Capacity[^0-9]{0,20}(\d+(?:\.\d+)?)\s*kWh", r"(\d+(?:\.\d+)?)\s*kWh\s*Nominal"])
  out["puissance_kw"] = first([r"Total Power[^0-9]{0,20}(\d+(?:\.\d+)?)\s*kW", r"(\d+(?:\.\d+)?)\s*kW\s*Total Power"])
  # WLTP officiel : on privilégie TEL (valeur « jusqu'à » publiée par les constructeurs)
  wltp = None
  for p in (r"WLTP[^0-9]{0,40}TEL[^0-9]{0,20}(\d+(?:\.\d+)?)\s*(km|mi)\b", r"(\d+(?:\.\d+)?)\s*(km|mi)\b[^A-Za-z]{0,6}(?:\(?WLTP\)?\s*)?\(?TEL\)?"):
    m = re.search(p, t, re.I)
    if m:
      wltp = to_km(m.group(1), m.group(2))
      break
  out["wltp_tel_km"] = wltp
  # recharge annoncée par le constructeur : tableau « <Marque> Claimed Specifications »
  m = re.search(r"Claimed Specifications\s*Max\.? Power\s*Charge From\s*Charge To\s*Time\s*(\d+)\s*kW\s*(\d+)\s*%\s*(\d+)\s*%\s*(\d+)\s*min", t, re.I)
  out["recharge_constructeur"] = ({"dc_max_kw": int(m.group(1)), "de_pct": int(m.group(2)), "a_pct": int(m.group(3)), "minutes": int(m.group(4))}
                                  if m else None)
  # mesures (Fastned) : informatives seulement
  mm = re.search(r"Charge Power \(max\)[^0-9]{0,15}(\d+)\s*kW", t, re.I)
  out["recharge_mesuree_dc_max_kw"] = int(mm.group(1)) if mm else None
  # pompe à chaleur / préconditionnement
  hp = re.search(r"Heat Pump \(HP\)[^A-Za-z]{0,10}(Yes|No|Optional)", t, re.I)
  std = re.search(r"HP Standard Equipment[^A-Za-z]{0,10}(Yes|No)", t, re.I)
  if hp:
    v, s = hp.group(1).lower(), (std.group(1).lower() if std else None)
    out["pompe_a_chaleur"] = "non" if v == "no" else ("serie" if (s == "yes" or v == "yes" and s is None) else "option")
  else:
    out["pompe_a_chaleur"] = None
  pc = re.search(r"Preconditioning Possible[^A-Za-z]{0,10}(Yes|No)", t, re.I)
  out["preconditionnement"] = None if not pc else pc.group(1).lower() == "yes"
  # années : « (MY25-26) » ou « October 2025 - March 2026 »
  years: List[int] = []
  for src in (out["titre"] or "", t[:600]):
    m1 = re.search(r"MY(\d{2})(?:\s*-\s*(\d{2}))?", src)
    if m1:
      a = 2000 + int(m1.group(1)); b = 2000 + int(m1.group(2) or m1.group(1))
      years = [a, b]
      break
    m2 = re.search(r"(?:January|February|March|April|May|June|July|August|September|October|November|December)\s+(\d{4})\s*-\s*(?:[A-Za-z]+\s+)?(\d{4}|present|now)", src, re.I)
    if m2:
      years = [int(m2.group(1)), int(m2.group(2)) if m2.group(2).isdigit() else 2030]
      break
  out["annees"] = years or None
  return out


def llm_extract(text: str, model: str = OLLAMA_MODEL) -> Optional[Dict[str, Any]]:
  """Second avis par Ollama quand les motifs échouent. Renvoie None si Ollama est injoignable ou répond mal."""
  keys = [m.start() for m in re.finditer(r"Useable|WLTP|Claimed|Heat Pump|Preconditioning|Total Power|Charge Power", text)]
  start = max(0, (min(keys) - 600) if keys else 0)
  excerpt = text[start:start + 7000]
  prompt = (
    "Tu lis la fiche technique d'une voiture électrique (texte brut d'ev-database.org). Réponds UNIQUEMENT par un objet JSON "
    "avec ces clés, null si l'information est absente (ne rien deviner) : "
    '{"batterie_utile_kwh": nombre, "puissance_kw": nombre, "wltp_tel_km": nombre en km (convertis les miles x1.609), '
    '"recharge_constructeur": {"dc_max_kw": nombre, "minutes": nombre pour 10 a 80 %} ou null, '
    '"pompe_a_chaleur": "serie" | "option" | "non" | null, "preconditionnement": true | false | null}. '
    "La recharge du constructeur vient du tableau « Claimed Specifications », JAMAIS des mesures.\n\n" + excerpt)
  try:
    r = requests.post(f"{OLLAMA_URL}/api/generate", json={"model": model, "prompt": prompt, "stream": False, "format": "json",
                                                          "options": {"temperature": 0}}, timeout=180)
    r.raise_for_status()
    return json.loads(r.json().get("response", "{}"))
  except (requests.RequestException, ValueError):
    return None


# --------------------------------------------------------------------------- #
# Accès réseau poli
# --------------------------------------------------------------------------- #
class Fetcher:
  def __init__(self, delay: float = DELAY_S, refresh: bool = False):
    self.delay, self.refresh, self.last = delay, refresh, 0.0
    self.requests = 0   # requêtes réellement envoyées au site (hors cache)
    self.session = requests.Session()
    self.session.headers.update({"User-Agent": USER_AGENT, "Accept-Language": "en"})
    self.robots = urllib.robotparser.RobotFileParser()
    self.robots_ok = False
    CACHE_DIR.mkdir(parents=True, exist_ok=True)

  def _check_robots(self) -> None:
    if self.robots_ok:
      return
    try:
      r = self.session.get(f"{BASE}/robots.txt", timeout=20)
      self.robots.parse(r.text.splitlines() if r.status_code == 200 else [])
    except requests.RequestException:
      self.robots.parse([])
    self.robots_ok = True

  @staticmethod
  def cache_path(url: str) -> Path:
    return CACHE_DIR / (re.sub(r"[^A-Za-z0-9]+", "_", url.replace(BASE, "")).strip("_")[:120] + ".html")

  def get(self, url: str) -> str:
    cache = self.cache_path(url)
    if cache.exists() and not self.refresh:
      return cache.read_text(encoding="utf-8")
    self._check_robots()
    if not self.robots.can_fetch(USER_AGENT, url):
      raise PermissionError(f"robots.txt interdit {url} : arrêt (voir --index-file / décisions manuelles)")
    wait = self.delay - (time.time() - self.last)
    if wait > 0:
      time.sleep(wait)
    r = self.session.get(url, timeout=30)
    self.last = time.time()
    self.requests += 1
    if r.status_code in (403, 429):
      raise PermissionError(f"HTTP {r.status_code} sur {url} : le site refuse l'accès, arrêt.")
    r.raise_for_status()
    cache.write_text(r.text, encoding="utf-8")
    return r.text


def build_index(fetcher: Fetcher, index_file: Optional[Path] = None) -> List[Dict[str, str]]:
  """Liste des fiches [{id, url, slug}] : fichier fourni, sinon plan du site, sinon page d'accueil."""
  cached = CACHE_DIR / "index.json"
  if index_file and Path(index_file).exists():
    return json.loads(Path(index_file).read_text(encoding="utf-8"))
  if cached.exists() and not fetcher.refresh:
    return json.loads(cached.read_text(encoding="utf-8"))
  found: Dict[str, Dict[str, str]] = {}
  for page in ("/sitemap.xml", "/"):
    try:
      html = fetcher.get(BASE + page)
    except (requests.RequestException, PermissionError) as e:
      print(f"⚠️ {page} : {e}")
      continue
    for m in re.finditer(r"/car/(\d+)/([A-Za-z0-9_%\-\.]+)", html):
      found[m.group(1)] = {"id": m.group(1), "slug": m.group(2), "url": f"{BASE}/car/{m.group(1)}/{m.group(2)}"}
  index = sorted(found.values(), key=lambda x: int(x["id"]))
  cached.write_text(json.dumps(index, indent=1), encoding="utf-8")
  return index


# --------------------------------------------------------------------------- #
# Appariement variante du catalogue <-> fiche EV Database
# --------------------------------------------------------------------------- #
def gen_years(generation: str) -> Optional[Tuple[int, int]]:
  g = generation or ""
  m = re.search(r"(\d{4})\s*[-–]\s*(\d{4})", g)
  if m:
    return int(m.group(1)), int(m.group(2))
  m = re.search(r"(\d{4})\s*\+", g)
  if m:
    return int(m.group(1)), 2030
  m = re.search(r"\((\d{4})\)", g)
  return (int(m.group(1)),) * 2 if m else None


def model_names(model: Dict[str, Any]) -> List[str]:
  names = [n.strip() for n in re.split(r"/", model["nom_canonique"])]
  names = [re.sub(r"\b(Électrique|Electrique|Electric)\b", "", n, flags=re.I).strip() for n in names]
  return [norm(n) for n in names if n]


def slug_ok(slug: str, brand_n: str, model: Dict[str, Any]) -> bool:
  s = norm(slug)
  if not s.startswith(brand_n):
    return False
  rest = s[len(brand_n):]
  if not any(rest.startswith(n) for n in model_names(model)):
    return False
  for word in ("coupe", "sportback"):   # variantes de carrosserie distinctes dans le catalogue
    if word in rest and word not in norm(model["nom_canonique"]):
      return False
  return True


def candidates(index: List[Dict[str, str]], brand: Dict[str, Any], model: Dict[str, Any]) -> List[Dict[str, str]]:
  b = norm(brand["marque_nom"])
  aliases = {"mercedesbenz": ["mercedesbenz", "mercedes"], "volkswagen": ["volkswagen", "vw"], "cupra": ["cupra"]}.get(b, [b])
  return [c for c in index if any(slug_ok(c["slug"], a, model) for a in aliases)]


def score(variant: Dict[str, Any], model: Dict[str, Any], page: Dict[str, Any]) -> Tuple[float, List[str]]:
  s, why = 0.0, []
  tech = variant["donnees_techniques"]
  ub, pb = to_float(tech.get("batterie_utile_kwh")), page.get("batterie_utile_kwh")
  if ub and pb:
    d = abs(ub - pb)
    s += 3 if d <= 1.0 else (1 if d <= 2.5 else -4)
    why.append(f"batterie {pb} vs {ub} kWh")
  pw = tech.get("puissance_moteur_kw")
  pws = [to_float(x) for x in (pw if isinstance(pw, list) else [pw]) if to_float(x)]
  if pws and page.get("puissance_kw"):
    d = min(abs(p - page["puissance_kw"]) for p in pws)
    s += 3 if d <= 6 else -2
    why.append(f"puissance {page['puissance_kw']} vs {pws} kW")
  gy, py = gen_years(variant.get("generation", "")), page.get("annees")
  if gy and py:
    overlap = min(gy[1], py[1]) - max(gy[0], py[0])
    s += 2 if overlap >= 0 else (-1 if overlap >= -1 else -3)
    why.append(f"années {py} vs {gy}")
  title = norm(page.get("titre") or "")
  for kw in variant.get("mots_cles") or []:
    if norm(kw) and norm(kw) in title:
      s += 1
      why.append(f"« {kw} » dans le titre")
  return s, why


def classify(scored: List[Tuple[float, Dict[str, Any], List[str]]]) -> Tuple[str, List[Tuple[float, Dict[str, Any], List[str]]]]:
  scored = sorted(scored, key=lambda x: -x[0])
  if not scored:
    return "introuvable", []
  if scored[0][0] >= 5 and (len(scored) == 1 or scored[0][0] - scored[1][0] >= 2):
    return "ok", scored[:1]
  return ("ambigu" if scored[0][0] >= 1 else "introuvable"), scored[:3]


# --------------------------------------------------------------------------- #
# Propositions et application
# --------------------------------------------------------------------------- #
def propose(variant: Dict[str, Any], page: Dict[str, Any], url: str) -> Dict[str, Any]:
  """Ce qu'on écrirait pour cette variante, et ce qu'on refuse d'écrire (avec la raison)."""
  tech = variant["donnees_techniques"]
  changes: Dict[str, Any] = {}
  notes: List[str] = []
  conflict: List[str] = []
  ub = to_float(tech.get("batterie_utile_kwh"))
  if page.get("batterie_utile_kwh") and ub and abs(page["batterie_utile_kwh"] - ub) > 1.0:
    conflict.append(f"batterie utile : catalogue {ub} kWh, EV Database {page['batterie_utile_kwh']} kWh")
  if page.get("wltp_tel_km") and abs(page["wltp_tel_km"] - tech["autonomie_wltp_km"]) >= 1:
    changes["autonomie_wltp_km"] = page["wltp_tel_km"]
  rc = page.get("recharge_constructeur")
  if rc and (rc["de_pct"], rc["a_pct"]) == (10, 80):
    if rc["dc_max_kw"] != tech["puissance_dc_max_kw"]:
      changes["puissance_dc_max_kw"] = rc["dc_max_kw"]
    if rc["minutes"] != tech["temps_charge_10_80_min"]:
      changes["temps_charge_10_80_min"] = rc["minutes"]
  else:
    notes.append("pas de tableau « Claimed Specifications » 10-80 % : recharge du catalogue conservée"
                 + (f" (mesure Fastned {page['recharge_mesuree_dc_max_kw']} kW, ignorée)" if page.get("recharge_mesuree_dc_max_kw") else ""))
  hiver: Dict[str, Any] = {}
  hp = page.get("pompe_a_chaleur")
  if hp:
    hiver["pompe_a_chaleur"] = {"valeur": {"serie": "serie", "option": "selon_finition", "non": "absent"}[hp], "confiance": "haute"}
  if page.get("preconditionnement") is not None:
    hiver["preconditionnement_batterie"] = {"valeur": "serie" if page["preconditionnement"] else "absent", "confiance": "moyenne"}
  return {"url": url, "titre": page.get("titre"), "changements": changes, "hiver": hiver, "conflits": conflict, "notes": notes,
          "extrait": {k: page.get(k) for k in ("batterie_utile_kwh", "batterie_nominale_kwh", "puissance_kw", "wltp_tel_km",
                                               "recharge_constructeur", "recharge_mesuree_dc_max_kw", "annees")}}


def recompute(variant: Dict[str, Any], segment: str) -> None:
  from algorithme_simulation_humaine import simuler_variante
  tech = variant["donnees_techniques"]
  tech["conso_wltp_theorique_kwh_100km"] = round(tech["batterie_utile_kwh"] / tech["autonomie_wltp_km"] * 100, 2)
  tech["puissance_charge_moyenne_10_80_kw"] = round(0.7 * tech["batterie_utile_kwh"] / (tech["temps_charge_10_80_min"] / 60), 1)
  variant["simulation_humaine_1000km"] = simuler_variante(tech["batterie_utile_kwh"], tech["conso_wltp_theorique_kwh_100km"],
                                                           tech["temps_charge_10_80_min"], segment,
                                                           ratio_autoroute_130=tech.get("ratio_autoroute_130"))


def apply_proposal(variant: Dict[str, Any], segment: str, prop: Dict[str, Any]) -> bool:
  """Écrit la proposition dans la variante. Renvoie False si un conflit empêche l'écriture."""
  if prop["conflits"]:
    return False
  tech = variant["donnees_techniques"]
  tech.update(prop["changements"])
  recompute(variant, segment)
  h = variant.setdefault("hiver", {})
  for k, v in prop["hiver"].items():
    if (h.get(k) or {}).get("valeur") in (None, "inconnu", "selon_finition", "absent") or k not in h:
      h[k] = v
  if prop["hiver"]:
    h["source"] = f"EV Database ({date.today():%d/%m/%Y}, {prop['url']}). Sièges et volant chauffants : non vérifiés."
  champs = [k for k in ("autonomie_wltp_km", "puissance_dc_max_kw", "temps_charge_10_80_min") if k in prop["changements"]]
  variant["verification_donnees"] = {
    "source": prop["url"], "date": f"{date.today():%d/%m/%Y}", "source_type": "EV Database (WLTP officiel, recharge annoncée constructeur)",
    "champs_verifies": "valeurs relues : " + (", ".join(champs) if champs else "aucune différence avec le catalogue")
                       + (" ; " + " ; ".join(prop["notes"]) if prop["notes"] else "")}
  return True


# --------------------------------------------------------------------------- #
# Programme principal
# --------------------------------------------------------------------------- #
def iter_variants(catalog: Dict[str, Any], segments: List[str], only: Optional[List[str]], force: bool):
  for brand in catalog["catalogue_filtrage"]:
    for model in brand["modeles"]:
      if model["segment"] not in segments:
        continue
      for v in model["variantes"]:
        if only and v["variante_id"] not in only:
          continue
        if v.get("verification_donnees") and not force:
          continue
        yield brand, model, v


def all_cached(fetcher: Fetcher, index: List[Dict[str, str]], decisions: Dict[str, str], brand: Dict[str, Any],
               model: Dict[str, Any], vid: str, pages: Dict[str, Dict[str, Any]]) -> bool:
  """Vrai si toutes les fiches à lire pour cette variante sont déjà en mémoire ou en cache (aucune requête au site)."""
  if fetcher.refresh:
    return False
  urls = [decisions[vid]] if vid in decisions else [c["url"] for c in candidates(index, brand, model)[:12]]
  return all(u in pages or fetcher.cache_path(u).exists() for u in urls)


def get_page(fetcher: Fetcher, url: str, use_llm: bool, llm_model: str) -> Dict[str, Any]:
  html = fetcher.get(url)
  page = parse_page(html)
  needed = ("batterie_utile_kwh", "wltp_tel_km", "puissance_kw")
  if use_llm and (any(page.get(k) is None for k in needed) or page.get("recharge_constructeur") is None):
    ai = llm_extract(page_text(html), llm_model)
    if ai:
      page["llm"] = ai
      for k in ("batterie_utile_kwh", "puissance_kw", "wltp_tel_km", "pompe_a_chaleur", "preconditionnement"):
        if page.get(k) is None and ai.get(k) is not None:
          page[k] = ai[k]
          page.setdefault("remplis_par_llm", []).append(k)
      if page.get("recharge_constructeur") is None and isinstance(ai.get("recharge_constructeur"), dict):
        r = ai["recharge_constructeur"]
        if r.get("dc_max_kw") and r.get("minutes"):
          page["recharge_constructeur"] = {"dc_max_kw": int(r["dc_max_kw"]), "de_pct": 10, "a_pct": 80, "minutes": int(r["minutes"])}
          page.setdefault("remplis_par_llm", []).append("recharge_constructeur")
  return page


def run(args: argparse.Namespace) -> int:
  catalog = json.loads(paths.CATALOG.read_text(encoding="utf-8"))
  decisions = json.loads(DECISIONS.read_text(encoding="utf-8")) if DECISIONS.exists() else {}
  fetcher = Fetcher(refresh=args.refresh)
  index = build_index(fetcher, Path(args.index_file) if args.index_file else None)
  print(f"Index EV Database : {len(index)} fiches")
  if not index:
    print("Index vide : fournissez --index-file (liste [{id, slug, url}]) ou des décisions manuelles dans", DECISIONS)
  todo = list(iter_variants(catalog, [s.strip() for s in args.segment.split(",")],
                            args.variants.split(",") if args.variants else None, args.force))
  if args.limit:
    todo = todo[:args.limit]
  print(f"{len(todo)} variante(s) à traiter")
  report: Dict[str, Any] = {"date": str(date.today()), "ok": {}, "ambigu": {}, "introuvable": [], "conflit": {}, "deja_sourcees": 0}
  pages: Dict[str, Dict[str, Any]] = {}
  by_id = {v["variante_id"]: (b, m, v) for b, m, v in iter_variants(catalog, ["A", "B", "C"], None, True)}
  report["deja_sourcees"] = sum(1 for b, m, v in by_id.values() if v.get("verification_donnees"))
  lot = args.top if args.top and args.top > 0 else None
  en_ligne, restantes = 0, 0
  try:
    for brand, model, variant in todo:
      vid = variant["variante_id"]
      if decisions.get(vid) == "skip":
        continue
      if lot is not None and en_ligne >= lot and not all_cached(fetcher, index, decisions, brand, model, vid, pages):
        restantes += 1
        continue
      avant = fetcher.requests
      cands = ([{"id": "manuel", "slug": "", "url": decisions[vid]}] if vid in decisions else candidates(index, brand, model))
      scored = []
      for c in cands[:12]:
        if c["url"] not in pages:
          pages[c["url"]] = get_page(fetcher, c["url"], args.llm, args.model)
        s, why = score(variant, model, pages[c["url"]])
        scored.append((s, {"url": c["url"], "titre": pages[c["url"]].get("titre"), **{k: pages[c["url"]].get(k) for k in
                           ("batterie_utile_kwh", "puissance_kw", "wltp_tel_km", "recharge_constructeur", "annees")}}, why))
      status, top = (("ok", [(99.0, scored[0][1], ["décision manuelle"])]) if vid in decisions and scored else classify(scored))
      if status == "ok":
        prop = propose(variant, pages[top[0][1]["url"]], top[0][1]["url"])
        if prop["conflits"]:
          report["conflit"][vid] = {"proposition": prop, "score": top[0][0]}
        else:
          report["ok"][vid] = {"proposition": prop, "score": top[0][0], "pourquoi": top[0][2]}
      elif status == "ambigu":
        report["ambigu"][vid] = [{"score": s, "pourquoi": w, **c} for s, c, w in top]
      else:
        report["introuvable"].append(vid)
      if fetcher.requests > avant:
        en_ligne += 1
      print(f"  {vid:34s} {status}" + ("" if fetcher.requests > avant else "  (cache)"))
  except PermissionError as e:
    print(f"⛔ {e}")
  if restantes:
    print(f"⏸️ Lot de {lot} variante(s) atteint : {restantes} variante(s) restent à interroger. "
          "Relancez plus tard (les pages déjà lues restent en cache).")
  paths.OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
  REPORT_JSON.write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
  REPORT_MD.write_text(render_md(report), encoding="utf-8")
  print(f"Rapport : {REPORT_MD}")
  if args.apply:
    applied = 0
    for vid, entry in report["ok"].items():
      b, m, v = by_id[vid]
      applied += apply_proposal(v, m["segment"], entry["proposition"])
    if applied:
      paths.CATALOG.write_bytes(json.dumps(catalog, ensure_ascii=False, indent=2).replace("\n", "\r\n").encode("utf-8"))
    print(f"{applied} variante(s) écrite(s) dans {paths.CATALOG.name}")
  return 0


def render_md(r: Dict[str, Any]) -> str:
  L = [f"# Propositions EV Database ({r['date']})", "",
       f"Variantes déjà sourcées (non touchées) : {r['deja_sourcees']}. Sûres : {len(r['ok'])}. Ambiguës : {len(r['ambigu'])}. "
       f"Conflits : {len(r['conflit'])}. Introuvables : {len(r['introuvable'])}.", ""]
  L += ["## Propositions sûres (écrites avec --apply)", ""]
  for vid, e in r["ok"].items():
    p = e["proposition"]
    L.append(f"- **{vid}** → {p['titre']} ([fiche]({p['url']})), score {e['score']}")
    for k, v in p["changements"].items():
      L.append(f"  - {k} : {v}")
    for k, v in p["hiver"].items():
      L.append(f"  - hiver/{k} : {v['valeur']}")
    for n in p["notes"]:
      L.append(f"  - note : {n}")
  L += ["", "## Ambiguïtés : à trancher dans data/evdb_decisions.json (« variante_id » : « adresse de la fiche » ou « skip »)", ""]
  for vid, cs in r["ambigu"].items():
    L.append(f"- **{vid}**")
    for c in cs:
      L.append(f"  - [{c['titre']}]({c['url']}) score {c['score']} : batterie {c['batterie_utile_kwh']} kWh, {c['puissance_kw']} kW, "
               f"WLTP {c['wltp_tel_km']} km, années {c['annees']} ({'; '.join(c['pourquoi'])})")
  L += ["", "## Conflits (rien n'est écrit)", ""]
  for vid, e in r["conflit"].items():
    L.append(f"- **{vid}** → [fiche]({e['proposition']['url']}) : " + " ; ".join(e["proposition"]["conflits"]))
  L += ["", "## Introuvables", ""] + [f"- {v}" for v in r["introuvable"]]
  return "\n".join(L) + "\n"


# --------------------------------------------------------------------------- #
# Tests hors réseau
# --------------------------------------------------------------------------- #
_FIXTURE_Q4 = """<html><body><h1>Audi Q4 Sportback e-tron 40 (MY25-26)</h1>
<div>59.0 kWhUseable Battery</div><div>Nominal Capacity 63.0 kWh</div>
<table><tr><td>Total Power</td><td>150 kW</td></tr><tr><td>WLTP Range (TEL)</td><td>423 km</td></tr></table>
<table><tr><td>Charge Power (max)</td><td>165 kW DC</td></tr></table>
<h3>Audi Claimed Specifications</h3><table><tr><th>Max. Power</th><th>Charge From</th><th>Charge To</th><th>Time</th></tr>
<tr><td>165 kW</td><td>10 %</td><td>80 %</td><td>24 min</td></tr></table>
<div>Heat Pump (HP) Yes</div><div>HP Standard Equipment No</div><div>Preconditioning Possible Yes</div></body></html>"""
_FIXTURE_MI = """<html><body><h1>Foo Bar 77 (MY24)</h1><div>77.0 kWhUseable Battery</div>
<table><tr><td>Total Power</td><td>210 kW</td></tr><tr><td>WLTP Range (TEL)</td><td>357 mi</td></tr></table>
<div>Heat Pump (HP) Yes</div><div>HP Standard Equipment Yes</div><div>Charge Power (max) 143 kW DC</div></body></html>"""


def selftest() -> int:
  ok = True

  def check(name: str, cond: bool) -> None:
    nonlocal ok
    print(("✅ " if cond else "❌ ") + name)
    ok &= cond
  p = parse_page(_FIXTURE_Q4)
  check("batterie utile 59", p["batterie_utile_kwh"] == 59.0)
  check("puissance 150", p["puissance_kw"] == 150)
  check("WLTP 423 km", p["wltp_tel_km"] == 423)
  check("recharge constructeur 165 kW 24 min", p["recharge_constructeur"] == {"dc_max_kw": 165, "de_pct": 10, "a_pct": 80, "minutes": 24})
  check("pompe à chaleur en option (oui, pas de série)", p["pompe_a_chaleur"] == "option")
  check("préconditionnement oui", p["preconditionnement"] is True)
  check("années MY25-26", p["annees"] == [2025, 2026])
  q = parse_page(_FIXTURE_MI)
  check("miles convertis en km (357 mi = 575 km)", q["wltp_tel_km"] == 575)
  check("pompe à chaleur de série", q["pompe_a_chaleur"] == "serie")
  check("recharge absente sans tableau constructeur", q["recharge_constructeur"] is None and q["recharge_mesuree_dc_max_kw"] == 143)
  # appariement
  brand = {"marque_nom": "Audi"}
  model = {"nom_canonique": "Q4 Sportback e-tron", "segment": "C"}
  idx = [{"id": "1", "slug": "Audi-Q4-Sportback-e-tron-40", "url": BASE + "/car/1/Audi-Q4-Sportback-e-tron-40"},
         {"id": "2", "slug": "Audi-Q4-e-tron-40", "url": BASE + "/car/2/Audi-Q4-e-tron-40"},
         {"id": "3", "slug": "Audi-A6-e-tron", "url": BASE + "/car/3/Audi-A6-e-tron"}]
  check("les fiches Sportback seules sont retenues", [c["id"] for c in candidates(idx, brand, model)] == ["1"])
  check("le SUV exclut les fiches Sportback", [c["id"] for c in candidates(idx, brand, {"nom_canonique": "Q4 e-tron", "segment": "C"})] == ["2"])
  variant = {"variante_id": "t", "generation": "Gén 1 (2025-2026)", "mots_cles": ["40"],
             "donnees_techniques": {"batterie_utile_kwh": 59.0, "puissance_moteur_kw": 150, "autonomie_wltp_km": 412,
                                    "puissance_dc_max_kw": 165, "temps_charge_10_80_min": 25}}
  s, _ = score(variant, model, p)
  check(f"score élevé pour la bonne fiche ({s})", s >= 8)
  bad = dict(p, batterie_utile_kwh=77.0, puissance_kw=250, annees=[2021, 2022])
  check("score bas pour une mauvaise fiche", score(variant, model, bad)[0] < 0)
  check("ambigu si deux fiches proches", classify([(8, {}, []), (7, {}, [])])[0] == "ambigu")
  check("ok si une fiche domine", classify([(8, {}, []), (3, {}, [])])[0] == "ok")
  # proposition : on suit le constructeur, jamais la mesure
  prop = propose(variant, p, "u")
  check("WLTP officiel proposé (412 -> 423)", prop["changements"].get("autonomie_wltp_km") == 423)
  check("temps de charge constructeur proposé (25 -> 24)", prop["changements"].get("temps_charge_10_80_min") == 24)
  prop2 = propose(variant, q, "u")
  check("sans tableau constructeur, aucune recharge n'est écrite", "puissance_dc_max_kw" not in prop2["changements"])
  conflit = propose(dict(variant, donnees_techniques=dict(variant["donnees_techniques"], batterie_utile_kwh=77.0)), p, "u")
  check("batterie qui diffère : conflit, rien d'écrit", bool(conflit["conflits"]) and not apply_proposal(copy.deepcopy(variant), "C", conflit))
  v2 = copy.deepcopy(variant)
  v2["hiver"] = {"source": "x"}
  check("application", apply_proposal(v2, "C", prop) and v2["donnees_techniques"]["autonomie_wltp_km"] == 423
        and v2["verification_donnees"]["source"] == "u")
  cat = {"catalogue_filtrage": [{"marque_id": "audi", "marque_nom": "Audi", "modeles": [dict(model, variantes=[
        dict(variant, variante_id="deja", verification_donnees={"source": "x"}), dict(variant, variante_id="a_faire")])]}]}
  check("les variantes déjà sourcées sont ignorées", [v["variante_id"] for _, _, v in iter_variants(cat, ["C"], None, False)] == ["a_faire"])
  check("--force les reprend", len(list(iter_variants(cat, ["C"], None, True))) == 2)
  print("Tous les tests passent." if ok else "ÉCHEC")
  return 0 if ok else 1


def main(argv: Optional[List[str]] = None) -> int:
  ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
  ap.add_argument("--segment", default="C", help="segments à traiter (défaut C ; ex. A,B,C)")
  ap.add_argument("--variants", help="liste de variante_id séparés par des virgules")
  ap.add_argument("--limit", type=int, help="nombre maximal de variantes (cache compris)")
  ap.add_argument("--top", type=int, default=TOP_DEFAULT,
                  help=f"variantes interrogeant le site par lot (défaut {TOP_DEFAULT}, 0 = sans limite) ; celles en cache ne comptent pas")
  ap.add_argument("--apply", action="store_true", help="écrire les propositions sûres dans models.json")
  ap.add_argument("--force", action="store_true", help="retraiter aussi les variantes déjà sourcées")
  ap.add_argument("--refresh", action="store_true", help="ignorer le cache des pages")
  ap.add_argument("--llm", action="store_true", help="Ollama complète l'extraction quand les motifs échouent")
  ap.add_argument("--model", default=OLLAMA_MODEL, help=f"modèle Ollama (défaut {OLLAMA_MODEL})")
  ap.add_argument("--index-file", help="liste de fiches [{id, slug, url}] si le plan du site n'est pas lisible")
  ap.add_argument("--debug-page", help="affiche ce que le programme lit sur une fiche, puis s'arrête")
  ap.add_argument("--selftest", action="store_true", help="tests hors réseau")
  args = ap.parse_args(argv)
  if args.selftest:
    return selftest()
  if args.debug_page:
    page = get_page(Fetcher(refresh=args.refresh), args.debug_page, args.llm, args.model)
    print(json.dumps(page, ensure_ascii=False, indent=1))
    return 0
  return run(args)


if __name__ == "__main__":
  sys.exit(main())
