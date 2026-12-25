"""Complète models.json depuis des fiches techniques trouvées sur le web (sans EV Database).

Chaîne de traitement, pensée pour tourner la nuit avec de fortes temporisations :
  1. Pour chaque modèle ayant des variantes non sourcées : on cherche « <marque> <modèle> datasheet » (et « fiche technique »)
     via un moteur de recherche (DuckDuckGo en HTML, ou l'API Brave / Google CSE si une clé est fournie), et/ou on lit les
     adresses que vous avez notées dans data/datasheet_urls.json  {"id_modele": ["https://…", …]}.
  2. Chaque page est téléchargée poliment (robots.txt, délai aléatoire par domaine, plafond journalier, mise en cache,
     arrêt du domaine au premier refus), convertie en Markdown (tableaux conservés).
  3. Ollama lit le Markdown avec un prompt directif et renvoie du JSON validé par Pydantic : la liste des VERSIONS de la page.
  4. Garde-fou anti-invention : tout chiffre qui n'apparaît pas dans le texte de la page est rejeté.
  5. Les versions sont rapprochées des variantes du catalogue (batterie, puissance, années, mots-clés). Doute : les deux
     possibilités sont notées dans le rapport.
  6. Consolidation entre sites : une valeur n'est écrite que si elle vient d'un site du constructeur, ou si deux sites
     distincts s'accordent. Sinon elle reste en proposition. Le constructeur prime toujours.

Rien n'est écrit dans models.json sans --apply. Les variantes qui ont `verification_donnees` ne sont jamais retouchées.

Usage
  python src/enrich_datasheets.py --models audi_q4_etron --limit 1            # essai sur un modèle
  python src/enrich_datasheets.py --segment C --delay-min 30 --delay-max 90    # nuit complète
  python src/enrich_datasheets.py --apply                                      # écrit les valeurs confirmées
  python src/enrich_datasheets.py --provider brave|google|ddg|none ; --selftest
Variables d'environnement : BRAVE_API_KEY, GOOGLE_API_KEY + GOOGLE_CSE_ID, OLLAMA_BASE_URL, CARSCRAPPER_DATASHEET_MODEL.
"""
import argparse
import copy
import hashlib
import json
import math
import os
import random
import re
import signal
import statistics
import sys
import time
import unicodedata
import urllib.robotparser
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Dict, List, Literal, Optional, Tuple
from urllib.parse import parse_qs, quote_plus, unquote, urlparse

import requests
from bs4 import BeautifulSoup
from pydantic import BaseModel, Field

import paths

CACHE_DIR = paths.DATA_DIR / "datasheet_cache"
STATE_FILE = paths.DATA_DIR / "datasheets_state.json"
URLS_FILE = paths.DATA_DIR / "datasheet_urls.json"
REPORT_JSON = paths.OUTPUT_DIR / "datasheets_propositions.json"
REPORT_MD = paths.OUTPUT_DIR / "datasheets_propositions.md"
OLLAMA_URL = os.environ.get("OLLAMA_BASE_URL", "http://localhost:11434").rstrip("/")
OLLAMA_MODEL = os.environ.get("CARSCRAPPER_DATASHEET_MODEL", "qwen2.5:14b")
USER_AGENT = os.environ.get("CARSCRAPPER_UA", "Mozilla/5.0 (compatible; carscrapper-catalogue/1.0; usage personnel)")
MI_TO_KM = 1.609344
BLOCKED_DOMAINS = ("ev-database.org", "youtube.", "facebook.", "reddit.", "ebay.", "leboncoin.", "autoscout24.", "2ememain.",
                   "marktplaats.", "pinterest.", "tiktok.", "instagram.", "twitter.", "x.com", "amazon.", "wikipedia.org")
PREFERRED = ("auto-data.net", "arenaev.com", "evkx.net", "ultimatespecs.com", "cars-data.com", "carwow.", "autoevolution.com",
             "adac.de", "carfolio.com", "fleetnews.co.uk", "electrive.com")
MAKER_HINTS = ("press", "media", "mediacenter", "newsroom", "storyboard", "pressroom", "corporate")


# --------------------------------------------------------------------------- #
# Schéma des données extraites (validé par Pydantic)
# --------------------------------------------------------------------------- #
class Version(BaseModel):
  libelle: str = Field(description="nom de la version tel qu'écrit dans la page")
  annee_debut: Optional[int] = None
  annee_fin: Optional[int] = None
  batterie_utile_kwh: Optional[float] = Field(None, description="capacité NETTE / utile")
  batterie_brute_kwh: Optional[float] = Field(None, description="capacité BRUTE")
  puissance_kw: Optional[float] = None
  wltp_km: Optional[int] = None
  dc_max_kw: Optional[float] = Field(None, description="puissance maximale de recharge rapide continue")
  charge_10_80_min: Optional[int] = Field(None, description="minutes pour passer de 10 à 80 %")
  pompe_a_chaleur: Optional[Literal["serie", "option", "non"]] = None
  preuve_wltp: Optional[str] = Field(None, description="phrase copiée du texte qui donne le WLTP")
  preuve_charge: Optional[str] = Field(None, description="phrase copiée du texte qui donne la recharge")


class Fiche(BaseModel):
  versions: List[Version] = Field(default_factory=list)


NUM_FIELDS = ("batterie_utile_kwh", "batterie_brute_kwh", "puissance_kw", "wltp_km", "dc_max_kw", "charge_10_80_min")


# --------------------------------------------------------------------------- #
# Texte
# --------------------------------------------------------------------------- #
def norm(s: str) -> str:
  s = unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode().lower()
  return re.sub(r"[^a-z0-9]", "", s)


