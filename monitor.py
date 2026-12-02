import asyncio
from urllib.parse import urlparse
import requests
from bs4 import BeautifulSoup
from database import (
    get_sources, is_url_seen, save_listing, touch_listing_seen,
    mark_listing_removed, get_active_approved_listings, sync_sources_and_cleanup
)
from dedup import check_and_deduplicate
from evaluator import evaluate_listing
from scrapers.subito_scraper import scrape_subito
from scrapers.immobiliare_scraper import scrape_immobiliare
from scrapers.agency_scraper import scrape_agency_site
from scrapers.facebook_scraper import scrape_facebook_group_or_marketplace

DEAD_LISTING_PHRASES = (
    "immobile non trovato",
    "annuncio non trovato",
    "pagina non trovata",
    "annuncio non è più disponibile",
    "annuncio non piu disponibile",
    "annuncio non più disponibile",
    "questo annuncio è stato rimosso",
    "spiacenti, nessun risultato",
    "impossibile trovare l'immobile",
    "l'immobile cercato non è più disponibile",
)


def check_listing_still_live(url: str) -> bool:
    """
    Verifica direttamente se l'URL di un annuncio già trovato è ancora attivo sul portale/agenzia.
    - Ritorna False SOLO se l'annuncio risulta rimosso (HTTP 404/410, redirect a lista generica o pagina 'Immobile non trovato').
    - In caso di errori temporanei di rete / timeout / blocco 403, ritorna True per non depennare per errore.
    """
    if not url or "facebook.com" in url.lower():
        return True

    resp = None
    try:
        from curl_cffi import requests as cffi_requests
        resp = cffi_requests.get(url, impersonate="chrome124", allow_redirects=True, timeout=12)
    except Exception:
        try:
            resp = requests.get(
                url,
                headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/124.0.0.0 Safari/537.36"},
                allow_redirects=True,
                timeout=12
            )
        except Exception:
            return True

    if resp is None:
        return True

    if resp.status_code in (404, 410):
        return False

    if resp.status_code != 200:
        # Blocco WAF/Cloudflare o errore temporaneo del server: non depennare
        return True

    orig_parsed = urlparse(url.lower())
    final_parsed = urlparse((resp.url or url).lower())

    # Su Subito.it un annuncio attivo termina con .htm; se viene rimosso redirige all'elenco senza .htm
    if "subito.it" in orig_parsed.netloc and orig_parsed.path.endswith(".htm") and not final_parsed.path.endswith(".htm"):
        return False

    # Se un URL profondo (scheda immobile) viene rediretto alla homepage o pagina generica
    if len(orig_parsed.path) > 20 and final_parsed.path.rstrip("/") in ("", "/", "/it", "/immobili", "/vendita", "/vendita-case"):
        return False

    try:
        soup = BeautifulSoup(resp.text[:60000], "html.parser")
        title_txt = (soup.title.get_text(" ", strip=True) if soup.title else "").lower()
        body_txt = " ".join(soup.get_text(" ", strip=True).split()[:250]).lower()
        combined = f"{title_txt} {body_txt}"
        if any(phrase in combined for phrase in DEAD_LISTING_PHRASES):
            return False
    except Exception:
        pass

    return True


async def prune_removed_listings(seen_urls=None):
    """
    Controlla tutti gli annunci idonei attivi che non sono stati già rivisti durante la scansione corrente
    e depenna automaticamente quelli che non esistono più sui siti di origine.
    """
    seen_set = set(seen_urls or [])
    active_ads = get_active_approved_listings(only_top=False, exclude_disliked=False)
    removed_items = []

    for ad in active_ads:
        url = ad.get("url")
        if not url or url in seen_set:
            continue
        still_live = await asyncio.to_thread(check_listing_still_live, url)
        if not still_live:
            mark_listing_removed(ad["id"])
            removed_items.append(ad)
        else:
            touch_listing_seen(url)

    return removed_items


