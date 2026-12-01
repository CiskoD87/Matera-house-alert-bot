import os
import re
import json
from database import get_rules, set_rule, get_zones, update_zone_tier

# Mappa di concetti immobiliari comuni quando l'utente spiega perché scarta un annuncio
CONCEPT_EXCLUSION_MAP = {
    "mansard": ["mansarda", "mansardato", "sottotetto"],
    "sottotett": ["sottotetto", "mansarda"],
    "due livelli": ["su due livelli", "su 2 livelli", "duplex", "doppio livello"],
    "duplex": ["duplex", "su due livelli", "su 2 livelli"],
    "tavernett": ["tavernetta"],
    "indipendent": ["soluzione indipendente", "casa indipendente", "ingresso indipendente"],
    "campagn": ["in campagna", "contrada", "uliveto", "terreno agricolo"],
    "convenzionat": ["edilizia convenzionata", "diritto di superficie", "edilizia agevolata"],
    "superficie": ["diritto di superficie"],
    "locat": ["locato", "affittato", "con rendita", "a reddito", "inquilino"],
    "occupat": ["occupato", "locato", "con rendita", "a reddito"],
    "rendita": ["con rendita", "a reddito", "ottimo investimento locato"],
    "reddito": ["a reddito", "con rendita"],
    "ruder": ["rudere", "collabente", "allo stato rustico", "grezzo"],
    "rustic": ["stato rustico", "allo stato grezzo", "al grezzo"],
    "grezz": ["allo stato grezzo", "al grezzo", "stato rustico"],
    "prefabbricat": ["prefabbricato"],
    "seminterrat": ["seminterrato", "piano s1"],
}


def _parse_euro_amount(raw_num_str, has_k_suffix=False):
    """Converte stringhe come '370.000', '370000', '370k', '370 mila' in intero euro."""
    cleaned = raw_num_str.replace(".", "").replace(",", ".").strip()
    val = float(cleaned)
    if has_k_suffix or val < 1000:
        val *= 1000
    return int(val)


def get_learned_state():
    """Restituisce le liste correnti di regole testuali, parole escluse e agenzie escluse."""
    rules = get_rules()
    return {
        "learned_rules": list(rules.get("learned_rules", [])),
        "excluded_keywords": list(rules.get("excluded_keywords", [])),
        "excluded_agencies": list(rules.get("excluded_agencies", [])),
    }


def add_excluded_agency(agency_name):
    """Aggiunge un'agenzia alla blacklist permanente."""
    state = get_learned_state()
    clean = (agency_name or "").strip()
    if clean and clean.lower() not in [a.lower() for a in state["excluded_agencies"]]:
        state["excluded_agencies"].append(clean)
        set_rule("excluded_agencies", state["excluded_agencies"])
        return True
    return False


def remove_last_learned_rule():
    """Rimuove l'ultima regola appresa e l'eventuale ultima parola chiave esclusa."""
    state = get_learned_state()
    removed_rule = state["learned_rules"].pop() if state["learned_rules"] else None
    set_rule("learned_rules", state["learned_rules"])
    return removed_rule


def remove_excluded_keyword(kw):
    """Rimuove una parola chiave dalla lista nera."""
    state = get_learned_state()
    kw_low = kw.strip().lower()
    new_list = [k for k in state["excluded_keywords"] if k.lower() != kw_low]
    changed = len(new_list) != len(state["excluded_keywords"])
    if changed:
        set_rule("excluded_keywords", new_list)
    return changed


