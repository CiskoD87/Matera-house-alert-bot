import os
import re
import logging
from datetime import time
from dotenv import load_dotenv

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
load_dotenv(os.path.join(BASE_DIR, ".env"))

try:
    from zoneinfo import ZoneInfo
    ROME_TZ = ZoneInfo("Europe/Rome")
except Exception:
    ROME_TZ = None

from telegram import (
    Update, InlineKeyboardButton, InlineKeyboardMarkup,
    ReplyKeyboardMarkup
)
from telegram.ext import (
    Application, CommandHandler, CallbackQueryHandler, MessageHandler,
    ChatMemberHandler, ContextTypes, filters
)
from database import (
    init_db, get_rules, set_rule, get_zones, update_zone_tier,
    get_sources, add_source, toggle_source, save_feedback, get_favorites, get_stats,
    get_listing_by_id, get_listing_by_telegram_msg_id,
    get_registered_chats, register_chat_id
)
from feedback_learner import (
    learn_from_feedback, get_learned_state, add_excluded_agency,
    remove_last_learned_rule, remove_excluded_keyword
)
from monitor import run_scan
from keep_alive import start_keep_alive

logging.basicConfig(format="%(asctime)s - %(name)s - %(levelname)s - %(message)s", level=logging.INFO)
logger = logging.getLogger(__name__)

TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "9269494568:AAH7iVb96yTjIALveW8LiKQPhIv_fJeH5KM")
TARGET_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "67966940")

# Tastiera persistente sempre visibile sotto la chat
MAIN_KEYBOARD = ReplyKeyboardMarkup(
    [
        ["🔍 Avvia Scansione Completa", "⭐ Preferiti"],
        ["⚙️ Regole & Filtri", "🧠 Istruzioni & Memoria"],
        ["📍 Zone & Tier", "📡 Fonti Monitorate"],
        ["📊 Statistiche"]
    ],
    resize_keyboard=True
)


async def safe_reply(message, text, reply_markup=None, disable_web_page_preview=True, quote=False):
    """Invia una risposta in Markdown con fallback automatico in testo semplice se caratteri speciali rompono il parsing."""
    try:
        return await message.reply_text(
            text,
            parse_mode="Markdown",
            reply_markup=reply_markup,
            disable_web_page_preview=disable_web_page_preview,
            do_quote=quote
        )
    except Exception:
        clean = text.replace("*", "").replace("_", "").replace("`", "")
        return await message.reply_text(
            clean,
            reply_markup=reply_markup,
            disable_web_page_preview=disable_web_page_preview,
            do_quote=quote
        )


def _build_rules_view():
    """Costruisce il messaggio e la pulsantiera interattiva +/- per modificare i parametri con un tocco."""
    rules = get_rules()
    learned = get_learned_state()
    elev_on = rules.get("elevator_required", True)
    excl_raised = rules.get("exclude_raised_floor", False)
    excl_ground = rules.get("exclude_ground_floor", True)
    gar_all = rules.get("garage_required_all", False)
    gar_t1 = rules.get("garage_required_tier1", True)

    gar_str = "Obbligatorio ovunque ✅" if gar_all else ("Obbligatorio in Tier 1 ✅" if gar_t1 else "Facoltativo")
    piani_esclusi = ["Seminterrato"]
    if excl_ground:
        piani_esclusi.insert(0, "Piano terra")
    if excl_raised:
        piani_esclusi.append("Piano rialzato")

    msg = (
        "⚙️ *Parametri di Ricerca Attivi (Matera Città):*\n\n"
        f"• 💰 *Prezzo:* {rules.get('price_min', 200000):,.0f} € - {rules.get('price_max', 350000):,.0f} €\n"
        f"• 🛠️ *Max Da Ristrutturare:* {rules.get('price_max_to_renovate', 250000):,.0f} €\n"
        f"• 📐 *Superficie:* {rules.get('mq_min', 95)} mq - {rules.get('mq_max', 130)} mq\n"
        f"• 🚪 *Camere minime:* {rules.get('bedrooms_min', 3)} | 🚿 *Bagni minimi:* {rules.get('bathrooms_min', 2)}\n"
        f"• 🛗 *Ascensore:* {'Obbligatorio ✅' if elev_on else 'Facoltativo ➖'}\n"
        f"• 🅿️ *Garage:* {gar_str}\n"
        f"• 🚫 *Piani esclusi:* {', '.join(piani_esclusi)}\n"
        f"• 🧠 *Regole/Parole apprese dai tuoi feedback:* {len(learned['learned_rules'])} regole, {len(learned['excluded_keywords'])} termini esclusi\n\n"
        "💡 *Come modificare i filtri:*\n"
        "1️⃣ Usa i *pulsanti rapidi* qui sotto;\n"
        "2️⃣ Oppure *scrivimi liberamente in chat* (es. `alza prezzo max a 370k`, `almeno 90 mq`, `escludi mansarde`, `basta 1 bagno`);\n"
        "3️⃣ Oppure *rispondi (Reply)* a qualsiasi annuncio spiegando perché non ti convince!"
    ).replace(",", ".")

    kb = [
        [
            InlineKeyboardButton("💰 Max -10k", callback_data="adj:pmax:-10000"),
            InlineKeyboardButton("💰 Max +10k", callback_data="adj:pmax:+10000"),
        ],
        [
            InlineKeyboardButton("📐 Mq Min -5", callback_data="adj:mqmin:-5"),
            InlineKeyboardButton("📐 Mq Min +5", callback_data="adj:mqmin:+5"),
            InlineKeyboardButton("📐 Mq Max -5", callback_data="adj:mqmax:-5"),
            InlineKeyboardButton("📐 Mq Max +5", callback_data="adj:mqmax:+5"),
        ],
        [
            InlineKeyboardButton(f"🛗 Ascensore: {'OBBLIG.' if elev_on else 'FACOLT.'}", callback_data="adj:toggle:elev"),
            InlineKeyboardButton(f"🏢 Rialzato: {'ESCLUSO' if excl_raised else 'AMMESSO'}", callback_data="adj:toggle:raised"),
        ],
        [
            InlineKeyboardButton("🧠 Vedi Regole & Esclusioni Apprese", callback_data="cmd:memory")
        ]
    ]
    return msg, InlineKeyboardMarkup(kb)