async def run_scan(bot_instance=None, chat_id=None):
    """
    Esegue una scansione completa di tutte le fonti attive (portali, agenzie, social).
    Pulisce eventuali fonti errate, filtra, deduplica, notifica i nuovi annunci idonei
    e depenna automaticamente quelli già trovati ma non più disponibili online.
    """
    sync_sources_and_cleanup()
    sources = get_sources(active_only=True)
    new_approved = 0
    prime_count = 0
    quasi_count = 0
    val_count = 0
    new_duplicates = 0
    scartati = 0
    seen_urls_this_scan = set()

    print(f"\n[Monitor] Inizio scansione su {len(sources)} fonti attive...")

    for src in sources:
        src_name = src["name"]
        src_type = src["type"]
        src_url = src["url"]

        items = []
        try:
            if "subito" in src_url.lower():
                items = await asyncio.to_thread(scrape_subito, src_url)
            elif "immobiliare.it" in src_url.lower():
                items = await asyncio.to_thread(scrape_immobiliare, src_url)
            elif src_type == "facebook" or "facebook.com" in src_url.lower() or "fb.com" in src_url.lower():
                items = await scrape_facebook_group_or_marketplace(src_url)
            elif src_type in ("agency", "custom"):
                items = await asyncio.to_thread(scrape_agency_site, src_name, src_url)
        except Exception as e:
            print(f"[Monitor] Errore scansione {src_name}: {e}")
            continue

        for item in items:
            url = item.get("url")
            if not url:
                continue

            seen_urls_this_scan.add(url)
            if is_url_seen(url):
                touch_listing_seen(url)
                continue

            # Controllo Anti-Doppione Cross-Platform
            is_dup, primary_ad, match_type = check_and_deduplicate(item, src_name)
            if is_dup:
                new_duplicates += 1
                if primary_ad and primary_ad.get("url"):
                    seen_urls_this_scan.add(primary_ad["url"])
                    touch_listing_seen(primary_ad["url"])
                if bot_instance and chat_id and primary_ad.get("telegram_message_id"):
                    target_chats = chat_id if isinstance(chat_id, (list, tuple, set)) else [chat_id]
                    for cid in target_chats:
                        try:
                            await bot_instance.send_message(
                                chat_id=cid,
                                text=f"ℹ️ *Aggiornamento:* L'immobile a *{primary_ad.get('zone_name')}* ({primary_ad.get('price'):,.0f} €) è presente anche su:\n🔗 [{src_name}]({url})",
                                parse_mode="Markdown"
                            )
                        except Exception as e:
                            print(f"[Telegram Dup Notify Error] {e}")
                continue

            # Valutazione di Pertinenza
            category, score, missing_params, zone_name, tier = evaluate_listing(item)
            item["category"] = category
            item["score"] = score
            item["missing_params"] = missing_params
            item["zone_name"] = zone_name or "Matera"
            item["tier"] = tier if tier is not None else 0
            item["rejection_reason"] = "; ".join(missing_params) if isinstance(missing_params, list) else str(missing_params)
            item["source_id"] = src["id"]

            listing_id = save_listing(item)

            if category in ["PRIMA_SCELTA", "QUASI_PERFETTO", "VALUTABILE"]:
                new_approved += 1
                if category == "PRIMA_SCELTA":
                    prime_count += 1
                elif category == "QUASI_PERFETTO":
                    quasi_count += 1
                elif category == "VALUTABILE":
                    val_count += 1

                if bot_instance and chat_id:
                    await send_telegram_alert(bot_instance, chat_id, item, listing_id)
            else:
                scartati += 1

    # Verifica disponibilità degli annunci già trovati in passato e depenna quelli rimossi/venduti
    removed_items = await prune_removed_listings(seen_urls=seen_urls_this_scan)
    if removed_items and bot_instance and chat_id:
        target_chats = chat_id if isinstance(chat_id, (list, tuple, set)) else [chat_id]
        lines = [f"🧹 *Depennati {len(removed_items)} annunci non più disponibili online:*"]
        for rem in removed_items[:8]:
            clean_t = (rem.get("title") or "Immobile").replace("*", "").replace("_", " ")[:55]
            p_str = f"{rem['price']:,.0f} €".replace(",", ".") if rem.get("price") else "N/D"
            lines.append(f"• ~{clean_t}~ ({p_str} - {rem.get('zone_name', 'Matera')})")
        prune_msg = "\n".join(lines)
        for cid in target_chats:
            try:
                await bot_instance.send_message(chat_id=cid, text=prune_msg, parse_mode="Markdown")
            except Exception:
                pass

    print(
        f"[Monitor] Scansione terminata: {new_approved} idonei ({prime_count} perfetti, {quasi_count} quasi perfetti, "
        f"{val_count} valutabili), {new_duplicates} doppioni, {scartati} scartati, {len(removed_items)} depennati.\n"
    )
    return {
        "approved": new_approved,
        "approved_prime": prime_count,
        "approved_quasi": quasi_count,
        "approved_valutabili": val_count,
        "duplicates": new_duplicates,
        "rejected": scartati,
        "removed": len(removed_items),
        "removed_items": removed_items,
    }


