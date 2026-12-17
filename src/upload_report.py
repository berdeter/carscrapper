#!/usr/bin/env python3
"""Envoie la version publiable des résultats au site (route POST /api/public-routes/ingest).

Dossier envoyé par défaut : ``output/public`` (écrit par l'estimateur, voir public_export.py) : classeur
SANS prix estimé, indice d'opportunité ni coefficients (classement par « Étoiles » et « Rang ») et rapports
de revue nettoyés. Un dossier qui contient encore une de ces données (ex. ``--dir output``) est refusé.

Le dossier est compressé en ``output.zip`` (le CONTENU du dossier est à la racine
de l'archive : classeur .xlsx + dossier ``reviews/``), puis posté en multipart/form-data
dans le champ ``file``. L'authentification se fait par le jeton de la variable
d'environnement EV_INGEST_TOKEN (en-tête ``x-ingest-token``).

Configuration (variables d'environnement) :
    EV_INGEST_TOKEN   jeton partagé (obligatoire)
    EV_INGEST_URL     URL du site publié, avec ou sans le chemin
                      ex. https://mon-site.base44.app  ou  https://mon-site.base44.app/api/public-routes/ingest

Usage en ligne de commande :
    python upload_report.py                      # envoie output/public
    python upload_report.py --dir C:\\chemin\\output
    python upload_report.py --dry-run            # contrôle + zip, sans envoi
    python upload_report.py --keep-zip           # conserve output.zip dans le dossier courant
    python upload_report.py --format json --dry-run   # valide output/ingest/ingest.json sans rien envoyer

Usage depuis Python :
    from upload_report import post_output
    resume = post_output()
"""
from __future__ import annotations

import argparse
import gzip
import json
import os
import shutil
import sys
import tempfile
import zipfile
from pathlib import Path

import requests

import paths
from public_export import find_leaks, private_headers

INGEST_PATH = "/api/public-routes/ingest"
TOKEN_ENV = "EV_INGEST_TOKEN"
URL_ENV = "EV_INGEST_URL"
SHEET_NAME = "Analyse Opportunités EV"
DOC_SHEETS = ("Lisez-moi", "Colonnes", "Méthode", "Road trip", "Revue IA")  # version publique (excel_doc, public=True)
DEFAULT_TIMEOUT = 300  # secondes (import de plusieurs dizaines de rapports)

_IGNORED_NAMES = {".DS_Store", "Thumbs.db", "desktop.ini"}
_IGNORED_DIRS = {"__pycache__", ".git"}


class UploadError(RuntimeError):
    """Erreur de préparation ou d'envoi (message destiné à l'utilisateur)."""


# --------------------------------------------------------------------------- #
# Préparation de l'archive
# --------------------------------------------------------------------------- #
def _iter_files(root: Path):
    """Fichiers à archiver, chemins relatifs triés (hors fichiers temporaires)."""
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(root)
        if any(part in _IGNORED_DIRS for part in rel.parts):
            continue
        if path.name in _IGNORED_NAMES or path.name.startswith("~$"):
            continue  # ~$ = fichier de verrou Excel
        yield path, rel


def check_structure(output_dir: Path) -> list[str]:
    """Contrôle local (même logique que le serveur). Retourne la liste des avertissements."""
    problems: list[str] = []
    xlsx = [p for p, rel in _iter_files(output_dir) if p.suffix.lower() == ".xlsx"]
    mds = [p for p, rel in _iter_files(output_dir)
           if p.suffix.lower() == ".md" and rel.parts[0].lower() == "reviews"]

    if not xlsx:
        problems.append("aucun classeur .xlsx dans le dossier")
    elif len(xlsx) > 1:
        problems.append(f"plusieurs classeurs .xlsx trouvés ({', '.join(p.name for p in xlsx)})")
    if not mds:
        problems.append("aucun rapport .md dans le sous-dossier reviews/")
    for md in mds:
        leaks = find_leaks(md.read_text(encoding="utf-8", errors="replace"))
        if leaks:
            problems.append(f"{md.name} cite un prix estimé ou un indice : « {leaks[0]} »")

    if len(xlsx) == 1:
        try:  # contrôle facultatif de l'onglet, si openpyxl est installé
            from openpyxl import load_workbook

            wb = load_workbook(xlsx[0], read_only=True)
            if SHEET_NAME not in wb.sheetnames:
                problems.append(f"onglet « {SHEET_NAME} » absent du classeur")
            else:
                header = next(wb[SHEET_NAME].iter_rows(min_row=1, max_row=1, values_only=True), ())
                private = private_headers(header)
                if private:
                    problems.append("colonnes non publiables dans le classeur : " + ", ".join(private)
                                    + f" (envoyer {paths.PUBLIC_DIR}, pas le dossier output complet)")
                for col in ("Étoiles", "Rang"):
                    if col not in header:
                        problems.append(f"colonne « {col} » absente du classeur (relancer estimate.bat)")
            # Documentation publique (affichée sur la page Comprendre) : un échec de excel_doc n'est qu'un
            # avertissement à l'estimation, il ne doit pas publier un classeur sans documentation.
            missing = [s for s in DOC_SHEETS if s not in wb.sheetnames]
            if missing:
                problems.append("onglets de documentation absents : " + ", ".join(missing)
                                + " (voir les avertissements de l'estimation)")
            if "Méthode prix" in wb.sheetnames:
                problems.append("onglet « Méthode prix » présent : c'est la documentation complète, pas la publique")
            wb.close()
        except ImportError:
            pass
        except Exception as exc:  # classeur illisible
            problems.append(f"classeur illisible : {exc}")
    return problems