def _build_memory_view():
    """Mostra tutte le regole apprese dai feedback, le parole bandite e le agenzie escluse."""
    state = get_learned_state()
    l_rules = state["learned_rules"]
    exc_kw = state["excluded_keywords"]
    exc_ag = state["excluded_agencies"]

    rules_txt = "\n".join(f"• {r}" for r in l_rules[-12:]) if l_rules else "_Nessuna istruzione personalizzata ancora salvata._"
    kw_txt = ", ".join(f"`{k}`" for k in exc_kw) if exc_kw else "_Nessuna_"
    ag_txt = ", ".join(f"`{a}`" for a in exc_ag) if exc_ag else "_Nessuna_"

    msg = (
        "🧠 *Memoria Intelligente & Regole Apprese:*\n\n"
        f"📌 *Ultime istruzioni/feedback registrati:*\n{rules_txt}\n\n"
        f"🚫 *Parole chiave / tipologie bloccate:*\n{kw_txt}\n\n"
        f"🏢 *Agenzie in blacklist:*\n{ag_txt}\n\n"
        "✍️ *Esempi di istruzioni che puoi scrivermi direttamente in chat:*\n"
        "• `Non voglio mansarde o sottotetti`\n"
        "• `Scarta immobili su due livelli`\n"
        "• `Escludi \"via cererie\"`\n"
        "• `Porta il prezzo massimo a 360k`\n"
        "• `Sposta San Giacomo in Tier 3`\n"
        "• `/sblocca mansarda` _(per riabilitare una parola esclusa)_"
    )

    kb = []
    if l_rules:
        kb.append([InlineKeyboardButton("↩️ Rimuovi ultima nota registrata", callback_data="rule:undo")])
    kb.append([InlineKeyboardButton("⚙️ Torna a Parametri & Filtri", callback_data="cmd:rules")])
    return msg, InlineKeyboardMarkup(kb)


