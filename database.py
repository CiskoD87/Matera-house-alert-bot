import sqlite3
import os
import json
from config import DB_PATH, DEFAULT_RULES, DEFAULT_ZONES, AGGREGATOR_SOURCES, AGENCY_SOURCES, FACEBOOK_SOURCES


def get_connection():
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def sync_sources_and_cleanup(conn=None):
    """
    Garantisce che fonti obsolete/errate (es. 86-iconacasa-matera = Milano Porta Vittoria)
    siano rimosse e che eventuali annunci fuori Matera siano scartati e disattivati.
    """
    own_conn = False
    if conn is None:
        conn = get_connection()
        own_conn = True
    cursor = conn.cursor()

    cursor.execute("DELETE FROM sources WHERE url LIKE '%86-iconacasa%' OR lower(url) LIKE '%milano%'")
    for src in AGGREGATOR_SOURCES + AGENCY_SOURCES + FACEBOOK_SOURCES:
        cursor.execute(
            "INSERT OR IGNORE INTO sources (name, type, url, active) VALUES (?, ?, ?, ?)",
            (src["name"], src["type"], src["url"], 1 if src.get("active", True) else 0)
        )
        cursor.execute(
            "UPDATE sources SET url = ? WHERE name = ? AND (url LIKE '%matera1.tecnocasa%' OR url LIKE '%matera1.tecnorete%')",
            (src["url"], src["name"])
        )

    cursor.execute("""
        UPDATE listings
        SET category = 'SCARTATO',
            is_active = 0,
            rejection_reason = 'Fuori comune (annuncio non di Matera)'
        WHERE lower(url) LIKE '%milano%'
           OR lower(url) LIKE '%porta-vittoria%'
           OR lower(url) LIKE '%lissone%'
           OR lower(url) LIKE '%-bari.html%'
           OR lower(title) LIKE '%milano%'
           OR lower(description) LIKE '%iconacasa milano%'
           OR lower(description) LIKE '%porta vittoria%'
    """)
    conn.commit()
    if own_conn:
        conn.close()


def init_db():
    conn = get_connection()
    cursor = conn.cursor()

    # Tabella Regole (parametri editabili dal bot)
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS rules (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL,
            description TEXT
        )
    """)

    # Tabella Zone e Quartieri (Tier 1, 2, 3 o 0 = escluso)
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS zones (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT UNIQUE NOT NULL,
            tier INTEGER NOT NULL,
            aliases TEXT NOT NULL
        )
    """)

    # Tabella Fonti (Aggregatori, Siti Agenzie, Gruppi FB)
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS sources (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT UNIQUE NOT NULL,
            type TEXT NOT NULL,
            url TEXT NOT NULL,
            active INTEGER NOT NULL DEFAULT 1,
            last_checked TIMESTAMP
        )
    """)

    # Tabella Annunci
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS listings (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            source_id INTEGER,
            external_id TEXT,
            url TEXT UNIQUE NOT NULL,
            title TEXT NOT NULL,
            price REAL,
            mq REAL,
            rooms INTEGER,
            bedrooms INTEGER,
            bathrooms INTEGER,
            floor TEXT,
            floor_number INTEGER,
            has_elevator INTEGER,
            has_terrace INTEGER,
            terrace_mq REAL,
            has_garden INTEGER,
            garden_mq REAL,
            has_balcony INTEGER,
            has_garage INTEGER,
            is_renovated INTEGER,
            is_to_renovate INTEGER,
            is_furnished INTEGER,
            zone_name TEXT,
            tier INTEGER,
            category TEXT,
            score REAL,
            satisfied_count INTEGER DEFAULT 0,
            total_params INTEGER DEFAULT 9,
            rejection_reason TEXT,
            image_url TEXT,
            description TEXT,
            agency_ref TEXT,
            fingerprint TEXT,
            telegram_message_id INTEGER,
            is_active INTEGER NOT NULL DEFAULT 1,
            last_seen_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            removed_at TIMESTAMP,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (source_id) REFERENCES sources (id)
        )
    """)

    # Migrazioni sicure per DB già esistenti
    migrations = [
        "ALTER TABLE listings ADD COLUMN is_active INTEGER NOT NULL DEFAULT 1",
        "ALTER TABLE listings ADD COLUMN satisfied_count INTEGER DEFAULT 0",
        "ALTER TABLE listings ADD COLUMN total_params INTEGER DEFAULT 9",
        "ALTER TABLE listings ADD COLUMN last_seen_at TIMESTAMP",
        "ALTER TABLE listings ADD COLUMN removed_at TIMESTAMP",
    ]
    for sql in migrations:
        try:
            cursor.execute(sql)
        except sqlite3.OperationalError:
            pass

    # Tabella per tracciare i doppioni (Cross-Platform)
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS duplicates (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            primary_listing_id INTEGER NOT NULL,
            duplicate_url TEXT NOT NULL,
            source_name TEXT,
            detected_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            match_type TEXT,
            FOREIGN KEY (primary_listing_id) REFERENCES listings (id)
        )
    """)

    # Tabella Feedback Utente
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS feedback (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            listing_id INTEGER NOT NULL,
            user_id INTEGER,
            rating TEXT NOT NULL,
            notes TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (listing_id) REFERENCES listings (id)
        )
    """)

    conn.commit()

    # Popola regole iniziali se vuoto
    cursor.execute("SELECT COUNT(*) FROM rules")
    if cursor.fetchone()[0] == 0:
        for k, v in DEFAULT_RULES.items():
            cursor.execute("INSERT INTO rules (key, value) VALUES (?, ?)", (k, json.dumps(v)))
        conn.commit()

    # Popola zone se vuoto
    cursor.execute("SELECT COUNT(*) FROM zones")
    if cursor.fetchone()[0] == 0:
        for name, data in DEFAULT_ZONES.items():
            cursor.execute(
                "INSERT INTO zones (name, tier, aliases) VALUES (?, ?, ?)",
                (name, data["tier"], json.dumps(data["aliases"]))
            )
        conn.commit()

    # Allinea fonti e pulisci annunci fuori comune
    sync_sources_and_cleanup(conn)

    # Backfill di satisfied_count per gli annunci idonei già presenti nel DB
    cursor.execute("""
        SELECT id, category, rejection_reason, satisfied_count
        FROM listings
        WHERE category IN ('PRIMA_SCELTA', 'QUASI_PERFETTO', 'VALUTABILE')
          AND (satisfied_count IS NULL OR satisfied_count = 0)
    """)
    for row in cursor.fetchall():
        rej = (row["rejection_reason"] or "").strip()
        miss_n = len([x for x in rej.split(";") if x.strip()]) if rej else 0
        if row["category"] == "PRIMA_SCELTA":
            sat = 9
        else:
            sat = max(1, 9 - miss_n)
        cursor.execute(
            "UPDATE listings SET satisfied_count = ?, total_params = 9, score = ? WHERE id = ?",
            (sat, (sat / 9.0) * 100.0, row["id"])
        )
    conn.commit()
    conn.close()


