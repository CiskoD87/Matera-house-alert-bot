import re
from urllib.parse import urlparse
from database import get_rules, get_zones

# Comuni della provincia di Matera, comuni limitrofi e principali città italiane
# da escludere rigorosamente quando non sono riferimenti a vie di Matera (es. "Via Roma", "Via Gravina").
OUTSIDE_MATERA_CITIES = [
    # Grandi città e capoluoghi italiani (spesso presenti nei franchising nazionali)
    "milano", "roma", "torino", "napoli", "bologna", "firenze", "genova", "venezia",
    "verona", "padova", "trieste", "bergamo", "brescia", "monza", "como", "varese",
    "pavia", "cremona", "mantova", "parma", "modena", "ferrara", "ravenna", "rimini",
    "forlì", "forli", "cesena", "ancona", "pesaro", "perugia", "terni", "pisa",
    "livorno", "lucca", "arezzo", "siena", "pescara", "chieti", "aquila", "campobasso",
    "bari", "taranto", "lecce", "brindisi", "foggia", "barletta", "andria", "trani",
    "potenza", "salerno", "caserta", "avellino", "benevento", "cosenza", "catanzaro",
    "palermo", "catania", "messina", "siracusa", "cagliari", "sassari",
    # Comuni dell'hinterland milanese/romano frequenti sui franchising
    "sesto san giovanni", "cinisello balsamo", "rozzano", "corsico", "segrate", "pioltello",
    "colognomonzese", "cologno monzese", "legnano", "rho",
    # Altri comuni della provincia di Matera e limitrofi pugliesi (fuori Matera città)
    "montescaglioso", "bernalda", "metaponto", "pisticci", "marconia", "policoro",
    "scanzano", "scanzano jonico", "nova siri", "ferrandina", "miglionico", "pomarico",
    "grottole", "grassano", "tricarico", "irsina", "salandra", "stigliano", "tursi",
    "montalbano", "montalbano jonico", "rotondella", "valsinni", "colobraro", "garaguso",
    "accettura", "calciano", "oliveto lucano", "san mauro forte", "craco", "aliano",
    "gorgoglione", "cirigliano", "altamura", "gravina in puglia", "santeramo",
    "ginosa", "marina di ginosa", "laterza", "castellaneta", "palagianello", "mottola",
    "massafra", "gioia del colle", "putignano", "bitonto", "modugno", "monopoli"
]

# Portali / franchising multi-città in cui ogni annuncio di Matera cita esplicitamente Matera o un suo rione
NATIONAL_PORTAL_DOMAINS = (
    "iconacasa.com", "gabetti.it", "remax.it", "tecnocasa.it", "tecnorete.it",
    "immobiliare.it", "idealista.it", "subito.it", "casa.it"
)

# Quartieri/toponimi univoci di Matera (non confondibili con vie generiche di altre città come "Via Roma" o "Centro")
MATERA_UNIQUE_LANDMARKS = (
    "matera", "sassi", "sasso barisano", "sasso caveoso", "piccianello", "lanera",
    "serra rifusa", "serra venerdì", "serra venerdi", "spine bianche", "agna",
    "giustino fortunato", "villa longo", "villalongo", "san pardo", "acquarium",
    "la martella", "venusio", "timmari", "castello tramontano", "via ridola",
    "via lucana", "via cererie", "via annunziatella", "contrada rondinelle"
)

STREET_MASK_RE = re.compile(
    r'\b(?:via|v\.le|viale|corso|c\.so|piazza|p\.zza|piazzale|largo|vicolo|'
    r'contrada|c\.da|strada|s\.s\.|ss|s\.p\.|sp|porta|galleria|'
    r'direzione|verso|svincolo(?:\s+per)?|uscita(?:\s+per)?|strada\s+per|'
    r'aeroporto(?:\s+di)?|stazione(?:\s+di)?|porto(?:\s+di)?)\s+'
    r'(?:di\s+|delle?\s+|dei\s+)?[a-zàèéìòù]+(?:\s+(?:in\s+puglia|in\s+colle|jonico|del\s+colle|di\s+ginosa|palese))?',
    re.IGNORECASE
)

URL_STREET_MASK_RE = re.compile(
    r'(?:via|viale|corso|piazza|contrada|strada|direzione|svincolo)-[a-z]+(?:-(?:in-puglia|in-colle|jonico))?',
    re.IGNORECASE
)

