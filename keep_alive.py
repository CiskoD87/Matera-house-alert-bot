import os
import json
import threading
from http.server import HTTPServer, BaseHTTPRequestHandler

BOT_VERSION = "2.4.0"


class HealthCheckHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path.startswith("/health") or self.path.startswith("/version"):
            base_dir = os.path.dirname(os.path.abspath(__file__))
            fb_ready = os.path.exists(os.path.join(base_dir, "data", "fb_session.json")) or bool(os.getenv("FB_SESSION_B64", "").strip())
            body = json.dumps({
                "status": "ok",
                "version": BOT_VERSION,
                "bot": "Matera House Bot",
                "fb_configured": fb_ready
            }).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-type", "application/json; charset=utf-8")
            self.end_headers()
            self.wfile.write(body)
            return

        self.send_response(200)
        self.send_header("Content-type", "text/plain; charset=utf-8")
        self.end_headers()
        self.wfile.write(f"Matera House Bot v{BOT_VERSION} is running 24/7!".encode("utf-8"))

    def do_HEAD(self):
        self.send_response(200)
        self.send_header("Content-type", "text/plain; charset=utf-8")
        self.send_header("X-Bot-Version", BOT_VERSION)
        self.end_headers()

    def log_message(self, format, *args):
        # Disabilita log spam per i ping periodici di UptimeRobot
        return


def run_http_server(port=8080):
    server = HTTPServer(("0.0.0.0", port), HealthCheckHandler)
    print(f"[KeepAlive] Web server v{BOT_VERSION} per UptimeRobot attivo sulla porta {port}")
    server.serve_forever()


def start_keep_alive():
    """Avvia il web server in un thread separato in background."""
    port = int(os.getenv("PORT", 8080))
    t = threading.Thread(target=run_http_server, args=(port,), daemon=True)
    t.start()


if __name__ == "__main__":
    run_http_server()