# Helper Regole
def get_rules():
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("SELECT key, value FROM rules")
    rows = cursor.fetchall()
    conn.close()
    return {row["key"]: json.loads(row["value"]) for row in rows}


def set_rule(key, value):
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("INSERT OR REPLACE INTO rules (key, value) VALUES (?, ?)", (key, json.dumps(value)))
    conn.commit()
    conn.close()


# Helper Zone
def get_zones():
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("SELECT name, tier, aliases FROM zones ORDER BY tier ASC, name ASC")
    rows = cursor.fetchall()
    conn.close()
    return [
        {"name": row["name"], "tier": row["tier"], "aliases": json.loads(row["aliases"])}
        for row in rows
    ]


def update_zone_tier(zone_name, new_tier):
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("UPDATE zones SET tier = ? WHERE name = ?", (new_tier, zone_name))
    updated = cursor.rowcount > 0
    conn.commit()
    conn.close()
    return updated


# Helper Fonti
def get_sources(active_only=True):
    conn = get_connection()
    cursor = conn.cursor()
    if active_only:
        cursor.execute("SELECT * FROM sources WHERE active = 1")
    else:
        cursor.execute("SELECT * FROM sources")
    rows = cursor.fetchall()
    conn.close()
    return [dict(row) for row in rows]


def add_source(name, url, source_type="custom"):
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute(
        "INSERT OR REPLACE INTO sources (name, type, url, active) VALUES (?, ?, ?, 1)",
        (name, source_type, url)
    )
    conn.commit()
    conn.close()


def toggle_source(source_id, active_state):
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("UPDATE sources SET active = ? WHERE id = ?", (1 if active_state else 0, source_id))
    conn.commit()
    conn.close()


# Helper Annunci, Stato Attivo/Rimosso e Deduplicazione
def is_url_seen(url):
    """
    Ritorna True SOLO se l'annuncio è già stato notificato su Telegram.
    Se era stato precedentemente scartato, permette la rivalutazione con i nuovi filtri!
    """
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("SELECT id, telegram_message_id FROM listings WHERE url = ?", (url,))
    row = cursor.fetchone()
    conn.close()
    if not row:
        return False
    return row["telegram_message_id"] is not None