NON_MT_PROVINCE_RE = re.compile(
    r'\(\s*(mi|rm|to|na|ba|ta|pz|le|br|fg|bt|bo|fi|ge|ve|vr|pd|ts|bs|bg|mb|va|co|pv|cr|mn|'
    r'pr|re|mo|fe|ra|rn|fc|an|pu|pg|tr|pi|li|lu|ar|si|pe|ch|aq|cb|sa|ce|av|bn|cs|cz|rc|pa|ct|me|sr|ca|ss)\s*\)',
    re.IGNORECASE
)


def _strip_agency_prefix(title):
    """Rimuove il prefisso '[Nome Agenzia]' aggiunto dallo scraper agenzie."""
    return re.sub(r'^\[[^\]]+\]\s*', '', title or '').strip()


def check_outside_matera(item):
    """
    Verifica se l'immobile si trova in un comune diverso da Matera (es. Milano, Bari,
    Montescaglioso, Altamura, ecc.), evitando falsi positivi sulle vie di Matera
    (es. 'Via Roma', 'Via Gravina', 'Via Montescaglioso', 'Aeroporto di Bari').
    Restituisce il motivo di scarto (str) oppure None se l'immobile è compatibile con Matera.
    """
    url = item.get("url") or ""
    parsed_url = urlparse(url.lower())
    domain = parsed_url.netloc
    url_path = URL_STREET_MASK_RE.sub(" ", parsed_url.path + " " + parsed_url.query)

    raw_title = _strip_agency_prefix(item.get("title") or "").lower()
    portal_zone = (item.get("zone_name") or "").lower()
    desc = (item.get("description") or "").lower()

    # 1. Sigla provincia esplicita diversa da (MT), es. "Bari (BA)" o "Milano (MI)"
    prov_match = NON_MT_PROVINCE_RE.search(f"{portal_zone} {raw_title} {desc}")
    if prov_match:
        return f"Fuori Matera (provincia '{prov_match.group(1).upper()}')"

    # 2. CAP italiano esplicito diverso da 75100 (Matera città)
    cap_match = re.search(r'\b(201\d{2}|001\d{2}|701\d{2}|101\d{2}|801\d{2}|401\d{2}|501\d{2}|750\d{2}|700\d{2}|740\d{2}|741\d{2})\b', f"{raw_title} {desc}")
    if cap_match and cap_match.group(1) != "75100":
        return f"Fuori Matera (CAP {cap_match.group(1)})"

    # 3. Controllo sull'URL dell'annuncio e su titolo/zona portale (mascherando i nomi di vie)
    masked_primary = STREET_MASK_RE.sub(" ", f"{portal_zone} {raw_title}")
    primary_has_matera = "matera" in url_path or "matera" in masked_primary

    for city in OUTSIDE_MATERA_CITIES:
        city_slug = city.replace(" ", "-")
        if re.search(r'(?:^|[/\-_])' + re.escape(city_slug) + r'(?:$|[/\-_\.])', url_path):
            if not primary_has_matera:
                return f"Fuori Matera (località nell'URL: {city.title()})"
        if re.search(r'\b' + re.escape(city) + r'\b', masked_primary):
            if "matera" not in masked_primary:
                return f"Fuori Matera (località nel titolo/zona: {city.title()})"

    # 4. Controllo sulla descrizione: scarta se nomina un'altra città come sede/ubicazione
    # quando l'annuncio NON è già confermato a Matera da URL o titolo/zona
    masked_desc = STREET_MASK_RE.sub(" ", desc)
    if not primary_has_matera:
        for city in OUTSIDE_MATERA_CITIES:
            if re.search(r'\b' + re.escape(city) + r'\b', masked_desc):
                return f"Fuori Matera (località rilevata: {city.title()})"

    # Anche se 'matera' compare da qualche parte, scarta se il testo dichiara esplicitamente
    # che la filiale proponente o l'immobile è in un'altra città (es. "ICONACASA MILANO ... propone")
    explicit_other = re.search(
        r'\b(?:iconacasa|tecnocasa|tecnorete|gabetti|remax|appartamento\s+a|vendita\s+a|ubicato\s+a|sito\s+a)\s+('
        + '|'.join(re.escape(c) for c in OUTSIDE_MATERA_CITIES)
        + r')\b',
        masked_desc
    )
    if explicit_other:
        return f"Fuori Matera (annuncio di {explicit_other.group(1).title()})"

    # 5. Sui portali nazionali / franchising multi-città, richiedi almeno un riferimento reale a Matera
    if any(d in domain for d in NATIONAL_PORTAL_DOMAINS):
        combined_clean = f"{url_path} {portal_zone} {raw_title} {desc}"
        if not any(lm in combined_clean for lm in MATERA_UNIQUE_LANDMARKS):
            return "Fuori Matera (nessun riferimento a Matera sul portale nazionale)"

    return None