async def start_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Comando di benvenuto con registrazione chat, riepilogo e tastiera fissa."""
    global TARGET_CHAT_ID
    chat_id = update.effective_chat.id
    TARGET_CHAT_ID = str(chat_id)
    register_chat_id(chat_id)

    state = get_learned_state()
    inline_keyboard = [
        [InlineKeyboardButton("🚀 Avvia Scansione Subito", callback_data="cmd:scan_now")],
        [
            InlineKeyboardButton("⚙️ Regole & Filtri", callback_data="cmd:rules"),
            InlineKeyboardButton("🧠 Memoria Feedback", callback_data="cmd:memory")
        ],
        [InlineKeyboardButton("📍 Mappa Zone", callback_data="cmd:zones")]
    ]

    msg = (
        "👋 *Benvenuto nel tuo Radar Immobiliare per Matera!*\n\n"
        f"✅ *Chat registrata:* `{chat_id}`\n"
        f"🧠 *Regole personalizzate in memoria:* *{len(state['learned_rules'])}* ({len(state['excluded_keywords'])} parole escluse)\n\n"
        "⏰ *Scansioni automatiche giornaliere:*\n"
        "• ☀️ Mattina: *08:30*\n"
        "• 🌙 Sera: *20:30*\n\n"
        "💡 *Novità interattive attive:*\n"
        "• Premi 👍 / 👎 / ⭐ / 🚫 sotto ogni annuncio;\n"
        "• *Rispondi (Reply)* a qualsiasi annuncio scrivendo _\"Non va bene perché...\"_ per insegnarmi cosa scartare;\n"
        "• Scrivimi istruzioni libere in chat per cambiare budget, mq, zone o filtri!"
    )
    await safe_reply(update.message, msg, reply_markup=MAIN_KEYBOARD)
    await safe_reply(
        update.message,
        "👇 *Accesso rapido:*",
        reply_markup=InlineKeyboardMarkup(inline_keyboard)
    )


async def handle_bot_added_to_group(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Registra automaticamente eventuali gruppi familiari in cui viene aggiunto il bot."""
    member_update = update.my_chat_member
    if not member_update:
        return
    new_status = member_update.new_chat_member.status
    chat = member_update.chat
    if chat and new_status in ("member", "administrator"):
        is_new = register_chat_id(chat.id)
        if is_new:
            await context.bot.send_message(
                chat_id=chat.id,
                text=(
                    "🏠 *Matera House Bot attivo in questo gruppo!*\n\n"
                    "Invierò qui i nuovi annunci immobiliari di Matera alle *08:30* e alle *20:30*.\n"
                    "Chiunque nel gruppo può cliccare 👍 / 👎 / ⭐ sugli annunci o *rispondere (Reply)* "
                    "a un annuncio scrivendo _\"Non va bene perché...\"_ per affinare insieme la ricerca!"
                ),
                parse_mode="Markdown"
            )


async def trigger_scan(chat_id, bot):
    """Esegue la scansione completa e notifica l'esito."""
    status_msg = await bot.send_message(
        chat_id=chat_id,
        text="⏳ *Avvio scansione completa di tutti i portali, gruppi e agenzie di Matera...*",
        parse_mode="Markdown"
    )

    res = await run_scan(bot_instance=bot, chat_id=chat_id)

    await status_msg.edit_text(
        f"✅ *Scansione completata!*\n\n"
        f"• 🌟 Match Perfetti: *{res.get('approved_prime', 0)}*\n"
        f"• 🟠 Quasi Perfetti (-1 parametro): *{res.get('approved_quasi', 0)}*\n"
        f"• 🟡 Valutabili (-2 parametri): *{res.get('approved_valutabili', 0)}*\n"
        f"• ♻️ Annunci duplicati unificati: *{res['duplicates']}*\n"
        f"• 🗑️ Annunci scartati (fuori Matera, regole escluse o troppi difetti): *{res['rejected']}*\n\n"
        f"_I prossimi controlli automatici avverranno alle 08:30 e alle 20:30._",
        parse_mode="Markdown"
    )


async def check_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Comando /controlla o /cerca."""
    chat_id = update.effective_chat.id
    register_chat_id(chat_id)
    await trigger_scan(chat_id, context.bot)


async def rules_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Visualizza i parametri attivi con pulsantiera interattiva."""
    msg, markup = _build_rules_view()
    target_msg = update.effective_message
    await safe_reply(target_msg, msg, reply_markup=markup)


async def memory_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Mostra le regole apprese dai feedback e le esclusioni personalizzate."""
    msg, markup = _build_memory_view()
    target_msg = update.effective_message
    await safe_reply(target_msg, msg, reply_markup=markup)


async def add_rule_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Comando /regola <testo> (identico al bot chimico)."""
    rule_body = " ".join(context.args).strip()
    if not rule_body:
        await safe_reply(
            update.message,
            "Usa `/regola <istruzione>` — es. `/regola escludi mansarde e sottotetti` oppure `/regola alza prezzo max a 360k`."
        )
        return
    confirm = learn_from_feedback(rule_body)
    await safe_reply(update.message, confirm, quote=True)