def touch_listing_seen(url):
    """Aggiorna last_seen_at e conferma che l'annuncio è ancora online e attivo."""
    conn = get_connection()
    conn.cursor().execute("""
        UPDATE listings
        SET is_active = 1, last_seen_at = CURRENT_TIMESTAMP, removed_at = NULL
        WHERE url = ?
    """, (url,))
    conn.commit()
    conn.close()


def mark_listing_removed(listing_id):
    """Depenna un annuncio che non è più disponibile sul sito di origine."""
    conn = get_connection()
    conn.cursor().execute("""
        UPDATE listings
        SET is_active = 0, removed_at = CURRENT_TIMESTAMP
        WHERE id = ?
    """, (listing_id,))
    conn.commit()
    conn.close()


def get_active_approved_listings(only_top=False, exclude_disliked=True):
    """
    Restituisce gli annunci idonei attualmente ATTIVI (non depennati),
    ordinati dal maggior numero di parametri rispettati (9/9 -> 8/9 -> 7/9),
    poi per Tier migliore (1 -> 2 -> 3) e prezzo crescente.
    """
    conn = get_connection()
    cursor = conn.cursor()
    cats = "('PRIMA_SCELTA', 'QUASI_PERFETTO')" if only_top else "('PRIMA_SCELTA', 'QUASI_PERFETTO', 'VALUTABILE')"
    dislike_clause = """
        AND l.id NOT IN (
            SELECT listing_id FROM feedback WHERE rating = 'dislike'
        )
    """ if exclude_disliked else ""

    cursor.execute(f"""
        SELECT l.*, s.name AS source_name, s.type AS source_type
        FROM listings l
        LEFT JOIN sources s ON l.source_id = s.id
        WHERE COALESCE(l.is_active, 1) = 1
          AND l.category IN {cats}
          {dislike_clause}
        ORDER BY
          COALESCE(l.satisfied_count, 0) DESC,
          COALESCE(l.score, 0) DESC,
          CASE WHEN l.tier IN (1, 2, 3) THEN l.tier ELSE 9 END ASC,
          CASE WHEN l.price > 0 THEN l.price ELSE 9999999 END ASC,
          l.id DESC
    """)
    rows = cursor.fetchall()
    conn.close()
    return [dict(r) for r in rows]


def find_duplicate(fingerprint=None, agency_ref=None):
    """Verifica se l'annuncio esiste già per impronta o riferimento agenzia."""
    conn = get_connection()
    cursor = conn.cursor()
    match = None

    if agency_ref:
        cursor.execute("SELECT * FROM listings WHERE agency_ref = ? AND agency_ref != '' AND COALESCE(is_active, 1) = 1", (agency_ref,))
        row = cursor.fetchone()
        if row:
            match = (dict(row), 'REF_CODE')

    if not match and fingerprint:
        cursor.execute("SELECT * FROM listings WHERE fingerprint = ? AND fingerprint != '' AND COALESCE(is_active, 1) = 1", (fingerprint,))
        row = cursor.fetchone()
        if row:
            match = (dict(row), 'FINGERPRINT')

    conn.close()
    return match


def save_listing(listing_data):
    listing_data.setdefault("satisfied_count", 0)
    listing_data.setdefault("total_params", 9)
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("SELECT id FROM listings WHERE url = :url", listing_data)
    row = cursor.fetchone()
    if row:
        listing_id = row["id"]
        cursor.execute("""
            UPDATE listings SET
                category = :category, score = :score,
                satisfied_count = :satisfied_count, total_params = :total_params,
                rejection_reason = :rejection_reason,
                zone_name = :zone_name, tier = :tier, price = :price, mq = :mq,
                is_active = 1, last_seen_at = CURRENT_TIMESTAMP, removed_at = NULL
            WHERE id = :id
        """, {**listing_data, "id": listing_id})
    else:
        cursor.execute("""
            INSERT INTO listings (
                source_id, external_id, url, title, price, mq, rooms, bedrooms,
                bathrooms, floor, floor_number, has_elevator, has_terrace, terrace_mq,
                has_garden, garden_mq, has_balcony, has_garage, is_renovated,
                is_to_renovate, is_furnished, zone_name, tier, category, score,
                satisfied_count, total_params,
                rejection_reason, image_url, description, agency_ref, fingerprint,
                is_active, last_seen_at
            ) VALUES (
                :source_id, :external_id, :url, :title, :price, :mq, :rooms, :bedrooms,
                :bathrooms, :floor, :floor_number, :has_elevator, :has_terrace, :terrace_mq,
                :has_garden, :garden_mq, :has_balcony, :has_garage, :is_renovated,
                :is_to_renovate, :is_furnished, :zone_name, :tier, :category, :score,
                :satisfied_count, :total_params,
                :rejection_reason, :image_url, :description, :agency_ref, :fingerprint,
                1, CURRENT_TIMESTAMP
            )
        """, listing_data)
        listing_id = cursor.lastrowid
    conn.commit()
    conn.close()
    return listing_id


