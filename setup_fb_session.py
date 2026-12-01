import asyncio
from scrapers.facebook_scraper import init_facebook_login, COOKIES_PATH, RENDER_B64_PATH

if __name__ == "__main__":
    print("=" * 65)
    print("AUTENTICAZIONE FACEBOOK PER MATERA HOUSE BOT")
    print("=" * 65)
    print("Si aprirà una finestra di Google Chrome / Edge.")
    print("1. Accedi manualmente al tuo account Facebook di servizio.")
    print("2. Se Facebook ti chiede il codice 2FA/SMS, inseriscilo normalmente.")
    print("3. Appena sarai dentro la Home di Facebook, lo script salverà")
    print("   automaticamente la sessione in:")
    print(f"   - {COOKIES_PATH} (per uso locale)")
    print(f"   - {RENDER_B64_PATH} (codice pronto da incollare su Render)")
    print("=" * 65)
    asyncio.run(init_facebook_login())