async def unblock_keyword_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Comando /sblocca <parola> per rimuovere una parola chiave esclusa."""
    kw = " ".join(context.args).strip()
    if not kw:
        await safe_reply(update.message, "Specifica la parola da sbloccare, es: `/sblocca mansarda`")
        return
    if remove_excluded_keyword(kw):
        await safe_reply(update.message, f"✅ Parola chiave `{kw}` rimossa dalle esclusioni!")
    else:
        await safe_reply(update.message, f"ℹ️ `{kw}` non era presente nella lista delle parole escluse.")


async def generic_setter_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Gestisce tutti i comandi /set_prezzo_max, /set_prezzo_min, /set_mq_min, /set_mq_max, /set_camere, /set_bagni."""
    cmd = (update.message.text or "").split()[0].lstrip("/").split("@")[0].lower()
    if not context.args:
        await safe_reply(update.message, f"Specifica il valore numerico dopo `/{cmd}`, es. `/{cmd} 350000`.")
        return

    raw_val = context.args[0].lower().replace(".", "").replace("€", "")
    try:
        if raw_val.endswith("k"):
            num = int(float(raw_val[:-1]) * 1000)
        else:
            num = int(float(raw_val))
    except ValueError:
        await safe_reply(update.message, "❌ Inserisci un numero valido.")
        return

    mapping = {
        "set_prezzo_min": ("price_min", f"💰 Prezzo minimo impostato a *{num:,.0f} €*".replace(",", ".")),
        "set_prezzo_max": ("price_max", f"💰 Prezzo massimo impostato a *{num:,.0f} €*".replace(",", ".")),
        "set_prezzo_ristrutturare": ("price_max_to_renovate", f"🛠️ Max da ristrutturare impostato a *{num:,.0f} €*".replace(",", ".")),
        "set_mq_min": ("mq_min", f"📐 Superficie minima impostata a *{num} mq*"),
        "set_mq_max": ("mq_max", f"📐 Superficie massima impostata a *{num} mq*"),
        "set_camere": ("bedrooms_min", f"🚪 Camere minime impostate a *{num}*"),
        "set_bagni": ("bathrooms_min", f"🚿 Bagni minimi impostati a *{num}*"),
    }
    if cmd in mapping:
        key, label = mapping[cmd]
        set_rule(key, num)
        await safe_reply(update.message, f"✅ {label}")


async def zones_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Elenco completo di tutti i quartieri suddivisi per Tier."""
    zones = get_zones()
    tier1 = [z["name"] for z in zones if z["tier"] == 1]
    tier2 = [z["name"] for z in zones if z["tier"] == 2]
    tier3 = [z["name"] for z in zones if z["tier"] == 3]
    excluded = [z["name"] for z in zones if z["tier"] == 0]

    msg = (
        "📍 *Mappatura Zone di Matera:*\n\n"
        "⭐ *TIER 1 (Massima priorità):*\n" + "\n".join([f"• {n}" for n in tier1]) + "\n\n"
        "🔹 *TIER 2 (Molto graditi):*\n" + "\n".join([f"• {n}" for n in tier2]) + "\n\n"
        "🔸 *TIER 3 (Valutabili se ottimo prezzo):*\n" + "\n".join([f"• {n}" for n in tier3]) + "\n\n"
        "❌ *ESCLUSE ATTUALMENTE:*\n" + "\n".join([f"• {n}" for n in excluded]) + "\n\n"
        "_Puoi spostare un quartiere scrivendo ad esempio:_\n"
        "`Sposta San Giacomo in Tier 2` _oppure_ `Escludi Piccianello`"
    )
    await safe_reply(update.effective_message, msg)


async def move_zone_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Sposta un quartiere da un Tier all'altro."""
    args = context.args
    if len(args) < 2:
        await safe_reply(update.message, "Usa il formato: `/sposta_zona NomeQuartiere NuovoTier`\nEs: `/sposta_zona San Giacomo 2`")
        return

    try:
        new_tier = int(args[-1])
        zone_name = " ".join(args[:-1])
        if update_zone_tier(zone_name, new_tier):
            await safe_reply(update.message, f"✅ Quartiere *{zone_name}* spostato nel *Tier {new_tier}*!")
        else:
            await safe_reply(update.message, f"❌ Quartiere '{zone_name}' non trovato. Verifica il nome esatto con /zone.")
    except ValueError:
        await safe_reply(update.message, "Il Tier deve essere un numero: 1, 2, 3 oppure 0 (per escluderlo).")


