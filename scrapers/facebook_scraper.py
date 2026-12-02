import os
import re
import json
import base64
import asyncio
import unicodedata
from urllib.parse import urlparse
from dedup import extract_agency_ref, generate_fingerprint

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
COOKIES_PATH = os.path.join(BASE_DIR, "data", "fb_session.json")
RENDER_B64_PATH = os.path.join(BASE_DIR, "data", "fb_session_render_b64.txt")
CHROME_DEV_EXE = r"C:\Program Files\Google\Chrome Dev\Application\chrome.exe"


def ensure_session_file():
    """
    Ripristina automaticamente data/fb_session.json dalla variabile d'ambiente
    FB_SESSION_B64 (usata su Render, dove il filesystem è effimero e i segreti
    non vanno mai caricati su GitHub).
    """
    if os.path.exists(COOKIES_PATH):
        return True

    env_b64 = os.getenv("FB_SESSION_B64", "").strip()
    if env_b64:
        try:
            os.makedirs(os.path.dirname(COOKIES_PATH), exist_ok=True)
            decoded = base64.b64decode(env_b64).decode("utf-8")
            json.loads(decoded)
            with open(COOKIES_PATH, "w", encoding="utf-8") as f:
                f.write(decoded)
            print("[Facebook Scraper] Sessione ripristinata da variabile FB_SESSION_B64.")
            return True
        except Exception as e:
            print(f"[Facebook Scraper] Errore decodifica FB_SESSION_B64: {e}")
    return False


def export_compact_render_b64():
    """Esporta in RENDER_B64_PATH una stringa Base64 compatta contenente solo i cookie Facebook essenziali."""
    if not os.path.exists(COOKIES_PATH):
        return ""
    with open(COOKIES_PATH, "r", encoding="utf-8") as f:
        state = json.load(f)
    fb_cookies = [
        {"name": c["name"], "value": c["value"], "domain": c.get("domain", ".facebook.com"), "path": c.get("path", "/")}
        for c in state.get("cookies", [])
        if "facebook.com" in c.get("domain", "")
    ]
    compact_json = json.dumps({"cookies": fb_cookies}, separators=(",", ":"))
    b64_str = base64.b64encode(compact_json.encode("utf-8")).decode("ascii")
    with open(RENDER_B64_PATH, "w", encoding="utf-8") as fb:
        fb.write(b64_str)
    return b64_str


async def _launch_browser(p, headless=True):
    """Avvia Chrome Dev, Edge di sistema o Chromium di Playwright come fallback."""
    if os.path.exists(CHROME_DEV_EXE):
        try:
            return await p.chromium.launch(headless=headless, executable_path=CHROME_DEV_EXE)
        except Exception:
            pass

    for ch in ("chrome-dev", "msedge", "chrome", None):
        try:
            if ch:
                return await p.chromium.launch(headless=headless, channel=ch)
            return await p.chromium.launch(headless=headless)
        except Exception:
            continue
    raise RuntimeError("Nessun browser compatibile (Chrome Dev/Edge/Chromium) trovato.")


