import os
import re
import json
import base64
import asyncio
from urllib.parse import urlparse
from bs4 import BeautifulSoup
from dedup import extract_agency_ref, generate_fingerprint

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
COOKIES_PATH = os.path.join(BASE_DIR, "data", "fb_session.json")
RENDER_B64_PATH = os.path.join(BASE_DIR, "data", "fb_session_render_b64.txt")


def ensure_session_file():
    """
    Ripristina automaticamente data/fb_session.json dalla variabile d'ambiente
    FB_SESSION_B64 (utile su Render, dove il filesystem è effimero e i segreti
    non vanno mai caricati su GitHub).
    """
    if os.path.exists(COOKIES_PATH):
        return True

    env_b64 = os.getenv("FB_SESSION_B64", "").strip()
    if env_b64:
        try:
            os.makedirs(os.path.dirname(COOKIES_PATH), exist_ok=True)
            decoded = base64.b64decode(env_b64).decode("utf-8")
            json.loads(decoded)  # Verifica validità JSON
            with open(COOKIES_PATH, "w", encoding="utf-8") as f:
                f.write(decoded)
            print("[Facebook Scraper] Sessione ripristinata da variabile FB_SESSION_B64.")
            return True
        except Exception as e:
            print(f"[Facebook Scraper] Errore decodifica FB_SESSION_B64: {e}")
    return False


async def _launch_browser(p, headless=True):
    """Avvia Chrome di sistema, Edge di sistema o Chromium di Playwright come fallback."""
    for ch in ("chrome", "msedge", None):
        try:
            if ch:
                return await p.chromium.launch(headless=headless, channel=ch)
            return await p.chromium.launch(headless=headless)
        except Exception:
            continue
    raise RuntimeError("Nessun browser compatibile (Chrome/Edge/Chromium) trovato.")


async def init_facebook_login():
    """
    Apre un browser visibile per consentire all'utente di effettuare il login manuale
    con l'account Facebook dedicato e salvare la sessione (cookies + stringa Base64 per Render).
    """
    try:
        from playwright.async_api import async_playwright
    except ImportError:
        print("[Facebook Scraper] Playwright non è installato. Esegui: pip install playwright")
        return False

    os.makedirs(os.path.dirname(COOKIES_PATH), exist_ok=True)
    async with async_playwright() as p:
        browser = await _launch_browser(p, headless=False)
        context = await browser.new_context(locale="it-IT")
        page = await context.new_page()

        print("[Facebook Login] Apertura pagina di login di Facebook...")
        await page.goto("https://www.facebook.com/login")
        print("[Facebook Login] Effettua il login manualmente nel browser aperto (hai 5 minuti, inclusa eventuale verifica 2FA)...")

        # Attende fino a 300 secondi che l'utente completi il login
        for _ in range(60):
            await asyncio.sleep(5)
            cookies = await context.cookies()
            if any(c.get("name") == "c_user" for c in cookies) and any(c.get("name") == "xs" for c in cookies):
                # Attende qualche secondo extra per stabilizzare tutti i cookie dopo il redirect
                await asyncio.sleep(4)
                await context.storage_state(path=COOKIES_PATH)
                with open(COOKIES_PATH, "rb") as f:
                    b64_str = base64.b64encode(f.read()).decode("ascii")
                with open(RENDER_B64_PATH, "w", encoding="utf-8") as f_b64:
                    f_b64.write(b64_str)

                print(f"[Facebook Login] Login rilevato con successo! Sessione salvata in: {COOKIES_PATH}")
                print(f"[Facebook Login] Stringa Base64 per Render salvata in: {RENDER_B64_PATH}")
                await browser.close()
                return True

        await browser.close()
        print("[Facebook Login] Timeout login (5 minuti trascorsi senza completare l'accesso).")
        return False


