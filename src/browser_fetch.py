"""Téléchargement par un vrai navigateur (Playwright), pour les sites qui refusent requests."""
import base64
from typing import Optional, Tuple
from urllib.parse import urlparse

# fetch() lancé depuis la page : même empreinte réseau et mêmes cookies que le navigateur.
_JS_FETCH = """async (url) => {
  const r = await fetch(url, {credentials: 'include'});
  const o = new Uint8Array(await r.arrayBuffer());
  let s = '';
  for (let i = 0; i < o.length; i += 32768) s += String.fromCharCode.apply(null, o.subarray(i, i + 32768));
  return {status: r.status, b64: btoa(s)};
}"""


def _lancer(p, headless: bool):
  """Chrome installé sur le poste de préférence, sinon le Chromium de Playwright."""
  options = {"headless": headless, "args": ["--disable-blink-features=AutomationControlled"]}
  try:
    return p.chromium.launch(channel="chrome", **options)
  except Exception:
    return p.chromium.launch(**options)


def telecharger(url: str, headless: bool = True, timeout_s: int = 45) -> Tuple[Optional[bytes], int]:
  """(contenu, statut HTTP). Statut 0 : le navigateur a échoué (le détail est affiché)."""
  try:
    from playwright.sync_api import sync_playwright
    from playwright.sync_api import TimeoutError as Delai
  except ImportError:
    print("   ⚠️ playwright non installé : pip install playwright && python -m playwright install chromium")
    return None, 0
  try:
    with sync_playwright() as p:
      browser = _lancer(p, headless)
      try:
        sonde = browser.new_page()
        ua = sonde.evaluate("navigator.userAgent").replace("HeadlessChrome", "Chrome")
        sonde.close()
        page = browser.new_context(user_agent=ua, locale="fr-BE").new_page()
        if url.lower().split("?", 1)[0].endswith(".pdf"):
          u = urlparse(url)
          page.goto(f"{u.scheme}://{u.netloc}/", wait_until="domcontentloaded", timeout=timeout_s * 1000)
          r = page.evaluate(_JS_FETCH, url)
          return base64.b64decode(r["b64"]), r["status"]
        resp = page.goto(url, wait_until="domcontentloaded", timeout=timeout_s * 1000)
        try:
          page.wait_for_load_state("networkidle", timeout=8000)
        except Delai:
          pass  # certains sites ne s'arrêtent jamais de charger
        return page.content().encode("utf-8"), resp.status if resp else 0
      finally:
        browser.close()
  except Exception as e:
    print(f"   ⚠️ playwright ({'invisible' if headless else 'visible'}) : {str(e).splitlines()[0]}")
    return None, 0
