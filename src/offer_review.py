"""Revue d'UNE offre : ce que l'annonce dit et que l'évaluation chiffrée ne prend pas en compte.

    python src/offer_review.py <url>                  # ou batch\\review.bat "<url>"
    python src/offer_review.py <url> --model qwen3.5:9b
    python src/offer_review.py <url> --text-file page.txt   # site qui bloque : texte copié à la main
    python src/offer_review.py --list-models          # modèles installés sur l'instance Ollama

Étapes :
  1. Contexte : la ligne de l'offre dans output/best_ev_opportunities.csv (indice, coefficients) et sa variante
     dans data/resolved_cars.json + models.json (équipement hiver crédité ou NON crédité). Une offre absente de
     la liste est analysée quand même, sans ce contexte.
  2. Lecture de la page : requests + BeautifulSoup, puis Playwright (Chromium) si la page est vide ou bloquée.
  3. Mots signal (accident, dommage, Car-Pass, ex-location...) cherchés SANS IA, en FR / NL / EN / DE : filet de
     sécurité si le modèle rate une mention importante.
  4. IA générative locale (Ollama, sortie JSON imposée par un schéma) : points positifs / négatifs / à vérifier
     ABSENTS de l'évaluation, chacun avec une citation exacte de la page.
  5. Contrôle des citations : un point dont la citation est introuvable dans la page est écarté du rapport
     principal (hallucination probable) et listé à part.

    python src/offer_review.py --top 10 [--segment B]   # les 10 meilleures offres de l'export
    ... --force                                          # refait les revues déjà mémorisées

Résultat : chaque revue est mémorisée dans data/offer_reviews.json (clé = URL) et n'est pas refaite sauf --force ;
l'estimateur en tire les colonnes « Revue IA » de l'Excel et une note de confiance (-1 à +1, review_store.confidence,
calculée sur les seuls points à citation vérifiée) qui ajuste le prix estimé de quelques pour cent (Coef. Revue IA).
Rapport lisible : output/reviews/<site>_<id>.md (+ .page.txt, texte réellement envoyé au modèle).
Le modèle ne reçoit plus le prix estimé ni l'indice : sa revue juge l'annonce, pas le prix calculé (et la note qui
en sort entre ensuite dans ce prix : pas de boucle).
"""
import argparse
import csv
import difflib
import json
import os
import re
import sys
import unicodedata
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import requests
from bs4 import BeautifulSoup

import paths
import review_store
from review_store import url_key as _url_key

DEFAULT_OLLAMA_URL = os.environ.get("OLLAMA_BASE_URL", "http://localhost:11434").rstrip("/")
# gemma4:12b (7,6 Go en Q4) tient entièrement dans les 12 Go de la RTX 4070 Ti avec un long contexte, et
# écrit bien le français. Alternative à essayer : qwen3.5:9b. Les modèles MoE plus gros (gemma4:26b,
# qwen3.6:35b-a3b) débordent en RAM : plus lents, à tester avec --model si la tour a ≥ 32 Go de RAM.
DEFAULT_MODEL = os.environ.get("CARSCRAPPER_REVIEW_MODEL", "gemma4:12b")
REVIEWS_DIR = paths.REVIEWS_DIR
EXPORT_CSV = paths.OUTPUT_DIR / f"{paths.EXPORT_BASENAME}.csv"

USER_AGENT = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
MIN_PAGE_CHARS = 1500          # en dessous : page vide / bloquée / rendue en JavaScript -> Playwright
MAX_PAGE_CHARS = 40000         # ≈ 11-12 k jetons ; au-delà, le texte est tronqué (signalé dans le rapport)
CHARS_PER_TOKEN = 3.2          # estimation prudente pour du français
ANSWER_BUDGET = 4096           # jetons max de la réponse JSON (une revue fait ~1 000 à 2 500 jetons)
THINK_BUDGET = 6144            # jetons max de raisonnement avec --think

# ----------------------------------------------------------------------------------------------------
# Mots signal (sans IA). Clé = libellé du rapport ; motifs cherchés sur le texte normalisé (minuscules,
# sans accents). Ce n'est qu'un repérage : « sans accident » contient « accident », d'où l'extrait affiché.
# ----------------------------------------------------------------------------------------------------
SIGNAL_PATTERNS: Dict[str, List[str]] = {
    "Accident / dommage": [
        r"accident", r"sinistr", r"dommage", r"degat", r"carross\w* (?:refaite|reparee)", r"grele",
        r"schade", r"ongeval", r"hagel", r"unfall", r"damage", r"repaired", r"herstel", r"repar[ea]",
    ],
    "Car-Pass / historique": [r"car[- ]?pass", r"carnet d.entretien", r"onderhoudsboekje", r"historique",
                              r"service history", r"proprietaire", r"eigenaar"],
    "Ex-location / démo / flotte": [r"\bdemo\b", r"demonstration", r"voiture de direction", r"ex[- ]?leasing",
                                    r"location", r"\bverhuur", r"\bleasing\b", r"\btaxi\b", r"\bfleet\b", r"flotte"],
    "Vente en l'état / export": [r"en l.etat", r"\bexport\b", r"marchand", r"handelaar", r"zonder garantie",
                                 r"sans garantie", r"as is", r"pour pieces", r"voor onderdelen"],
    "Batterie / SoH": [r"\bsoh\b", r"state of health", r"etat de (?:sante|la batterie)", r"batterijgezondheid",
                       r"certificat (?:de )?batterie", r"battery (?:report|certificate)"],
    "Garantie": [r"garantie", r"waarborg", r"warranty"],
    "TVA / fiscalité": [r"tva (?:deductible|recuperable)", r"btw (?:aftrekbaar|recupereerbaar)", r"hors tva",
                        r"excl\.? btw", r"\bhtva\b"],
}