def html_to_markdown(html: str, max_chars: int = 14000) -> str:
  """HTML -> Markdown léger : titres, listes, tableaux (conservés), sans menus ni scripts ; centré sur les chiffres techniques."""
  soup = BeautifulSoup(html, "html.parser")
  for t in soup(["script", "style", "noscript", "nav", "footer", "header", "aside", "form", "svg", "iframe"]):
    t.decompose()
  lines: List[str] = []

  def cell(c) -> str:
    return re.sub(r"\s+", " ", c.get_text(" ")).replace("|", "/").strip()

  root = soup.body or soup
  for el in root.descendants:
    if getattr(el, "name", None) is None:
      continue
    if el.name in ("h1", "h2", "h3", "h4"):
      lines.append("\n" + "#" * int(el.name[1]) + " " + re.sub(r"\s+", " ", el.get_text(" ")).strip())
    elif el.name == "table":
      rows = [[cell(c) for c in tr.find_all(["th", "td"])] for tr in el.find_all("tr")]
      rows = [r for r in rows if any(r)]
      if rows:
        width = max(len(r) for r in rows)
        rows = [r + [""] * (width - len(r)) for r in rows]
        lines.append("")
        lines.append("| " + " | ".join(rows[0]) + " |")
        lines.append("|" + " --- |" * width)
        lines.extend("| " + " | ".join(r) + " |" for r in rows[1:])
        lines.append("")
        for sub in el.find_all(True):   # évite de reprendre le contenu du tableau en texte brut
          sub.attrs["data-vu"] = "1"
    elif el.name in ("p", "li") and not el.attrs.get("data-vu") and not el.find_parent("table"):
      txt = re.sub(r"\s+", " ", el.get_text(" ")).strip()
      if len(txt) > 3:
        lines.append(("- " if el.name == "li" else "") + txt)
  text = "\n".join(lines)
  text = re.sub(r"\n{3,}", "\n\n", text)
  if len(text) <= max_chars:
    return text
  keys = [m.start() for m in re.finditer(r"kWh|WLTP|autonomie|range|Reichweite|DC|charge|laad|recharge", text, re.I)]
  if not keys:
    return text[:max_chars]
  start = max(0, min(keys) - 500)
  return text[start:start + max_chars]


def nombre_dans_texte(valeur: float, texte: str) -> bool:
  """Le chiffre apparaît-il dans la page ? Tolère « 435 », « 61,7 », « 1 200 » et les miles (×1,609)."""
  t = re.sub(r"(?<=\d)[\s\u00a0\u202f](?=\d{3}\b)", "", texte)
  cands = {str(int(valeur)) if float(valeur).is_integer() else str(valeur)}
  if not float(valeur).is_integer():
    cands.add(str(valeur).replace(".", ","))
  else:
    cands |= {f"{int(valeur):,}".replace(",", ""), f"{int(valeur):,}"}
  if any(re.search(rf"(?<![\d.,]){re.escape(c)}(?![\d])", t) for c in cands):
    return True
  miles = valeur / MI_TO_KM   # page en miles
  return any(re.search(rf"(?<![\d.,]){m}(?![\d])", t) for m in {str(round(miles)), f"{miles:.1f}"})


def verifier_preuves(v: Version, texte: str) -> Tuple[Version, List[str]]:
  """Supprime les chiffres que la page ne contient pas ; efface les « preuves » qui ne sont pas des citations exactes."""
  rejets: List[str] = []
  plat = re.sub(r"\s+", " ", texte)
  d = v.model_copy()
  for f in NUM_FIELDS:
    val = getattr(d, f)
    if val is not None and not nombre_dans_texte(val, plat):
      rejets.append(f"{f}={val} absent de la page")
      setattr(d, f, None)
  for f in ("preuve_wltp", "preuve_charge"):
    p = getattr(d, f)
    if p and re.sub(r"\s+", " ", p).strip().lower() not in plat.lower():
      setattr(d, f, None)
  return d, rejets


# --------------------------------------------------------------------------- #
# Réseau poli, recherche, Ollama
# --------------------------------------------------------------------------- #
def now() -> float:
  return time.time()


