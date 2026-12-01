import requests
import re
from bs4 import BeautifulSoup
from urllib.parse import urljoin
from dedup import extract_agency_ref, generate_fingerprint

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
}


def _extract_metrics(text):
    """
    Estrae superficie (mq), locali/vani e bagni gestendo sia il formato standard
    ('110 mq', '4 locali', '2 bagni') sia il formato con etichetta anteposta
    tipico di alcuni gestionali come Iconacasa ('Area M 2 70 Locali 3 Bagni 1').
    """
    t = text.lower()
    mq = 0.0
    rooms = 0
    bathrooms = 0

    # Caso 1: Formato con 'Area M 2 <val>' (es. Iconacasa)
    icona_mq = re.search(r'area\s*(?:\|\s*)?m\s*(?:\|\s*)?2\s*(?:\|\s*)?(\d{2,4})\b', t)
    if icona_mq:
        mq = float(icona_mq.group(1))
        loc_m = re.search(r'\b(?:locali|vani)\s*(?:\|\s*|:\s*)?(\d{1,2})\b', t)
        if loc_m and 1 <= int(loc_m.group(1)) <= 15:
            rooms = int(loc_m.group(1))
        bath_m = re.search(r'\b(?:bagni|bagno|servizi)\s*(?:\|\s*|:\s*)?(\d{1,2})\b', t)
        if bath_m and 1 <= int(bath_m.group(1)) <= 8:
            bathrooms = int(bath_m.group(1))
        return mq, rooms, bathrooms

    # Caso 2: Formato standard ('110 mq' oppure 'Mq: 110')
    mq_match = re.search(r'\b(\d{2,4})\s*(?:mq|m²|m2)\b', t)
    if not mq_match:
        mq_match = re.search(r'\b(?:superficie|mq|m²)\s*[:\-]\s*(\d{2,4})\b', t)
    if mq_match:
        mq = float(mq_match.group(1))

    rooms_match = re.search(r'\b(\d{1,2})\s*(?:locali|vani|camere)\b', t)
    if not rooms_match:
        rooms_match = re.search(r'\b(?:locali|vani|camere)\s*:\s*(\d{1,2})\b', t)
    if rooms_match and 1 <= int(rooms_match.group(1)) <= 15:
        rooms = int(rooms_match.group(1))

    bath_match = re.search(r'\b(\d{1,2})\s*(?:bagni|bagno|servizi)\b', t)
    if not bath_match:
        bath_match = re.search(r'\b(?:bagni|bagno|servizi)\s*:\s*(\d{1,2})\b', t)
    if bath_match and 1 <= int(bath_match.group(1)) <= 8:
        bathrooms = int(bath_match.group(1))
    elif "doppi servizi" in t or "doppio servizio" in t:
        bathrooms = 2

    return mq, rooms, bathrooms


def scrape_agency_site(agency_name, base_url):
    """
    Parser versatile per siti di agenzie immobiliari locali di Matera.
    Estrae le schede immobile identificando i pattern comuni dei gestionali immobiliari
    ed evitando l'accorpamento di contenitori padre multi-scheda.
    """
    results = []
    try:
        resp = requests.get(base_url, headers=HEADERS, timeout=15)
        if resp.status_code != 200:
            return results

        soup = BeautifulSoup(resp.text, "html.parser")

        # Cerca contenitori di annunci comuni (incluso .property_list di Iconacasa)
        cards = soup.select(
            ".immobile, .property, .property_list, .property-item, .card-immobile, "
            ".annuncio, .annuncio-item, .listing, article, .item-immobile, .real-estate-item, .estate-card"
        )
        if not cards:
            # Fallback generico: cerca blocchi foglia contenenti prezzo (€) e metratura/locali
            candidates = [
                elem for elem in soup.find_all(["div", "article", "li"])
                if "€" in elem.get_text()
                and any(u in elem.get_text().lower() for u in ["mq", "m²", "m2", "area m", "locali", "vani"])
            ]
            cand_set = set(candidates)
            cards = [
                c for c in candidates
                if not any((child in cand_set) for child in c.find_all(["div", "article", "li"]))
            ]
        else:
            # Anche nei selettori espliciti evitiamo wrapper che contengono altre card
            card_set = set(cards)
            cards = [
                c for c in cards
                if not any((child in card_set) for child in c.find_all(True))
            ]

        seen_links = set()
        for card in cards:
            # Preferisci link specifico alla scheda immobile rispetto a link generici '#'
            link_tag = None
            for a_tag in card.find_all("a", href=True):
                href = a_tag["href"].strip()
                if href and not href.startswith("#") and not href.startswith("javascript:") and not href.startswith("tel:") and not href.startswith("mailto:"):
                    link_tag = a_tag
                    break
            if not link_tag:
                continue

            url = urljoin(base_url, link_tag["href"])
            if url in seen_links or url == base_url or len(url) < 15:
                continue
            seen_links.add(url)

            text = card.get_text(separator=" ", strip=True)
            text_lower = text.lower()

            # Estrazione prezzo
            price_match = re.search(r'(?:€|euro)\s*([0-9]{1,3}(?:\.[0-9]{3})+)', text, re.IGNORECASE)
            if not price_match:
                price_match = re.search(r'([0-9]{1,3}(?:\.[0-9]{3})+)\s*(?:€|euro)', text, re.IGNORECASE)

            price = 0.0
            if price_match:
                price = float(price_match.group(1).replace(".", ""))

            # Filtro rapido: solo immobili nel range o con prezzo da verificare
            if price > 0 and (price < 180000 or price > 400000):
                continue

            mq, rooms, bathrooms = _extract_metrics(text)

            # Immagine (tag <img> oppure background-image CSS)
            img_url = ""
            img_tag = card.find("img")
            if img_tag:
                img_url = img_tag.get("src") or img_tag.get("data-src") or ""
            if not img_url:
                bg_el = card.find(style=re.compile(r'background-image\s*:\s*url', re.IGNORECASE))
                if bg_el:
                    bg_m = re.search(r'url\([\'"]?([^\'")]+)[\'"]?\)', bg_el.get("style", ""))
                    if bg_m:
                        img_url = bg_m.group(1)
            if img_url:
                img_url = urljoin(base_url, img_url)

            # Titolo significativo (ignora tag che contengono solo il prezzo o 'In vendita')
            title = ""
            for h_tag in card.find_all(["h2", "h3", "h4", "h5", "h6", "strong"]):
                cand_t = h_tag.get_text(" ", strip=True)
                if len(cand_t) >= 6 and "€" not in cand_t and cand_t.lower() not in ("in vendita", "vendita", "affitto"):
                    title = cand_t
                    break
            if not title:
                title = f"Immobile {agency_name}"

            agency_ref = extract_agency_ref(text)
            fingerprint = generate_fingerprint(price, mq, "", "", bathrooms)

            results.append({
                "external_id": f"{agency_name}_{len(results)}",
                "url": url,
                "title": f"[{agency_name}] {title}",
                "description": text[:800],
                "price": price,
                "mq": mq,
                "rooms": rooms,
                "bedrooms": max(rooms - 2, 0) if rooms >= 3 else 0,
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
            })
    except Exception as e:
        print(f"[{agency_name} Scraper Error] {e}")

    return results