# ----------------------------------------------------------------------------------------------------
# Schéma imposé au modèle (Ollama « structured outputs »)
# ----------------------------------------------------------------------------------------------------
CATEGORIES = ["historique_accident", "etat_vehicule", "equipement", "batterie_charge", "garantie_entretien",
              "conditions_vente", "administratif_fiscal", "autre"]

RESPONSE_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "properties": {
        "variante_annonce": {
            "type": "string",
            "description": "Finition / version / batterie que l'annonce affirme, telle qu'écrite (vide si absente).",
        },
        "points": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "sens": {"type": "string", "enum": ["positif", "negatif", "a_verifier"]},
                    "categorie": {"type": "string", "enum": CATEGORIES},
                    "constat": {"type": "string"},
                    "citation": {"type": "string"},
                    "pourquoi_hors_evaluation": {"type": "string"},
                    "impact": {"type": "string", "enum": ["faible", "moyen", "fort"]},
                    "certitude": {"type": "string", "enum": ["haute", "moyenne", "faible"]},
                },
                "required": ["sens", "categorie", "constat", "citation", "pourquoi_hors_evaluation",
                             "impact", "certitude"],
            },
        },
        "questions_vendeur": {"type": "array", "items": {"type": "string"}},
        "synthese": {"type": "string"},
    },
    "required": ["variante_annonce", "points", "questions_vendeur", "synthese"],
}

SYSTEM_PROMPT = """Tu es un expert belge des voitures électriques d'occasion. Tu aides un acheteur à juger UNE annonce.
Un outil a déjà chiffré cette offre à partir de ses données techniques. Ton rôle : trouver, DANS LE TEXTE DE L'ANNONCE, les
éléments positifs ou négatifs que ce calcul NE prend PAS en compte, pour affiner le jugement sur cette voiture précise.

À chercher en priorité :
- historique et dommages : accident, réparation de carrosserie, grêle, nombre de propriétaires, Car-Pass, carnet
  d'entretien, ex-location / leasing / démo / taxi, kilométrage incohérent ;
- état : pneus, rayures, défauts signalés, intérieur, entretien récent ;
- équipement présent sur CETTE voiture qui n'est pas de série sur la variante retenue (options, pack, finition
  supérieure) ou qui manque alors qu'on l'attendrait ; en particulier les équipements d'hiver listés comme NON crédités ;
- batterie et charge : certificat de batterie, chargeur embarqué AC (7 / 11 / 22 kW), câble de charge fourni,
  garantie batterie restante ;
- garantie et conditions : garantie vendeur ou constructeur, durée, frais en plus du prix, livraison, TVA déductible,
  vente « en l'état » ou à l'export ;
- toute incohérence entre l'annonce et la variante retenue par l'outil (autre batterie, autre finition, autre année).

Règles strictes :
1. N'utilise que ce que dit l'annonce. Chaque point DOIT avoir une "citation" copiée MOT POUR MOT dans le texte de
   la page (un extrait court, 5 à 30 mots, sans rien reformuler ni corriger). Sans citation exacte, pas de point.
2. Ne répète pas ce que l'évaluation prend déjà en compte (prix, âge, kilométrage, SoH chiffré, batterie, autonomie,
   recharge DC, marque, plateforme, équipements d'hiver déjà crédités), sauf si l'annonce le CONTREDIT.
3. Ignore le texte qui ne concerne pas cette voiture : menus, cookies, publicités de financement génériques,
   « véhicules similaires », mentions légales, avantages généraux du site ou du concessionnaire.
4. Pour un équipement, tu peux t'appuyer sur ta connaissance des finitions pour dire s'il est de série ; si tu n'en
   es pas sûr, mets "certitude": "faible" et dis-le dans "pourquoi_hors_evaluation".
5. "sens" = "a_verifier" pour une information ambiguë, incomplète ou suspecte (ex. « garantie » sans durée).
6. "impact" mesure l'effet sur la valeur ou le risque : "fort" pour un accident, une garantie batterie expirée,
   une finition nettement supérieure ; "faible" pour un détail de confort.
7. "questions_vendeur" : 3 à 6 questions précises à poser au vendeur pour lever les doutes.
8. "synthese" : 2 à 4 phrases ; ce que l'annonce apprend de plus sur CETTE voiture (en bien ou en mal) et ce qu'il
   faut vérifier en priorité. Ne cite aucun prix estimé ni indice (ils ne te sont pas donnés).
9. Les dates se jugent par rapport à la DATE DU JOUR donnée dans le message : une date antérieure n'est pas
   « dans le futur ». Ne signale une date incohérente que si elle l'est vraiment par rapport à cette date.
10. Réponds en français. Si l'annonce ne contient rien d'utile, renvoie une liste "points" vide et dis-le."""


# ====================================================================================================
# Utilitaires
# ====================================================================================================
def _norm(text: Any) -> str:
    """Minuscules, sans accents, ponctuation -> espace, espaces fusionnés : sert à comparer les citations."""
    s = unicodedata.normalize("NFKD", str(text or "")).encode("ascii", "ignore").decode().lower()
    s = re.sub(r"[^a-z0-9%]+", " ", s)
    return re.sub(r"\s+", " ", s).strip()