def detect_zone(text_to_search, portal_zone="", url=""):
    """
    Riconosce la zona di Matera e il Tier analizzando il testo dell'annuncio e la zona del portale.
    Dà priorità ai nomi specifici di rioni e vie (inclusi i rioni esclusi come Sassi o Serra Rifusa)
    rispetto a termini generici come 'centro' (es. 'a 5 minuti dal centro').
    Restituisce (nome_zona, tier).
    """
    zones = get_zones()
    search_corpus = f"{portal_zone} {text_to_search}".lower()
    generic_terms = {"centro", "centro storico"}

    # Passaggio 1: Rioni e vie specifiche (prima Tier 1-3, poi rioni specifici Tier 0 come Sassi/Serra Rifusa)
    sorted_zones = sorted(zones, key=lambda z: (z["tier"] == 0, z["tier"]))
    # Se però compare esplicitamente un rione escluso ben preciso (Tier 0), non lasciarlo scavalcare da 'centro'
    for z in zones:
        if z["tier"] == 0:
            for alias in z["aliases"]:
                pattern = r'\b' + re.escape(alias.lower()) + r'\b'
                if re.search(pattern, search_corpus):
                    # Verifica che non ci sia anche una via specifica di Tier 1-3 (es. Via Nazionale)
                    has_specific_good_zone = any(
                        re.search(r'\b' + re.escape(a.lower()) + r'\b', search_corpus)
                        for gz in sorted_zones if gz["tier"] in (1, 2, 3)
                        for a in gz["aliases"] if a.lower() not in generic_terms
                    )
                    if not has_specific_good_zone:
                        return z["name"], 0

    for z in sorted_zones:
        for alias in z["aliases"]:
            if alias.lower() in generic_terms:
                continue
            pattern = r'\b' + re.escape(alias.lower()) + r'\b'
            if re.search(pattern, search_corpus):
                return z["name"], z["tier"]

    # Passaggio 2: Termini generici ('centro', 'centro storico') se non è emerso nessun altro rione
    for z in sorted_zones:
        for alias in z["aliases"]:
            if alias.lower() in generic_terms:
                pattern = r'\b' + re.escape(alias.lower()) + r'\b'
                if re.search(pattern, search_corpus):
                    return z["name"], z["tier"]

    if "matera" in search_corpus or "matera" in (url or "").lower():
        return "Matera (Zona non specificata)", 0
    return "Zona non specificata", 0


