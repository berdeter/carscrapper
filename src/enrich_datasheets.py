"""Complète models.json depuis des fiches techniques trouvées sur le web (sans EV Database).

Chaîne de traitement : téléchargements poliments entrelacés avec l'IA locale (qui couvre l'attente) :
  1. Pour chaque modèle ayant des variantes non sourcées : on cherche « <marque> <modèle> datasheet » (et « fiche technique »)
     via l'API Tavily (TAVILY_API_KEY), et/ou on lit les
     adresses que vous avez notées dans data/datasheet_urls.json  {"id_modele": ["https://…", …]}.
  2. Chaque page est téléchargée poliment (robots.txt, délai minimal `--min-interval` par domaine, plafond journalier,
     cache binaire, arrêt du domaine au premier refus), bornée puis convertie en Markdown (tableaux conservés).
  3. Ollama lit le Markdown avec un prompt directif et renvoie du JSON validé par Pydantic : la liste des VERSIONS de la page.
  4. Garde-fou anti-invention : tout chiffre qui n'apparaît pas dans le texte de la page est rejeté.
  5. Les versions sont rapprochées des variantes du catalogue (batterie, puissance, années, mots-clés). Doute : les deux
     possibilités sont notées dans le rapport.
  6. Consolidation entre sites : une valeur n'est écrite que si elle vient d'un site du constructeur, ou si deux sites
     distincts s'accordent. Sinon elle reste en proposition. Le constructeur prime toujours.

Rien n'est écrit dans models.json sans --apply. Les champs confirmés sont mémorisés dans `verification_champs` ;
une variante n'a `verification_donnees` (et n'est plus jamais retouchée) que lorsqu'ils le sont tous.

Usage
  python src/enrich_datasheets.py --models audi_q4_etron --limit 1       # essai sur un modèle
  python src/enrich_datasheets.py --segment C --min-interval 5           # nuit complète
  python src/enrich_datasheets.py --apply                                # écrit les valeurs confirmées
  python src/enrich_datasheets.py --apply-choices                        # applique les choix annotés dans le .md
  python src/enrich_datasheets.py --selftest
Variables d'environnement : TAVILY_API_KEY, OLLAMA_BASE_URL, CARSCRAPPER_DATASHEET_MODEL.

Les propositions d'ajout / suppression sont écrites dans output/datasheets_propositions.md avec des identifiants
stables ; l'utilisateur annote « Ajouter », « Supprimer » ou « Ignorer », puis --apply-choices relit ces choix
(regex, puis LLM en secours) sans jamais laisser le LLM inventer une variante ou une valeur.
"""
import argparse
import bisect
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
from urllib.parse import urlparse

import requests
from bs4 import BeautifulSoup
from pydantic import BaseModel, Field

import browser_fetch
import paths