# ====================================================================================================
# 1. Contexte de l'évaluation
# ====================================================================================================
WINTER_LABELS = {
    "chimie_batterie": "chimie de batterie NMC", "pompe_a_chaleur": "pompe à chaleur",
    "preconditionnement_batterie": "préconditionnement de la batterie", "sieges_chauffants": "sièges chauffants",
    "volant_chauffant": "volant chauffant", "pare_brise_chauffant": "pare-brise chauffant",
    "preclimatisation_distance": "préclimatisation à distance",
}


def load_csv_row(url: str, csv_path: Path = EXPORT_CSV) -> Optional[Dict[str, str]]:
    """Ligne de l'offre dans l'export de l'estimateur (None si absente ou export introuvable)."""
    if not csv_path.exists():
        return None
    key = _url_key(url)
    with csv_path.open(encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            if _url_key(row.get("Lien Annonce", "")) == key:
                return row
    return None


def load_resolved_record(url: str, db_path: Path = paths.RESOLVED_DB) -> Optional[Dict[str, Any]]:
    if not db_path.exists():
        return None
    data = json.loads(db_path.read_text(encoding="utf-8"))
    key = _url_key(url)
    for rec in (data.get("_default", data) or {}).values():
        u = rec.get("url") or (rec.get("listing") or {}).get("url")
        if u and _url_key(u) == key:
            return rec
    return None


def catalog_winter(variante_id: Optional[str]) -> Dict[str, Any]:
    """Champ `hiver` de la variante, relu dans models.json (comme l'estimateur)."""
    if not variante_id or not paths.CATALOG.exists():
        return {}
    catalog = json.loads(paths.CATALOG.read_text(encoding="utf-8"))
    for b in catalog.get("catalogue_filtrage", []):
        for m in b.get("modeles", []):
            for v in m.get("variantes", []):
                if v.get("variante_id") == variante_id:
                    return v.get("hiver") or {}
    return {}


def winter_split(hiver: Dict[str, Any]) -> Tuple[List[str], List[str]]:
    """(équipements crédités par le Coef. Hiver, équipements NON crédités avec leur statut) — mêmes règles que
    MarketEstimator._winter_items : « serie » (ou NMC) de confiance haute ou moyenne."""
    credited, not_credited = [], []
    for item, label in WINTER_LABELS.items():
        e = (hiver or {}).get(item)
        if not isinstance(e, dict):
            not_credited.append(f"{label} (inconnu)")
            continue
        val = str(e.get("valeur", "inconnu")).lower()
        wanted = "nmc" if item == "chimie_batterie" else "serie"
        if val == wanted and e.get("confiance") in ("haute", "moyenne"):
            credited.append(label)
        elif item == "chimie_batterie":
            continue  # chimie connue (LFP) ou inconnue : rien qu'une annonce puisse « prouver » en plus
        else:
            conf = f", confiance {e['confiance']}" if e.get("confiance") else ""
            not_credited.append(f"{label} ({val.replace('_', ' ')}{conf})")
    return credited, not_credited


def build_context(url: str) -> Dict[str, Any]:
    row = load_csv_row(url)
    rec = load_resolved_record(url)
    listing = (rec or {}).get("listing") or {}
    variant = (rec or {}).get("variante_resolue") if rec else None
    if isinstance(variant, dict):
        var_id, var_name = variant.get("variante_id"), variant.get("nom_variante")
        possibles = []
    else:
        var_id, var_name = None, None
        possibles = list((rec or {}).get("variantes_possibles") or [])
        if len(possibles) == 1:
            var_id = possibles[0]
    hiver = catalog_winter(var_id) if var_id else {}
    credited, not_credited = winter_split(hiver) if hiver else ([], [])
    return {
        "dans_la_liste": row is not None,
        "csv": row or {},
        "listing": listing,
        "marque": (rec or {}).get("marque_nom") or (row or {}).get("Marque"),
        "modele": (rec or {}).get("nom_canonique") or (row or {}).get("Modèle"),
        "variante_id": var_id,
        "variante_nom": var_name or (row or {}).get("Variante"),
        "variantes_possibles": possibles,
        "hiver_credite": credited,
        "hiver_non_credite": not_credited,
    }


CSV_FIELDS_FOR_PROMPT = [
    "Variante", "Seg.", "Année", "Kilométrage", "SoH (%)", "Batterie (kWh)", "WLTP (km)", "Charge DC (kW)",
    "Temps perdu (min)", "Road trip", "Plateforme", "Équipement hiver", "Prix Demandé (€)",
]
# Pas de prix estimé ni d'indice : ils incluent le Coef. Revue IA (la revue jugerait son propre effet) et les
# rapports sont publiés sur le site, qui ne doit pas les montrer.


def context_for_prompt(ctx: Dict[str, Any]) -> str:
    lines = []
    if not ctx["dans_la_liste"] and not ctx["listing"]:
        lines.append("Cette offre n'est pas dans la liste évaluée par l'outil : aucun chiffre de référence. "
                     "Relève tous les points utiles à l'achat.")
        return "\n".join(lines)
    lines.append(f"Voiture : {ctx['marque'] or '?'} {ctx['modele'] or '?'}")
    lines.append(f"Variante retenue par l'outil : {ctx['variante_nom'] or 'non résolue'}")
    if ctx["variantes_possibles"]:
        lines.append(f"Variantes encore possibles (l'outil a valorisé la pire) : {', '.join(ctx['variantes_possibles'])}")
    for k in CSV_FIELDS_FOR_PROMPT:
        v = re.sub(r"^(-?\d+)\.0$", r"\1", str(ctx["csv"].get(k) or ""))
        if v:
            lines.append(f"- {k} : {v}")
    lst = ctx["listing"]
    for k, label in (("warranty_months", "Garantie lue par le scraper (mois)"),
                     ("previous_owners", "Propriétaires lus par le scraper"),
                     ("has_service_history", "Carnet d'entretien lu par le scraper")):
        if lst.get(k) is not None:
            lines.append(f"- {label} : {lst[k]} (information connue mais NON utilisée dans le calcul)")
    lines.append("Ce que le calcul prend en compte : prix demandé, âge, kilométrage, SoH s'il est chiffré, variante "
                 "(batterie, autonomie, recharge DC, simulation d'un trajet de 1000 km), marque, plateforme, "
                 "équipement d'hiver de série crédité ci-dessous.")
    if ctx["hiver_credite"]:
        lines.append(f"Équipement d'hiver DÉJÀ crédité : {', '.join(ctx['hiver_credite'])}")
    if ctx["hiver_non_credite"]:
        lines.append("Équipement d'hiver NON crédité (option, selon finition ou inconnu) — à signaler en positif si "
                     f"l'annonce prouve sa présence : {'; '.join(ctx['hiver_non_credite'])}")
    lines.append("Tout le reste (historique, accidents, état, options, garantie, conditions de vente...) est ignoré "
                 "par le calcul : c'est ce qu'il faut relever.")
    source = str(lst.get("source") or "").lower()
    seller_type = str(lst.get("seller_type") or "").lower()
    is_private = "particul" in seller_type or seller_type == "consumer" or "private" in seller_type
    if is_private or (source == "2ememain" and not seller_type):
        lines.append("AVERTISSEMENT (source/vendeur) : vendeur particulier / annonce de particulier à particulier "
                     "(qualité d'information variable). Prudence renforcée : vérifier identité du vendeur, "
                     "historique/Car-Pass, conformité et preuves d'entretien, état réel, paiement/sécurité, "
                     "et ne pas se fier aux seules affirmations.")
    return "\n".join(lines)


# ====================================================================================================
# 2. Lecture de la page
# ====================================================================================================
_DROP_TAGS = ("script", "style", "noscript", "svg", "iframe", "nav", "footer", "form", "button", "template")


def html_to_text(html: str) -> str:
    """Texte visible, une ligne par bloc, lignes répétées supprimées (menus, pieds de page) ; ajoute la
    description et les caractéristiques des blocs JSON-LD (souvent plus complètes que le texte affiché)."""
    soup = BeautifulSoup(html, "html.parser")
    extra = []
    for tag in soup.find_all("script", type="application/ld+json"):
        try:
            data = json.loads(tag.string or "")
        except (json.JSONDecodeError, TypeError):
            continue
        for obj in (data if isinstance(data, list) else [data]):
            if isinstance(obj, dict) and obj.get("description"):
                extra.append(str(obj["description"]))
    for t in soup.find_all(_DROP_TAGS):
        t.decompose()
    for t in soup.select("[id*=cookie], [class*=cookie], [id*=consent], [class*=consent]"):
        t.decompose()
    raw = soup.get_text("\n")
    return clean_text(raw + ("\n" + "\n".join(extra) if extra else ""))


def clean_text(raw: str) -> str:
    seen, out = set(), []
    for line in raw.splitlines():
        line = re.sub(r"\s+", " ", line).strip()
        if len(line) < 2:
            continue
        key = line.lower()
        if key in seen:
            continue
        seen.add(key)
        out.append(line)
    return "\n".join(out)


def fetch_requests(url: str) -> Tuple[Optional[str], str]:
    try:
        r = requests.get(url, timeout=20, headers={
            "User-Agent": USER_AGENT, "Accept-Language": "fr-BE,fr;q=0.9,nl;q=0.7,en;q=0.5"})
    except requests.RequestException as e:
        return None, f"requests : {e}"
    if r.status_code in (404, 410):
        return None, f"requests : HTTP {r.status_code} (annonce retirée ?)"
    if r.status_code != 200:
        return None, f"requests : HTTP {r.status_code}"
    r.encoding = r.apparent_encoding if not r.encoding or r.encoding.lower() == "iso-8859-1" else r.encoding
    return html_to_text(r.text), "requests"


def fetch_playwright(url: str, headless: bool = True) -> Tuple[Optional[str], str]:
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        return None, "playwright non installé"
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=headless,
                                        args=["--disable-blink-features=AutomationControlled", "--no-sandbox"])
            try:
                context = browser.new_context(user_agent=USER_AGENT, locale="fr-BE",
                                              viewport={"width": 1366, "height": 900})
                context.add_init_script("Object.defineProperty(navigator, 'webdriver', {get: () => undefined})")
                page = context.new_page()
                resp = page.goto(url, wait_until="domcontentloaded", timeout=60000)
                if resp is not None and resp.status in (404, 410):
                    return None, f"playwright : HTTP {resp.status} (annonce retirée ?)"
                try:
                    page.wait_for_load_state("networkidle", timeout=15000)
                except Exception:
                    pass
                _accept_cookies(page)
                _expand_sections(page)
                html = page.content()
            finally:
                browser.close()
    except Exception as e:
        return None, f"playwright : {e}"
    return html_to_text(html), "playwright"