class Politesse:
  """Délais aléatoires par domaine, plafond journalier, robots.txt, domaines mis de côté après un refus."""

  def __init__(self, delay_min: float, delay_max: float, max_requests: int, sleep: Callable[[float], None] = time.sleep):
    self.dmin, self.dmax, self.cap, self.sleep = delay_min, delay_max, max_requests, sleep
    self.last: Dict[str, float] = {}
    self.count = 0
    self.robots: Dict[str, urllib.robotparser.RobotFileParser] = {}
    self.state = json.loads(STATE_FILE.read_text(encoding="utf-8")) if STATE_FILE.exists() else {"bloques": {}, "requetes": {}}
    self.session = requests.Session()
    self.session.headers.update({"User-Agent": USER_AGENT, "Accept-Language": "fr,en;q=0.8"})
    CACHE_DIR.mkdir(parents=True, exist_ok=True)

  def save(self) -> None:
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    STATE_FILE.write_text(json.dumps(self.state, indent=1), encoding="utf-8")

  def requetes_aujourdhui(self) -> int:
    return self.state["requetes"].get(str(date.today()), 0)

  def domaine_bloque(self, dom: str) -> bool:
    until = self.state["bloques"].get(dom)
    return bool(until and datetime.fromisoformat(until) > datetime.now())

  def attendre(self, dom: str) -> None:
    wait = random.uniform(self.dmin, self.dmax) - (now() - self.last.get(dom, 0))
    if wait > 0:
      self.sleep(wait)

  def robots_ok(self, url: str) -> bool:
    p = urlparse(url)
    base = f"{p.scheme}://{p.netloc}"
    if base not in self.robots:
      rp = urllib.robotparser.RobotFileParser()
      try:
        r = self.session.get(base + "/robots.txt", timeout=20)
        rp.parse(r.text.splitlines() if r.status_code == 200 else [])
      except requests.RequestException:
        rp.parse([])
      self.robots[base] = rp
    return self.robots[base].can_fetch(USER_AGENT, url)

  def get(self, url: str, cache_days: int = 30) -> Optional[str]:
    """HTML de la page, ou None si elle est interdite / refusée / hors quota (la raison est imprimée)."""
    cache = CACHE_DIR / (hashlib.sha1(url.encode()).hexdigest() + ".html")
    if cache.exists() and now() - cache.stat().st_mtime < cache_days * 86400:
      return cache.read_text(encoding="utf-8")
    dom = urlparse(url).netloc.lower()
    if self.domaine_bloque(dom):
      print(f"   ⏭️  {dom} mis de côté jusqu'à {self.state['bloques'][dom][:16]}")
      return None
    if self.requetes_aujourdhui() >= self.cap or self.count >= self.cap:
      raise QuotaAtteint(f"plafond de {self.cap} requêtes atteint")
    if not self.robots_ok(url):
      print(f"   ⛔ robots.txt interdit {url}")
      return None
    self.attendre(dom)
    try:
      r = self.session.get(url, timeout=40)
    except requests.RequestException as e:
      print(f"   ⚠️ {url} : {e}")
      return None
    finally:
      self.last[dom] = now()
      self.count += 1
      self.state["requetes"][str(date.today())] = self.requetes_aujourdhui() + 1
      self.save()
    if r.status_code in (403, 429, 503) or re.search(r"captcha|are you a robot|access denied", r.text[:3000], re.I):
      self.state["bloques"][dom] = (datetime.now() + timedelta(hours=12)).isoformat()
      self.save()
      print(f"   🛑 {dom} refuse (HTTP {r.status_code}) : domaine mis de côté 12 h")
      return None
    if r.status_code != 200:
      print(f"   ⚠️ HTTP {r.status_code} sur {url}")
      return None
    cache.write_text(r.text, encoding="utf-8")
    return r.text


class QuotaAtteint(Exception):
  pass


def decoder_ddg(href: str) -> str:
  if "uddg=" in href:
    return unquote(parse_qs(urlparse(href if href.startswith("http") else "https:" + href).query).get("uddg", [""])[0])
  return href


def rechercher(requete: str, provider: str, pol: Politesse) -> List[str]:
  """Adresses de résultats.

  Ordre par défaut ('auto' / inconnu) : Tavily -> SearXNG -> Brave -> 'none'.
  DuckDuckGo HTML est retiré du flux principal (blocage anti-bot fréquent).
  """
  if provider == "none":
    return []

  tavily_key = os.environ.get("TAVILY_API_KEY")
  searxng_url = os.environ.get("SEARXNG_URL")  # ex. http://localhost:8080
  brave_key = os.environ.get("BRAVE_API_KEY")

  order = (
      ["tavily", "searxng", "brave"]
      if provider in ("auto", "ddg", "duckduckgo", "")
      else [provider]
  )

  pol.attendre("search")
  urls: List[str] = []
  try:
    for p in order:
      if p == "tavily" and tavily_key:
        r = pol.session.post(
            "https://api.tavily.com/search",
            json={"query": requete, "max_results": 10, "search_depth": "basic"},
            headers={
                "Authorization": f"Bearer {tavily_key}",
                "Content-Type": "application/json",
            },
            timeout=30,
        )
        r.raise_for_status()
        urls = [x["url"] for x in r.json().get("results", []) if x.get("url")]
        break

      if p == "searxng" and searxng_url:
        base = searxng_url.rstrip("/")
        r = pol.session.get(
            f"{base}/search",
            params={"q": requete, "format": "json"},
            timeout=30,
        )
        r.raise_for_status()
        data = r.json()
        urls = [
            x["url"]
            for x in data.get("results", [])[:10]
            if x.get("url")
        ]
        break

      if p == "brave" and brave_key:
        # 1000 req/mois gratuites, mais carte bancaire requise à l'activation.
        r = pol.session.get(
            "https://api.search.brave.com/res/v1/web/search",
            params={"q": requete, "count": 10},
            headers={
                "X-Subscription-Token": brave_key,
                "Accept": "application/json",
            },
            timeout=30,
        )
        r.raise_for_status()
        urls = [
            x["url"]
            for x in r.json().get("web", {}).get("results", [])
            if x.get("url")
        ]
        break

      if p == "google" and os.environ.get("GOOGLE_API_KEY") and os.environ.get("GOOGLE_CSE_ID"):
        # Custom Search JSON API : fermée aux nouveaux clients / migration avant le 1er janv. 2027.
        r = pol.session.get(
            "https://www.googleapis.com/customsearch/v1",
            params={
                "key": os.environ["GOOGLE_API_KEY"],
                "cx": os.environ["GOOGLE_CSE_ID"],
                "q": requete,
                "num": 10,
            },
            timeout=30,
        )
        r.raise_for_status()
        urls = [x["link"] for x in r.json().get("items", []) if x.get("link")]
        break
    else:
      print(
          "   ⚠️ Aucun fournisseur de recherche configuré "
          "(définissez TAVILY_API_KEY ou SEARXNG_URL, ou utilisez data/datasheet_urls.json)"
      )
      return []

  except (requests.RequestException, ValueError, KeyError) as e:
    print(f"   ⚠️ recherche « {requete} » : {e}")
    return []
  finally:
    pol.last["search"] = now()
  return urls