def build_zip(output_dir: Path, zip_path: Path) -> int:
    """Crée ``zip_path`` avec le contenu de ``output_dir`` à la racine. Retourne le nb de fichiers."""
    count = 0
    zip_resolved = zip_path.resolve()
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for path, rel in _iter_files(output_dir):
            if path.resolve() == zip_resolved:
                continue
            zf.write(path, arcname=rel.as_posix())
            count += 1
    return count


# --------------------------------------------------------------------------- #
# Envoi
# --------------------------------------------------------------------------- #
def _resolve_url(url: str | None) -> str:
    url = (url or os.environ.get(URL_ENV, "")).strip()
    if not url:
        raise UploadError(
            f"URL du site inconnue : définissez la variable d'environnement {URL_ENV} "
            f"(ex. https://mon-site.base44.app) ou passez --url."
        )
    if not url.startswith(("http://", "https://")):
        url = "https://" + url
    if INGEST_PATH not in url:
        url = url.rstrip("/") + INGEST_PATH
    return url


def _describe_error(response: requests.Response) -> str:
    """Message lisible pour une réponse non-200 (401, 422, ...)."""
    try:
        data = response.json()
    except ValueError:
        return response.text.strip()[:2000] or "(réponse vide)"
    lines = []
    if isinstance(data, dict):
        for key in ("error", "message"):
            if data.get(key):
                lines.append(str(data[key]))
        for key in ("issues", "problems", "problemes", "errors", "details"):
            items = data.get(key)
            if isinstance(items, list):
                lines += [f"  - {i if isinstance(i, str) else json.dumps(i, ensure_ascii=False)}"
                          for i in items]
    return "\n".join(lines) or json.dumps(data, ensure_ascii=False, indent=2)


def post_output(
    output_dir: str | os.PathLike = paths.PUBLIC_DIR,
    url: str | None = None,
    token: str | None = None,
    dry_run: bool = False,
    keep_zip: bool = False,
    timeout: int = DEFAULT_TIMEOUT,
) -> dict:
    """Zippe ``output_dir`` en output.zip et le poste au site. Retourne le résumé JSON du serveur.

    Lève UploadError en cas de problème (dossier non conforme, jeton refusé, rejet 422...).
    """
    out = Path(output_dir).expanduser().resolve()
    if not out.is_dir():
        raise UploadError(f"dossier introuvable : {out}")

    problems = check_structure(out)
    if problems:
        raise UploadError("structure non conforme, envoi annulé :\n  - " + "\n  - ".join(problems))

    token = (token or os.environ.get(TOKEN_ENV, "")).strip()
    if not token and not dry_run:
        raise UploadError(f"jeton absent : définissez la variable d'environnement {TOKEN_ENV}.")
    target = None if dry_run and not (url or os.environ.get(URL_ENV)) else _resolve_url(url)

    tmp_dir = Path(tempfile.mkdtemp(prefix="ev_upload_"))
    zip_path = (Path.cwd() if keep_zip else tmp_dir) / "output.zip"
    try:
        nb = build_zip(out, zip_path)
        size_kb = zip_path.stat().st_size / 1024
        print(f"Archive output.zip : {nb} fichiers, {size_kb:.0f} Ko")

        if dry_run:
            print("Mode --dry-run : aucun envoi." + (f" Cible : {target}" if target else ""))
            return {"dry_run": True, "files": nb, "zip": str(zip_path) if keep_zip else None}

        print(f"Envoi vers {target} ...")
        try:
            with open(zip_path, "rb") as fh:
                response = requests.post(
                    target,
                    headers={"x-ingest-token": token},
                    files={"file": ("output.zip", fh, "application/zip")},
                    timeout=timeout,
                )
        except requests.RequestException as exc:
            raise UploadError(f"échec de connexion : {exc}") from exc

        if response.status_code == 200:
            try:
                return response.json()
            except ValueError:
                return {"status": "ok", "raw": response.text}
        if response.status_code == 401:
            raise UploadError(f"jeton refusé (401). Vérifiez {TOKEN_ENV} et le secret INGEST_TOKEN du site.")
        if response.status_code == 404:
            raise UploadError("route introuvable (404) : l'app a-t-elle été republiée ? URL utilisée : " + target)
        if response.status_code == 422:
            raise UploadError("archive rejetée par le site (422), rien n'a été écrit en base :\n"
                              + _describe_error(response))
        raise UploadError(f"réponse inattendue HTTP {response.status_code} :\n" + _describe_error(response))
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