async def init_facebook_login():
    """
    Apre una finestra visibile di Chrome Dev per consentire all'utente di effettuare il login manuale
    con l'account Facebook dedicato e salvare la sessione (cookies + stringa Base64 compatta per Render).
    """
    import subprocess
    try:
        from playwright.async_api import async_playwright
    except ImportError:
        print("[Facebook Scraper] Playwright non è installato. Esegui: pip install playwright")
        return False

    os.makedirs(os.path.dirname(COOKIES_PATH), exist_ok=True)
    profile_dir = os.path.join(BASE_DIR, "data", "fb_chrome_profile")
    os.makedirs(profile_dir, exist_ok=True)

    exe = CHROME_DEV_EXE if os.path.exists(CHROME_DEV_EXE) else r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"
    debug_port = 9229

    print(f"[Facebook Login] Avvio finestra visibile usando: {exe}")
    proc = subprocess.Popen([
        exe,
        f"--user-data-dir={profile_dir}",
        f"--remote-debugging-port={debug_port}",
        "--no-first-run",
        "--no-default-browser-check",
        "--new-window",
        "https://www.facebook.com/login"
    ])

    await asyncio.sleep(3)

    async with async_playwright() as p:
        browser = None
        for _ in range(10):
            try:
                browser = await p.chromium.connect_over_cdp(f"http://127.0.0.1:{debug_port}")
                break
            except Exception:
                await asyncio.sleep(1)

        if not browser:
            print("[Facebook Login] Impossibile collegarsi alla porta di debug di Chrome Dev.")
            proc.terminate()
            return False

        context = browser.contexts[0] if browser.contexts else await browser.new_context(locale="it-IT")
        page = context.pages[0] if context.pages else await context.new_page()
        print("[Facebook Login] Effettua il login manualmente nella finestra di Chrome Dev appena aperta...")

        for _ in range(120):
            await asyncio.sleep(5)
            try:
                cur_url = (page.url or "").lower()
                cookies = await context.cookies()
            except Exception:
                break

            has_auth = any(c.get("name") == "c_user" for c in cookies) and any(c.get("name") == "xs" for c in cookies)
            still_in_auth_flow = any(x in cur_url for x in ("/login", "/checkpoint", "/two_step", "/recover"))

            if has_auth and not still_in_auth_flow:
                print("[Facebook Login] Accesso completato! Stabilizzazione sessione e lettura gruppi iscritti...")
                await asyncio.sleep(5)

                joined_groups = []
                try:
                    await page.goto("https://www.facebook.com/groups/joins/", wait_until="domcontentloaded", timeout=25000)
                    await asyncio.sleep(4)
                    await page.evaluate("window.scrollBy(0, 1200)")
                    await asyncio.sleep(2)
                    links = await page.query_selector_all("a[href*='/groups/']")
                    seen_g = set()
                    skip_slugs = {"feed", "discover", "joins", "create", "notifications", "search", "settings"}
                    for a in links:
                        href = await a.get_attribute("href") or ""
                        txt = (await a.inner_text() or "").strip()
                        m = re.search(r'facebook\.com/groups/([^/?#]+)|^/groups/([^/?#]+)', href)
                        if not m:
                            continue
                        slug = (m.group(1) or m.group(2) or "").strip("/")
                        if not slug or slug.lower() in skip_slugs:
                            continue
                        clean_url = f"https://www.facebook.com/groups/{slug}/"
                        if clean_url in seen_g:
                            continue
                        clean_name = " ".join(txt.splitlines()[0].split()) if txt else slug
                        if len(clean_name) < 3 or clean_name.lower() in ("visualizza gruppo", "visita", "altro"):
                            continue
                        seen_g.add(clean_url)
                        joined_groups.append({"name": clean_name[:60], "url": clean_url})
                except Exception as ge:
                    print(f"[Facebook Login] Nota lettura gruppi: {ge}")

                groups_path = os.path.join(BASE_DIR, "data", "fb_joined_groups.json")
                with open(groups_path, "w", encoding="utf-8") as fg:
                    json.dump(joined_groups, fg, indent=2, ensure_ascii=False)

                await context.storage_state(path=COOKIES_PATH)
                export_compact_render_b64()

                print(f"[Facebook Login] Sessione salvata in: {COOKIES_PATH}")
                print(f"[Facebook Login] Stringa Base64 compatta per Render salvata in: {RENDER_B64_PATH}")
                try:
                    await browser.close()
                except Exception:
                    pass
                proc.terminate()
                return True

        try:
            await browser.close()
        except Exception:
            pass
        proc.terminate()
        print("[Facebook Login] Finestra chiusa o timeout raggiunto senza completare l'accesso.")
        return False