def est_constructeur(url: str, marque: str) -> bool:
  dom = urlparse(url).netloc.lower()
  b = norm(marque)
  return b in norm(dom) or (any(h in dom for h in MAKER_HINTS) and b in norm(url))


def filtrer_urls(urls: List[str], marque: str, max_sites: int) -> List[str]:
  vus, out = set(), []
  ok = [u for u in urls if u.startswith("http") and not any(b in urlparse(u).netloc.lower() for b in BLOCKED_DOMAINS)]
  ok.sort(key=lambda u: (0 if est_constructeur(u, marque) else (1 if any(p in u for p in PREFERRED) else 2)))
  for u in ok:
    dom = urlparse(u).netloc.lower().removeprefix("www.")
    if dom in vus:
      continue
    vus.add(dom)
    out.append(u)
  return out[:max_sites]


def prompt_extraction(marque: str, modele: str, markdown: str) -> str:
  return (
    f"Tu es un extracteur de données automatique. Le texte ci-dessous est une page web sur la voiture électrique {marque} {modele}.\n"
    "TÂCHE : lister les VERSIONS électriques de cette voiture que la page décrit, avec leurs caractéristiques.\n"
    "RÈGLES STRICTES :\n"
    "1. N'utilise que ce qui est ÉCRIT dans le texte. Si une valeur n'est pas écrite : null. Ne devine jamais, ne calcule jamais.\n"
    "2. Une version = une ligne de tableau ou un bloc de texte distinct. N'invente aucune version.\n"
    "3. batterie_utile_kwh = capacité nette / utile / usable ; batterie_brute_kwh = capacité brute / gross.\n"
    "4. wltp_km = autonomie WLTP combinée en km (convertis seulement les miles en km, x1,609).\n"
    "5. dc_max_kw = puissance maximale de recharge rapide en courant continu ; charge_10_80_min = durée de 10 à 80 % en minutes "
    "(ignore 0-100 % et les temps AC).\n"
    "6. pompe_a_chaleur : 'serie' si de série, 'option' si optionnelle, 'non' si absente, sinon null.\n"
    "7. preuve_wltp et preuve_charge : recopie MOT POUR MOT (160 caractères max) la phrase ou la ligne du texte qui donne le chiffre.\n"
    "8. Réponds UNIQUEMENT par un objet JSON conforme au schéma, sans commentaire.\n\n"
    f"=== TEXTE DE LA PAGE ===\n{markdown}\n=== FIN ===")


def appeler_ollama(prompt: str, model: str) -> Optional[Fiche]:
  for essai, fmt in enumerate((Fiche.model_json_schema(), "json")):
    try:
      r = requests.post(f"{OLLAMA_URL}/api/generate", timeout=600, json={
        "model": model, "prompt": prompt, "stream": False, "format": fmt,
        "options": {"temperature": 0, "seed": 7, "num_ctx": 16384}})
      r.raise_for_status()
      return Fiche.model_validate_json(r.json().get("response", "{}"))
    except (requests.RequestException, ValueError) as e:
      print(f"   ⚠️ Ollama (essai {essai + 1}) : {str(e)[:120]}")
  return None


# --------------------------------------------------------------------------- #
# Rapprochement avec le catalogue et consolidation
# --------------------------------------------------------------------------- #
def annees_generation(g: str) -> Optional[Tuple[int, int]]:
  m = re.search(r"(\d{4})\s*[-–]\s*(\d{4})", g or "")
  if m:
    return int(m.group(1)), int(m.group(2))
  m = re.search(r"(\d{4})\s*\+", g or "")
  return (int(m.group(1)), 2030) if m else None


def score_version(variant: Dict[str, Any], ver: Version) -> float:
  tech, s = variant["donnees_techniques"], 0.0
  batt = [b for b in (ver.batterie_utile_kwh, ver.batterie_brute_kwh) if b]
  if batt:
    d = min(abs(tech["batterie_utile_kwh"] - b) for b in batt)
    s += 3 if d <= 1.0 else (1 if d <= 2.5 else -4)
  pw = tech.get("puissance_moteur_kw")
  pws = [float(x) for x in (pw if isinstance(pw, list) else [pw]) if x]
  if pws and ver.puissance_kw:
    s += 3 if min(abs(p - ver.puissance_kw) for p in pws) <= 6 else -2
  gy = annees_generation(variant.get("generation", ""))
  if gy and ver.annee_debut:
    fin = ver.annee_fin or 2030
    ov = min(gy[1], fin) - max(gy[0], ver.annee_debut)
    s += 2 if ov >= 0 else (-1 if ov >= -1 else -3)
  lib = norm(ver.libelle)
  s += sum(1 for k in variant.get("mots_cles") or [] if norm(k) and norm(k) in lib)
  return s


def rapprocher(variants: List[Dict[str, Any]], versions: List[Version]) -> Dict[str, List[Tuple[float, Version]]]:
  """variante_id -> versions candidates (score ≥ 4, au plus 2 ; deux si leurs scores diffèrent de moins de 2)."""
  out: Dict[str, List[Tuple[float, Version]]] = {}
  for v in variants:
    sc = sorted(((score_version(v, ver), ver) for ver in versions), key=lambda x: -x[0])
    sc = [x for x in sc if x[0] >= 4]
    if not sc:
      continue
    out[v["variante_id"]] = [sc[0]] + ([sc[1]] if len(sc) > 1 and sc[0][0] - sc[1][0] < 2 else [])
  return out


TOLERANCE = {"wltp_km": 3, "dc_max_kw": 2, "charge_10_80_min": 1}
CHAMP_CATALOGUE = {"wltp_km": "autonomie_wltp_km", "dc_max_kw": "puissance_dc_max_kw", "charge_10_80_min": "temps_charge_10_80_min"}


