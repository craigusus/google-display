"""The settings page: open it in any browser on the same network."""
import ipaddress
import json
import shutil
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from album_sync import album_folder
from media import ITEM_ID, item_id, library, thumbnail
from store import RANGES
from wifi import PORTAL

PAGE = Path(__file__).with_name("settings.html")
WIFI_PAGE = Path(__file__).with_name("wifi.html")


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


def make_server(store, syncer, player, root, host, port, wifi=None, updater=None,
                screen=None):
    def in_setup():
        return wifi is not None and wifi.state in ("setup", "joining")

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def reply(self, code, body, kind="application/json", cache="no-store"):
            data = body if isinstance(body, bytes) else json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Type", kind + (
                "" if kind.startswith("image/") else "; charset=utf-8"))
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", cache)
            self.send_header("Cross-Origin-Resource-Policy", "same-origin")
            self.send_header("X-Frame-Options", "DENY")
            self.end_headers()
            self.wfile.write(data)

        def state(self):
            data = store.get()
            for album in data["albums"]:
                album["status"] = syncer.status.get(album["link"], "Waiting to sync")
            data["syncing"], data["ranges"] = syncer.busy, RANGES
            data["wifi"] = wifi and {"name": wifi.network, "state": wifi.state}
            showing = player.showing()
            data["showing"], data["library"] = showing and item_id(showing), store.version
            data["screen"] = screen and screen.public()
            data["update"] = updater and updater.public()
            return data

        def photos(self):
            """One page of what's in the slideshow, newest first."""
            query = parse_qs(urlsplit(self.path).query)
            try:
                count = min(max(int(query.get("count", ["40"])[0]), 1), 2000)
            except ValueError:
                count = 40
            items = sorted(library(store.get(), root), key=lambda i: i[0], reverse=True)
            return {"total": len(items), "items": [
                {"id": item_id(path), "video": video, "taken_ms": taken}
                for taken, path, video in items[:count]]}

        def send_thumbnail(self, name):
            path = Path(root) / name
            if not ITEM_ID.fullmatch(name) or not path.exists():
                return self.reply(404, {"error": "not found"})
            try:
                data = thumbnail(path).read_bytes()
            except Exception as e:
                print(f"no preview for {path.name}: {e}")
                return self.reply(404, {"error": "no preview"})
            return self.reply(200, data, "image/jpeg", "private, max-age=604800")

        def do_GET(self):
            if not known_host(self.headers.get("Host")):
                if in_setup():
                    # Phones test a new network by loading a page of their own. Sending
                    # them here instead is what makes the setup page pop up.
                    self.send_response(302)
                    self.send_header("Location", f"http://{PORTAL}/")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return None
                return self.reply(403, {"error": "unknown host name"})
            if self.path == "/":
                if in_setup():
                    wifi.touched()
                elif updater:
                    updater.look(stale_only=True)
                return self.reply(200, (WIFI_PAGE if in_setup() else PAGE).read_bytes(),
                                  "text/html")
            if self.path.split("?")[0] == "/api/photos":
                return self.reply(200, self.photos())
            if self.path.startswith("/thumb/"):
                return self.send_thumbnail(self.path[len("/thumb/"):])
            if self.path == "/api/wifi" and wifi:
                return self.reply(200, wifi.public())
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
                elif self.path == "/api/wifi/join" and wifi:
                    wifi.touched()
                    wifi.ask_join(body.get("ssid"), body.get("password", ""),
                                  body.get("hidden") is True)
                    return self.reply(200, wifi.public())
                elif self.path == "/api/wifi/setup" and wifi:
                    wifi.ask_setup()
                    if screen:
                        screen.turn(True)        # the setup code has to be visible
                elif self.path == "/api/update/check" and updater:
                    updater.look()
                elif self.path == "/api/update/install" and updater:
                    if in_setup():
                        raise ValueError("Finish setting up the WiFi first.")
                    updater.ask_install()
                elif self.path == "/api/show":
                    wanted = next((i for i in library(store.get(), root)
                                   if item_id(i[1]) == body.get("id")), None)
                    if wanted is None or not wanted[1].exists():
                        raise ValueError("That one isn't on the frame any more.")
                    player.show(wanted[1], wanted[2])
                    if screen:
                        screen.turn(True)
                elif self.path == "/api/next":
                    player.skip = True
                    if screen:
                        screen.turn(True)
                elif self.path == "/api/screen" and screen:
                    screen.turn(body.get("on") is True)
                else:
                    return self.reply(404, {"error": "not found"})
                self.reply(200, self.state())
            except ValueError as e:
                self.reply(400, {"error": str(e)})

    server = ThreadingHTTPServer((host, port), Handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server