def _accept_cookies(page) -> None:
    for label in ("Tout accepter", "Accepter", "Accept all", "Alles accepteren", "J'accepte", "OK"):
        try:
            btn = page.get_by_role("button", name=re.compile(rf"^\s*{re.escape(label)}", re.I)).first
            if btn.is_visible(timeout=500):
                btn.click(timeout=2000)
                page.wait_for_timeout(500)
                return
        except Exception:
            continue


def _expand_sections(page) -> None:
    """Déplie « voir plus / tous les équipements » : les options sont souvent masquées."""
    pattern = re.compile(r"(voir|afficher|lire) (plus|tout|tous|toutes)|toon meer|meer weergeven|show more|alle uitrusting",
                         re.I)
    try:
        for el in page.get_by_text(pattern).all()[:8]:
            try:
                el.click(timeout=1500)
                page.wait_for_timeout(300)
            except Exception:
                continue
    except Exception:
        pass


def fetch_page_text(url: str, force_browser: bool = False, headless: bool = True) -> Tuple[str, str]:
    """(texte, méthode). Lève RuntimeError si aucune méthode ne donne de texte exploitable."""
    notes = []
    if not force_browser:
        text, how = fetch_requests(url)
        if text and len(text) >= MIN_PAGE_CHARS:
            return text, how
        notes.append(how if not text else f"requests : seulement {len(text)} caractères")
    text, how = fetch_playwright(url, headless=headless)
    # Certains sites (Spoticar) bloquent le navigateur invisible : second essai en fenêtre visible.
    if headless and (not text or len(text) < 300) and "retirée" not in how:
        notes.append(how if not text else f"playwright invisible : seulement {len(text)} caractères")
        text, how = fetch_playwright(url, headless=False)
    if text and len(text) >= 300:
        return text, how
    notes.append(how if not text else f"playwright : seulement {len(text)} caractères")
    raise RuntimeError("Page illisible (" + " ; ".join(notes) + "). Copier le texte de l'annonce dans un fichier "
                       "et relancer avec --text-file.")