def consolider(releves: List[Dict[str, Any]], tech: Dict[str, Any]) -> Dict[str, Any]:
  """releves : [{url, constructeur, ambigu, version(Version)}]. Décide champ par champ.

  statut : 'confirme' (écrit avec --apply), 'propose' (une seule source tierce), 'conflit' (sources en désaccord).
  Les relevés ambigus (deux versions possibles) ne comptent jamais comme confirmation."""
  res: Dict[str, Any] = {}
  for champ, tol in TOLERANCE.items():
    vals = [(getattr(r["version"], champ), r) for r in releves if getattr(r["version"], champ) is not None]
    if not vals:
      continue
    makers = [(v, r) for v, r in vals if r["constructeur"] and not r["ambigu"]]
    if makers:
      v = makers[0][0]
      res[champ] = {"statut": "confirme", "valeur": v, "sources": [makers[0][1]["url"]], "motif": "site constructeur"}
      continue
    sûrs = [(v, r) for v, r in vals if not r["ambigu"]]
    groupes: List[List[Tuple[float, Dict[str, Any]]]] = []
    for v, r in sûrs:
      for g in groupes:
        if abs(g[0][0] - v) <= tol:
          g.append((v, r))
          break
      else:
        groupes.append([(v, r)])
    if len(groupes) > 1:
      res[champ] = {"statut": "conflit", "valeurs": [{"valeur": g[0][0], "sources": [x[1]["url"] for x in g]} for g in groupes]}
      continue
    if groupes:
      g = groupes[0]
      domaines = {urlparse(x[1]["url"]).netloc for x in g}
      val = round(statistics.median(x[0] for x in g))
      res[champ] = ({"statut": "confirme", "valeur": val, "sources": [x[1]["url"] for x in g], "motif": f"{len(domaines)} sites concordent"}
                    if len(domaines) >= 2 else {"statut": "propose", "valeur": val, "sources": [g[0][1]["url"]], "motif": "une seule source"})
    else:
      res[champ] = {"statut": "propose", "valeurs_ambigues": [v for v, _ in vals], "sources": [r["url"] for _, r in vals],
                    "motif": "version ambiguë sur la page"}
  return res


def recompute(variant: Dict[str, Any], segment: str) -> None:
  from algorithme_simulation_humaine import simuler_variante
  t = variant["donnees_techniques"]
  t["conso_wltp_theorique_kwh_100km"] = round(t["batterie_utile_kwh"] / t["autonomie_wltp_km"] * 100, 2)
  t["puissance_charge_moyenne_10_80_kw"] = round(0.7 * t["batterie_utile_kwh"] / (t["temps_charge_10_80_min"] / 60), 1)
  variant["simulation_humaine_1000km"] = simuler_variante(
    t["batterie_utile_kwh"], t["conso_wltp_theorique_kwh_100km"], t["temps_charge_10_80_min"], segment,
    ratio_autoroute_130=t.get("ratio_autoroute_130"))


def appliquer(variant: Dict[str, Any], segment: str, decision: Dict[str, Any]) -> List[str]:
  """Écrit les champs confirmés ; renvoie la liste des champs modifiés ou confirmés (variante marquée vérifiée si ≥ 1)."""
  ok = {c: d for c, d in decision.items() if d["statut"] == "confirme"}
  if not ok:
    return []
  tech = variant["donnees_techniques"]
  notes = []
  for c, d in ok.items():
    cat = CHAMP_CATALOGUE[c]
    val = int(d["valeur"]) if float(d["valeur"]).is_integer() else d["valeur"]
    if tech[cat] != val:
      notes.append(f"{cat} {tech[cat]} → {val}")
      tech[cat] = val
    else:
      notes.append(f"{cat} {tech[cat]} (confirmé)")
  recompute(variant, segment)
  urls = sorted({u for d in ok.values() for u in d["sources"]})
  variant["verification_donnees"] = {
    "source": " ; ".join(urls), "date": f"{date.today():%d/%m/%Y}",
    "source_type": "fiches techniques web (" + ("constructeur" if any("constructeur" in d["motif"] for d in ok.values()) else "recoupement de sites") + ")",
    "champs_verifies": " ; ".join(notes)}
  return notes


# --------------------------------------------------------------------------- #
# Programme principal
# --------------------------------------------------------------------------- #
def a_traiter(catalog: Dict[str, Any], segments: List[str], models: Optional[List[str]], force: bool):
  for brand in catalog["catalogue_filtrage"]:
    for model in brand["modeles"]:
      if model["segment"] not in segments or (models and model["id"] not in models):
        continue
      todo = [v for v in model["variantes"] if force or not v.get("verification_donnees")]
      if todo:
        yield brand, model, todo


import io
from pypdf import PdfReader  # pip install pypdf


def _extraire_texte_pdf(data: bytes) -> str:
  reader = PdfReader(io.BytesIO(data))
  return "\n\n".join((p.extract_text() or "") for p in reader.pages).strip()


def _telecharger_contenu(pol: Politesse, url: str) -> tuple[Optional[str], str]:
  """Retourne (texte_markdown_ou_pdf, statut)."""
  est_pdf_url = url.lower().split("?", 1)[0].endswith(".pdf")
  try:
    r = pol.session.get(url, timeout=30, allow_redirects=True)
    if r.status_code != 200:
      return None, f"http_{r.status_code}"
    ctype = (r.headers.get("Content-Type") or "").lower()
    if est_pdf_url or "application/pdf" in ctype or r.content.startswith(b"%PDF"):
      texte = _extraire_texte_pdf(r.content)
      if len(texte) < 200:
        return None, "pdf_vide_ou_scanne"
      return texte, "ok_pdf"
    md = html_to_markdown(r.text)
    if len(md) < 200:
      return None, "html_vide_ou_js"
    return md, "ok_html"
  except requests.RequestException as e:
    return None, f"erreur_reseau:{type(e).__name__}"
  except Exception as e:
    return None, f"erreur_extraction:{type(e).__name__}"