def learn_from_feedback(user_text: str, replied_text: str = "", listing_row: dict = None) -> str:
    """
    Analizza un messaggio libero, comando /regola o risposta (Reply) a un annuncio su Telegram.
    1. Modifica direttamente parametri numerici, booleani o Tier dei quartieri se rilevati.
    2. Estrae parole chiave / tipologie / vie da escludere dai futuri annunci.
    3. Supporta anche l'affinamento opzionale con Gemini AI se GEMINI_API_KEY è impostata.
    Restituisce il messaggio di conferma formattato in Markdown per Telegram.
    """
    text = (user_text or "").strip()
    t_low = text.lower()
    state = get_learned_state()
    learned_rules = state["learned_rules"]
    excluded_keywords = state["excluded_keywords"]
    excluded_agencies = state["excluded_agencies"]

    applied_changes = []
    added_keywords = []

    # ==========================================================
    # 1. RICONOSCIMENTO MODIFICHE DIRETTE AI PARAMETRI NUMERICI
    # ==========================================================
    euro_num_pat = r'(\d{1,3}(?:[\.,]\d{3})+|\d{5,7}|\d{2,3})\s*(k|mila)?(?:\s*€|\s*euro)?'

    # Prezzo massimo (es. "porta prezzo max a 370k", "prezzo massimo 370000", "budget massimo 360.000", "fino a 380 mila euro")
    m_pmax = re.search(
        r'(?:prezzo\s*(?:max|massimo)|massimo\s*prezzo|budget(?:\s*(?:max|massimo))?|tetto(?:\s*(?:max|massimo))?|fino\s*a)\s*(?:a|di|:|=)?\s*' + euro_num_pat,
        t_low
    )
    if m_pmax and not re.search(r'^\d+\s*(?:mq|m²|m2|metri)', t_low[m_pmax.start(1):]) and "ristruttur" not in t_low:
        val = _parse_euro_amount(m_pmax.group(1), bool(m_pmax.group(2)))
        if 80000 <= val <= 1500000:
            set_rule("price_max", val)
            applied_changes.append(f"💰 *Prezzo massimo* aggiornato a *{val:,.0f} €*".replace(",", "."))

    # Prezzo minimo (es. "prezzo minimo 180k", "prezzo min 190000")
    m_pmin = re.search(
        r'(?:prezzo\s*(?:min|minimo)|minimo\s*prezzo|da\s*almeno)\s*(?:a|di|:|=)?\s*' + euro_num_pat,
        t_low
    )
    if m_pmin and not re.search(r'^\d+\s*(?:mq|m²|m2|metri)', t_low[m_pmin.start(1):]):
        val = _parse_euro_amount(m_pmin.group(1), bool(m_pmin.group(2)))
        if 50000 <= val <= 800000:
            set_rule("price_min", val)
            applied_changes.append(f"💰 *Prezzo minimo* aggiornato a *{val:,.0f} €*".replace(",", "."))

    # Prezzo max da ristrutturare (es. "da ristrutturare max 260k", "tetto ristrutturare 240.000")
    if "ristruttur" in t_low:
        m_pren = re.search(euro_num_pat, t_low)
        if m_pren:
            val = _parse_euro_amount(m_pren.group(1), bool(m_pren.group(2)))
            if 80000 <= val <= 800000:
                set_rule("price_max_to_renovate", val)
                applied_changes.append(f"🛠️ *Max da ristrutturare* aggiornato a *{val:,.0f} €*".replace(",", "."))
        elif any(w in t_low for w in ["escludi", "no ", "non voglio", "scarta", "evita"]):
            added_keywords.append("da ristrutturare")

    # Superficie minima (es. "almeno 90 mq", "superficie minima 100 mq", "mq min 90")
    m_mqmin = re.search(
        r'(?:(?:superficie|metratura|mq)\s*min(?:ima|imo)?|almeno|minimo)\s*(?:a|di|:|=)?\s*(\d{2,3})\s*(?:mq|m²|m2|metri)?\b',
        t_low
    )
    if m_mqmin and ("mq" in t_low or "metr" in t_low or "superfici" in t_low):
        val = int(m_mqmin.group(1))
        if 40 <= val <= 350:
            set_rule("mq_min", val)
            applied_changes.append(f"📐 *Superficie minima* aggiornata a *{val} mq*")

    # Superficie massima (es. "superficie massima 140 mq", "mq max 145", "fino a 140 mq")
    m_mqmax = re.search(
        r'(?:(?:superficie|metratura|mq)\s*max|(?:superficie|metratura)\s*massima|massimo|fino\s*a)\s*(?:a|di|:|=)?\s*(\d{2,3})\s*(?:mq|m²|m2|metri)\b',
        t_low
    )
    if m_mqmax:
        val = int(m_mqmax.group(1))
        if 50 <= val <= 500:
            set_rule("mq_max", val)
            applied_changes.append(f"📐 *Superficie massima* aggiornata a *{val} mq*")

    # Camere da letto (es. "bastano 2 camere", "minimo 3 camere")
    m_bed = re.search(r'(?:almeno|minimo|bastano|cerca\s*con)\s*(\d)\s*camer[ae]', t_low)
    if m_bed:
        val = int(m_bed.group(1))
        if 1 <= val <= 6:
            set_rule("bedrooms_min", val)
            applied_changes.append(f"🚪 *Camere minime* aggiornate a *{val}*")

    # Bagni (es. "basta 1 bagno", "almeno 2 bagni")
    m_bath = re.search(r'(?:almeno|minimo|basta(?:no)?)\s*(\d)\s*bagn[oi]', t_low)
    if m_bath:
        val = int(m_bath.group(1))
        if 1 <= val <= 5:
            set_rule("bathrooms_min", val)
            applied_changes.append(f"🚿 *Bagni minimi* aggiornati a *{val}*")

    # ==========================================================
    # 2. MODIFICHE BOOLEANE (Ascensore, Piani, Garage)
    # ==========================================================
    if "ascensore" in t_low:
        if any(p in t_low for p in ["non obbligatorio", "facoltativo", "anche senza", "togli obbligo", "non serve"]):
            set_rule("elevator_required", False)
            applied_changes.append("🛗 *Ascensore* impostato come *Facoltativo*")
        elif any(p in t_low for p in ["obbligatorio", "solo con", "deve avere", "indispensabile"]):
            set_rule("elevator_required", True)
            applied_changes.append("🛗 *Ascensore* impostato come *Obbligatorio*")

    if "piano terra" in t_low:
        if any(p in t_low for p in ["accetta", "includi", "va bene", "ammetti", "anche piano terra"]):
            set_rule("exclude_ground_floor", False)
            applied_changes.append("🏢 *Piano terra* ora *Ammesso*")
        elif any(p in t_low for p in ["escludi", "no ", "non voglio", "scarta", "evita"]):
            set_rule("exclude_ground_floor", True)
            applied_changes.append("🚫 *Piano terra* confermato *Escluso*")

    if "piano rialzato" in t_low or "rialzato" in t_low:
        if any(p in t_low for p in ["escludi", "no ", "non voglio", "scarta", "evita"]):
            set_rule("exclude_raised_floor", True)
            applied_changes.append("🚫 *Piano rialzato* impostato come *Escluso*")
        elif any(p in t_low for p in ["accetta", "includi", "va bene", "ammetti", "anche rialzato"]):
            set_rule("exclude_raised_floor", False)
            applied_changes.append("🏢 *Piano rialzato* impostato come *Ammesso*")

    if any(g in t_low for g in ["garage", "box auto", "posto auto"]):
        if any(p in t_low for p in ["obbligatorio ovunque", "sempre obbligatorio", "solo con garage", "solo con box"]):
            set_rule("garage_required_all", True)
            applied_changes.append("🅿️ *Garage/Posto auto* impostato come *Obbligatorio in tutti i Tier*")
        elif any(p in t_low for p in ["non obbligatorio", "facoltativo", "anche senza", "togli obbligo"]):
            set_rule("garage_required_all", False)
            set_rule("garage_required_tier1", False)
            applied_changes.append("🅿️ *Garage/Posto auto* impostato come *Facoltativo*")

    # ==========================================================
    # 3. GESTIONE ZONE E QUARTIERI IN LINGUAGGIO NATURALE
    # ==========================================================
    zones = get_zones()
    for z in zones:
        z_name = z["name"]
        matched_zone = z_name.lower() in t_low or any(
            len(a) >= 5 and re.search(r'\b' + re.escape(a.lower()) + r'\b', t_low)
            for a in z["aliases"] if a.lower() not in ("centro", "stadio", "castello", "università", "tribunale")
        )
        if matched_zone:
            m_tier = re.search(r'tier\s*([0123])', t_low)
            if m_tier:
                new_t = int(m_tier.group(1))
                update_zone_tier(z_name, new_t)
                lbl = f"Tier {new_t}" if new_t > 0 else "Esclusa (Tier 0)"
                applied_changes.append(f"📍 Zona *{z_name}* spostata in *{lbl}*")
            elif any(p in t_low for p in ["escludi", "scarta", "togli", "non voglio", "evita", "niente"]):
                if z["tier"] != 0:
                    update_zone_tier(z_name, 0)
                    applied_changes.append(f"📍 Zona *{z_name}* *Esclusa* dalle ricerche")
            elif any(p in t_low for p in ["includi", "aggiungi", "riattiva", "accetta anche", "valuta anche"]):
                if z["tier"] == 0:
                    update_zone_tier(z_name, 3)
                    applied_changes.append(f"📍 Zona *{z_name}* *Attivata in Tier 3*")

    # ==========================================================
    # 4. ESTRAZIONE PAROLE CHIAVE E CONCETTI DA ESCLUDERE
    # ==========================================================
    # 4a. Concetti immobiliari noti se il messaggio esprime rifiuto/esclusione
    is_negative_feedback = (
        bool(replied_text)
        or any(w in t_low for w in [
            "non va bene", "non mi piace", "non pertinente", "scarta", "escludi",
            "evita", "niente", "non voglio", "no ", "troppo", "perché è", "perche è", "perche e", "è un", "è una"
        ])
    )
    if is_negative_feedback:
        for stem, kws in CONCEPT_EXCLUSION_MAP.items():
            if stem in t_low:
                for k in kws:
                    if k not in [x.lower() for x in excluded_keywords] and k not in added_keywords:
                        added_keywords.append(k)

    # 4b. Termini esplicitamente tra virgolette dopo escludi/scarta/no/evita (es. escludi "via cererie")
    quoted_kws = re.findall(
        r"(?:escludi|scarta|evita|no|niente|non\s+voglio)\s+['\"«]([^'\"»]{3,40})['\"»]",
        text,
        flags=re.IGNORECASE
    )
    for qk in quoted_kws:
        cand = qk.strip().lower()
        if cand and cand not in [x.lower() for x in excluded_keywords] and cand not in added_keywords:
            added_keywords.append(cand)

    # 4c. Vie specifiche da escludere senza virgolette (es. "escludi via la croce", "non voglio viale italia")
    street_excl = re.findall(
        r"(?:escludi|scarta|evita|non\s+voglio|no)\s+((?:via|viale|piazza|rione|contrada)\s+[a-zA-ZàèéìòùÀÈÉÌÒÙ0-9\s]{3,28})",
        text,
        flags=re.IGNORECASE
    )
    for se in street_excl:
        cand = re.sub(r'\s+(?:perché|perche|in\s+quanto|troppo).*$', '', se.strip().lower()).strip()
        if len(cand) >= 6 and cand not in [x.lower() for x in excluded_keywords] and cand not in added_keywords:
            added_keywords.append(cand)

    # 5. Opzionale: Gemini AI se GEMINI_API_KEY è presente nell'ambiente
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if api_key and not applied_changes and not added_keywords:
        try:
            from google import genai
            client = genai.Client(api_key=api_key)
            prompt = f"""L'utente sta configurando un bot Telegram che cerca appartamenti in vendita a Matera.
Annuncio a cui ha eventualmente risposto:
\"\"\"{replied_text[:600]}\"\"\"

Istruzione/Feedback dell'utente:
\"\"\"{text}\"\"\"

Rispondi SOLO in JSON valido:
{{
  "new_rule": "Sintesi chiara della regola in italiano",
  "add_excluded_keywords": ["eventuali", "termini", "immobiliari", "da", "escludere"]
}}"""
            resp = client.models.generate_content(model="gemini-2.5-flash", contents=prompt)
            raw = re.sub(r"^```(?:json)?|```$", "", resp.text.strip(), flags=re.MULTILINE).strip()
            ai_data = json.loads(raw)
            for kw in ai_data.get("add_excluded_keywords", []):
                if kw and kw.lower() not in [x.lower() for x in excluded_keywords]:
                    added_keywords.append(kw.lower())
        except Exception:
            pass

    for kw in added_keywords:
        if kw.lower() not in [x.lower() for x in excluded_keywords]:
            excluded_keywords.append(kw.lower())
    if added_keywords:
        set_rule("excluded_keywords", excluded_keywords)

    # Registra sempre la nota nella memoria storica se è un feedback discorsivo o una regola testuale
    if listing_row:
        ref_title = listing_row.get("title", "Annuncio")[:50]
        rule_entry = f"Su '{ref_title}': {text}"
    elif replied_text:
        first_line = next((ln.strip() for ln in replied_text.splitlines() if "🏠" in ln or ln.strip()), "Annuncio")[:50]
        rule_entry = f"Su '{first_line}': {text}"
    else:
        rule_entry = text

    if rule_entry and rule_entry not in learned_rules:
        learned_rules.append(rule_entry)
        set_rule("learned_rules", learned_rules)

    # Costruzione risposta chiara per Telegram
    lines = ["✅ *Istruzione ricevuta e memorizzata!*"]
    if applied_changes:
        lines.append("\n⚙️ *Parametri aggiornati subito:*")
        for ch in applied_changes:
            lines.append(f"• {ch}")
    if added_keywords:
        kw_fmt = ", ".join(f"`{k}`" for k in added_keywords)
        lines.append(f"\n🚫 *Nuove parole/tipologie escluse automaticamente:* {kw_fmt}")
    if not applied_changes and not added_keywords:
        lines.append(f"\n📌 *Nota salvata nel profilo:* _{rule_entry}_")
        lines.append("_(Suggerimento: puoi anche scrivere frasi dirette come `alza prezzo max a 360k`, `escludi mansarde`, `escludi \"via cererie\"` o `sposta San Giacomo in Tier 3`)_")
    else:
        lines.append("\n_Le modifiche saranno applicate già dalla prossima scansione!_")

    return "\n".join(lines)
