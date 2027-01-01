"""Local-only HTTP entry point. No request, search or exception logging."""
import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
from threading import Thread

from .demo import examples
from .vault import Vault

PUBLIC = Path(__file__).with_name("web")
FILES = {"/": ("index.html", "text/html"), "/style.css": ("style.css", "text/css"),
         "/app.js": ("app.js", "text/javascript"), "/icons.js": ("icons.js", "text/javascript"),
         "/mark.svg": ("mark.svg", "image/svg+xml")}


class Server(ThreadingHTTPServer):
    request_queue_size = 32

    def __init__(self, port, vault):
        self.vault = vault
        super().__init__(("127.0.0.1", port), Handler)
        self.host = f"127.0.0.1:{self.server_port}"

    def handle_error(self, request, client_address):
        # Browser disconnects and parser failures must never dump request bodies.
        pass


class Handler(BaseHTTPRequestHandler):
    server_version = "SessionVault"
    sys_version = ""

    def setup(self):
        super().setup()
        self.connection.settimeout(8)

    def log_message(self, *args):
        pass

    def send_error(self, code, *args):
        self.respond(code)

    def respond(self, code, data=b"", mime="text/plain"):
        self.send_response(code)
        self.send_header("Content-Type", mime + "; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'self'; object-src 'none'; "
                         "base-uri 'none'; frame-ancestors 'none'; form-action 'none'")
        self.end_headers()
        if data:
            self.wfile.write(data)

    def local(self):
        return (self.headers.get_all("Host") == [self.server.host]
                and self.headers.get("Origin", "http://" + self.server.host) == "http://" + self.server.host)

    def do_GET(self):
        if not self.local():
            return self.respond(403)
        if self.path not in FILES:
            return self.respond(404)
        name, mime = FILES[self.path]
        self.respond(200, (PUBLIC / name).read_bytes(), mime)

    def do_POST(self):
        if (not self.local() or self.headers.get("X-Session-Vault") != "1"
                or self.headers.get("Sec-Fetch-Site", "same-origin") != "same-origin"):
            return self.respond(403)
        if self.headers.get_content_type() != "application/json":
            return self.respond(415)
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= 4096:
                return self.respond(413)
            body = json.loads(self.rfile.read(size))
            if not isinstance(body, dict):
                return self.respond(400)
        except (ValueError, RecursionError):
            return self.respond(400)
        vault = self.server.vault
        if self.path == "/api/query":
            q = body.get("q", "")
            if not isinstance(q, str) or len(q) > 200:
                return self.respond(400)
            data = vault.query(q, body.get("refresh") is True)
        elif self.path == "/api/detail" and isinstance(body.get("id"), str):
            data = vault.detail(body["id"])
            if not data:
                return self.respond(404)
        else:
            return self.respond(404)
        self.respond(200, json.dumps(data, ensure_ascii=False).encode(), "application/json")


def main():
    parser = argparse.ArgumentParser(prog="session-vault")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--demo", action="store_true", help="synthetic records only")
    parser.add_argument("--check", action="store_true", help="scan once, print aggregate counts and exit")
    parser.add_argument("--open", action="store_true", help="open the dashboard in the default browser")
    args = parser.parse_args()
    vault = Vault(demo=examples() if args.demo else None)
    if args.check:
        vault.scan()
        info = vault.query()
        for client, report in info["report"].items():
            rows = [r for r in info["rows"] if r["client"] == client]
            partial = sum("partial" in r["flags"] for r in rows)
            print(f"{client}: folders={report['folders']} sessions={len(rows)} "
                  f"partial={partial} skipped={report['skipped']}")
        return
    try:
        server = Server(args.port, vault)
    except (OSError, OverflowError):
        parser.error("Cannot bind loopback port. Try --port 8766")
    with server:
        print(f"Session Vault  http://{server.host}  (Ctrl+C to stop)", flush=True)
        Thread(target=vault.run, daemon=True).start()
        if args.open:
            import webbrowser
            Thread(target=webbrowser.open, args=(f"http://{server.host}/",), daemon=True).start()
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