def lire_page(pol: Politesse, url: str, marque: str, modele: str, llm: Callable[[str], Optional[Fiche]]) -> Optional[Dict[str, Any]]:
  cache_ia = CACHE_DIR / (hashlib.sha1(f"{url}|{marque}|{modele}".encode()).hexdigest() + ".json")
  if cache_ia.exists():
    return json.loads(cache_ia.read_text(encoding="utf-8"))

  md, statut = _telecharger_contenu(pol, url)
  if not md:
    print(f"   ⚠️ {statut} sur {url}")
    return None

  fiche = llm(prompt_extraction(marque, modele, md))
  if not fiche:
    return None
  versions, rejets = [], []
  for v in fiche.versions:
    v2, rj = verifier_preuves(v, md)
    versions.append(v2.model_dump())
    rejets += [f"{v.libelle} : {x}" for x in rj]
  out = {"url": url, "constructeur": est_constructeur(url, marque), "versions": versions, "rejets": rejets}
  cache_ia.write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
  return out



def _lire_page_sure(pol, url: str, marque: str, nom: str, llm) -> tuple[Optional[Dict[str, Any]], str]:
  """Retourne (page_ou_None, statut) pour piloter le rebond."""
  try:
    page = lire_page(pol, url, marque, nom, llm)
  except requests.HTTPError as e:
    code = e.response.status_code if e.response is not None else 0
    return None, f"http_{code}"
  except requests.RequestException:
    return None, "erreur_reseau"

  if not page:
    return None, "vide_ou_404"
  if not page.get("versions") and not page.get("rejets"):
    return None, "sans_donnees"
  return page, "ok"


def traiter_modele(brand, model, todo, args, pol, llm, urls_manuelles) -> Dict[str, Any]:
  marque, nom = brand["marque_nom"], model["nom_canonique"].split("/")[0].strip()
  manuelles = list(urls_manuelles.get(model["id"], []))

  brutes = list(manuelles)
  if len(brutes) < args.max_sites and args.provider != "none":
    requetes = (
        f"{marque} {nom} datasheet",
        f"{marque} {nom} fiche technique autonomie WLTP batterie",
        f"{marque} {nom} specifications kWh WLTP",  # requête de secours si besoin
    )
    for q in requetes:
      brutes += rechercher(q, args.provider, pol)
      # Si on a déjà un bon vivier filtré, inutile de cramer du quota sur la 3e requête
      if len(filtrer_urls(brutes, marque, args.max_sites * 3)) >= args.max_sites * 3:
        break

  # File prioritaire : manuelles d'abord, puis candidats filtrés sans troncature prématurée
  candidats = filtrer_urls(brutes, marque, args.max_sites * 4)
  file_urls: List[str] = []
  vues = set()
  for u in manuelles + candidats:
    cle = u.rstrip("/").lower()
    if cle not in vues:
      vues.add(cle)
      file_urls.append(u)

  max_pages_ok = args.max_sites
  max_tentatives = max(args.max_sites * 3, len(manuelles) + args.max_sites)
  pages: List[Dict[str, Any]] = []
  sites_ok: List[str] = []
  tentatives = 0

  for u in file_urls:
    if len(pages) >= max_pages_ok or tentatives >= max_tentatives:
      break
    tentatives += 1
    page, statut = _lire_page_sure(pol, u, marque, nom, llm)
    if page:
      pages.append(page)
      sites_ok.append(u)
    else:
      print(f"  ↪ rebond après {u} ({statut})")

  # Dernier filet : si aucune page exploitable n'a été trouvée, retenter les domaines
  # restants au-delà de max_tentatives (utile quand les 10 premiers liens sont des portails JS).
  if not pages and len(file_urls) > max_tentatives:
    for u in file_urls[max_tentatives:max_tentatives + args.max_sites]:
      page, _ = _lire_page_sure(pol, u, marque, nom, llm)
      if page:
        pages.append(page)
        sites_ok.append(u)
        break

  print(f"  sites retenus : {[urlparse(u).netloc for u in sites_ok]}")

  releves_par_variante: Dict[str, List[Dict[str, Any]]] = {v["variante_id"]: [] for v in todo}
  rejets: List[str] = []
  for p in pages:
    rejets += p["rejets"]
    versions = [Version(**v) for v in p["versions"]]
    for vid, cands in rapprocher(todo, versions).items():
      for s, ver in cands:
        releves_par_variante[vid].append({
            "url": p["url"],
            "constructeur": p["constructeur"],
            "ambigu": len(cands) > 1,
            "version": ver,
            "score": s,
        })

  out = {"sites": sites_ok, "variantes": {}, "rejets": rejets}
  for v in todo:
    rel = releves_par_variante[v["variante_id"]]
    out["variantes"][v["variante_id"]] = {
        "releves": [
            {
                "url": r["url"],
                "ambigu": r["ambigu"],
                "score": r["score"],
                "libelle": r["version"].libelle,
                **{
                    c: getattr(r["version"], c)
                    for c in ("batterie_utile_kwh", "puissance_kw", "wltp_km", "dc_max_kw", "charge_10_80_min")
                },
            }
            for r in rel
        ],
        "decision": consolider(rel, v["donnees_techniques"]) if rel else {},
    }
  return out