async def sources_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Mostra le fonti attive con pulsanti inline per attivarle/disattivarle."""
    sources = get_sources(active_only=False)
    keyboard = []
    active_count = sum(1 for s in sources if s["active"])
    text_lines = [f"📡 *Fonti e Siti Monitorati ({active_count}/{len(sources)} attive):*\n"]

    for src in sources[:18]:
        status_icon = "🟢" if src["active"] else "🔴"
        action_text = "Disattiva" if src["active"] else "Attiva"
        keyboard.append([
            InlineKeyboardButton(f"{status_icon} {src['name']}", callback_data="noop"),
            InlineKeyboardButton(action_text, callback_data=f"src:toggle:{src['id']}")
        ])

    text_lines.append("\n_Per aggiungere un gruppo Facebook o un sito agenzia, incolla direttamente l'URL qui in chat!_")
    reply_markup = InlineKeyboardMarkup(keyboard)
    await safe_reply(update.effective_message, "\n".join(text_lines), reply_markup=reply_markup)


async def favorites_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Mostra gli annunci salvati nei preferiti."""
    favs = get_favorites()
    if not favs:
        await safe_reply(update.message, "Non hai ancora salvato nessun annuncio nei preferiti ⭐!")
        return

    msg_lines = ["⭐ *I tuoi Annunci Preferiti:*\n"]
    for f in favs:
        p_str = f"{f['price']:,.0f} €".replace(",", ".") if f['price'] else "N/D"
        clean_t = (f['title'] or "Immobile").replace("[", "(").replace("]", ")")
        msg_lines.append(f"• [{clean_t}]({f['url']}) - *{p_str}* ({f['zone_name']})")

    await safe_reply(update.message, "\n".join(msg_lines), disable_web_page_preview=True)


async def stats_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Mostra le statistiche del bot."""
    stats = get_stats()
    learned = get_learned_state()
    msg = (
        "📊 *Statistiche Monitoraggio:* \n\n"
        f"• Annunci totali esaminati: *{stats['total']}*\n"
        f"• 🌟 Prima Scelta (Match 100%): *{stats.get('prima_scelta', 0)}*\n"
        f"• 🟠 Quasi Perfetti (-1 parametro): *{stats.get('quasi_perfetto', 0)}*\n"
        f"• 🟡 Valutabili (-2 parametri): *{stats.get('valutabile', 0)}*\n"
        f"• ♻️ Doppioni identificati e unificati: *{stats['duplicati']}*\n"
        f"• 🗑️ Annunci scartati: *{stats['scartati']}*\n"
        f"• ⭐ Immobili salvati nei preferiti: *{stats['preferiti']}*\n"
        f"• 🧠 Regole apprese dai tuoi feedback: *{len(learned['learned_rules'])}*"
    )
    await safe_reply(update.message, msg)


def _updated_listing_keyboard(listing_id, listing_url, status_label):
    """Ricostruisce la tastiera sotto l'annuncio senza perdere i tasti Preferiti e Vedi Annuncio."""
    rows = [[InlineKeyboardButton(status_label, callback_data="noop")]]
    sub_row = [InlineKeyboardButton("⭐ Salva Preferito", callback_data=f"fb:star:{listing_id}")]
    if listing_url:
        sub_row.append(InlineKeyboardButton("🔗 Vedi Annuncio", url=listing_url))
    rows.append(sub_row)
    return InlineKeyboardMarkup(rows)