def _parse_post_text_to_item(text_content, post_url, img_url=""):
    """Converte il testo grezzo di un post Facebook in un dizionario annuncio se pertinente."""
    if not text_content or len(text_content) < 50:
        return None

    text_lower = text_content.lower()
    if not any(k in text_lower for k in ["vend", "appartament", "casa", "quadrilocale", "trilocale", "pentavano", "attico"]):
        return None

    # Estrazione Prezzo
    price_match = re.search(r'(?:€|euro)\s*([0-9]{1,3}(?:\.[0-9]{3})+)', text_content, re.IGNORECASE)
    if not price_match:
        price_match = re.search(r'([0-9]{1,3}(?:\.[0-9]{3})+)\s*(?:€|euro)', text_content, re.IGNORECASE)
    price = float(price_match.group(1).replace(".", "")) if price_match else 0.0

    if price > 0 and (price < 180000 or price > 400000):
        return None

    # Mq
    mq_match = re.search(r'\b(\d{2,3})\s*(?:mq|m²|m2|metri\s*quadri)\b', text_lower)
    mq = float(mq_match.group(1)) if mq_match else 0.0

    # Vani / Camere / Bagni
    rooms_m = re.search(r'\b(\d{1,2})\s*(?:vani|locali)\b', text_lower)
    rooms = int(rooms_m.group(1)) if rooms_m and int(rooms_m.group(1)) <= 12 else 0

    bed_m = re.search(r'\b(\d{1,2})\s*(?:camere|stanze\s+da\s+letto)\b', text_lower)
    if bed_m and int(bed_m.group(1)) <= 8:
        bedrooms = int(bed_m.group(1))
    elif "tre camere" in text_lower or "quadrilocale" in text_lower:
        bedrooms = 3
    else:
        bedrooms = max(rooms - 2, 0) if rooms >= 4 else 0

    bath_m = re.search(r'\b(\d{1,2})\s*(?:bagni|bagno|servizi)\b', text_lower)
    if bath_m and int(bath_m.group(1)) <= 6:
        bathrooms = int(bath_m.group(1))
    elif "due bagni" in text_lower or "doppi servizi" in text_lower or "doppio servizio" in text_lower:
        bathrooms = 2
    else:
        bathrooms = 0

    agency_ref = extract_agency_ref(text_content)
    fingerprint = generate_fingerprint(price, mq, "", "Facebook", bathrooms)

    clean_first_line = re.sub(r'\s+', ' ', text_content).strip()[:65]
    return {
        "external_id": f"fb_{abs(hash(post_url))}",
        "url": post_url,
        "title": f"[Facebook] {clean_first_line}...",
        "description": text_content[:1000],
        "price": price,
        "mq": mq,
        "rooms": rooms,
        "bedrooms": bedrooms,
        "bathrooms": bathrooms,
        "floor": "",
        "floor_number": 0,
        "has_elevator": True if "ascensore" in text_lower and "senza" not in text_lower else None,
        "has_terrace": 1 if "terrazz" in text_lower else 0,
        "terrace_mq": 0,
        "has_garden": 1 if "giardin" in text_lower else 0,
        "garden_mq": 0,
        "has_balcony": 1 if "balcon" in text_lower else 0,
        "has_garage": 1 if "garage" in text_lower or "box" in text_lower or "posto auto" in text_lower else 0,
        "is_renovated": 1 if "ristrutturato" in text_lower else 0,
        "is_to_renovate": 1 if "da ristrutturare" in text_lower else 0,
        "is_furnished": 1 if "arredato" in text_lower else 0,
        "zone_name": "",
        "image_url": img_url,
        "agency_ref": agency_ref,
        "fingerprint": fingerprint
    }