def rendre_md(rapport: Dict[str, Any]) -> str:
  L = [f"# Fiches techniques web : propositions ({rapport['date']})", ""]
  for mid, m in rapport["modeles"].items():
    L += [f"## {mid}", f"Sites lus : {', '.join(m['sites']) or 'aucun'}", ""]
    for vid, v in m["variantes"].items():
      if not v["releves"]:
        L.append(f"- **{vid}** : aucune version correspondante trouvée")
        continue
      L.append(f"- **{vid}**")
      for champ, d in v["decision"].items():
        if d["statut"] == "conflit":
          L.append(f"  - ⚠️ {champ} : CONFLIT " + " | ".join(f"{x['valeur']} ({', '.join(urlparse(s).netloc for s in x['sources'])})" for x in d["valeurs"]))
        else:
          val = d.get("valeur", d.get("valeurs_ambigues"))
          L.append(f"  - {'✅' if d['statut'] == 'confirme' else '❔'} {champ} : {val} ({d['motif']}) {', '.join(urlparse(s).netloc for s in d['sources'])}")
      amb = [r for r in v["releves"] if r["ambigu"]]
      if amb:
        L.append("  - versions ambiguës : " + " ou ".join(f"« {r['libelle']} » ({urlparse(r['url']).netloc})" for r in amb))
    if m["rejets"]:
      L.append(f"\n_Chiffres rejetés car absents de la page : {len(m['rejets'])}_ ")
    L.append("")
  return "\n".join(L)


def run(args: argparse.Namespace, llm: Optional[Callable[[str], Optional[Fiche]]] = None, sleep: Callable[[float], None] = time.sleep) -> int:
  catalog = json.loads(paths.CATALOG.read_text(encoding="utf-8"))
  pol = Politesse(args.delay_min, args.delay_max, args.max_requests, sleep)
  llm = llm or (lambda p: appeler_ollama(p, args.model))
  urls_manuelles = json.loads(URLS_FILE.read_text(encoding="utf-8")) if URLS_FILE.exists() else {}
  rapport: Dict[str, Any] = {"date": str(date.today()), "modeles": {}}
  arret = {"oui": False}
  signal.signal(signal.SIGINT, lambda *a: arret.update(oui=True) or print("\n⏹️  arrêt demandé : fin du modèle en cours…"))
  liste = list(a_traiter(catalog, [s.strip() for s in args.segment.split(",")], args.models.split(",") if args.models else None, args.force))
  if args.limit:
    liste = liste[:args.limit]
  print(f"{len(liste)} modèle(s) à traiter")
  try:
    for brand, model, todo in liste:
      if arret["oui"]:
        break
      print(f"▶ {model['id']} ({len(todo)} variante(s) non sourcée(s))")
      rapport["modeles"][model["id"]] = traiter_modele(brand, model, todo, args, pol, llm, urls_manuelles)
      REPORT_JSON.parent.mkdir(parents=True, exist_ok=True)
      REPORT_JSON.write_text(json.dumps(rapport, ensure_ascii=False, indent=1, default=str), encoding="utf-8")   # reprise possible
  except QuotaAtteint as e:
    print(f"⏸️  {e} : relancez demain, le cache évite de tout refaire")
  REPORT_MD.write_text(rendre_md(rapport), encoding="utf-8")
  print(f"Rapport : {REPORT_MD}")
  if args.apply:
    by_id = {v["variante_id"]: (m["segment"], v) for b in catalog["catalogue_filtrage"] for m in b["modeles"] for v in m["variantes"]}
    n = 0
    for m in rapport["modeles"].values():
      for vid, info in m["variantes"].items():
        seg, var = by_id[vid]
        if info["decision"] and appliquer(var, seg, info["decision"]):
          n += 1
    if n:
      paths.CATALOG.write_bytes(json.dumps(catalog, ensure_ascii=False, indent=2).replace("\n", "\r\n").encode("utf-8"))
    print(f"{n} variante(s) mise(s) à jour dans {paths.CATALOG.name}")
  return 0


# --------------------------------------------------------------------------- #
# Tests hors réseau
# --------------------------------------------------------------------------- #
_HTML = """<html><body><nav>Menu</nav><h1>Hyundai Ioniq 3 datasheet</h1>
<table><tr><th>Version</th><th>Battery (net)</th><th>Power</th><th>WLTP</th><th>DC 10-80%</th></tr>
<tr><td>Ioniq 3 Standard</td><td>42 kWh</td><td>84 kW</td><td>350 km</td><td>25 min</td></tr>
<tr><td>Ioniq 3 Long Range</td><td>61 kWh</td><td>99 kW</td><td>496 km</td><td>29 min</td></tr></table>
<p>Fast charging up to 187 kW, 10-80% in 29 minutes.</p></body></html>"""


def _variant(vid, batt, wltp, kw, mc=(), gen="2026+", t=29, dc=187):
  return {"variante_id": vid, "generation": gen, "mots_cles": list(mc), "donnees_techniques": {
    "batterie_utile_kwh": batt, "autonomie_wltp_km": wltp, "puissance_dc_max_kw": dc, "temps_charge_10_80_min": t,
    "puissance_moteur_kw": kw, "conso_wltp_theorique_kwh_100km": round(batt / wltp * 100, 2), "puissance_charge_moyenne_10_80_kw": 100}}