def _parse_post_text_to_item(raw_text, post_url, img_url="", explicit_price_raw=""):
    """
    Converte il testo di un post Facebook (normalizzando anche eventuali font Unicode grassetti
    usati dalle agenzie) in un dizionario annuncio se riguarda una vendita immobiliare.
    """
    if not raw_text:
        return None

    text_content = unicodedata.normalize("NFKC", raw_text).strip()
    if len(text_content) < 45:
        return None

    text_lower = text_content.lower()

    # Escludi avvisi amministratori del gruppo e post di persone che CERCANO casa invece di venderla
    admin_phrases = ("verrà cancellato", "regolamento del gruppo", "eliminato dal gruppo", "spacciandosi")
    if any(ap in text_lower for ap in admin_phrases):
        return None
    if re.search(r'\b(?:cerco|cerchiamo|cercasi)\s+(?:casa|appartamento|immobile|quadrilocale|trilocale|stanza|camera)\b', text_lower):
        if "vendesi" not in text_lower and "proponiamo in vendita" not in text_lower and "propone in vendita" not in text_lower:
            return None

    # Richiedi segnali di vendita immobiliare
    has_property_word = any(k in text_lower for k in ["appartament", "casa", "quadrilocale", "trilocale", "pentavano", "vani", "attico", "immobile", "abitazione"])
    has_sale_signal = any(k in text_lower for k in ["vendesi", "in vendita", "vendita", "vendo", "acquist", "prezzo", "€", "euro"])
    if not (has_property_word and has_sale_signal):
        return None

    # Scarta subito affitti espliciti nei gruppi misti
    if re.search(r'\b(?:affittasi|fittasi|in affitto|in locazione|solo studenti|solo trasfertisti|affitto stanza|posto letto)\b', text_lower):
        if "vendita" not in text_lower and "vendesi" not in text_lower:
            return None

    # Estrazione Prezzo (da campo prezzo Marketplace oppure dal testo)
    price = 0.0
    if explicit_price_raw:
        pm = re.search(r'(\d{5,7}|\d{2,3}(?:\.\d{3})+)', explicit_price_raw.replace(",", "."))
        if pm:
            price = float(pm.group(1).replace(".", ""))

    if price == 0:
        price_match = re.search(r'(?:€|\beuro\b)\s*([0-9]{1,3}(?:\.[0-9]{3})+|[0-9]{5,6})\b', text_content, re.IGNORECASE)
        if not price_match:
            price_match = re.search(r'\b([0-9]{1,3}(?:\.[0-9]{3})+|[0-9]{5,6})\s*(?:€|\beuro\b)', text_content, re.IGNORECASE)
        if not price_match:
            k_match = re.search(r'\b([1-4][0-9]{2})\s*(?:k|mila\s*euro)\b', text_lower)
            if k_match:
                price = float(k_match.group(1)) * 1000
        if price_match:
            price = float(price_match.group(1).replace(".", ""))

    if price > 0 and (price < 150000 or price > 420000):
        return None

    # Mq (evitando di prendere garage/cantina se c'è prima la metratura dell'appartamento)
    mq_match = re.search(r'(?:appartamento|casa|immobile|superficie|abitazione)[^\d]{0,20}(\d{2,3})\s*(?:mq|m²|m2|metri\s*quadri)\b', text_lower)
    if not mq_match:
        mq_match = re.search(r'\b(\d{2,3})\s*(?:mq|m²|m2|metri\s*quadri)\b', text_lower)
    mq = float(mq_match.group(1)) if mq_match else 0.0

    # Vani / Camere / Bagni
    rooms_m = re.search(r'\b(\d{1,2})\s*(?:vani|locali)\b', text_lower)
    rooms = int(rooms_m.group(1)) if rooms_m and int(rooms_m.group(1)) <= 12 else 0
    if not rooms:
        for word_num, n_val in (("trilocale", 3), ("tre vani", 3), ("quadrilocale", 4), ("quattro vani", 4), ("pentavano", 5), ("cinque vani", 5)):
            if word_num in text_lower:
                rooms = n_val
                break

    bed_m = re.search(r'\b(\d{1,2})\s*(?:camere|stanze\s+da\s+letto)\b', text_lower)
    if bed_m and int(bed_m.group(1)) <= 8:
        bedrooms = int(bed_m.group(1))
    elif "tre camere" in text_lower or "3 camere" in text_lower or "quadrilocale" in text_lower:
        bedrooms = 3
    elif "due camere" in text_lower or "2 camere" in text_lower:
        bedrooms = 2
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
        "description": text_content[:1200],
        "price": price,
        "mq": mq,
        "rooms": rooms,
        "bedrooms": bedrooms,
        "bathrooms": bathrooms,
        "floor": "",
        "floor_number": 0,
        "has_elevator": True if "ascensore" in text_lower and "senza" not in text_lower else None,
        "has_terrace": 1 if "terrazz" in text_lower or "veranda" in text_lower else 0,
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


def _extract_first_image_uri(node):
    if isinstance(node, dict):
        uri = node.get("uri")
        if isinstance(uri, str) and ("scontent" in uri or "fbcdn" in uri) and not uri.endswith(".mp4"):
            return uri
        for v in node.values():
            res = _extract_first_image_uri(v)
            if res:
                return res
    elif isinstance(node, list):
        for it in node:
            res = _extract_first_image_uri(it)
            if res:
                return res
    return ""


def _extract_commerce_fields(node, acc):
    if isinstance(node, dict):
        if isinstance(node.get("marketplace_listing_title"), str):
            acc["title"] = node["marketplace_listing_title"]
        lp = node.get("listing_price") or node.get("formatted_price")
        if isinstance(lp, dict):
            amt = lp.get("amount") or lp.get("formatted_amount") or lp.get("text")
            if amt:
                acc["price_raw"] = str(amt)
        rd = node.get("redacted_description")
        if isinstance(rd, dict) and isinstance(rd.get("text"), str):
            acc["desc"] = rd["text"]
        for v in node.values():
            _extract_commerce_fields(v, acc)
    elif isinstance(node, list):
        for it in node:
            _extract_commerce_fields(it, acc)