def evaluate_listing(item):
    """
    Valutazione con Sistema Near-Match (Giardino escluso come richiesto):
    Parametri considerati (8 parametri):
    1. Zona di Matera (Tier 1, 2 o 3)
    2. Prezzo (200.000 € - 350.000 €; max 250k se da ristrutturare)
    3. Superficie (95 mq - 130 mq)
    4. Camere / Locali (almeno 3 camere da letto / 4 vani)
    5. Bagni (almeno 2 bagni)
    6. Ascensore (presente)
    7. Spazio Aperto (balcone o terrazzo) - Giardino escluso dai requisiti!
    8. Piano (esclusi piano terra e seminterrato; piano rialzato ammesso)
    + Garage / Posto auto (richiesto in Tier 1, preferibile altrove)
    """
    rules = get_rules()
    raw_title = _strip_agency_prefix(item.get("title") or "").lower()
    title = (item.get("title") or "").lower()
    desc = (item.get("description") or "").lower()
    full_text = f"{raw_title} {desc}"

    # ==========================================
    # 0. FILTRO GEOGRAFICO ASSOLUTO (Solo Matera!)
    # ==========================================
    city_rejection = check_outside_matera(item)
    if city_rejection:
        return "SCARTATO", 0, [city_rejection], "Fuori Matera", 0

    # ==========================================
    # 0b. REGOLE APPRESE DALL'UTENTE (Agenzie e Parole Escluse)
    # ==========================================
    for exc_ag in rules.get("excluded_agencies", []):
        if exc_ag and (exc_ag.lower() in title or exc_ag.lower() in (item.get("url") or "").lower()):
            return "SCARTATO", 0, [f"Agenzia/Fonte esclusa dall'utente ({exc_ag})"], None, 0

    for exc_kw in rules.get("excluded_keywords", []):
        if exc_kw and exc_kw.lower() in full_text:
            return "SCARTATO", 0, [f"Escluso dalle tue regole ('{exc_kw}')"], None, 0

    # ==========================================
    # 1. FILTRI DI SICUREZZA ASSOLUTI (Hard Exclusions)
    # ==========================================
    auction_keywords = ["asta", "giudiziaria", "tribunale fallimentare", "esecutivo", "custode"]
    if rules.get("exclude_auctions", True):
        for kw in auction_keywords:
            if re.search(r'\b' + re.escape(kw) + r'\b', full_text):
                return "SCARTATO", 0, [f"Asta giudiziaria ({kw})"], None, 0

    if rules.get("exclude_bare_ownership", True):
        if "nuda proprietà" in full_text or "nuda proprieta" in full_text or "usufrutto" in full_text:
            return "SCARTATO", 0, ["Nuda proprietà / Usufrutto"], None, 0

    if rules.get("exclude_rent", True):
        rent_keywords = ["affittasi", "in affitto", "canone mensile", "locazione transitoria", "rent to buy"]
        for kw in rent_keywords:
            if re.search(r'\b' + re.escape(kw) + r'\b', title):
                return "SCARTATO", 0, ["Annuncio di affitto/locazione"], None, 0

    # Escludi annunci palesemente non residenziali (controllo sia titolo che descrizione iniziale)
    non_res_keywords = [
        "locale commerciale", "locale uso deposito", "uso deposito", "ufficio in vendita",
        "capannone", "negozio", "terreno agricolo", "terreno edificabile", "box auto in vendita"
    ]
    if any(k in full_text[:250] for k in non_res_keywords) or any(k in raw_title for k in ["ufficio", "deposito"]):
        return "SCARTATO", 0, ["Non residenziale (commerciale/ufficio/terreno/deposito/solo box)"], None, 0

    missing_params = []
    satisfied_count = 0
    total_params = 9  # 9 parametri complessivi (incluso Garage/Posto auto)

    # 1. ZONA & TIER
    zone_name, tier = detect_zone(full_text, item.get("zone_name", ""), item.get("url", ""))
    item["zone_name"] = zone_name
    item["tier"] = tier

    if tier in [1, 2, 3]:
        satisfied_count += 1
    else:
        missing_params.append(f"Zona: '{zone_name}' (fuori dai Tier 1, 2 o 3)")

    # 2. PREZZO
    price = item.get("price") or 0
    price_min = rules.get("price_min", 200000)
    price_max = rules.get("price_max", 350000)
    price_max_renovate = rules.get("price_max_to_renovate", 250000)
    is_to_renovate = item.get("is_to_renovate", 0) or ("da ristrutturare" in full_text)
    mq = item.get("mq") or 0

    if price > 0 and (price < 70000 or price > 600000):
        return "SCARTATO", 0, [f"Prezzo totalmente fuori scala ({price:,.0f} €)"], zone_name, tier

    if price_min <= price <= price_max:
        if is_to_renovate and price > price_max_renovate and not (tier == 1 and mq >= 125):
            missing_params.append(f"Prezzo da ristrutturare: {price:,.0f} € (sopra il limite di {price_max_renovate:,.0f} €)")
        else:
            satisfied_count += 1
    else:
        if price < price_min:
            missing_params.append(f"Prezzo: {price:,.0f} € (inferiore al minimo di {price_min:,.0f} €)")
        else:
            missing_params.append(f"Prezzo: {price:,.0f} € (superiore al massimo di {price_max:,.0f} €)")

    # 3. SUPERFICIE (Mq)
    mq_min = rules.get("mq_min", 95)
    mq_max = rules.get("mq_max", 130)
    if mq > 0:
        if mq_min <= mq <= mq_max:
            satisfied_count += 1
        elif mq < mq_min:
            missing_params.append(f"Superficie: {mq:.0f} mq (inferiore a {mq_min} mq)")
        else:
            missing_params.append(f"Superficie: {mq:.0f} mq (superiore a {mq_max} mq)")
    else:
        missing_params.append("Superficie: non specificata")

    # 4. CAMERE DA LETTO / LOCALI
    bedrooms = item.get("bedrooms") or 0
    rooms = item.get("rooms") or 0
    bedrooms_min = int(rules.get("bedrooms_min", 3))
    rooms_min = bedrooms_min + 1
    if bedrooms >= bedrooms_min or rooms >= rooms_min:
        satisfied_count += 1
    else:
        cam_desc = f"{bedrooms} camere" if bedrooms > 0 else (f"{rooms} vani" if rooms > 0 else "non specificate")
        missing_params.append(f"Camere da letto: {cam_desc} (richieste {bedrooms_min} camere / min {rooms_min} vani)")

    # 5. BAGNI
    bathrooms = item.get("bathrooms") or 0
    bathrooms_min = int(rules.get("bathrooms_min", 2))
    if bathrooms >= bathrooms_min:
        satisfied_count += 1
    else:
        missing_params.append(f"Bagni: {bathrooms if bathrooms > 0 else 'non specificati'} (richiesti almeno {bathrooms_min} bagni)")

    # 6. ASCENSORE
    elevator_required = rules.get("elevator_required", True)
    has_elevator = item.get("has_elevator")
    floor_num = item.get("floor_number", 0)
    if re.search(r'\b(?:senza|no|privo di)\s+ascensore\b', full_text):
        has_elevator = False
    elif has_elevator is None and re.search(r'\b(?:con|servito da|dotato di)\s+ascensore\b', full_text):
        has_elevator = True

    if not elevator_required or has_elevator is True or (floor_num == 1 and has_elevator is not False):
        satisfied_count += 1
    else:
        missing_params.append("Ascensore: Assente o non specificato")

    # 7. PIANO (Esclusi piano terra / seminterrato e opzionalmente rialzato in base alle regole)
    floor_str = (item.get("floor") or "").lower()
    exclude_ground = rules.get("exclude_ground_floor", True)
    exclude_semi = rules.get("exclude_semi_basement", True)
    exclude_raised = rules.get("exclude_raised_floor", False)

    is_semi = "seminterrato" in floor_str or "piano s1" in full_text or "seminterrato" in full_text
    is_ground = "piano terra" in floor_str or "piano terra" in full_text
    is_raised = "rialzato" in floor_str or "piano rialzato" in full_text

    if (exclude_semi and is_semi) or (exclude_ground and is_ground):
        missing_params.append("Piano: Piano terra / Seminterrato escluso")
    elif exclude_raised and is_raised:
        missing_params.append("Piano: Piano rialzato escluso")
    else:
        satisfied_count += 1

    # 8. SPAZIO APERTO (Balcone o Terrazzo - GIARDINO NON RICHIESTO)
    has_terrace = item.get("has_terrace", 0) or ("terrazz" in full_text)
    has_balcony = item.get("has_balcony", 0) or ("balcon" in full_text)

    if has_terrace or has_balcony:
        satisfied_count += 1
    else:
        missing_params.append("Spazio Aperto: Nessun balcone o terrazzo specificato")

    # 9. GARAGE / POSTO AUTO (Richiesto in Tier 1 o se impostato obbligatorio ovunque; soddisfatto d'ufficio negli altri Tier)
    has_garage = item.get("has_garage", 0)
    if re.search(r'\b(?:senza|no|privo di)\s+(?:garage|box|posto auto)\b', full_text):
        has_garage = 0
    elif not has_garage and re.search(r'\b(?:con|dotato di|compreso|incluso)?\s*(?:garage|box auto|posto auto)\b', full_text):
        has_garage = 1

    garage_req_all = rules.get("garage_required_all", False)
    garage_req_t1 = rules.get("garage_required_tier1", True)
    if not has_garage and (garage_req_all or (tier == 1 and garage_req_t1)):
        missing_params.append("Garage/Posto Auto: Assente")
    else:
        satisfied_count += 1

    item["satisfied_count"] = satisfied_count
    item["total_params"] = total_params

    # ==========================================
    # CLASSIFICAZIONE
    # ==========================================
    score = (satisfied_count / total_params) * 100.0
    miss_count = len(missing_params)

    if miss_count == 0:
        category = "PRIMA_SCELTA"
    elif miss_count == 1:
        category = "QUASI_PERFETTO"
    elif miss_count == 2:
        category = "VALUTABILE"
    else:
        category = "SCARTATO"
    return category, score, missing_params, zone_name, tier