def selftest() -> int:
  ok = True

  def check(name: str, cond: bool) -> None:
    nonlocal ok
    print(("✅ " if cond else "❌ ") + name)
    ok &= bool(cond)
  md = html_to_markdown(_HTML)
  check("tableau converti en Markdown", "| Ioniq 3 Long Range | 61 kWh | 99 kW | 496 km | 29 min |" in md)
  check("menu supprimé", "Menu" not in md)
  check("chiffre présent dans la page accepté", nombre_dans_texte(496, md) and nombre_dans_texte(61.0, md))
  check("chiffre inventé rejeté", not nombre_dans_texte(612, md))
  check("miles reconnus (300 mi ≈ 483 km)", nombre_dans_texte(483, "range 300 mi"))
  v = Version(libelle="Ioniq 3 Long Range", batterie_utile_kwh=61, wltp_km=499, dc_max_kw=187, charge_10_80_min=29,
              preuve_wltp="Ioniq 3 Long Range | 61 kWh | 99 kW | 496 km", preuve_charge="phrase inventée")
  v2, rj = verifier_preuves(v, md)
  check("WLTP 499 absent de la page : effacé", v2.wltp_km is None and any("wltp_km" in x for x in rj))
  check("DC 187 présent : conservé", v2.dc_max_kw == 187)
  check("fausse citation effacée, vraie conservée", v2.preuve_charge is None and v2.preuve_wltp is not None)
  vars_ = [_variant("std", 42.0, 350, 84, ["standard"]), _variant("lr", 61.0, 480, 99, ["long range"])]
  versions = [Version(libelle="Ioniq 3 Standard", batterie_utile_kwh=42, puissance_kw=84, wltp_km=350),
              Version(libelle="Ioniq 3 Long Range", batterie_utile_kwh=61, puissance_kw=99, wltp_km=496)]
  r = rapprocher(vars_, versions)
  check("rapprochement par batterie et puissance", r["std"][0][1].wltp_km == 350 and r["lr"][0][1].wltp_km == 496)
  amb = rapprocher([_variant("x", 61.0, 480, 99)], [Version(libelle="A", batterie_utile_kwh=61, puissance_kw=99),
                                                       Version(libelle="B", batterie_utile_kwh=61.5, puissance_kw=100)])
  check("deux versions proches : les deux possibilités sont gardées", len(amb["x"]) == 2)

  def rel(url, w, maker=False, ambigu=False):
    return {"url": url, "constructeur": maker, "ambigu": ambigu, "version": Version(libelle="v", wltp_km=w)}
  t = vars_[1]["donnees_techniques"]
  d = consolider([rel("https://a.com/x", 496), rel("https://b.com/y", 497)], t)
  check("deux sites concordants : confirmé", d["wltp_km"]["statut"] == "confirme")
  d = consolider([rel("https://a.com/x", 496)], t)
  check("un seul site tiers : simple proposition", d["wltp_km"]["statut"] == "propose")
  d = consolider([rel("https://a.com/x", 496), rel("https://b.com/y", 520)], t)
  check("sites en désaccord : conflit, rien d'écrit", d["wltp_km"]["statut"] == "conflit")
  d = consolider([rel("https://a.com/x", 496), rel("https://hyundai.com/press", 480, maker=True)], t)
  check("le constructeur prime", d["wltp_km"]["statut"] == "confirme" and d["wltp_km"]["valeur"] == 480)
  d = consolider([rel("https://a.com/x", 496, ambigu=True), rel("https://b.com/y", 496, ambigu=True)], t)
  check("relevés ambigus : jamais confirmés", d["wltp_km"]["statut"] == "propose")
  check("domaines bloqués et préférés", filtrer_urls(["https://ev-database.org/car/1", "https://www.auto-data.net/x", "https://blog.fr/y", "https://auto-data.net/z"], "Hyundai", 4)
        == ["https://www.auto-data.net/x", "https://blog.fr/y"])
  check("site constructeur reconnu", est_constructeur("https://www.hyundai.com/be/ioniq3", "Hyundai") and not est_constructeur("https://blog.fr", "Hyundai"))
  cat_v = copy.deepcopy(vars_[1]); cat_v["donnees_techniques"].update({"ratio_autoroute_130": 1.4})
  decision = consolider([rel("https://a.com/x", 496), rel("https://b.com/y", 497)], cat_v["donnees_techniques"])
  notes = appliquer(cat_v, "C", decision)
  check("application : valeur écrite et variante marquée", cat_v["donnees_techniques"]["autonomie_wltp_km"] in (496, 497) and "verification_donnees" in cat_v and notes)
  check("simulation recalculée", "simulation_humaine_1000km" in cat_v)
  cat = {"catalogue_filtrage": [{"marque_id": "h", "marque_nom": "Hyundai", "modeles": [{"id": "m", "segment": "C", "nom_canonique": "Ioniq 3",
         "variantes": [dict(vars_[0], verification_donnees={"source": "x"}), vars_[1]]}]}]}
  check("variantes déjà sourcées ignorées", [v["variante_id"] for _, _, tv in a_traiter(cat, ["C"], None, False) for v in tv] == ["lr"])
  print("Tous les tests passent." if ok else "ÉCHEC")
  return 0 if ok else 1


def main(argv: Optional[List[str]] = None) -> int:
  ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
  ap.add_argument("--segment", default="C")
  ap.add_argument("--models", help="id_modele séparés par des virgules")
  ap.add_argument("--limit", type=int)
  ap.add_argument("--provider", default="ddg", choices=("ddg", "brave", "google", "none"))
  ap.add_argument("--max-sites", type=int, default=4, help="sites lus par modèle")
  ap.add_argument("--delay-min", type=float, default=30.0)
  ap.add_argument("--delay-max", type=float, default=90.0)
  ap.add_argument("--max-requests", type=int, default=200, help="plafond de pages téléchargées par jour")
  ap.add_argument("--model", default=OLLAMA_MODEL)
  ap.add_argument("--force", action="store_true")
  ap.add_argument("--apply", action="store_true")
  ap.add_argument("--selftest", action="store_true")
  args = ap.parse_args(argv)
  return selftest() if args.selftest else run(args)


if __name__ == "__main__":
  sys.exit(main())