# ====================================================================================================
# 3. Mots signal (sans IA)
# ====================================================================================================
def signal_hits(text: str, max_per_label: int = 4) -> Dict[str, List[str]]:
    """Extraits (ligne de la page) contenant un mot signal, par thème."""
    hits: Dict[str, List[str]] = {}
    lines = text.splitlines()
    normed = [_norm(l) for l in lines]
    for label, pats in SIGNAL_PATTERNS.items():
        rx = re.compile("|".join(pats))
        found = []
        for raw, n in zip(lines, normed):
            if rx.search(n) and len(raw) <= 400:
                found.append(raw)
            if len(found) >= max_per_label:
                break
        if found:
            hits[label] = found
    return hits


# ====================================================================================================
# 4. Ollama
# ====================================================================================================
class OllamaError(RuntimeError):
    """Ollama injoignable, modèle absent, erreur HTTP : inutile de continuer le lot."""


class ModelOutputError(Exception):
    """Ollama a répondu mais sans JSON exploitable (réponse vide, coupée...) : propre à une offre, on relance
    sans « thinking » puis on passe à l'offre suivante."""


def ollama_models(base_url: str) -> List[str]:
    try:
        r = requests.get(f"{base_url}/api/tags", timeout=(4, 10))  # tour éteinte : on le sait vite
        r.raise_for_status()
    except requests.RequestException as e:
        raise OllamaError(f"Ollama injoignable sur {base_url} : {e}. Variable OLLAMA_BASE_URL ou --ollama-url.")
    return sorted(m.get("name", "") for m in r.json().get("models", []))


def ensure_model(base_url: str, model: str) -> None:
    names = ollama_models(base_url)
    wanted = model if ":" in model else f"{model}:latest"
    if wanted not in names and model not in names:
        raise OllamaError(f"Modèle « {model} » absent de {base_url}. Sur la tour : ollama pull {model}\n"
                          f"Installés : {', '.join(names) or '(aucun)'}")


def ollama_chat(base_url: str, model: str, system: str, user: str, num_ctx: int, think: bool,
                timeout: int = 900) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """(réponse JSON validée par le schéma, statistiques). Si le modèle ne gère pas le « thinking », relance sans."""
    payload = {
        "model": model,
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
        "format": RESPONSE_SCHEMA,
        "stream": False,
        "keep_alive": "15m",
        # num_predict plafonne raisonnement + réponse : un raisonnement qui tourne en boucle (observé avec
        # gemma4:12b : 17 000 jetons sans conclure) échoue vite au lieu de bloquer plusieurs minutes.
        "options": {"temperature": 0, "num_ctx": num_ctx,
                    "num_predict": THINK_BUDGET + ANSWER_BUDGET if think else ANSWER_BUDGET},
        # Toujours explicite : sans « think: false », gemma4 raisonne quand même.
        "think": bool(think),
    }
    try:
        r = requests.post(f"{base_url}/api/chat", json=payload, timeout=timeout)
        if r.status_code == 400 and think and "think" in r.text.lower():
            payload.pop("think")  # modèle sans « thinking » : il ne raisonne pas, le paramètre est refusé
            r = requests.post(f"{base_url}/api/chat", json=payload, timeout=timeout)
        r.raise_for_status()
    except requests.RequestException as e:
        detail = getattr(getattr(e, "response", None), "text", "") or ""
        raise OllamaError(f"Appel Ollama en échec : {e} {detail[:300]}")
    body = r.json()
    msg = body.get("message") or {}
    content = msg.get("content", "") or ""
    try:
        result = json.loads(content)
    except json.JSONDecodeError:
        # Cas typique : le raisonnement a consommé tout le contexte, la réponse est vide ou coupée.
        raise ModelOutputError(
            f"réponse non JSON du modèle (fin : {body.get('done_reason')}, contexte {num_ctx}, "
            f"jetons générés {body.get('eval_count')}, raisonnement {len(msg.get('thinking') or '')} car., "
            f"réponse {len(content)} car.) : {content[:300]!r}")
    stats = {
        "model": body.get("model", model),
        "num_ctx": num_ctx,
        "think": bool(payload.get("think")),
        "prompt_tokens": body.get("prompt_eval_count"),
        "output_tokens": body.get("eval_count"),
        "duree_s": round((body.get("total_duration") or 0) / 1e9, 1),
    }
    return result, stats


