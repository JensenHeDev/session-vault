"""Local-only HTTP entry point. No request, search or exception logging."""
import argparse
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import secrets
import sys
from pathlib import Path
from threading import Thread

from .demo import examples
from .vault import Vault
from .local import reveal

PUBLIC = Path(__file__).with_name("web")
FILES = {"/": ("index.html", "text/html"), "/style.css": ("style.css", "text/css"),
         "/app.js": ("app.js", "text/javascript"), "/icons.js": ("icons.js", "text/javascript"),
         "/report.js": ("report.js", "text/javascript"),
         "/mark.svg": ("mark.svg", "image/svg+xml")}


class Server(ThreadingHTTPServer):
    request_queue_size = 32
    # Let in-flight exports finish before process exit.
    daemon_threads = False

    def __init__(self, port, vault, private=False):
        self.vault = vault
        self.access = secrets.token_urlsafe(32) if private else ""
        super().__init__(("127.0.0.1", port), Handler)
        self.host = f"127.0.0.1:{self.server_port}"

    def handle_error(self, request, client_address):
        # Browser disconnects and parser failures must never dump request bodies.
        pass

    def server_close(self):
        self.vault.stop()
        super().server_close()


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
        try:
            size = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            return self.respond(400)
        # An unread POST body can cause a TCP reset on Windows, hiding the 403.
        # Drain only small bounded requests. Authenticate before decoding any JSON.
        raw = self.rfile.read(size) if 0 < size <= 8192 else b""
        if (not self.local() or self.headers.get("X-Session-Vault") != "1"
                or self.headers.get("Sec-Fetch-Site", "same-origin") != "same-origin"):
            return self.respond(403)
        if self.server.access and self.headers.get("X-Vault-Access") != self.server.access:
            return self.respond(403)
        if self.headers.get_content_type() != "application/json":
            return self.respond(415)
        if not 0 < size <= 4096:
            return self.respond(413)
        try:
            body = json.loads(raw)
            if not isinstance(body, dict):
                return self.respond(400)
        except (ValueError, RecursionError):
            return self.respond(400)
        vault = self.server.vault
        key = body.get("id")
        local = body.get("mode") == "local"
        if self.path == "/api/query":
            q = body.get("q", "")
            if not isinstance(q, str) or len(q) > 200:
                return self.respond(400)
            data = vault.query(q, body.get("refresh") is True, local=local)
        elif self.path == "/api/detail" and isinstance(key, str):
            data = vault.detail(key, local=local)
            if not data:
                return self.respond(404)
        else:
            if self.headers.get("Origin") != "http://" + self.server.host:
                return self.respond(403)
            try:
                if self.path == "/api/exports" and not body:
                    reveal(str(vault.state.folder("exports", create=False)))
                    data = {}
                elif not isinstance(key, str):
                    return self.respond(400)
                elif self.path == "/api/review" and isinstance(body.get("ignore"), bool):
                    if not vault.review(key, body.get("incident"), body["ignore"]):
                        return self.respond(409)
                    data = {}
                elif self.path == "/api/folder" and set(body) == {"id"}:
                    vault.open_project(key)
                    data = {}
                elif self.path == "/api/save" and body.get("mode") in ("local", "share"):
                    report = vault.detail(key, local=local)
                    if (not report or body.get("last") != report["row"]["last"]
                            or "stale" in report["row"]["flags"]
                            or body.get("preview") != sha256(report["markdown"].encode()).hexdigest()):
                        return self.respond(409)
                    data = {"name": vault.state.save(report["markdown"], not local)}
                else:
                    return self.respond(404)
            except (OSError, ValueError):
                return self.respond(422)
        self.respond(200, json.dumps(data, ensure_ascii=False).encode(), "application/json")


def main():
    parser = argparse.ArgumentParser(prog="session-vault")
    parser.add_argument("--port", type=int)
    parser.add_argument("--desktop", action="store_true", help="private desktop window")
    parser.add_argument("--demo", action="store_true", help="synthetic records only")
    parser.add_argument("--check", action="store_true", help="scan once, print aggregate counts and exit")
    parser.add_argument("--open", action="store_true", help="open the dashboard in the default browser")
    args = parser.parse_args()
    # Spawn only from the guarded application entry point, never on import.
    workers = max(1, min(6, (os.cpu_count() or 1) - 1))
    vault = Vault(demo=examples() if args.demo else None, workers=workers)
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
        port = args.port if args.port is not None else (0 if args.desktop else 8765)
        server = Server(port, vault, private=args.desktop or args.open)
    except (OSError, OverflowError):
        parser.error("Cannot bind loopback port. Try --port 8766")
    with server:
        scanner = Thread(target=vault.run, daemon=True)
        scanner.start()
        url = f"http://{server.host}/" + ("#" + server.access if server.access else "")
        if args.desktop:
            from .desktop import launch
            worker = Thread(target=server.serve_forever, daemon=True)
            worker.start()
            try:
                launch(url, state=vault.state)
            except Exception:
                message = "Desktop unavailable. Install requirements-desktop.txt and WebView2."
                if sys.stderr is None and sys.platform == "win32":
                    import ctypes
                    ctypes.windll.user32.MessageBoxW(None, message, "Session Vault", 0x10)
                sys.exit(message)
            finally:
                vault.stop()
                server.shutdown()
                worker.join()
                scanner.join(timeout=2)
            return
        print(f"Session Vault  http://{server.host}  (Ctrl+C to stop)", flush=True)
        if args.open:
            import webbrowser
            Thread(target=webbrowser.open, args=(url,), daemon=True).start()
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            vault.stop()
            scanner.join(timeout=2)


if __name__ == "__main__":
    main()