def _scrape_fb_lightweight_http(target_url):
    """
    Fallback leggero tramite curl_cffi + cookie di sessione (compatibile con i 512 MB di RAM su Render Free).
    Se Facebook richiede login o checkpoint, interrompe la lettura senza alcun tentativo di aggiramento.
    """
    results = []
    try:
        from curl_cffi import requests as cffi_requests
        with open(COOKIES_PATH, "r", encoding="utf-8") as f:
            state = json.load(f)

        cookie_dict = {
            c["name"]: c["value"]
            for c in state.get("cookies", [])
            if "facebook.com" in c.get("domain", "")
        }
        if "c_user" not in cookie_dict:
            return results

        # Usa mbasic per HTML leggero e privo di pesante rendering JS
        parsed = urlparse(target_url)
        mbasic_url = f"https://mbasic.facebook.com{parsed.path}"
        if parsed.query:
            mbasic_url += f"?{parsed.query}"

        resp = cffi_requests.get(
            mbasic_url,
            cookies=cookie_dict,
            impersonate="chrome124",
            headers={"Accept-Language": "it-IT,it;q=0.9"},
            timeout=20
        )

        if "login" in resp.url.lower() or "checkpoint" in resp.url.lower():
            print("[Facebook Scraper] Sessione scaduta o verifica di sicurezza richiesta da Facebook. Rigenera la sessione in locale.")
            return results

        if resp.status_code != 200:
            return results

        soup = BeautifulSoup(resp.text, "html.parser")
        articles = soup.find_all(["article", "div"], attrs={"role": "article"}) or soup.select("#m_group_stories_container div")

        seen_urls = set()
        for art in articles[:20]:
            text_content = art.get_text(separator=" ", strip=True)
            link_el = art.find("a", href=re.compile(r'/groups/[^/]+/permalink/|/story\.php|/posts/|/marketplace/item/'))
            if not link_el:
                continue
            href = link_el.get("href", "")
            post_url = f"https://www.facebook.com{href}" if href.startswith("/") else href
            post_url = post_url.split("&refid=")[0].split("?refid=")[0]
            if post_url in seen_urls:
                continue
            seen_urls.add(post_url)

            img_el = art.find("img", src=re.compile(r'scontent|fbcdn'))
            img_url = img_el.get("src", "") if img_el else ""

            item = _parse_post_text_to_item(text_content, post_url, img_url)
            if item:
                results.append(item)
    except Exception as e:
        print(f"[Facebook HTTP Fallback Error] {e}")

    return results


async def scrape_facebook_group_or_marketplace(target_url):
    """
    Scraper per gruppi o Marketplace di Facebook utilizzando la sessione autenticata dall'utente.
    Prova Playwright se il browser è installato (locale), altrimenti usa il client leggero HTTP (Render).
    """
    results = []
    if not ensure_session_file():
        print(f"[Facebook Scraper] Sessione non configurata ({COOKIES_PATH} assente). Effettua prima il login con setup_fb_session.py.")
        return results

    try:
        from playwright.async_api import async_playwright
        async with async_playwright() as p:
            browser = await _launch_browser(p, headless=True)
            context = await browser.new_context(storage_state=COOKIES_PATH, locale="it-IT")
            page = await context.new_page()

            await page.goto(target_url, wait_until="domcontentloaded", timeout=30000)
            await asyncio.sleep(3)

            if "login" in page.url.lower() or "checkpoint" in page.url.lower():
                print("[Facebook Scraper] Sessione scaduta o checkpoint richiesto da Facebook. Accedi manualmente per verificare l'account.")
                await browser.close()
                return results

            await page.evaluate("window.scrollBy(0, 1500)")
            await asyncio.sleep(2)

            posts = await page.query_selector_all("div[role='feed'] > div, div[role='article']")
            seen_urls = set()

            for post in posts[:15]:
                try:
                    text_content = await post.inner_text()
                    link_el = await post.query_selector("a[href*='/posts/'], a[href*='/permalink/'], a[href*='/marketplace/item/']")
                    post_url = target_url
                    if link_el:
                        href = await link_el.get_attribute("href")
                        if href:
                            post_url = f"https://www.facebook.com{href}" if href.startswith("/") else href
                            post_url = post_url.split("?")[0]
                    if post_url == target_url or post_url in seen_urls:
                        continue
                    seen_urls.add(post_url)

                    img_el = await post.query_selector("img[src*='scontent']")
                    img_url = await img_el.get_attribute("src") if img_el else ""

                    item = _parse_post_text_to_item(text_content, post_url, img_url)
                    if item:
                        results.append(item)
                except Exception:
                    continue

            await browser.close()
            return results
    except Exception as e:
        print(f"[Facebook Playwright indisponibile sul server ({e}), uso client leggero HTTP...]")
        return _scrape_fb_lightweight_http(target_url)