async def callback_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Gestisce tutti i click sui pulsanti inline (feedback, regolazione parametri, fonti)."""
    query = update.callback_query
    data = query.data or ""

    if data == "noop":
        await query.answer()
        return

    if data == "cmd:scan_now":
        await query.answer("Avvio scansione...")
        chat_id = update.effective_chat.id
        await trigger_scan(chat_id, context.bot)

    elif data == "cmd:rules":
        await query.answer()
        msg, markup = _build_rules_view()
        try:
            await query.edit_message_text(msg, parse_mode="Markdown", reply_markup=markup)
        except Exception:
            await safe_reply(query.message, msg, reply_markup=markup)

    elif data == "cmd:memory":
        await query.answer()
        msg, markup = _build_memory_view()
        try:
            await query.edit_message_text(msg, parse_mode="Markdown", reply_markup=markup)
        except Exception:
            await safe_reply(query.message, msg, reply_markup=markup)

    elif data == "cmd:zones":
        await query.answer()
        await zones_command(update, context)

    elif data == "rule:undo":
        removed = remove_last_learned_rule()
        await query.answer(f"Rimossa: {removed[:30]}..." if removed else "Nessuna regola da rimuovere")
        msg, markup = _build_memory_view()
        try:
            await query.edit_message_text(msg, parse_mode="Markdown", reply_markup=markup)
        except Exception:
            pass

    elif data.startswith("adj:"):
        parts = data.split(":")
        rules = get_rules()
        if parts[1] == "pmax":
            delta = int(parts[2])
            new_v = max(100000, int(rules.get("price_max", 350000)) + delta)
            set_rule("price_max", new_v)
            await query.answer(f"Prezzo max: {new_v:,.0f} €".replace(",", "."))
        elif parts[1] == "mqmin":
            delta = int(parts[2])
            new_v = max(40, int(rules.get("mq_min", 95)) + delta)
            set_rule("mq_min", new_v)
            await query.answer(f"Mq minimi: {new_v} mq")
        elif parts[1] == "mqmax":
            delta = int(parts[2])
            new_v = max(60, int(rules.get("mq_max", 130)) + delta)
            set_rule("mq_max", new_v)
            await query.answer(f"Mq massimi: {new_v} mq")
        elif parts[1] == "toggle":
            if parts[2] == "elev":
                new_v = not rules.get("elevator_required", True)
                set_rule("elevator_required", new_v)
                await query.answer(f"Ascensore: {'Obbligatorio' if new_v else 'Facoltativo'}")
            elif parts[2] == "raised":
                new_v = not rules.get("exclude_raised_floor", False)
                set_rule("exclude_raised_floor", new_v)
                await query.answer(f"Piano rialzato: {'Escluso' if new_v else 'Ammesso'}")

        msg, markup = _build_rules_view()
        try:
            await query.edit_message_text(msg, parse_mode="Markdown", reply_markup=markup)
        except Exception:
            pass

    elif data.startswith("fb:"):
        _, action, raw_id = data.split(":")
        listing_id = int(raw_id)
        user_id = query.from_user.id
        listing = get_listing_by_id(listing_id) or {}
        listing_url = listing.get("url", "")

        if action == "like":
            save_feedback(listing_id, user_id, "like")
            zone_lbl = listing.get("zone_name", "Matera")
            learn_from_feedback(f"Apprezzato immobile '{listing.get('title', '')[:45]}' in zona {zone_lbl}")
            await query.answer("👍 Preferenza positiva salvata!")
            await query.edit_message_reply_markup(
                reply_markup=_updated_listing_keyboard(listing_id, listing_url, "✅ Valutato: Pertinente 👍")
            )

        elif action == "dislike":
            save_feedback(listing_id, user_id, "dislike")
            await query.answer("👎 Segnato non pertinente! Rispondi al messaggio per spiegare il motivo.")
            await query.edit_message_reply_markup(
                reply_markup=_updated_listing_keyboard(listing_id, listing_url, "❌ Valutato: Non pertinente 👎")
            )
            await safe_reply(
                query.message,
                "👎 Ho segnato questo annuncio come *non pertinente*.\n"
                "💬 _Rispondi (Reply) direttamente alla scheda dell'immobile scrivendo perché non va bene "
                "(es. «È una mansarda», «Su due livelli», «Escludi via Cererie», «Troppo piccolo») così aggiorno subito i filtri!_",
                quote=True
            )

        elif action == "star":
            save_feedback(listing_id, user_id, "star")
            await query.answer("⭐ Salvato nei Preferiti!")
            await query.edit_message_reply_markup(
                reply_markup=InlineKeyboardMarkup([
                    [InlineKeyboardButton("⭐ Salvato nei Preferiti!", callback_data="noop")],
                    [
                        InlineKeyboardButton("👍 Pertinente", callback_data=f"fb:like:{listing_id}"),
                        InlineKeyboardButton("👎 Non Pertinente", callback_data=f"fb:dislike:{listing_id}")
                    ],
                    *([[InlineKeyboardButton("🔗 Vedi Annuncio", url=listing_url)]] if listing_url else [])
                ])
            )

        elif action == "ban":
            # Estrae il nome agenzia se è una fonte agenzia, evitando di spegnere interi portali come Subito/Immobiliare
            title_str = listing.get("title") or ""
            m_ag = re.match(r'^\[([^\]]+)\]', title_str)
            src_type = listing.get("source_type")
            src_name = listing.get("source_name") or ""

            if src_type == "agency":
                if listing.get("source_id"):
                    toggle_source(listing["source_id"], False)
                ag_label = m_ag.group(1) if m_ag else src_name
                add_excluded_agency(ag_label)
                await query.answer(f"🚫 Agenzia {ag_label} esclusa!")
                await query.edit_message_reply_markup(
                    reply_markup=_updated_listing_keyboard(listing_id, listing_url, f"🚫 Agenzia esclusa: {ag_label}")
                )
                await safe_reply(query.message, f"🚫 Ho escluso *{ag_label}* dai prossimi controlli.")
            else:
                await query.answer("Fonte aggregatore: rispondi con il nome dell'agenzia da bloccare")
                await safe_reply(
                    query.message,
                    "ℹ️ Questo annuncio proviene da un portale generale (*Subito/Immobiliare*), quindi non ho disattivato l'intero portale.\n"
                    "Per bloccare solo una specifica agenzia o parola, rispondi con: `escludi \"Nome Agenzia\"`.",
                    quote=True
                )

    elif data.startswith("src:toggle:"):
        source_id = int(data.split(":")[2])
        sources = get_sources(active_only=False)
        src = next((s for s in sources if s["id"] == source_id), None)
        if src:
            new_state = not src["active"]
            toggle_source(source_id, new_state)
            await query.answer(f"Fonte {src['name']} {'attivata' if new_state else 'disattivata'}")
            await sources_command(update, context)


async def handle_text_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Gestisce pulsanti della tastiera fissa, link di nuove fonti, Reply agli annunci e istruzioni libere."""
    if not update.message or not update.message.text:
        return

    text = update.message.text.strip()
    chat_id = update.effective_chat.id
    chat_type = update.effective_chat.type
    register_chat_id(chat_id)

    # 1. Pulsanti della tastiera persistente
    if text == "🔍 Avvia Scansione Completa":
        await trigger_scan(chat_id, context.bot)
        return
    if text in ("⭐ Preferiti", "⭐ I Miei Preferiti"):
        await favorites_command(update, context)
        return
    if text == "⚙️ Regole & Filtri":
        await rules_command(update, context)
        return
    if text == "🧠 Istruzioni & Memoria":
        await memory_command(update, context)
        return
    if text in ("📍 Zone & Tier", "📍 Mappa Zone"):
        await zones_command(update, context)
        return
    if text == "📡 Fonti Monitorate":
        await sources_command(update, context)
        return
    if text == "📊 Statistiche":
        await stats_command(update, context)
        return

    # 2. Aggiunta rapida di un nuovo URL (Gruppo Facebook o Sito Agenzia)
    if text.startswith("http://") or text.startswith("https://"):
        url_lower = text.lower()
        if "facebook.com" in url_lower or "fb.com" in url_lower:
            slug = text.rstrip("/").split("/")[-1][:28] or "gruppo"
            src_name = f"Facebook ({slug})"
            add_source(src_name, text, "facebook")
            await safe_reply(
                update.message,
                f"✅ *Gruppo/Pagina Facebook aggiunto al monitoraggio!*\n"
                f"📌 Nome: *{src_name}*\n🔗 `{text}`\n\n"
                f"_Assicurati che l'account di servizio sia iscritto al gruppo e che la sessione sia attiva._"
            )
        else:
            add_source(f"Fonte Custom {text[:30]}", text, "custom")
            await safe_reply(
                update.message,
                f"✅ *Nuova fonte aggiunta al monitoraggio!*\n🔗 `{text}`"
            )
        return

    # 3. Risposta diretta (Reply) a un annuncio inviato dal bot ("Non va bene perché...")
    reply_msg = update.message.reply_to_message
    if reply_msg:
        replied_text = reply_msg.caption or reply_msg.text or ""
        linked_listing = get_listing_by_telegram_msg_id(reply_msg.message_id)
        if linked_listing:
            save_feedback(linked_listing["id"], update.effective_user.id, "dislike", notes=text)
        confirm = learn_from_feedback(text, replied_text=replied_text, listing_row=linked_listing)
        await safe_reply(update.message, confirm, quote=True)
        return

    # 4. Istruzioni in linguaggio naturale in chat privata (o in gruppo se contiene parole chiave di filtro)
    instruction_triggers = (
        "non va bene", "scarta", "escludi", "evita", "niente", "non voglio", "no ",
        "prezzo", "budget", "tetto", "mq", "metri", "superficie", "camere", "bagn",
        "ascensore", "rialzato", "piano terra", "garage", "box", "tier", "sposta",
        "includi", "aggiungi", "accetta", "cerca"
    )
    if chat_type == "private" or any(tr in text.lower() for tr in instruction_triggers):
        confirm = learn_from_feedback(text)
        await safe_reply(update.message, confirm, quote=True)