def _scrape_fb_relay_http(target_url):
    """
    Estrae i post recenti di un gruppo Facebook interrogando direttamente il payload Relay JSON
    con curl_cffi + cookie di sessione (0 MB di RAM extra, funziona identicamente in locale e su Render Free).
    Se Facebook richiede login o checkpoint, si ferma senza alcun tentativo di aggiramento.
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

        parsed = urlparse(target_url)
        clean_group_base = f"https://www.facebook.com{parsed.path.rstrip('/')}/"
        chrono_url = f"{clean_group_base}?sorting_setting=CHRONOLOGICAL"

        resp = cffi_requests.get(
            chrono_url,
            cookies=cookie_dict,
            impersonate="chrome124",
            headers={
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                "Accept-Language": "it-IT,it;q=0.9",
                "Sec-Fetch-Mode": "navigate",
                "Sec-Fetch-Site": "none",
            },
            timeout=22
        )

        final_u = (resp.url or "").lower()
        if "/login" in final_u or "/checkpoint" in final_u:
            print("[Facebook Scraper] Sessione scaduta o verifica richiesta da Facebook. Rigenera la sessione con setup_fb_session.py.")
            return results

        if resp.status_code != 200:
            return results

        scripts = re.findall(r'<script[^>]*type="application/json"[^>]*>(.*?)</script>', resp.text, flags=re.DOTALL)
        stories = {}

        def walk(obj):
            if isinstance(obj, dict):
                msg = obj.get("message")
                msg_txt = msg.get("text") if isinstance(msg, dict) and isinstance(msg.get("text"), str) else ""
                comm = {}
                if "attachments" in obj:
                    _extract_commerce_fields(obj["attachments"], comm)

                parts = []
                for piece in (comm.get("title", ""), msg_txt, comm.get("desc", "")):
                    if piece and piece not in parts:
                        parts.append(piece)
                full_t = " ".join(parts).strip()

                if len(full_t) >= 45:
                    pid = str(obj.get("post_id") or "")
                    if not pid and isinstance(obj.get("id"), str):
                        try:
                            dec = base64.b64decode(obj["id"] + "===").decode("utf-8", errors="ignore")
                            m_vk = re.search(r':(\d{10,22})$', dec)
                            if m_vk:
                                pid = m_vk.group(1)
                        except Exception:
                            pass

                    purl = obj.get("wwwURL") or obj.get("url") or obj.get("permalink_url") or ""
                    if not purl and pid:
                        purl = f"{clean_group_base}permalink/{pid}/"

                    img = _extract_first_image_uri(obj.get("attachments"))
                    key = pid or full_t[:80]
                    if key not in stories:
                        stories[key] = {
                            "url": purl or clean_group_base,
                            "text": full_t,
                            "price_raw": comm.get("price_raw", ""),
                            "img": img,
                        }
                    else:
                        if len(full_t) > len(stories[key]["text"]):
                            stories[key]["text"] = full_t
                        if img and not stories[key]["img"]:
                            stories[key]["img"] = img
                        if comm.get("price_raw") and not stories[key]["price_raw"]:
                            stories[key]["price_raw"] = comm["price_raw"]

                for v in obj.values():
                    walk(v)
            elif isinstance(obj, list):
                for it in obj:
                    walk(it)

        for s in scripts:
            if any(k in s for k in ("message", "marketplace_listing_title", "redacted_description")):
                try:
                    walk(json.loads(s))
                except Exception:
                    pass

        for st in stories.values():
            if st["url"] == clean_group_base:
                continue
            item = _parse_post_text_to_item(
                st["text"],
                st["url"],
                img_url=st["img"],
                explicit_price_raw=st["price_raw"]
            )
            if item:
                results.append(item)

    except Exception as e:
        print(f"[Facebook Relay Scraper Error] {e}")

    return results


async def scrape_facebook_group_or_marketplace(target_url):
    """
    Scraper per gruppi Facebook utilizzando la sessione autenticata dall'utente.
    Usa il parser Relay JSON via curl_cffi (veloce e compatibile con Render Free 512MB).
    """
    if not ensure_session_file():
        print(f"[Facebook Scraper] Sessione non configurata ({COOKIES_PATH} assente). Effettua il login con setup_fb_session.py.")
        return []

    return await asyncio.to_thread(_scrape_fb_relay_http, target_url)