CACHE_DIR = paths.DATA_DIR / "datasheet_cache"
STATE_FILE = paths.DATA_DIR / "datasheets_state.json"
URLS_FILE = paths.DATA_DIR / "datasheet_urls.json"
REPORT_JSON = paths.OUTPUT_DIR / "datasheets_propositions.json"
REPORT_MD = paths.OUTPUT_DIR / "datasheets_propositions.md"
CHOICES_JSON = paths.OUTPUT_DIR / "datasheets_choices.json"
OLLAMA_URL = os.environ.get("OLLAMA_BASE_URL", "http://localhost:11434").rstrip("/")
OLLAMA_MODEL = os.environ.get("CARSCRAPPER_DATASHEET_MODEL", "qwen2.5:14b")
USER_AGENT = os.environ.get("CARSCRAPPER_UA", "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                            "(KHTML, like Gecko) Chrome/141.0.0.0 Safari/537.36")
ENTETES = {"User-Agent": USER_AGENT, "Accept-Language": "fr-BE,fr;q=0.9,en;q=0.7",
           "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,application/pdf,*/*;q=0.8"}
REFUS_PAGE = re.compile(r"captcha|are you a robot|access denied", re.I)
MODES_NAVIGATEUR = {"off": (), "headless": (True,), "visible": (False,), "auto": (True, False)}  # valeurs = headless
MI_TO_KM = 1.609344
MIN_INTERVAL = 5.0
GLOBAL_INTERVAL = 2.0
MAX_PAGE_CHARS = 28000
PROMPT_VERSION = "v5"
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


def html_to_markdown(html: str, max_chars: Optional[int] = MAX_PAGE_CHARS) -> str:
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
  return bornier_texte(text, max_chars) if max_chars else text


def bornier_texte(texte: str, max_chars: int = MAX_PAGE_CHARS) -> str:
  """Fenêtre bornée autour de la zone la plus dense en chiffres techniques (PDF longs)."""
  if len(texte) <= max_chars:
    return texte
  keys = [m.start() for m in re.finditer(
      r"kWh|WLTP|Reichweite|range|autonomie|DC|charge|10\s*[-–]\s*80|Peak electrical|Leistung|\bkW\b|mol", texte, re.I)]
  if not keys:
    return texte[:max_chars]
  debut, meilleur = 0, -1
  for k in keys:
    s = max(0, min(k - max_chars // 3, len(texte) - max_chars))
    hits = bisect.bisect_right(keys, s + max_chars) - bisect.bisect_left(keys, s)
    if hits > meilleur:
      debut, meilleur = s, hits
  return texte[debut:debut + max_chars]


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


def corriger_puissance(valeur: float, texte: str) -> float:
  """Convertit en kW un nombre que la page ne donne qu'en chevaux (« 213HP » -> 157)."""
  nombre = rf"(?<![\d.,]){re.escape(f'{valeur:g}')}(?:[.,]0)?\s*"
  if re.search(nombre + r"(?i:kw)(?![a-zA-Z])", texte):
    return valeur
  # KM (slovène), KS (croate) et CP (roumain) en majuscules seulement : « km » est une distance
  if re.search(nombre + r"(?:(?i:hp|bhp|ps|ch|cv|pk)|KM|KS|CP)(?![a-zA-Z])", texte):
    return float(round(valeur * 0.7355))  # les « HP » des fiches européennes sont des chevaux métriques
  return valeur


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
  if d.puissance_kw is not None:
    d.puissance_kw = corriger_puissance(d.puissance_kw, plat)
  for f in ("preuve_wltp", "preuve_charge"):
    p = getattr(d, f)
    if not p:
      continue
    p = re.sub(r"\s+", " ", p).strip()
    bas = p.lower()
    if p.lower() not in plat.lower() or re.search(r"\bnull\b|pas de donn|n/?a\b|k\. a\.", bas):
      setattr(d, f, None)
      rejets.append(f"{f} : citation invalide « {p[:60]} »")
    elif f == "preuve_wltp" and not re.search(r"\bkm\b|\bmi\b|\(mi\)|\bmeilen\b", bas):
      setattr(d, f, None)
      rejets.append(f"{f} : pas une autonomie en km (« {p[:60]} »)")
  return d, rejets


# --------------------------------------------------------------------------- #
# Réseau poli, recherche, Ollama
# --------------------------------------------------------------------------- #
def now() -> float:
  return time.time()


class Politesse:
  """Délai minimal entre requêtes (l'IA locale couvre l'attente), plafond journalier, robots.txt, cache binaire."""

  def __init__(self, min_interval: float, max_requests: int, sleep: Callable[[float], None] = time.sleep,
               navigateur: str = "off"):
    self.navigateur = navigateur
    self.min_interval, self.cap, self.sleep = min_interval, max_requests, sleep
    self.last: Dict[str, float] = {}
    self.last_global = 0.0
    self.attente_totale = 0.0
    self.count = 0
    self.robots: Dict[str, urllib.robotparser.RobotFileParser] = {}
    self.state = json.loads(STATE_FILE.read_text(encoding="utf-8")) if STATE_FILE.exists() else {"bloques": {}, "requetes": {}}
    self.session = requests.Session()
    self.session.headers.update(ENTETES)
    CACHE_DIR.mkdir(parents=True, exist_ok=True)

  def save(self) -> None:
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    STATE_FILE.write_text(json.dumps(self.state, indent=1), encoding="utf-8")

  def requetes_aujourdhui(self) -> int:
    return self.state["requetes"].get(str(date.today()), 0)

  def domaine_bloque(self, dom: str) -> bool:
    until = self.state["bloques"].get(dom)
    return bool(until and datetime.fromisoformat(until) > datetime.now())

  def attendre(self, dom: str, force: Optional[float] = None) -> float:
    """Temps dormi : comble min_interval depuis la dernière requête au domaine (et GLOBAL_INTERVAL globalement)."""
    cible = max(self.min_interval, force or 0.0) if dom != "search" else 2.0
    wait = max(cible - (now() - self.last.get(dom, 0)),
               min(GLOBAL_INTERVAL, cible) - (now() - self.last_global), 0.0)
    if wait > 0:
      self.sleep(wait)
      self.attente_totale += wait
    return wait

  def marquer(self, dom: str) -> None:
    self.last[dom] = now()
    self.last_global = self.last[dom]
    self.count += 1
    self.state["requetes"][str(date.today())] = self.requetes_aujourdhui() + 1
    self.save()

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

  def get_bytes(self, url: str, cache_days: int = 30) -> Tuple[Optional[bytes], str]:
    """(contenu brut, raison). Met en cache en binaire ; ignore les anciens caches PDF corrompus en texte."""
    h = hashlib.sha1(url.encode()).hexdigest()
    cache = CACHE_DIR / (h + ".bin")
    if cache.exists() and now() - cache.stat().st_mtime < cache_days * 86400:
      return cache.read_bytes(), "cache"
    ancien = CACHE_DIR / (h + ".html")
    if ancien.exists() and ancien.read_bytes()[:4] == b"%PDF":
      ancien.unlink()
    dom = urlparse(url).netloc.lower()
    if self.domaine_bloque(dom):
      print(f"   ⏭️  {dom} mis de côté jusqu'à {self.state['bloques'][dom][:16]}")
      return None, "domaine_bloque"
    if self.requetes_aujourdhui() >= self.cap or self.count >= self.cap:
      raise QuotaAtteint(f"plafond de {self.cap} requêtes atteint")
    if not self.robots_ok(url):
      print(f"   ⛔ robots.txt interdit {url}")
      return None, "robots_interdit"
    self.attendre(dom)
    contenu, code, refus = None, 0, False
    try:
      r = self.session.get(url, timeout=40, allow_redirects=True)
      contenu, code = r.content, r.status_code
      refus = code in (403, 429, 503) or (code == 200 and bool(REFUS_PAGE.search(r.text[:3000])))
    except requests.RequestException as e:
      print(f"   ⚠️ {url} : {e}")
    finally:
      self.marquer(dom)
    # 429 = trop de requêtes : on n'insiste pas avec un navigateur
    if code != 429 and (refus or code == 0):
      data = self.via_navigateur(url)
      if data is not None:
        cache.write_bytes(data)
        return data, "ok_navigateur"
    if refus:
      self.state["bloques"][dom] = (datetime.now() + timedelta(hours=12)).isoformat()
      self.save()
      print(f"   🛑 {dom} refuse (HTTP {code}) : domaine mis de côté 12 h")
      return None, f"http_{code}"
    if code == 0:
      return None, "erreur_reseau"
    if code != 200:
      print(f"   ⚠️ HTTP {code} sur {url}")
      return None, f"http_{code}"
    cache.write_bytes(contenu)
    return contenu, "ok"

  def via_navigateur(self, url: str) -> Optional[bytes]:
    """Essaie Playwright selon le mode choisi ; None si rien d'exploitable."""
    dom = urlparse(url).netloc.lower()
    for headless in MODES_NAVIGATEUR[self.navigateur]:
      self.attendre(dom)
      data, code = browser_fetch.telecharger(url, headless)
      self.marquer(dom)
      if data is not None and code == 200 and (data.startswith(b"%PDF") or not REFUS_PAGE.search(
          html_to_markdown(data.decode("utf-8", errors="replace"), 3000))):
        print(f"   🌐 lu avec le navigateur {'invisible' if headless else 'visible'}")
        return data
      if code in (404, 410, 429):
        break
    return None

  def get(self, url: str, cache_days: int = 30) -> Optional[str]:
    data, _ = self.get_bytes(url, cache_days)
    return data.decode("utf-8", errors="replace") if data is not None else None


class QuotaAtteint(Exception):
  pass


def rechercher(requete: str, pol: Politesse, max_results: int = 10) -> List[str]:
  """Adresses de résultats via l'API Tavily (TAVILY_API_KEY)."""
  tavily_key = os.environ.get("TAVILY_API_KEY")
  if not tavily_key:
    print("   ⚠️ TAVILY_API_KEY absente : utilisez data/datasheet_urls.json")
    return []

  pol.attendre("search")
  try:
    r = pol.session.post(
        "https://api.tavily.com/search",
        json={"query": requete, "max_results": max_results, "search_depth": "basic"},
        headers={
            "Authorization": f"Bearer {tavily_key}",
            "Content-Type": "application/json",
        },
        timeout=30,
    )
    r.raise_for_status()
    return [x["url"] for x in r.json().get("results", []) if x.get("url")]
  except (requests.RequestException, ValueError, KeyError) as e:
    print(f"   ⚠️ recherche « {requete} » : {e}")
    return []
  finally:
    pol.last["search"] = now()



def est_constructeur(url: str, marque: str) -> bool:
  """ford.com, nissannews.com, audi-mediacenter.com : oui ; ford-troyes.amplitude-auto.com : non."""
  labels = urlparse(url).netloc.lower().split(":")[0].split(".")
  i = -3 if len(labels) > 2 and labels[-2] in ("com", "co", "org", "net") else -2
  nom = norm(labels[i]) if len(labels) >= -i else ""
  b = norm(marque)
  suffixes = ("", "official", "mediacenter", "mediadrive", "media", "newsroom", "news", "group", "automotive",
              "motor", "cdn", "press", "auto")
  return bool(b) and nom.startswith(b) and nom[len(b):] in suffixes


def filtrer_urls(urls: List[str], marque: str, max_sites: int, par_domaine: int = 3) -> List[str]:
  """Trie constructeur > sites préférés, sans garder qu'une seule fiche par domaine (PDF par variante)."""
  comptes: Dict[str, int] = {}
  vus, out = set(), []
  ok = [u for u in urls if u.startswith("http") and not any(b in urlparse(u).netloc.lower() for b in BLOCKED_DOMAINS)]
  ok.sort(key=lambda u: (0 if est_constructeur(u, marque) else (1 if any(p in u for p in PREFERRED) else 2)))
  for u in ok:
    cle = u.rstrip("/").lower()
    if cle in vus:
      continue
    dom = urlparse(u).netloc.lower().removeprefix("www.")
    limite = par_domaine + 2 if est_constructeur(u, marque) else par_domaine
    if comptes.get(dom, 0) >= limite:
      continue
    vus.add(cle)
    comptes[dom] = comptes.get(dom, 0) + 1
    out.append(u)
  return out[:max_sites]


def prompt_extraction(marque: str, modele: str, markdown: str) -> str:
  return (
    f"Tu es un extracteur de données automatique. Le texte ci-dessous est une page web sur la voiture électrique {marque} {modele}.\n"
    "TÂCHE : lister TOUTES les VERSIONS électriques de cette voiture que la page décrit, avec leurs caractéristiques.\n"
    "RÈGLES STRICTES :\n"
    "1. N'utilise que ce qui est ÉCRIT dans le texte. Si une valeur n'est pas écrite : null. Ne devine jamais, ne calcule jamais.\n"
    "2. Une version = une ligne de tableau ou un bloc de texte distinct. N'invente aucune version.\n"
    "3. libelle = nom COMPLET de la version, incluant la puissance si elle figure dans le titre (ex. « Q4 e-tron 40 150 kW »).\n"
    "4. puissance_kw = puissance maximale du moteur en kW (cherche « Peak electrical output », « Leistung », « output », "
    "ou la puissance écrite dans le nom de la version).\n"
    "5. annee_debut / annee_fin = années du modèle si elles sont indiquées, sinon null.\n"
    "6. batterie_utile_kwh = capacité nette / utile / usable ; batterie_brute_kwh = capacité brute / gross "
    "(si le texte donne « 82 / 77 kWh », brute = 82 et utile = 77).\n"
    "7. wltp_km = autonomie WLTP combinée en km, PAS la consommation en kWh/100 km (convertis seulement les miles en km, x1,609). "
    "Quand une plage « A - B km » est donnée, prends la valeur MAXIMALE B.\n"
    "8. dc_max_kw = puissance maximale de recharge en courant continu ACCEPTÉE PAR LE VÉHICULE, jamais la puissance d'une borne "
    "(« 350 kW charging station », « 50 kW / 350 kW ladestasjon » ne sont pas la voiture) ; charge_10_80_min = durée de 10 à 80 % "
    "en minutes (ignore 0-100 % et les temps AC). Si une ligne dit « Ladezeit (DC, 185 kW): 27 min (10 - 80%) », "
    "alors dc_max_kw = 185 et charge_10_80_min = 27.\n"
    "9. pompe_a_chaleur : 'serie' si de série, 'option' si optionnelle, 'non' si absente, sinon null.\n"
    "10. preuve_wltp et preuve_charge : recopie MOT POUR MOT (160 caractères max) la phrase ou la ligne du texte qui donne le chiffre "
    "(preuve_wltp doit contenir une distance en km ou mi, jamais une consommation ; n'écris jamais « null » dans une preuve).\n"
    "11. Vérifie pour chaque version les champs : puissance_kw, batterie utile/brute, wltp_km, dc_max_kw, charge_10_80_min.\n"
    "12. Réponds UNIQUEMENT par un objet JSON conforme au schéma, sans commentaire.\n\n"
    f"=== TEXTE DE LA PAGE ===\n{markdown}\n=== FIN ===")


def schema_ollama() -> Dict[str, Any]:
  """Schéma imposé au modèle : les textes libres sont bornés pour qu'il ne recopie pas la page sans fin."""
  schema = Fiche.model_json_schema()
  for nom, champ in schema["$defs"]["Version"]["properties"].items():
    if nom == "libelle" or nom.startswith("preuve_"):
      for t in champ.get("anyOf", [champ]):
        if t.get("type") == "string":
          t["maxLength"] = 200
  return schema


def recuperer_fiche(reponse: str) -> Optional[Fiche]:
  """Sauve les versions d'un JSON coupé : objets complets, puis champs complets du dernier."""
  debut = re.search(r'"versions"\s*:\s*\[', reponse)
  if not debut:
    return None
  versions, pos, decodeur = [], debut.end(), json.JSONDecoder()
  while (pos := reponse.find("{", pos)) >= 0:
    try:
      obj, pos = decodeur.raw_decode(reponse, pos)
    except ValueError:
      reste = reponse[pos:]
      for virgule in reversed([m.start() for m in re.finditer(",", reste)]):
        try:
          versions.append(json.loads(reste[:virgule] + "}"))
          break
        except ValueError:
          pass
      break
    versions.append(obj)
  try:
    fiche = Fiche.model_validate({"versions": versions})
  except ValueError:
    return None
  return fiche if fiche.versions else None


def appeler_ollama(prompt: str, model: str) -> Optional[Fiche]:
  for essai, fmt in enumerate((schema_ollama(), "json")):
    reponse = ""
    try:
      r = requests.post(f"{OLLAMA_URL}/api/generate", timeout=600, json={
        "model": model, "prompt": prompt, "stream": False, "format": fmt,
        "options": {"temperature": 0, "seed": 7, "num_ctx": 16384, "num_predict": 4096}})
      r.raise_for_status()
      reponse = r.json().get("response", "{}")
      return Fiche.model_validate_json(reponse)
    except (requests.RequestException, ValueError) as e:
      fiche = recuperer_fiche(reponse)
      if fiche:
        print(f"   🩹 réponse Ollama coupée : {len(fiche.versions)} version(s) récupérée(s)")
        return fiche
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


def batterie_brute_catalogue(variant: Dict[str, Any]) -> Optional[float]:
  """Capacité brute lue dans « … (77 kWh utile / 82 kWh) », si présente."""
  m = re.findall(r"(\d+(?:[.,]\d+)?)\s*kWh", variant.get("nom_variante", ""), re.I)
  return float(m[-1].replace(",", ".")) if m else None


def puissance_du_libelle(libelle: str) -> Optional[float]:
  """Puissance moteur en kW écrite dans le nom de la version (ex. « Q4 40 150 kW »)."""
  m = re.search(r"(?<![A-Za-z])(\d{2,3}(?:[.,]\d+)?)\s*kW\b", libelle or "", re.I)
  return float(m.group(1).replace(",", ".")) if m else None


def score_version(variant: Dict[str, Any], ver: Version) -> float:
  """Preuves positives uniquement : batterie brute à brute, puissance, WLTP, années, mots-clés."""
  tech, s = variant["donnees_techniques"], 0.0
  utile = float(tech["batterie_utile_kwh"])
  brut = batterie_brute_catalogue(variant)
  if ver.batterie_utile_kwh is not None:
    d = abs(utile - ver.batterie_utile_kwh)
    s += 4 if d <= 1.5 else (2 if d <= 3 else (-3 if d > 6 else 0))
  elif ver.batterie_brute_kwh is not None:
    ref = brut if brut is not None else utile + 5
    d = abs(ref - ver.batterie_brute_kwh)
    s += 4 if d <= 2 else (2 if d <= 4 else (-3 if d > 6 else 0))
  pw = tech.get("puissance_moteur_kw")
  pws = [float(x) for x in (pw if isinstance(pw, list) else [pw]) if x]
  ver_kw = ver.puissance_kw if ver.puissance_kw is not None else puissance_du_libelle(ver.libelle)
  if pws and ver_kw is not None:
    d = min(abs(p - ver_kw) for p in pws)
    if d > 20:
      return 0.0
    s += 4 if d <= 6 else -2
  if ver.wltp_km is not None:
    d = abs(float(tech["autonomie_wltp_km"]) - ver.wltp_km)
    s += 4 if d <= 10 else (2 if d <= 40 else (1 if d <= 80 else 0))
  gy = annees_generation(variant.get("generation", ""))
  if gy and ver.annee_debut:
    fin = ver.annee_fin or 2030
    ov = min(gy[1], fin) - max(gy[0], ver.annee_debut)
    s += 2 if ov >= 0 else (1 if ov >= -1 else 0)
  lib = unicodedata.normalize("NFKD", ver.libelle or "").encode("ascii", "ignore").decode().lower()
  for k in variant.get("mots_cles") or []:
    kl = unicodedata.normalize("NFKD", str(k)).encode("ascii", "ignore").decode().lower()
    if kl and re.search(rf"(?<![a-z0-9]){re.escape(kl)}(?![a-z0-9])", lib):
      s += 1
  return s


def rapprocher(variants: List[Dict[str, Any]], versions: List[Version]) -> Dict[str, List[Tuple[float, Version]]]:
  """variante_id -> versions candidates (score ≥ 4, au plus 2 ; deux si leurs scores diffèrent de 2 au plus)."""
  out: Dict[str, List[Tuple[float, Version]]] = {}
  for v in variants:
    sc = sorted(((score_version(v, ver), ver) for ver in versions), key=lambda x: -x[0])
    sc = [x for x in sc if x[0] >= 4]
    if not sc:
      continue
    out[v["variante_id"]] = [sc[0]] + ([sc[1]] if len(sc) > 1 and sc[0][0] - sc[1][0] <= 2 else [])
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


def comparer_catalogue(decision: Dict[str, Any], tech: Dict[str, Any], estimes=()) -> Dict[str, Any]:
  """Une valeur lue qui contredit le catalogue n'est pas écrite : elle devient un « écart » à vérifier.
  Les pages actuelles décrivent souvent le véhicule neuf, pas le millésime vendu d'occasion."""
  for champ, d in decision.items():
    # une valeur estimée (reprise d'une voisine) ne s'oppose pas à une valeur lue
    ancienne = None if CHAMP_CATALOGUE[champ] in estimes else tech.get(CHAMP_CATALOGUE[champ])
    if d["statut"] == "confirme" and ancienne is not None and abs(float(d["valeur"]) - float(ancienne)) > TOLERANCE[champ]:
      d.update(statut="ecart", ancienne=ancienne)
  return decision


def recompute(variant: Dict[str, Any], segment: str) -> None:
  from algorithme_simulation_humaine import simuler_variante
  t = variant["donnees_techniques"]
  t["conso_wltp_theorique_kwh_100km"] = round(t["batterie_utile_kwh"] / t["autonomie_wltp_km"] * 100, 2)
  t["puissance_charge_moyenne_10_80_kw"] = round(0.7 * t["batterie_utile_kwh"] / (t["temps_charge_10_80_min"] / 60), 1)
  variant["simulation_humaine_1000km"] = simuler_variante(
    t["batterie_utile_kwh"], t["conso_wltp_theorique_kwh_100km"], t["temps_charge_10_80_min"], segment,
    ratio_autoroute_130=t.get("ratio_autoroute_130"))


def appliquer(variant: Dict[str, Any], segment: str, decision: Dict[str, Any]) -> List[str]:
  """Écrit les champs confirmés et les mémorise un par un dans `verification_champs`. La variante n'est marquée
  `verification_donnees` (plus jamais retraitée) que lorsque TOUS les champs de CHAMP_CATALOGUE sont confirmés.
  Renvoie la liste des champs modifiés ou confirmés lors de ce passage."""
  deja = variant.get("verification_champs", {})
  # un champ confirmé lors d'un passage précédent n'est plus remis en cause
  decision = {c: d for c, d in decision.items() if CHAMP_CATALOGUE[c] not in deja}
  ok = {c: d for c, d in decision.items() if d["statut"] == "confirme"}
  if not ok:
    return []
  tech = variant["donnees_techniques"]
  champs, notes = dict(deja), []
  for c, d in ok.items():
    cat = CHAMP_CATALOGUE[c]
    val = int(d["valeur"]) if float(d["valeur"]).is_integer() else d["valeur"]
    note = f"{cat} {tech[cat]} → {val}" if tech[cat] != val else f"{cat} {tech[cat]} (confirmé)"
    tech[cat] = val
    variant.get("champs_estimes", {}).pop(cat, None)
    notes.append(note)
    champs[cat] = {"note": note, "source": " ; ".join(sorted(set(d["sources"]))), "date": f"{date.today():%d/%m/%Y}",
                   "constructeur": "constructeur" in d["motif"]}
  if not variant.get("champs_estimes", True):
    del variant["champs_estimes"]
  recompute(variant, segment)
  complet = all(cat in champs for cat in CHAMP_CATALOGUE.values())
  if not complet or any(d["statut"] in ("ecart", "conflit") for d in decision.values()):
    variant["verification_champs"] = champs
    return notes
  variant.pop("verification_champs", None)
  variant["verification_donnees"] = {
    "source": " ; ".join(sorted({u for x in champs.values() for u in x["source"].split(" ; ")})),
    "date": f"{date.today():%d/%m/%Y}",
    "source_type": "fiches techniques web (" + (
        "constructeur" if any(x["constructeur"] for x in champs.values()) else "recoupement de sites") + ")",
    "champs_verifies": " ; ".join(x["note"] for x in champs.values())}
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
  try:
    return bornier_texte("\n\n".join((p.extract_text() or "") for p in reader.pages).strip())
  finally:
    reader.close()


def _telecharger_contenu(pol: Politesse, url: str) -> tuple[Optional[str], str]:
  """Retourne (texte borné, statut) via Politesse (délai adaptatif, robots, quota, cache binaire)."""
  est_pdf_url = url.lower().split("?", 1)[0].endswith(".pdf")
  data, statut = pol.get_bytes(url)
  if data is None:
    return None, statut
  try:
    if est_pdf_url or data.startswith(b"%PDF"):
      texte = _extraire_texte_pdf(data)
      if len(texte) < 200:
        return None, "pdf_vide_ou_scanne"
      return texte, "ok_pdf"
    md = html_to_markdown(data.decode("utf-8", errors="replace"))
    if len(md) < 200 and statut != "ok_navigateur":
      rendu = pol.via_navigateur(url)  # page construite en JavaScript
      if rendu is not None:
        md = html_to_markdown(rendu.decode("utf-8", errors="replace"))
        h = hashlib.sha1(url.encode()).hexdigest()
        (CACHE_DIR / (h + ".bin")).write_bytes(rendu)
    if len(md) < 200:
      return None, "html_vide_ou_js"
    return md, "ok_html"
  except Exception as e:
    return None, f"erreur_extraction:{type(e).__name__}"


def cache_ia_path(url: str, marque: str, modele: str) -> Path:
  cle = hashlib.sha1(f"{url}|{marque}|{modele}|{PROMPT_VERSION}".encode()).hexdigest()
  return CACHE_DIR / (cle + ".json")


def lire_page(pol: Politesse, url: str, marque: str, modele: str, llm: Callable[[str], Optional[Fiche]]) -> Optional[Dict[str, Any]]:
  cache_ia = cache_ia_path(url, marque, modele)
  if cache_ia.exists():
    page = json.loads(cache_ia.read_text(encoding="utf-8"))
    page["constructeur"] = est_constructeur(url, marque)  # recalculé : la règle peut avoir changé
    return page

  md, statut = _telecharger_contenu(pol, url)
  if not md:
    print(f"   ⚠️ {statut} sur {url}")
    return None

  t0 = now()
  fiche = llm(prompt_extraction(marque, modele, md))
  temps_ia = round(now() - t0, 1)
  if not fiche:
    pol.attendre(urlparse(url).netloc.lower(), force=pol.min_interval)
    print(f"   ⏱️ IA échouée en {temps_ia} s sur {url}")
    return None
  versions, rejets = [], []
  for v in fiche.versions:
    v2, rj = verifier_preuves(v, md)
    versions.append(v2.model_dump())
    rejets += [f"{v.libelle} : {x}" for x in rj]
  out = {"url": url, "constructeur": est_constructeur(url, marque), "versions": versions,
         "rejets": rejets, "temps_ia_s": temps_ia, "texte_caracteres": len(md)}
  cache_ia.write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
  return out


def _lire_page_sure(pol, url: str, marque: str, nom: str, llm) -> tuple[Optional[Dict[str, Any]], str]:
  """Retourne (page_ou_None, statut) pour piloter le rebond."""
  try:
    page = lire_page(pol, url, marque, nom, llm)
  except QuotaAtteint:
    raise
  except requests.HTTPError as e:
    code = e.response.status_code if e.response is not None else 0
    return None, f"http_{code}"
  except requests.RequestException:
    return None, "erreur_reseau"

  if not page:
    return None, "vide_ou_404"
  if not page.get("versions"):
    return None, "sans_donnees"
  return page, "ok"


def requete_ciblee(marque: str, nom: str, v: Dict[str, Any]) -> str:
  titre = re.sub(r"\s*\([^)]*\)\s*$", "", v.get("nom_variante", "")).strip()
  titre = re.sub(rf"^{re.escape(nom)}\s*", "", titre, flags=re.I).strip()
  tech = v["donnees_techniques"]
  pw = tech.get("puissance_moteur_kw")
  pws = pw if isinstance(pw, list) else [pw]
  kws = " ".join(f"{int(float(x))} kW" for x in pws if x)
  return " ".join(x for x in (marque, nom, titre, kws, f"{int(tech['batterie_utile_kwh'])} kWh", "PDF technical data WLTP") if x)


def sans_donnees_substantielles(releves: List[Dict[str, Any]]) -> bool:
  """Un relevé avec seulement la puissance lue dans un libellé ne suffit pas à conclure."""
  return not any(any(getattr(r["version"], c) is not None for c in
                     ("batterie_utile_kwh", "batterie_brute_kwh", "wltp_km", "dc_max_kw", "charge_10_80_min"))
                 for r in releves)


def harmoniser_puissances(pages: List[Dict[str, Any]], variants: List[Dict[str, Any]]) -> None:
  """« ÉLECTRIQUE 213 » : un nombre sans unité qui, lu en chevaux, tombe sur une puissance du catalogue."""
  connues = []
  for v in variants:
    pw = v["donnees_techniques"].get("puissance_moteur_kw")
    connues += [float(x) for x in (pw if isinstance(pw, list) else [pw]) if x]
  for p in pages:
    for ver in p["versions"]:
      n = ver.get("puissance_kw")
      if not n or any(abs(n - k) <= 6 for k in connues):
        continue
      en_kw = round(n * 0.7355)
      if (any(abs(en_kw - k) <= 1.5 for k in connues)
          and re.search(rf"(?<![\d.,]){n:g}(?![\d.,])(?!\s*kw)", ver.get("libelle", ""), re.I)):
        ver["puissance_kw"] = float(en_kw)


def releves_pour(pages: List[Dict[str, Any]], variants: List[Dict[str, Any]]) -> Dict[str, List[Dict[str, Any]]]:
  out: Dict[str, List[Dict[str, Any]]] = {v["variante_id"]: [] for v in variants}
  harmoniser_puissances(pages, variants)
  for p in pages:
    versions = [Version(**v) for v in p["versions"]]
    for vid, cands in rapprocher(variants, versions).items():
      for s, ver in cands:
        out[vid].append({"url": p["url"], "constructeur": p["constructeur"],
                         "ambigu": len(cands) > 1, "version": ver, "score": s})
  return out


def versions_orphelines(pages: List[Dict[str, Any]], variants: List[Dict[str, Any]],
                        stats: Optional[Dict[str, int]] = None) -> List[Dict[str, Any]]:
  """Versions sans équivalent technique : une proposition par motorisation/batterie, jamais une par finition."""
  apparies: set = set()
  harmoniser_puissances(pages, variants)
  for p in pages:
    versions = [Version(**v) for v in p["versions"]]
    for cands in rapprocher(variants, versions).values():
      for _, ver in cands:
        apparies.add((p["url"], ver.libelle))
  connues = [(v["donnees_techniques"].get("puissance_moteur_kw"),
              float(v["donnees_techniques"]["batterie_utile_kwh"]),
              float(v["donnees_techniques"]["autonomie_wltp_km"])) for v in variants]
  groupes: List[Dict[str, Any]] = []
  ignores = 0
  champs = ("puissance_kw", "annee_debut", "annee_fin", "batterie_utile_kwh",
            "batterie_brute_kwh", "wltp_km", "dc_max_kw", "charge_10_80_min")
  for p in pages:
    for raw in p["versions"]:
      if (p["url"], raw["libelle"]) in apparies:
        continue
      ver = Version(**raw)
      if ver.wltp_km is None or (ver.puissance_kw is None and ver.batterie_utile_kwh is None and ver.batterie_brute_kwh is None):
        ignores += 1
        continue
      pw = ver.puissance_kw or 0.0
      deja = False
      for cpw, cu, cw in connues:
        wl = abs(cw - ver.wltp_km) <= 15
        ba = any(abs(cu - b) <= 3 for b in (ver.batterie_utile_kwh, ver.batterie_brute_kwh) if b is not None)
        cpws = [float(x) for x in (cpw if isinstance(cpw, list) else [cpw]) if x]
        pwo = not cpws or ver.puissance_kw is None or any(abs(x - pw) <= 6 for x in cpws)
        if pwo and (wl or ba):
          deja = True
          break
      if deja:
        ignores += 1
        continue
      g = next((g for g in groupes if abs((g["puissance_kw"] or 0.0) - pw) <= 6
                and abs((g["wltp_km"] or 0) - ver.wltp_km) <= 30), None)
      if g is None:
        g = {**{c: getattr(ver, c) for c in champs}, "libelle": ver.libelle,
             "sources": [], "_score_lib": (-1, 0)}
        groupes.append(g)
      if p["url"] not in g["sources"]:
        g["sources"].append(p["url"])
      score_lib = (bool(re.search(r"kWh|kW|\d{2,3}\s*(?:cv|PS|ch)", ver.libelle, re.I)), -len(ver.libelle))
      if score_lib > g["_score_lib"]:
        g["libelle"], g["_score_lib"] = ver.libelle, score_lib
      for c in champs:
        if g[c] is None and getattr(ver, c) is not None:
          g[c] = getattr(ver, c)
      if p["constructeur"] or any(x in s for s in g["sources"] for x in PREFERRED) or len(g["sources"]) >= 2:
        g["_fiable"] = True
  retenus = [g for g in groupes if g.get("_fiable")]
  if stats is not None:
    stats["finitions_ignorees"] = ignores + len(groupes) - len(retenus)
  return sorted(({k: v for k, v in g.items() if not k.startswith("_")} for g in retenus),
                key=lambda x: (x["puissance_kw"] or 0, x["libelle"].lower()))


def traiter_modele(brand, model, todo, args, pol, llm, urls_manuelles, compteur) -> Dict[str, Any]:
  marque, nom = brand["marque_nom"], model["nom_canonique"].split("/")[0].strip()
  manuelles = list(urls_manuelles.get(model["id"], []))

  brutes = list(manuelles)
  if len(filtrer_urls(brutes, marque, args.max_sites * 3)) < args.max_sites * 3:
    requetes = (
        f"{marque} {nom} datasheet",
        f"{marque} {nom} fiche technique autonomie WLTP batterie",
        f"{marque} {nom} specifications kWh WLTP",
    )
    for q in requetes:
      brutes += rechercher(q, pol)
      if len(filtrer_urls(brutes, marque, args.max_sites * 3)) >= args.max_sites * 3:
        break

  candidats = filtrer_urls(brutes, marque, args.max_sites * 6)
  file_urls: List[str] = []
  vues = set()
  for u in manuelles + candidats:
    cle = u.rstrip("/").lower()
    if cle not in vues:
      vues.add(cle)
      file_urls.append(u)

  pages: List[Dict[str, Any]] = []
  sites_ok: List[str] = []
  lues: set = set()
  invalides: set = set()
  tentatives = 0
  index = 0
  max_pages_ok = args.max_sites
  max_pages_total = args.max_sites * 2
  max_tentatives = max(args.max_sites * 3, len(manuelles) + args.max_sites)
  t_ia = 0.0

  for u in file_urls:
    cle = u.rstrip("/").lower()
    # les adresses manuelles sont toujours lues, même si le cache remplit déjà le quota de pages
    if (u in manuelles or cache_ia_path(u, marque, nom).exists()) and cle not in lues:
      lues.add(cle)
      page, statut = _lire_page_sure(pol, u, marque, nom, llm)
      if page:
        pages.append(page)
        sites_ok.append(u)
      elif u in manuelles:
        print(f"  ⚠️ adresse manuelle non exploitée : {u} ({statut})")

  def lire_suivant(limite_pages: int, limite_tentatives: int) -> bool:
    nonlocal index, tentatives, t_ia
    while index < len(file_urls) and file_urls[index].rstrip("/").lower() in lues:
      index += 1
    if index >= len(file_urls) or len(pages) >= limite_pages or tentatives >= limite_tentatives:
      return False
    u = file_urls[index]
    index += 1
    tentatives += 1
    lues.add(u.rstrip("/").lower())
    page, statut = _lire_page_sure(pol, u, marque, nom, llm)
    if page:
      pages.append(page)
      sites_ok.append(u)
      t_ia += float(page.get("temps_ia_s") or 0)
      return True
    if statut.startswith("http_"):
      invalides.add(u.rstrip("/").lower())
    print(f"  ↪ rebond après {u} ({statut})")
    return False

  while index < len(file_urls) and len(pages) < max_pages_ok and tentatives < max_tentatives:
    lire_suivant(max_pages_ok, max_tentatives)

  releves = releves_pour(pages, todo)
  orphelines = [v for v in todo if sans_donnees_substantielles(releves[v["variante_id"]])]
  while orphelines and index < len(file_urls) and len(pages) < max_pages_total and tentatives < max_tentatives + args.max_sites * 2:
    avant = len(pages)
    lire_suivant(max_pages_total, max_tentatives + args.max_sites * 2)
    if len(pages) > avant:
      releves = releves_pour(pages, todo)
      orphelines = [v for v in todo if sans_donnees_substantielles(releves[v["variante_id"]])]

  requetes_ciblees = 0
  for v in orphelines:
    if args.max_queries_per_variant <= 0:
      break
    if pol.requetes_aujourdhui() >= pol.cap - 2:
      print("  ⏸️  quota proche : recherche ciblée interrompue")
      break
    q = requete_ciblee(marque, nom, v)
    requetes_ciblees += 1
    print(f"  🎯 recherche ciblée : {q}")
    resultats = rechercher(q, pol, max_results=20)
    for u in resultats:
      cle = u.rstrip("/").lower()
      if cle not in lues and cache_ia_path(u, marque, nom).exists():
        lues.add(cle)
        page = lire_page(pol, u, marque, nom, llm)
        if page and page.get("versions"):
          pages.append(page)
          sites_ok.append(u)
          releves = releves_pour(pages, todo)
    cibles = [u for u in resultats
              if u.rstrip("/").lower() not in invalides and not cache_ia_path(u, marque, nom).exists()]
    for u in filtrer_urls(cibles, marque, max(2, args.max_sites // 2)):
      if sans_donnees_substantielles(releves[v["variante_id"]]):
        lues.add(u.rstrip("/").lower())
        page, statut = _lire_page_sure(pol, u, marque, nom, llm)
        if page:
          pages.append(page)
          sites_ok.append(u)
          t_ia += float(page.get("temps_ia_s") or 0)
          releves = releves_pour(pages, todo)
        else:
          if statut.startswith("http_"):
            invalides.add(u.rstrip("/").lower())
          print(f"  ↪ rebond après {u} ({statut})")

  print(f"  sites retenus : {[urlparse(u).netloc for u in sites_ok]}")
  releves = releves_pour(pages, todo)
  rejets = [r for p in pages for r in p["rejets"]]

  stats_prop: Dict[str, int] = {}
  adds = versions_orphelines(pages, model["variantes"], stats_prop)
  rems: List[Dict[str, Any]] = []  # pas de fiche trouvée ne prouve pas que la variante n'existe pas
  propositions = {
      "ajouter": [{"id": f"A{compteur['A'] + 1 + i}", "modele": model["id"], **ver}
                  for i, ver in enumerate(adds)],
      "supprimer": [{"id": f"R{compteur['R'] + 1 + i}", "modele": model["id"], "variante_id": v["variante_id"],
                     "nom_variante": v.get("nom_variante", ""), "raison": "aucune fiche technique correspondante"}
                    for i, v in enumerate(rems)],
      "finitions_ignorees": stats_prop.get("finitions_ignorees", 0),
      "note_audit_datasheets": "Une proposition par motorisation/batterie, jamais par finition ; variantes déjà vérifiées (verification_donnees) préservées.",
      "preservees": [v["variante_id"] for v in model["variantes"] if v.get("verification_donnees")],
  }
  compteur["A"] += len(adds)
  compteur["R"] += len(rems)

  out: Dict[str, Any] = {
      "sites": sites_ok, "variantes": {}, "rejets": rejets, "propositions": propositions,
      "statistiques": {"pages_lues": len(pages), "tentatives": tentatives, "requetes_ciblees": requetes_ciblees,
                       "temps_ia_s": round(t_ia, 1), "temps_attente_s": round(pol.attente_totale, 1)},
  }
  for v in todo:
    rel = releves[v["variante_id"]]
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
        "decision": comparer_catalogue(consolider(rel, v["donnees_techniques"]), v["donnees_techniques"],
                                       v.get("champs_estimes", {})) if rel else {},
    }
  return out

def rendre_md(rapport: Dict[str, Any]) -> str:
  deja_choisis: Dict[str, str] = {}
  if CHOICES_JSON.exists():
    try:
      deja_choisis = {str(k): str(v).lower() for k, v in json.loads(CHOICES_JSON.read_text(encoding="utf-8")).get("choix", {}).items()}
    except (ValueError, AttributeError):
      deja_choisis = {}
  def decision_init(cid: str) -> str:
    v = deja_choisis.get(cid)
    return v.capitalize() if v in ("ajouter", "supprimer", "ignorer") else "_à annoter_"

  L = [f"# Fiches techniques web : propositions ({rapport['date']})", ""]
  for mid, m in rapport["modeles"].items():
    st = m.get("statistiques", {})
    L += [f"## {mid}", f"Sites lus : {', '.join(m['sites']) or 'aucun'}"]
    if st:
      L.append(f"Pages lues : {st.get('pages_lues', 0)} | IA : {st.get('temps_ia_s', 0)} s | Attente : {st.get('temps_attente_s', 0)} s | Recherches ciblées : {st.get('requetes_ciblees', 0)}")
    L.append("")
    for vid, v in m["variantes"].items():
      if not v["releves"]:
        L.append(f"- **{vid}** : aucune version correspondante trouvée")
        continue
      L.append(f"- **{vid}**")
      for champ, d in v["decision"].items():
        if d["statut"] == "conflit":
          L.append(f"  - ⚠️ {champ} : CONFLIT " + " | ".join(f"{x['valeur']} ({', '.join(urlparse(s).netloc for s in x['sources'])})" for x in d["valeurs"]))
        elif d["statut"] == "ecart":
          L.append(f"  - ⚠️ {champ} : À VÉRIFIER, catalogue {d['ancienne']}, lu {d['valeur']} ({d['motif']}) {', '.join(urlparse(s).netloc for s in d['sources'])}")
        else:
          val = d.get("valeur", d.get("valeurs_ambigues"))
          L.append(f"  - {'✅' if d['statut'] == 'confirme' else '❔'} {champ} : {val} ({d['motif']}) {', '.join(urlparse(s).netloc for s in d['sources'])}")
      amb = [r for r in v["releves"] if r["ambigu"]]
      if amb:
        L.append("  - versions ambiguës : " + " ou ".join(f"« {r['libelle']} » ({urlparse(r['url']).netloc})" for r in amb))
    if m["rejets"]:
      L.append(f"\n_Chiffres rejetés car absents de la page : {len(m['rejets'])}_ ")
    if m.get("propositions", {}).get("finitions_ignorees"):
      L.append(f"_Finitions / lignes sans nouveau couple motorisation-batterie ignorées : {m['propositions']['finitions_ignorees']}_")
    L.append("")

  L += ["## Décisions à annoter", "",
        "_Remplacez `_à annoter_` par `Ajouter`, `Supprimer` ou `Ignorer`, puis lancez `_env.bat` / `datasheets.bat --apply-choices`._", ""]
  for mid, m in rapport["modeles"].items():
    prop = m.get("propositions", {})
    for a in prop.get("ajouter", []):
      detail = " ; ".join(f"{k}={a[k]}" for k in ("puissance_kw", "batterie_utile_kwh", "batterie_brute_kwh",
                                                   "wltp_km", "dc_max_kw", "charge_10_80_min") if a.get(k) is not None)
      srcs = ", ".join(sorted({urlparse(s).netloc for s in a.get("sources", [])}))
      L += [f"<!-- choix: {a['id']} | modele: {mid} -->",
            f"- **{a['id']} — Ajouter ?** `{mid}` : « {a['libelle']} » — {detail} — sources : {srcs}",
            f"  Décision : {decision_init(a['id'])} (Ajouter / Ignorer)", ""]
    for r in prop.get("supprimer", []):
      L += [f"<!-- choix: {r['id']} | modele: {mid} -->",
            f"- **{r['id']} — Supprimer ?** `{mid}` : `{r['variante_id']}` ({r['nom_variante']}) — {r['raison']}",
            f"  Décision : {decision_init(r['id'])} (Supprimer / Ignorer)", ""]
  notes = {m.get("propositions", {}).get("note_audit_datasheets") for m in rapport["modeles"].values()}
  notes.discard(None)
  for note in sorted(notes):
    L += [f"> {note}", ""]
  return "\n".join(L)


CHOIX_SCHEMA = {
    "type": "object", "properties": {
        "choix": {"type": "array", "items": {"type": "object", "properties": {
            "id": {"type": "string"}, "decision": {"type": "string", "enum": ["Ajouter", "Supprimer", "Ignorer"]}},
            "required": ["id", "decision"], "additionalProperties": False}}},
    "required": ["choix"], "additionalProperties": False}


def extraire_choix_md(texte: str) -> Dict[str, str]:
  """Décisions explicites annotées à côté d'un marqueur `<!-- choix: ID | modele: ... -->`."""
  blocs = re.split(r"(?=<!-- choix: )", texte)[1:]
  out: Dict[str, str] = {}
  for b in blocs:
    m = re.match(r"<!-- choix:\s*([AR]\d+)\s*\|\s*modele:\s*([\w-]+)\s*-->", b)
    if not m:
      continue
    cid, mid = m.group(1), m.group(2)
    d = re.search(r"Décision\s*:\s*(Ajouter|Supprimer|Ignorer)\b", b, re.I)
    if not d:
      continue
    val = d.group(1).lower()
    if (cid.startswith("A") and val == "supprimer") or (cid.startswith("R") and val == "ajouter"):
      continue
    out[cid] = val
  return out


def extraire_choix_llm(blocs: List[Dict[str, str]], model: str) -> Dict[str, str]:
  """Fallback unique : classer l'ID annoté parmi Ajouter/Supprimer/Ignorer (aucune valeur inventée)."""
  if not blocs:
    return {}
  liste = "\n".join(f"{b['id']} ({b['modele']}) : {b['texte']}" for b in blocs)
  prompt = (
    "Pour chaque identifiant ci-dessous, lis la décision écrite par l'utilisateur après « Décision : ».\n"
    "Réponds UNIQUEMENT par un objet JSON conforme au schéma : ids et decision parmi Ajouter, Supprimer, Ignorer.\n"
    "Si « Décision : _à annoter_ » ou aucune décision claire : Ignorer. N'invente aucune valeur.\n\n" + liste)
  try:
    r = requests.post(f"{OLLAMA_URL}/api/chat", timeout=180, json={
        "model": model, "messages": [{"role": "user", "content": prompt}], "stream": False,
        "format": CHOIX_SCHEMA, "options": {"temperature": 0, "num_predict": 512, "think": False}})
    r.raise_for_status()
    data = json.loads(r.json().get("message", {}).get("content", "{}"))
  except (requests.RequestException, ValueError) as e:
    print(f"   ⚠️ Ollama (décisions) : {str(e)[:120]}")
    return {}
  ids = {b["id"] for b in blocs}
  out: Dict[str, str] = {}
  for item in data.get("choix", []):
    cid, val = str(item.get("id", "")), str(item.get("decision", "")).lower()
    if cid in ids and val in ("ajouter", "supprimer", "ignorer"):
      out[cid] = val
  return out


def construire_variante(model: Dict[str, Any], p: Dict[str, Any]) -> Tuple[Optional[Dict[str, Any]], str]:
  """Variante à ajouter d'après une proposition approuvée, ou (None, motif du refus).
  Les champs lus dans les sources vont dans `verification_champs` ; les valeurs reprises d'une variante voisine
  sont listées dans `champs_estimes` (champ -> variante d'origine) et restent à vérifier."""
  puissance = p.get("puissance_kw")
  if puissance is not None and float(puissance).is_integer():
    puissance = int(puissance)
  tech = {
      "batterie_utile_kwh": p.get("batterie_utile_kwh"),
      "autonomie_wltp_km": p.get("wltp_km"),
      "puissance_moteur_kw": puissance,
      "puissance_dc_max_kw": p.get("dc_max_kw"),
      "temps_charge_10_80_min": p.get("charge_10_80_min"),
  }
  sources = list(p.get("sources", []))
  if not sources:
    return None, "source absente"
  lus = [k for k in CHAMP_CATALOGUE.values() if tech[k] is not None]

  def brute_du_nom(texte: str) -> Optional[float]:
    m = re.search(r"/\s*(\d+(?:[.,]\d+)?)\s*kWh", texte)
    return float(m.group(1).replace(",", ".")) if m else None

  libelle = p.get("libelle", "")
  brute = p.get("batterie_brute_kwh") or brute_du_nom(libelle)
  # capacité de nature inconnue (brute ou utile) : sert à choisir la voisine, jamais de capacité utile
  indice = brute
  if indice is None:
    m = re.search(r"(?<![\d.,])(\d+(?:[.,]\d+)?)\s*kWh", libelle)
    indice = float(m.group(1).replace(",", ".")) if m else None

  emprunts: Dict[str, str] = {}
  if any(v is None for v in tech.values()):
    def score(v: Dict[str, Any]) -> int:
      ct = v["donnees_techniques"]
      s, motifs = 0, []
      if puissance is not None:
        pw = ct.get("puissance_moteur_kw")
        pws = [float(x) for x in (pw if isinstance(pw, list) else [pw]) if x]
        if pws:
          d = min(abs(x - puissance) for x in pws)
          if d <= 6:
            s += 4
            motifs.append("même puissance")
          elif d <= 20:
            s -= 2
          else:
            return -999
      utile = ct.get("batterie_utile_kwh")
      if tech["batterie_utile_kwh"] is not None and utile is not None:
        d = abs(float(utile) - tech["batterie_utile_kwh"])
        if d <= 6:
          s += 4
          motifs.append("même batterie")
        elif d <= 12:
          s += 1
        else:
          return -999
      elif tech["batterie_utile_kwh"] is None:
        # sans capacité utile lue, la voisine doit avoir la même capacité, brute ou utile
        connues = [float(x) for x in (utile, brute_du_nom(v.get("nom_variante", ""))) if x]
        if indice is None or not any(abs(x - indice) <= 1.5 for x in connues):
          return -999
        s += 4
        motifs.append("même batterie")
      if tech["autonomie_wltp_km"] is not None and ct.get("autonomie_wltp_km") is not None:
        if abs(float(ct["autonomie_wltp_km"]) - tech["autonomie_wltp_km"]) <= 60:
          s += 2
          motifs.append("WLTP proche")
      return s if motifs or s >= 2 else -999

    notes = [(score(v), v) for v in model["variantes"]]
    voisine = max((x for x in notes if x[0] >= 2), key=lambda x: x[0], default=(None, None))[1]
    if voisine is None:
      return None, "données incomplètes et aucune variante de même batterie/puissance à reprendre"
    dtech = voisine["donnees_techniques"]
    for k in tech:
      if tech[k] is None and dtech.get(k) is not None:
        tech[k] = copy.deepcopy(dtech[k])
        emprunts[k] = voisine["variante_id"]
    for k in ("ratio_autoroute_130", "conso_wltp_theorique_kwh_100km", "puissance_charge_moyenne_10_80_kw"):
      if k in dtech:
        tech[k] = dtech[k]
    brute = brute or brute_du_nom(voisine.get("nom_variante", ""))
  requis = ("batterie_utile_kwh", *CHAMP_CATALOGUE.values())
  if any(tech[k] is None for k in requis):
    return None, "données incomplètes"

  base = f"{model['id']}_p{int(puissance)}" if puissance else f"{model['id']}_new"
  vid, i = base, 2
  while any(v["variante_id"] == vid for v in model["variantes"]):
    vid, i = f"{base}_{i}", i + 1
  nv = {
      "variante_id": vid,
      "nom_variante": f"{p['libelle']} ({int(tech['batterie_utile_kwh'])} kWh utile" +
                      (f" / {int(brute)} kWh)" if brute else ")"),
      "generation": (f"{p['annee_debut']}-{p['annee_fin']}" if p.get("annee_debut") and p.get("annee_fin")
                     else (model["variantes"][0].get("generation", "") if model["variantes"] else "")),
      "mots_cles": [], "donnees_techniques": tech,
  }
  source, jour = " ; ".join(sources), f"{date.today():%d/%m/%Y}"
  champs = {k: {"note": f"{k} {tech[k]} (ajout approuvé)", "source": source, "date": jour, "constructeur": False}
            for k in lus}
  if emprunts:
    nv["champs_estimes"] = emprunts
  if len(champs) == len(CHAMP_CATALOGUE):
    nv["verification_donnees"] = {"source": source, "date": jour, "source_type": "fiches techniques web",
                                  "champs_verifies": " ; ".join(x["note"] for x in champs.values())}
  elif champs:
    nv["verification_champs"] = champs
  return nv, ""


def appliquer_choix(catalog: Dict[str, Any], args) -> int:
  if not REPORT_JSON.exists():
    print(f"⚠️ {REPORT_JSON} absent : lancez d'abord le calcul sans --apply-choices")
    return 0
  rapport = json.loads(REPORT_JSON.read_text(encoding="utf-8"))
  md = REPORT_MD.read_text(encoding="utf-8") if REPORT_MD.exists() else rendre_md(rapport)
  choix = extraire_choix_md(md)
  hist: Dict[str, Any] = {}
  if CHOICES_JSON.exists():
    try:
      hist = json.loads(CHOICES_JSON.read_text(encoding="utf-8"))
      for cid, val in hist.get("choix", {}).items():
        if str(cid) not in choix and str(val).lower() in ("ajouter", "supprimer", "ignorer"):
          choix[str(cid)] = str(val).lower()
    except (ValueError, AttributeError):
      hist = {}
  deja_appliquees = set(hist.get("appliquees", {}))
  for cid in deja_appliquees:
    choix.pop(cid, None)
  blocs = []
  for b in re.split(r"(?=<!-- choix: )", md)[1:]:
    m = re.match(r"<!-- choix:\s*([AR]\d+)\s*\|\s*modele:\s*([\w-]+)\s*-->", b)
    if m and m.group(1) not in choix and m.group(1) not in deja_appliquees:
      blocs.append({"id": m.group(1), "modele": m.group(2), "texte": b.split("Décision", 1)[0].strip()})
  if blocs and not getattr(args, "no_choices_llm", False):
    choix.update(extraire_choix_llm(blocs, getattr(args, "model", None)))
  if choix or deja_appliquees:
    CHOICES_JSON.parent.mkdir(parents=True, exist_ok=True)
    hist["date"] = str(date.today())
    hist["choix"] = choix
    hist["non_annotés"] = [b["id"] for b in blocs if b["id"] not in choix]
    CHOICES_JSON.write_text(json.dumps(hist, ensure_ascii=False, indent=1), encoding="utf-8")
  print(f"Décisions lues : {len(choix)} ({CHOICES_JSON.name})")

  par_modele: Dict[str, Dict[str, Any]] = {}
  for brand in catalog["catalogue_filtrage"]:
    for model in brand["modeles"]:
      par_modele[model["id"]] = model
  propositions = {p["id"]: p for m in rapport["modeles"].values() for p in
                  m.get("propositions", {}).get("ajouter", []) + m.get("propositions", {}).get("supprimer", [])}
  n = 0
  for cid, decision in choix.items():
    p = propositions.get(cid)
    if not p or decision == "ignorer":
      continue
    model = par_modele.get(p["modele"])
    if model is None:
      continue
    if decision == "ajouter" and cid.startswith("A"):
      nv, motif = construire_variante(model, p)
      if nv is None:
        print(f"   ⚠️ {cid} : {motif} : ajout refusé")
        continue
      vid = nv["variante_id"]
      recompute(nv, model["segment"])
      model["variantes"].append(nv)
      print(f"   ➕ {vid} ajouté à {model['id']}")
      n += 1
    elif decision == "supprimer" and cid.startswith("R"):
      var = next((v for v in model["variantes"] if v["variante_id"] == p["variante_id"]), None)
      if var is None:
        continue
      if var.get("verification_donnees"):
        print(f"   🛡️ {cid} : {p['variante_id']} déjà vérifiée : suppression refusée")
        continue
      model["variantes"].remove(var)
      print(f"   ➖ {p['variante_id']} supprimé de {model['id']}")
      n += 1
  if n:
    paths.CATALOG.write_bytes(json.dumps(catalog, ensure_ascii=False, indent=2).replace("\n", "\r\n").encode("utf-8"))
    appliquees = hist.get("appliquees", {})
    for cid, decision in choix.items():
      if cid in propositions:
        appliquees[cid] = {"decision": decision, "date": str(date.today())}
        b = re.search(r"(?=<!-- choix: " + re.escape(cid) + r" \|)", md)
        if b:
          e = md.find("<!-- choix: ", b.end())
          bloc = md[b.start():e if e >= 0 else len(md)]
          bloc2 = re.sub(r"Décision\s*:\s*(Ajouter|Supprimer|Ignorer)\b", "Décision : _à annoter_", bloc, count=1, flags=re.I)
          md = md[:b.start()] + bloc2 + md[e if e >= 0 else len(md):]
    hist["choix"] = {}
    hist["appliquees"] = appliquees
    CHOICES_JSON.parent.mkdir(parents=True, exist_ok=True)
    CHOICES_JSON.write_text(json.dumps(hist, ensure_ascii=False, indent=1), encoding="utf-8")
    if REPORT_MD.exists():
      REPORT_MD.write_text(md, encoding="utf-8")
  return n


def run(args: argparse.Namespace, llm: Optional[Callable[[str], Optional[Fiche]]] = None, sleep: Callable[[float], None] = time.sleep) -> int:
  catalog = json.loads(paths.CATALOG.read_text(encoding="utf-8"))
  if args.apply_choices:
    n = appliquer_choix(catalog, args)
    print(f"{n} modification(s) appliquée(s) dans {paths.CATALOG.name}")
    return 0
  pol = Politesse(args.min_interval, args.max_requests, sleep, getattr(args, "browser", "off"))
  if getattr(args, "unblock", False):
    pol.state["bloques"] = {}
    pol.save()
  llm = llm or (lambda p: appeler_ollama(p, args.model))
  urls_manuelles = json.loads(URLS_FILE.read_text(encoding="utf-8")) if URLS_FILE.exists() else {}
  rapport: Dict[str, Any] = {"date": str(date.today()), "modeles": {}}
  compteur = {"A": 0, "R": 0}
  arret = {"oui": False}
  signal.signal(signal.SIGINT, lambda *a: arret.update(oui=True) or print("\n⏹️  arrêt demandé : fin du modèle en cours…"))
  models_to_process = args.models.split(",") if args.models else None
  if getattr(args, "url", None):
    cibles = models_to_process or [m for m, urls in urls_manuelles.items() if args.url in urls]
    if len(cibles) != 1:
      print("⚠️ --url : précisez un seul modèle avec --models id_modele")
      return 2
    urls_manuelles[cibles[0]] = [args.url] + [u for u in urls_manuelles.get(cibles[0], []) if u != args.url]
    models_to_process = cibles
   
  liste = list(a_traiter(catalog, [s.strip() for s in args.segment.split(",")], models_to_process, args.force))
  if args.limit:
    liste = liste[:args.limit]
  print(f"{len(liste)} modèle(s) à traiter")
  try:
    for brand, model, todo in liste:
      if arret["oui"]:
        break
      print(f"▶ {model['id']} ({len(todo)} variante(s) non sourcée(s))")
      rapport["modeles"][model["id"]] = traiter_modele(brand, model, todo, args, pol, llm, urls_manuelles, compteur)
      REPORT_JSON.parent.mkdir(parents=True, exist_ok=True)
      REPORT_JSON.write_text(json.dumps(rapport, ensure_ascii=False, indent=1, default=str), encoding="utf-8")   # reprise possible
  except QuotaAtteint as e:
    print(f"⏸️  {e} : relancez demain, le cache évite de tout refaire")
  REPORT_MD.write_text(rendre_md(rapport), encoding="utf-8")
  print(f"Rapport : {REPORT_MD}")
  print(f"Attente totale : {pol.attente_totale:.1f} s")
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
  check("domaines bloqués et préférés", filtrer_urls(["https://ev-database.org/car/1", "https://www.auto-data.net/x", "https://blog.fr/y", "https://auto-data.net/z"], "Hyundai", 4, par_domaine=1)
        == ["https://www.auto-data.net/x", "https://blog.fr/y"])
  check("plusieurs PDF d'un même domaine conservés", len(filtrer_urls(["https://media.audi.com/a.pdf", "https://media.audi.com/b.pdf"], "Audi", 4)) == 2)
  check("brut lu dans nom_variante", batterie_brute_catalogue({"nom_variante": "Q4 e-tron 40 (77 kWh utile / 82 kWh)"}) == 82.0)
  check("kW lu dans libellé", puissance_du_libelle("Audi Q4 40 e-tron 150 kW") == 150.0)
  check("bornier_texte centré sur les techniques", "WLTP" in bornier_texte("x" * 9000 + " WLTP 520 km " + "y" * 9000, 2000))
  v3, rj3 = verifier_preuves(Version(libelle="X", wltp_km=520, preuve_wltp="Electric consumption 15.3 kWh/100 km", preuve_charge="null"), md)
  check("consommation et « null » rejetées comme preuves", v3.wltp_km is None and v3.preuve_charge is None and v3.preuve_wltp is None)
  check("décisions annotées lues", extraire_choix_md("<!-- choix: A1 | modele: audi_q4_etron -->\n- **A1**\n  Décision : Ajouter\n<!-- choix: R2 | modele: audi_q4_etron -->\n- **R2**\n  Décision : _à annoter_")
        == {"A1": "ajouter"})
  check("site constructeur reconnu", est_constructeur("https://www.hyundai.com/be/ioniq3", "Hyundai") and not est_constructeur("https://blog.fr", "Hyundai"))
  cat_v = copy.deepcopy(vars_[1]); cat_v["donnees_techniques"].update({"ratio_autoroute_130": 1.4})
  decision = consolider([rel("https://a.com/x", 496), rel("https://b.com/y", 497)], cat_v["donnees_techniques"])
  notes = appliquer(cat_v, "C", decision)
  check("un seul champ confirmé : écrit, variante pas encore vérifiée", cat_v["donnees_techniques"]["autonomie_wltp_km"] in (496, 497)
        and "autonomie_wltp_km" in cat_v["verification_champs"] and "verification_donnees" not in cat_v and notes)
  reste = {c: {"statut": "confirme", "valeur": cat_v["donnees_techniques"][CHAMP_CATALOGUE[c]], "sources": ["https://c.com/z"],
               "motif": "site constructeur"} for c in ("dc_max_kw", "charge_10_80_min")}
  reste["wltp_km"] = {"statut": "ecart", "valeur": 520, "sources": ["https://d.com"], "motif": "x"}  # déjà confirmé : ignoré
  appliquer(cat_v, "C", reste)
  check("tous les champs confirmés au fil des passages : variante vérifiée", "verification_champs" not in cat_v
        and "autonomie_wltp_km" in cat_v["verification_donnees"]["champs_verifies"]
        and "a.com" in cat_v["verification_donnees"]["source"])
  check("simulation recalculée", "simulation_humaine_1000km" in cat_v)
  cat = {"catalogue_filtrage": [{"marque_id": "h", "marque_nom": "Hyundai", "modeles": [{"id": "m", "segment": "C", "nom_canonique": "Ioniq 3",
         "variantes": [dict(vars_[0], verification_donnees={"source": "x"}), vars_[1]]}]}]}
  multi = _variant("multi", 58.0, 420, [132, 150])
  page = {"url": "https://auto-data.net/x", "constructeur": False,
          "versions": [Version(libelle="Enyaq 210 kW", puissance_kw=210, batterie_utile_kwh=77, wltp_km=550).model_dump()]}
  check("puissance en liste acceptée", len(versions_orphelines([page], [multi])) == 1)
  check("variantes déjà sourcées ignorées", [v["variante_id"] for _, _, tv in a_traiter(cat, ["C"], None, False) for v in tv] == ["lr"])
  check("chevaux convertis en kW", corriger_puissance(213, "BEV 74kWh 500km 213HP") == 157 and corriger_puissance(213, "213 PS") == 157)
  check("kW conservés", corriger_puissance(157, "157 kW (213 PS)") == 157 and corriger_puissance(170, "170 km") == 170)
  coupee = recuperer_fiche('{"versions": [{"libelle": "A", "wltp_km": 400}, {"libelle": "B", "wltp_km": 500, "preuve_wltp": "xxx')
  check("JSON coupé récupéré", coupee is not None and [v.wltp_km for v in coupee.versions] == [400, 500])
  ec = comparer_catalogue(consolider([rel("https://hyundai.com/x", 620, maker=True)], t), t)
  inchangee = copy.deepcopy(vars_[1])
  check("écart avec le catalogue : rien d'écrit", ec["wltp_km"]["statut"] == "ecart" and not appliquer(inchangee, "C", ec))
  check("concessionnaire non constructeur", not est_constructeur("https://ford-troyes.amplitude-auto.com/x", "Ford")
        and all(est_constructeur(u, m) for u, m in (("https://europe.nissannews.com", "Nissan"), ("https://www.audi-mediacenter.com", "Audi"),
                                                    ("https://media.mercedes-benz.com", "Mercedes-Benz"), ("https://mgmotor.com.kh", "MG"))))
  sans_unite = [{"versions": [{"libelle": "ÉLECTRIQUE 213 (73 kWh)", "puissance_kw": 213.0}]}]
  harmoniser_puissances(sans_unite, [_variant("e", 73.0, 525, 157)])
  check("chevaux sans unité convertis", sans_unite[0]["versions"][0]["puissance_kw"] == 157)
  mod = {"id": "m", "segment": "C", "variantes": [dict(_variant("v61", 61.0, 400, 99), nom_variante="X (61 kWh utile / 64 kWh)")]}
  prop = {"libelle": "N Line 64 kWh", "batterie_brute_kwh": 64.0, "puissance_kw": 99.0, "wltp_km": 430,
          "sources": ["https://a.com/x"]}
  nv, _ = construire_variante(mod, prop)
  check("ajout : la capacité brute ne devient pas la capacité utile", nv["donnees_techniques"]["batterie_utile_kwh"] == 61.0)
  check("ajout : lu et emprunté distingués", list(nv["verification_champs"]) == ["autonomie_wltp_km"]
        and nv["champs_estimes"]["puissance_dc_max_kw"] == "v61" and "verification_donnees" not in nv)
  check("ajout refusé sans capacité utile ni voisine de même batterie",
        construire_variante(mod, dict(prop, libelle="N 84 kWh", batterie_brute_kwh=84.0))[0] is None)
  web = comparer_catalogue({c: {"statut": "confirme", "valeur": x, "sources": ["https://b.com"], "motif": "site constructeur"}
                            for c, x in (("dc_max_kw", 120), ("charge_10_80_min", 35))},
                           nv["donnees_techniques"], nv["champs_estimes"])
  appliquer(nv, "C", web)
  check("une estimation est remplacée par la valeur lue", nv["donnees_techniques"]["puissance_dc_max_kw"] == 120
        and "puissance_dc_max_kw" not in nv["champs_estimes"] and "verification_donnees" in nv)
  print("Tous les tests passent." if ok else "ÉCHEC")
  return 0 if ok else 1


def tester_url(url: str) -> int:
  """Compare requests et Playwright sur une adresse, sans cache, quota ni IA."""
  def bilan(nom: str, data: Optional[bytes], code: int) -> None:
    if data is None:
      print(f"{nom:<22} échec")
      return
    if data.startswith(b"%PDF"):
      detail = f"PDF, {len(data)} octets"
    else:
      md = html_to_markdown(data.decode("utf-8", errors="replace"))
      detail = f"{len(md)} caractères de texte" + (" (page de refus ?)" if REFUS_PAGE.search(md[:3000]) else "")
    print(f"{nom:<22} HTTP {code}, {detail}")

  try:
    r = requests.get(url, headers=ENTETES, timeout=40)
    bilan("requests", r.content, r.status_code)
  except requests.RequestException as e:
    print(f"{'requests':<22} échec : {e}")
  for nom, headless in (("playwright invisible", True), ("playwright visible", False)):
    bilan(nom, *browser_fetch.telecharger(url, headless))
  return 0


def main(argv: Optional[List[str]] = None) -> int:
  ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
  ap.add_argument("--url", help="fiche à lire en priorité, pour le modèle donné par --models")
  ap.add_argument("--segment", default="C")
  ap.add_argument("--models", help="id_modele séparés par des virgules")
  ap.add_argument("--limit", type=int)
  ap.add_argument("--max-sites", type=int, default=4, help="sites lus par modèle (extension si variante orpheline)")
  ap.add_argument("--min-interval", type=float, default=MIN_INTERVAL, help="délai minimal entre deux requêtes au même domaine (s)")
  ap.add_argument("--max-requests", type=int, default=200, help="plafond de pages téléchargées par jour")
  ap.add_argument("--max-queries-per-variant", type=int, default=1, help="recherche ciblée par variante non trouvée")
  ap.add_argument("--model", default=OLLAMA_MODEL)
  ap.add_argument("--force", action="store_true")
  ap.add_argument("--apply", action="store_true")
  ap.add_argument("--apply-choices", action="store_true", help="applique les Décisions annotées dans le rapport md")
  ap.add_argument("--no-choices-llm", action="store_true", help="désactive le fallback LLM pour les Décisions")
  ap.add_argument("--browser", choices=list(MODES_NAVIGATEUR), default="auto",
                  help="repli Playwright si le site refuse (auto : invisible puis visible)")
  ap.add_argument("--unblock", action="store_true", help="oublie les domaines mis de côté après un refus")
  ap.add_argument("--test-url", help="compare requests / invisible / visible sur une adresse, puis s'arrête")
  ap.add_argument("--selftest", action="store_true")
  args = ap.parse_args(argv)
  if args.test_url:
    return tester_url(args.test_url)
  return selftest() if args.selftest else run(args)


if __name__ == "__main__":
  sys.exit(main())