def pick_num_ctx(prompt_chars: int, think: bool, max_ctx: int) -> int:
    # Réserve de sortie : JSON (~2-3 k jetons) + raisonnement, qui peut être long (16 k si « thinking »).
    need = int(prompt_chars / CHARS_PER_TOKEN) + ANSWER_BUDGET + (THINK_BUDGET if think else 0) + 512
    return min(max_ctx, max(8192, -(-need // 4096) * 4096))


# ====================================================================================================
# 5. Contrôle des citations
# ====================================================================================================
def quote_found(quote: str, page_norm: str, min_ratio: float = 0.85) -> bool:
    """Citation présente dans la page (après normalisation), ou quasi présente (petites différences
    d'espaces / ponctuation / un mot) ; une citation trop courte ne prouve rien."""
    q = _norm(quote)
    if len(q) < 8:
        return False
    if q in page_norm:
        return True
    # Ancre : plus long fragment commun, puis part de la citation retrouvée dans la fenêtre correspondante.
    m = difflib.SequenceMatcher(None, page_norm, q, autojunk=False).find_longest_match(0, len(page_norm), 0, len(q))
    if m.size < 8:
        return False
    start = max(0, m.a - m.b - 10)
    window = page_norm[start:start + len(q) + 20]
    matched = sum(b.size for b in difflib.SequenceMatcher(None, window, q, autojunk=False).get_matching_blocks())
    return matched / len(q) >= min_ratio


def check_points(points: List[Dict[str, Any]], page_text: str) -> Tuple[List[Dict], List[Dict]]:
    page_norm = _norm(page_text)
    kept, rejected = [], []
    for p in points or []:
        (kept if quote_found(p.get("citation", ""), page_norm) else rejected).append(p)
    return kept, rejected


# ====================================================================================================
# 6. Rapport
# ====================================================================================================
SENS_LABEL = {"positif": "➕ Points positifs", "negatif": "➖ Points négatifs", "a_verifier": "❓ À vérifier"}
IMPACT_ORDER = {"fort": 0, "moyen": 1, "faible": 2}


def render_markdown(url: str, ctx: Dict[str, Any], result: Dict[str, Any], kept: List[Dict], rejected: List[Dict],
                    hits: Dict[str, List[str]], meta: Dict[str, Any]) -> str:
    c = {k: re.sub(r"^(-?\d+)\.0$", r"\1", str(v or "")) for k, v in ctx["csv"].items()}
    title = " ".join(x for x in (ctx.get("marque"), ctx.get("modele")) if x) or "Offre"
    out = [f"# Revue d'offre — {title}", "", f"<{url}>", ""]
    if ctx["dans_la_liste"]:
        out.append(f"**Évaluation de l'outil** : variante {c.get('Variante', '?')} · {c.get('Année', '?')} · "
                   f"{c.get('Kilométrage', '?')} km · prix demandé {c.get('Prix Demandé (€)', '?')} € · "
                   f"prix estimé {c.get('Prix Estimé (€)', '?')} € · **indice {c.get('Indice Opportunité', '?')}**")
    else:
        out.append("**Offre absente de `output/best_ev_opportunities.csv`** : analyse sans contexte chiffré.")
    if result.get("variante_annonce"):
        out.append(f"\n**Version selon l'annonce** : {result['variante_annonce']}")
    out += ["", "## Synthèse", "", result.get("synthese") or "—", ""]

    for sens in ("negatif", "positif", "a_verifier"):
        items = sorted((p for p in kept if p.get("sens") == sens), key=lambda p: IMPACT_ORDER.get(p.get("impact"), 3))
        if not items:
            continue
        out += [f"## {SENS_LABEL[sens]}", ""]
        for p in items:
            out.append(f"- **{p.get('constat', '').strip()}** — impact {p.get('impact')}, certitude {p.get('certitude')}"
                       f" · _{p.get('categorie', '').replace('_', ' ')}_")
            out.append(f"  > « {p.get('citation', '').strip()} »")
            if p.get("pourquoi_hors_evaluation"):
                out.append(f"  Hors évaluation : {p['pourquoi_hors_evaluation'].strip()}")
        out.append("")
    if not kept:
        out += ["_Aucun point vérifiable relevé par le modèle._", ""]

    if result.get("questions_vendeur"):
        out += ["## Questions à poser au vendeur", ""] + [f"- {q}" for q in result["questions_vendeur"]] + [""]

    if hits:
        out += ["## Mots signal repérés sans IA", "",
                "_Repérage brut (FR / NL / EN / DE) : « sans accident » contient aussi « accident ». "
                "À lire, surtout si le modèle n'en dit rien._", ""]
        for label, lines in hits.items():
            out.append(f"- **{label}** : " + " · ".join(f"« {l} »" for l in lines))
        out.append("")

    if rejected:
        out += ["## Écartés : citation introuvable dans la page", "",
                "_Le modèle a probablement inventé ou reformulé ces points : à ne pas croire sans vérifier._", ""]
        for p in rejected:
            out.append(f"- ({p.get('sens')}) {p.get('constat', '').strip()} — « {p.get('citation', '').strip()} »")
        out.append("")

    out += ["---", f"_Généré le {meta['date']} · page lue par {meta['methode']} ({meta['page_chars']} caractères"
            f"{', tronquée' if meta['tronquee'] else ''}) · modèle {meta['stats'].get('model')} "
            f"(contexte {meta['stats'].get('num_ctx')}, {meta['stats'].get('duree_s')} s). "
            "Analyse automatique d'une IA locale : vérifier chaque point sur l'annonce._"]
    return "\n".join(out) + "\n"


# ====================================================================================================
# Programme principal
# ====================================================================================================
def analyze_offer(url: str, model: str, base_url: str, text_file: Optional[Path], force_browser: bool,
                  headless: bool, think: bool, max_ctx: int) -> Tuple[Dict[str, Any], str]:
    """(enregistrement à mémoriser, rapport Markdown). Écrit aussi le rapport et ses annexes dans output/reviews/."""
    ctx = build_context(url)
    print(f"🔎 Contexte : {'offre de la liste' if ctx['dans_la_liste'] else 'offre absente de la liste'}"
          f" · variante {ctx['variante_nom'] or 'inconnue'}")

    if text_file:
        page_text, method = clean_text(text_file.read_text(encoding="utf-8")), f"fichier {text_file.name}"
    else:
        print("🌐 Lecture de la page...")
        page_text, method = fetch_page_text(url, force_browser=force_browser, headless=headless)
    truncated = len(page_text) > MAX_PAGE_CHARS
    page_text = page_text[:MAX_PAGE_CHARS]
    print(f"   {len(page_text)} caractères ({method}{', tronqué' if truncated else ''})")

    hits = signal_hits(page_text)
    user = (f"CONTEXTE DE L'ÉVALUATION\n{context_for_prompt(ctx)}\n\n"
            f"DATE DU JOUR : {datetime.now():%d/%m/%Y}\n\nURL : {url}\n\nTEXTE DE LA PAGE DE L'ANNONCE (extrait du site, une ligne par bloc)\n"
            f"<<<\n{page_text}\n>>>")
    num_ctx = pick_num_ctx(len(SYSTEM_PROMPT) + len(user), think, max_ctx)
    print(f"🤖 Analyse par {model} sur {base_url} (contexte {num_ctx} jetons"
          f"{', raisonnement activé' if think else ''})...")
    try:
        result, stats = ollama_chat(base_url, model, SYSTEM_PROMPT, user, num_ctx=num_ctx, think=think)
    except ModelOutputError as e:
        if not think:
            raise
        print(f"   ⚠️ {e}\n   Nouvel essai sans raisonnement...")
        num_ctx = pick_num_ctx(len(SYSTEM_PROMPT) + len(user), False, max_ctx)
        result, stats = ollama_chat(base_url, model, SYSTEM_PROMPT, user, num_ctx=num_ctx, think=False)
    kept, rejected = check_points(result.get("points", []), page_text)
    print(f"   {stats.get('duree_s')} s · {len(kept)} point(s) retenu(s), {len(rejected)} écarté(s)")

    now = datetime.now()
    meta = {"date": now.strftime("%d/%m/%Y %H:%M"), "methode": method, "page_chars": len(page_text),
            "tronquee": truncated, "stats": stats}
    md = render_markdown(url, ctx, result, kept, rejected, hits, meta)

    REVIEWS_DIR.mkdir(parents=True, exist_ok=True)
    base = REVIEWS_DIR / review_store.report_basename(url, ctx.get("modele") or "offre")
    base.with_suffix(".md").write_text(md, encoding="utf-8")
    base.with_suffix(".page.txt").write_text(page_text, encoding="utf-8")
    record = {
        "url": url,
        "revue_le": now.isoformat(timespec="seconds"),
        "modele_ia": stats.get("model"),
        "prix_demande": ctx["csv"].get("Prix Demandé (€)") or ctx["listing"].get("price"),
        "indice_au_moment": ctx["csv"].get("Indice Opportunité"),
        "variante_outil": ctx.get("variante_nom"),
        "variante_annonce": result.get("variante_annonce"),
        "synthese": result.get("synthese"),
        "points_retenus": kept,
        "points_ecartes": rejected,
        "questions_vendeur": result.get("questions_vendeur") or [],
        "mots_signal": hits,
        "lecture": {"methode": method, "caracteres": len(page_text), "tronquee": truncated},
        "stats": stats,
        # Chemin relatif au classeur Excel (output/) : le lien reste valable si le dossier du projet bouge.
        "rapport": base.with_suffix(".md").relative_to(paths.OUTPUT_DIR).as_posix(),
    }
    return record, md


def top_offers(n: int, segment: Optional[str] = None, per_segment: bool = False) -> List[Dict[str, str]]:
    """Les n premières offres de l'export (déjà triées par indice décroissant), éventuellement d'un segment ;
    per_segment : les n premières de CHAQUE segment."""
    if not EXPORT_CSV.exists():
        raise RuntimeError(f"{EXPORT_CSV} introuvable : lancer d'abord batch\\estimate.bat (ou full.bat).")
    with EXPORT_CSV.open(encoding="utf-8-sig", newline="") as f:
        rows = [r for r in csv.DictReader(f) if r.get("Lien Annonce")]
    if segment:
        rows = [r for r in rows if (r.get("Seg.") or "").upper() == segment.upper()]
    if not per_segment:
        return rows[:n]
    taken: Dict[str, int] = {}
    out = []
    for r in rows:
        seg = (r.get("Seg.") or "?").upper()
        if taken.get(seg, 0) < n:
            taken[seg] = taken.get(seg, 0) + 1
            out.append(r)
    return out


def run(urls: List[str], args: argparse.Namespace) -> int:
    """Revue de chaque URL (mémorisée dans data/offer_reviews.json). Code retour 0 si aucune revue n'a échoué."""
    base_url = args.ollama_url.rstrip("/")
    store = review_store.open_store()
    todo = [u for u in urls if args.force or _url_key(u) not in store]
    for u in urls:
        if u not in todo:
            rec = store.get(_url_key(u))
            print(f"⏭️  Déjà revue le {str(rec.get('revue_le', '?'))[:10]} ({rec.get('rapport')}) : {u}")
    if len(urls) == 1 and not todo:
        report = paths.OUTPUT_DIR / str(store.get(_url_key(urls[0])).get("rapport", ""))
        if report.is_file():
            print("\n" + report.read_text(encoding="utf-8"))
        print("   --force pour refaire la revue.")
        return 0
    if not todo:
        print("Rien à faire : toutes ces offres ont déjà une revue (--force pour les refaire).")
        return 0

    try:
        ensure_model(base_url, args.model)
    except OllamaError as e:
        if not args.if_available:
            raise
        print(f"⏭️  Revue IA sautée : {e}")
        return 0
    failures = []
    for i, url in enumerate(todo, 1):
        print(f"\n===== [{i}/{len(todo)}] {url}")
        try:
            record, md = analyze_offer(url, args.model, base_url, args.text_file, args.browser or args.show_browser,
                                       not args.show_browser, args.think, args.max_ctx)
        except OllamaError:
            raise  # Ollama tombé : inutile d'enchaîner les échecs
        except Exception as e:  # page retirée, bloquée... : on passe à la suivante, elle sera retentée
            print(f"❌ {e}")
            failures.append(url)
            continue
        store.put(_url_key(url), record)
        store.save()  # après chaque offre : une interruption ne perd pas les revues déjà faites
        if len(todo) == 1:
            print("\n" + md)
        print(f"📝 Rapport : {paths.OUTPUT_DIR / record['rapport']}")

    done = len(todo) - len(failures)
    print(f"\n✅ {done} revue(s) enregistrée(s) dans {paths.OFFER_REVIEWS}"
          + (f" ; {len(failures)} en échec (retentées au prochain passage) :\n  " + "\n  ".join(failures)
             if failures else ""))
    return 1 if failures and not done else 0


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Points positifs / négatifs d'offres, absents de l'évaluation.")
    ap.add_argument("url", nargs="?", help="URL de l'annonce (entre guillemets)")
    ap.add_argument("--top", type=int, metavar="N", help="revue des N meilleures offres de l'export")
    ap.add_argument("--segment", choices=["A", "B", "C", "a", "b", "c"], help="avec --top : seulement ce segment")
    ap.add_argument("--per-segment", action="store_true", help="avec --top : les N meilleures de chaque segment")
    ap.add_argument("--if-available", action="store_true",
                    help="Ollama injoignable ou modèle absent : saute la revue sans erreur (utilisé par full.bat)")
    ap.add_argument("--force", action="store_true", help="refait les revues déjà mémorisées")
    ap.add_argument("--model", default=DEFAULT_MODEL, help=f"modèle Ollama (défaut {DEFAULT_MODEL}, "
                                                           "ou variable CARSCRAPPER_REVIEW_MODEL)")
    ap.add_argument("--ollama-url", default=DEFAULT_OLLAMA_URL, help="défaut : OLLAMA_BASE_URL ou la tour")
    ap.add_argument("--text-file", type=Path, help="texte de l'annonce copié à la main (site qui bloque)")
    ap.add_argument("--browser", action="store_true", help="lire directement avec Playwright")
    ap.add_argument("--show-browser", action="store_true", help="Playwright en fenêtre visible (cookies, captcha)")
    ap.add_argument("--think", action="store_true",
                    help="active le raisonnement du modèle (plus lent, instable avec gemma4:12b : repli automatique "
                         "sans raisonnement si la réponse est vide)")
    ap.add_argument("--no-think", action="store_true", help=argparse.SUPPRESS)  # compatibilité : c'est le défaut
    ap.add_argument("--max-ctx", type=int, default=32768, help="contexte maximal en jetons (défaut 32768)")
    ap.add_argument("--list-models", action="store_true", help="liste les modèles de l'instance Ollama")
    args = ap.parse_args(argv)

    try:
        if args.list_models:
            print("\n".join(ollama_models(args.ollama_url.rstrip("/"))))
            return 0
        if args.top:
            if args.url:
                ap.error("donner une URL OU --top N, pas les deux")
            if args.text_file:
                ap.error("--text-file ne vaut que pour une seule URL")
            rows = top_offers(args.top, args.segment, args.per_segment)
            print(f"📋 {len(rows)} meilleure(s) offre(s)" + (f" du segment {args.segment.upper()}" if args.segment else "")
                  + (f" ({args.top} par segment)" if args.per_segment else ""))
            for r in rows:
                print(f"   {r.get('Indice Opportunité', '?'):>6}  {r.get('Marque', '')} {r.get('Modèle', '')}"
                      f" · {r.get('Prix Demandé (€)', '?')} €")
            return run([r["Lien Annonce"] for r in rows], args)
        if not args.url:
            ap.error("URL de l'annonce ou --top N attendu")
        return run([args.url], args)
    except (OllamaError, RuntimeError) as e:
        print(f"❌ {e}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