async def scheduled_scanner_job(context: ContextTypes.DEFAULT_TYPE):
    """Job periodico che esegue lo scraping alle 8:30 e alle 20:30 su tutte le chat registrate."""
    chats = get_registered_chats(default_chat_id=TARGET_CHAT_ID)
    if not chats:
        return

    logger.info(f"[Scheduler] Esecuzione scansione programmata per chat {chats}...")
    try:
        for cid in chats:
            try:
                await context.bot.send_message(
                    chat_id=cid,
                    text="⏰ *Scansione Programmata in corso...* Sto controllando i nuovi annunci su portali, gruppi e agenzie di Matera.",
                    parse_mode="Markdown"
                )
            except Exception as e:
                logger.error(f"[Scheduler Pre-Msg Error chat {cid}] {e}")

        res = await run_scan(bot_instance=context.bot, chat_id=chats)
        if res["approved"] == 0:
            for cid in chats:
                try:
                    await context.bot.send_message(
                        chat_id=cid,
                        text=f"ℹ️ *Nessun nuovo annuncio idoneo* in questo momento ({res['rejected']} esaminati e scartati, {res['duplicates']} già noti).\nProssimo controllo alle 08:30 / 20:30.",
                        parse_mode="Markdown"
                    )
                except Exception as e:
                    logger.error(f"[Scheduler Post-Msg Error chat {cid}] {e}")
    except Exception as e:
        logger.error(f"[Scheduler Error] {e}")