JSON_BLOCK = paths.ROOT / "ENVOI_JSON_DESACTIVE.txt"   # présent tant que le site n'accepte pas le format JSON


def post_json(
    json_path: str | os.PathLike = paths.INGEST_JSON,
    url: str | None = None,
    token: str | None = None,
    dry_run: bool = False,
    timeout: int = DEFAULT_TIMEOUT,
) -> dict:
    """Valide puis envoie la charge utile JSON v2 (output/ingest/ingest.json), compressée en gzip."""
    from ingest_payload import validate
    from public_export import find_leaks

    path = Path(json_path).expanduser().resolve()
    if not path.is_file():
        raise UploadError(f"fichier introuvable : {path} (lancer l'estimation pour le générer)")
    raw = path.read_bytes()
    payload = json.loads(raw.decode("utf-8"))

    problems = validate(payload)
    texts = [(f"offre {o['id']}", (o.get("review") or {}).get("report_md") or "") for o in payload.get("offers", [])]
    texts += [(f"doc {d['id']}", d["markdown"]) for d in payload.get("docs", [])]
    problems += [f"{name} : {line}" for name, md in texts for line in find_leaks(md)]
    if problems:
        raise UploadError("charge utile non conforme, envoi annulé :\n  - " + "\n  - ".join(problems[:20]))

    body = gzip.compress(raw)
    print(f"Charge utile JSON : {len(payload['offers'])} actives, {len(payload['retired_offers'])} retirées, "
          f"{len(payload['docs'])} documents, {len(raw) / 1024:.0f} Ko ({len(body) / 1024:.0f} Ko compressés)")
    if dry_run:
        print("Mode --dry-run : charge utile valide, aucun envoi.")
        return {"dry_run": True, "offers": len(payload["offers"]), "retired": len(payload["retired_offers"])}
    if JSON_BLOCK.exists():
        raise UploadError(f"envoi JSON désactivé dans ce dossier ({JSON_BLOCK.name}) : le site n'accepte pas encore "
                          "ce format. Supprimer ce fichier une fois le site adapté.")

    token = (token or os.environ.get(TOKEN_ENV, "")).strip()
    if not token:
        raise UploadError(f"jeton absent : définissez la variable d'environnement {TOKEN_ENV}.")
    target = _resolve_url(url)
    print(f"Envoi vers {target} ...")
    try:
        response = requests.post(target, data=body, timeout=timeout, headers={
            "x-ingest-token": token, "Content-Type": "application/json", "Content-Encoding": "gzip"})
    except requests.RequestException as exc:
        raise UploadError(f"échec de connexion : {exc}") from exc
    if response.status_code == 200:
        try:
            return response.json()
        except ValueError:
            return {"status": "ok", "raw": response.text}
    if response.status_code == 401:
        raise UploadError(f"jeton refusé (401). Vérifiez {TOKEN_ENV} et le secret INGEST_TOKEN du site.")
    if response.status_code == 404:
        raise UploadError("route introuvable (404) : l'app a-t-elle été republiée ? URL utilisée : " + target)
    if response.status_code == 422:
        raise UploadError("charge utile rejetée par le site (422), rien n'a été écrit en base :\n" + _describe_error(response))
    raise UploadError(f"réponse inattendue HTTP {response.status_code} :\n" + _describe_error(response))


# --------------------------------------------------------------------------- #
# Ligne de commande
# --------------------------------------------------------------------------- #
def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):  # consoles Windows : éviter les erreurs d'encodage
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")

    parser = argparse.ArgumentParser(description="Envoie le dossier output au site (zip + POST).")
    parser.add_argument("--dir", default=str(paths.PUBLIC_DIR),
                        help=f"dossier à envoyer (défaut : {paths.PUBLIC_DIR}, écrit par l'estimateur)")
    parser.add_argument("--url", help=f"URL du site (défaut : variable {URL_ENV})")
    parser.add_argument("--dry-run", action="store_true", help="contrôle et zip sans envoi")
    parser.add_argument("--keep-zip", action="store_true", help="conserve output.zip dans le dossier courant")
    parser.add_argument("--timeout", type=int, default=DEFAULT_TIMEOUT, help="délai en secondes")
    parser.add_argument("--format", choices=("xlsx", "json"), default="xlsx",
                        help="xlsx : archive zip actuelle (défaut) ; json : charge utile v2 (output/ingest/ingest.json)")
    args = parser.parse_args(argv)

    try:
        if args.format == "json":
            resume = post_json(url=args.url, dry_run=args.dry_run, timeout=args.timeout)
        else:
            resume = post_output(args.dir, url=args.url, dry_run=args.dry_run,
                                 keep_zip=args.keep_zip, timeout=args.timeout)
    except UploadError as exc:
        print(f"ERREUR : {exc}", file=sys.stderr)
        return 1

    if not args.dry_run:
        print("Import réussi. Résumé du serveur :")
        print(json.dumps(resume, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