def record_duplicate(primary_id, duplicate_url, source_name, match_type):
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("""
        INSERT INTO duplicates (primary_listing_id, duplicate_url, source_name, match_type)
        VALUES (?, ?, ?, ?)
    """, (primary_id, duplicate_url, source_name, match_type))
    conn.commit()
    conn.close()


def save_feedback(listing_id, user_id, rating, notes=None):
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("""
        INSERT INTO feedback (listing_id, user_id, rating, notes)
        VALUES (?, ?, ?, ?)
    """, (listing_id, user_id, rating, notes))
    conn.commit()
    conn.close()


def get_listing_by_id(listing_id):
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("""
        SELECT l.*, s.name AS source_name, s.type AS source_type
        FROM listings l
        LEFT JOIN sources s ON l.source_id = s.id
        WHERE l.id = ?
    """, (listing_id,))
    row = cursor.fetchone()
    conn.close()
    return dict(row) if row else None


def get_listing_by_telegram_msg_id(telegram_message_id):
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("""
        SELECT l.*, s.name AS source_name, s.type AS source_type
        FROM listings l
        LEFT JOIN sources s ON l.source_id = s.id
        WHERE l.telegram_message_id = ?
    """, (telegram_message_id,))
    row = cursor.fetchone()
    conn.close()
    return dict(row) if row else None


def get_registered_chats(default_chat_id=None):
    rules = get_rules()
    chats = list(rules.get("registered_chats", []))
    if default_chat_id:
        cid_str = str(default_chat_id).strip()
        if cid_str and cid_str not in [str(c) for c in chats]:
            chats.append(cid_str)
    return chats


def register_chat_id(chat_id):
    chats = get_registered_chats()
    cid_str = str(chat_id).strip()
    if cid_str and cid_str not in [str(c) for c in chats]:
        chats.append(cid_str)
        set_rule("registered_chats", chats)
        return True
    return False


def get_favorites():
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("""
        SELECT DISTINCT l.* FROM listings l
        JOIN feedback f ON l.id = f.listing_id
        WHERE f.rating = 'star'
          AND COALESCE(l.is_active, 1) = 1
        ORDER BY COALESCE(l.satisfied_count, 0) DESC, f.created_at DESC
    """)
    rows = cursor.fetchall()
    conn.close()
    return [dict(r) for r in rows]


def get_stats():
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("SELECT COUNT(*) FROM listings")
    total = cursor.fetchone()[0]
    cursor.execute("SELECT COUNT(*) FROM listings WHERE category = 'PRIMA_SCELTA' AND COALESCE(is_active, 1) = 1")
    prime = cursor.fetchone()[0]
    cursor.execute("SELECT COUNT(*) FROM listings WHERE category = 'QUASI_PERFETTO' AND COALESCE(is_active, 1) = 1")
    quasi = cursor.fetchone()[0]
    cursor.execute("SELECT COUNT(*) FROM listings WHERE category = 'VALUTABILE' AND COALESCE(is_active, 1) = 1")
    valutabili = cursor.fetchone()[0]
    cursor.execute("SELECT COUNT(*) FROM listings WHERE category = 'SCARTATO'")
    scartati = cursor.fetchone()[0]
    cursor.execute("SELECT COUNT(*) FROM listings WHERE COALESCE(is_active, 1) = 0 AND category != 'SCARTATO'")
    depennati = cursor.fetchone()[0]
    cursor.execute("SELECT COUNT(*) FROM duplicates")
    duplicati = cursor.fetchone()[0]
    cursor.execute("""
        SELECT COUNT(DISTINCT l.id) FROM listings l
        JOIN feedback f ON l.id = f.listing_id
        WHERE f.rating = 'star' AND COALESCE(l.is_active, 1) = 1
    """)
    preferiti = cursor.fetchone()[0]
    conn.close()
    return {
        "total": total,
        "prima_scelta": prime,
        "quasi_perfetto": quasi,
        "valutabile": valutabili,
        "scartati": scartati,
        "depennati": depennati,
        "duplicati": duplicati,
        "preferiti": preferiti
    }
