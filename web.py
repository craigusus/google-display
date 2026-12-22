"""The settings page: open it in any browser on the same network."""
import ipaddress
import json
import shutil
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from album_sync import album_folder
from store import RANGES

PAGE = Path(__file__).with_name("settings.html")


def lan_address():
    """This machine's address on the home network (sends nothing)."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("192.0.2.1", 9))
        return s.getsockname()[0]
    except OSError:
        return None
    finally:
        s.close()


def known_host(header):
    """Refuse other sites' names pointed at this frame (DNS rebinding)."""
    host = (header or "").rsplit(":", 1)[0].strip("[]").lower()
    if host in ("localhost", socket.gethostname().lower()) or host.endswith(".local"):
        return True
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        return False


def make_server(store, syncer, player, root, host, port):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def reply(self, code, body, kind="application/json"):
            data = body if isinstance(body, bytes) else json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Type", kind + "; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Frame-Options", "DENY")
            self.end_headers()
            self.wfile.write(data)

        def state(self):
            data = store.get()
            for album in data["albums"]:
                album["status"] = syncer.status.get(album["link"], "Waiting to sync")
            data["syncing"], data["ranges"] = syncer.busy, RANGES
            return data

        def do_GET(self):
            if not known_host(self.headers.get("Host")):
                return self.reply(403, {"error": "unknown host name"})
            if self.path == "/":
                return self.reply(200, PAGE.read_bytes(), "text/html")
            if self.path == "/api/state":
                return self.reply(200, self.state())
            self.reply(404, {"error": "not found"})

        def do_POST(self):
            # Requiring JSON makes browsers block posts from other websites.
            kind = self.headers.get("Content-Type", "").split(";")[0].strip()
            length = self.headers.get("Content-Length", "")
            if not known_host(self.headers.get("Host")) or kind != "application/json":
                return self.reply(403, {"error": "refused"})
            if not length.isdigit() or int(length) > 20000:
                return self.reply(400, {"error": "bad request"})
            try:
                body = json.loads(self.rfile.read(int(length)) or b"{}")
                if not isinstance(body, dict):
                    raise ValueError("bad request")
                if self.path == "/api/settings":
                    store.update(body)
                elif self.path == "/api/albums/add":
                    store.add_album(str(body.get("link", "")))
                    syncer.wake.set()
                elif self.path == "/api/albums/enable":
                    store.set_enabled(body.get("link"), body.get("enabled"))
                elif self.path == "/api/albums/remove":
                    link = str(body.get("link", ""))
                    store.remove_album(link)
                    with syncer.lock:        # never delete files mid-download
                        shutil.rmtree(album_folder(link, root), ignore_errors=True)
                elif self.path == "/api/sync":
                    syncer.wake.set()
                elif self.path == "/api/next":
                    player.skip = True
                else:
                    return self.reply(404, {"error": "not found"})
                self.reply(200, self.state())
            except ValueError as e:
                self.reply(400, {"error": str(e)})

    server = ThreadingHTTPServer((host, port), Handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server