def main():
    init_db()
    start_keep_alive()

    application = Application.builder().token(TELEGRAM_BOT_TOKEN).build()

    # Handlers Comandi (inclusi tutti gli alias del bot chimico + setter numerici)
    application.add_handler(CommandHandler("start", start_command))
    application.add_handler(CommandHandler("help", start_command))
    application.add_handler(CommandHandler("profilo", start_command))
    application.add_handler(CommandHandler("regole", rules_command))
    application.add_handler(CommandHandler("parametri", rules_command))
    application.add_handler(CommandHandler("memoria", memory_command))
    application.add_handler(CommandHandler("istruzioni", memory_command))
    application.add_handler(CommandHandler("regola", add_rule_command))
    application.add_handler(CommandHandler("sblocca", unblock_keyword_command))
    application.add_handler(CommandHandler("zone", zones_command))
    application.add_handler(CommandHandler("sposta_zona", move_zone_command))
    application.add_handler(CommandHandler("fonti", sources_command))
    application.add_handler(CommandHandler("controlla", check_command))
    application.add_handler(CommandHandler("cerca", check_command))
    application.add_handler(CommandHandler("preferiti", favorites_command))
    application.add_handler(CommandHandler("stats", stats_command))

    for setter_cmd in (
        "set_prezzo_min", "set_prezzo_max", "set_prezzo_ristrutturare",
        "set_mq_min", "set_mq_max", "set_camere", "set_bagni"
    ):
        application.add_handler(CommandHandler(setter_cmd, generic_setter_command))

    # Handler ingresso bot in gruppi Telegram
    application.add_handler(ChatMemberHandler(handle_bot_added_to_group, ChatMemberHandler.MY_CHAT_MEMBER))

    # Handler Callback Pulsanti Inline
    application.add_handler(CallbackQueryHandler(callback_handler))

    # Handler Messaggi di Testo (Pulsanti tastiera persistente, Reply agli annunci e istruzioni libere)
    application.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_text_message))

    # Scheduler: 8:30 Mattina e 20:30 Sera (Fuso Orario Italiano)
    job_queue = application.job_queue
    if job_queue:
        time_morning = time(hour=8, minute=30, tzinfo=ROME_TZ)
        time_evening = time(hour=20, minute=30, tzinfo=ROME_TZ)
        job_queue.run_daily(scheduled_scanner_job, time=time_morning, name="morning_scan")
        job_queue.run_daily(scheduled_scanner_job, time=time_evening, name="evening_scan")
        logger.info("[Scheduler] Configurato per le 08:30 e le 20:30 (Europe/Rome).")

    print("[Matera House Bot] Bot riavviato e aggiornato con Feedback Learner. In ascolto...")
    application.run_polling()


if __name__ == "__main__":
    main()