async def send_telegram_alert(bot, chat_id, item, listing_id):
    """Invia una notifica formattata con pulsanti interattivi e banner dei parametri mancanti."""
    # pyrefly: ignore[missing-import]
    from telegram import InlineKeyboardButton, InlineKeyboardMarkup

    cat = item.get("category", "")
    sat = item.get("satisfied_count", 9)
    tot = item.get("total_params", 9)
    missing_list = item.get("missing_params") or []
    if isinstance(missing_list, str):
        missing_list = [m.strip() for m in missing_list.split(";") if m.strip()]

    if cat == "PRIMA_SCELTA":
        badge = f"🌟 *PRIMA SCELTA (Match Perfetto: {sat}/{tot})*"
        missing_section = "✨ *Rispetta TUTTI i parametri richiesti!*\n"
    elif cat == "QUASI_PERFETTO":
        badge = f"🟠 *QUASI PERFETTO (Rispetta {sat} su {tot} parametri)*"
        lines = [f"• ❌ {m}" for m in missing_list]
        missing_section = "⚠️ *PARAMETRO NON RISPETTATO:*\n" + "\n".join(lines) + "\n"
    elif cat == "VALUTABILE":
        badge = f"🟡 *SECONDA SCELTA (Rispetta {sat} su {tot} parametri)*"
        lines = [f"• ❌ {m}" for m in missing_list]
        missing_section = f"⚠️ *PARAMETRI NON RISPETTATI ({len(missing_list)}):*\n" + "\n".join(lines) + "\n"
    else:
        badge = "📌 *ANNUNCIO SEGNALATO*"
        missing_section = ""

    tier_label = f"Tier {item.get('tier', 1)}" if item.get('tier') else "Zona Esterna"

    price_str = f"{item.get('price'):,.0f} €".replace(",", ".") if item.get('price') else "Trattativa riservata"
    mq_str = f"{item.get('mq'):.0f} mq" if item.get('mq') else "N/D"
    rooms_str = f"{item.get('bedrooms', 0)} camere ({item.get('rooms', 0)} vani)" if item.get('rooms') else "N/D"
    bath_str = f"{item.get('bathrooms', 0)} bagni"
    piano_str = item.get("floor") or "N/D"
    ascensore_str = "Sì ✅" if item.get("has_elevator") else ("No ❌" if item.get("has_elevator") is False else "Da verificare")
    garage_str = "Sì 🚗" if item.get("has_garage") else "Non specificato"
    arredo_str = "Arredato 🛋️" if item.get("is_furnished") else "Non arredato"

    spazi_aperti = []
    if item.get("has_terrace"):
        t_mq = f" ({item.get('terrace_mq'):.0f} mq)" if item.get('terrace_mq') else ""
        spazi_aperti.append(f"Terrazzo{t_mq} ☀️")
    if item.get("has_garden"):
        g_mq = f" ({item.get('garden_mq'):.0f} mq)" if item.get('garden_mq') else ""
        spazi_aperti.append(f"Giardino{g_mq} 🌳")
    if item.get("has_balcony"):
        spazi_aperti.append("Balconi")

    spazi_str = ", ".join(spazi_aperti) if spazi_aperti else "Nessuno specificato"
    safe_title = (item.get("title") or "Immobile").replace("*", "").replace("_", " ").replace("`", "'")

    caption = (
        f"{badge} (Score: {item.get('score', 0):.0f}%)\n\n"
        f"{missing_section}\n"
        f"🏠 *{safe_title}*\n"
        f"📍 *Zona:* {item.get('zone_name')} ({tier_label})\n"
        f"💰 *Prezzo:* {price_str}\n"
        f"📐 *Superficie:* {mq_str}\n"
        f"🚪 *Spazi:* {rooms_str} | {bath_str}\n"
        f"🏢 *Piano:* {piano_str} | *Ascensore:* {ascensore_str}\n"
        f"🌿 *Spazi Aperti:* {spazi_str}\n"
        f"🅿️ *Garage/Posto Auto:* {garage_str}\n"
        f"🛋️ *Arredo:* {arredo_str}\n\n"
        f"🔗 [Apri Annuncio Originale]({item.get('url')})\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"💬 _Rispondi a questo messaggio con \"Non va bene perché...\" per affinare i filtri!_"
    )

    keyboard = [
        [
            InlineKeyboardButton("👍 Pertinente", callback_data=f"fb:like:{listing_id}"),
            InlineKeyboardButton("👎 Non Pertinente", callback_data=f"fb:dislike:{listing_id}"),
        ],
        [
            InlineKeyboardButton("⭐ Salva Preferito", callback_data=f"fb:star:{listing_id}"),
            InlineKeyboardButton("🚫 Escludi Agenzia", callback_data=f"fb:ban:{listing_id}"),
        ],
        [
            InlineKeyboardButton("🔗 Vedi Annuncio Completo", url=item.get("url"))
        ]
    ]
    reply_markup = InlineKeyboardMarkup(keyboard)

    target_chats = chat_id if isinstance(chat_id, (list, tuple, set)) else [chat_id]
    first_msg_id = None

    for cid in target_chats:
        try:
            if item.get("image_url") and item.get("image_url").startswith("http"):
                try:
                    msg = await bot.send_photo(
                        chat_id=cid,
                        photo=item["image_url"],
                        caption=caption[:1024],
                        parse_mode="Markdown",
                        reply_markup=reply_markup
                    )
                except Exception:
                    msg = await bot.send_photo(
                        chat_id=cid,
                        photo=item["image_url"],
                        caption=caption[:1024].replace("*", "").replace("_", ""),
                        reply_markup=reply_markup
                    )
            else:
                try:
                    msg = await bot.send_message(
                        chat_id=cid,
                        text=caption,
                        parse_mode="Markdown",
                        reply_markup=reply_markup,
                        disable_web_page_preview=False
                    )
                except Exception:
                    msg = await bot.send_message(
                        chat_id=cid,
                        text=caption.replace("*", "").replace("_", ""),
                        reply_markup=reply_markup,
                        disable_web_page_preview=False
                    )
            if first_msg_id is None and msg:
                first_msg_id = msg.message_id
        except Exception as e:
            print(f"[Telegram Alert Send Error per chat {cid}] {e}")

    if first_msg_id is not None:
        try:
            from database import get_connection
            conn = get_connection()
            conn.cursor().execute("UPDATE listings SET telegram_message_id = ? WHERE id = ?", (first_msg_id, listing_id))
            conn.commit()
            conn.close()
        except Exception as e:
            print(f"[DB Update telegram_message_id Error] {e}")
