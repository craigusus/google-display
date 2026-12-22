#!/usr/bin/env python3
"""Google Display: a slideshow of Google Photos shared albums.

    python frame.py                 window on this PC, settings on this PC only
    python frame.py --lan           settings page open to phones on your network
    python frame.py --fullscreen    fill the screen

Keys: right arrow or space = next, F = full screen, Esc or Q = quit.
"""
import argparse
import threading
import time
from pathlib import Path

import album_sync
from media import Playlist
from player import Player
from store import Store
from web import lan_address, make_server

HERE = Path(__file__).resolve().parent
RETRY_SECONDS = 300


class Syncer(threading.Thread):
    def __init__(self, store, root):
        super().__init__(daemon=True)
        self.store, self.root = store, root
        self.wake, self.lock = threading.Event(), threading.Lock()
        self.status, self.busy = {}, False

    def run(self):
        while True:
            self.busy = True
            ok = self.sync_all()
            self.busy = False
            self.wake.wait(self.store.get()["sync_hours"] * 3600 if ok else RETRY_SECONDS)
            self.wake.clear()

    def sync_all(self):
        ok = True
        for album in self.store.get()["albums"]:
            link = album["link"]
            self.status[link] = "Syncing…"
            with self.lock:
                if not any(a["link"] == link for a in self.store.get()["albums"]):
                    continue                 # removed while we were busy
                try:
                    r = album_sync.sync(link, self.root)
                except Exception as e:       # a sync problem must never stop the slideshow
                    print(f"  ! {e}")
                    ok = False
                    self.status[link] = "Couldn't reach this album. Showing the saved copy."
                    continue
            self.store.set_title(link, r["title"])
            text = f"{r['photos']} photos, {r['videos']} videos. Synced {time.strftime('%H:%M')}"
            if r["failed"]:
                ok = False
                text += f". {r['failed']} failed, will retry"
            if not r["complete"]:
                text += ". Large album: only the first part was read"
            self.status[link] = text
            if r["added"] or r["removed"]:
                self.store.touch()
        return ok


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--fullscreen", action="store_true")
    ap.add_argument("--lan", action="store_true",
                    help="let other devices on your network open the settings page")
    ap.add_argument("--port", type=int, default=8080)
    ap.add_argument("--data", type=Path, default=HERE,
                    help="where config.json and frame_media are kept")
    a = ap.parse_args()

    root = a.data / "frame_media"
    store = Store(a.data / "config.json")
    syncer = Syncer(store, root)

    def address():
        return f"http://{(a.lan and lan_address()) or 'localhost'}:{a.port}"

    def status():
        albums = store.get()["albums"]
        if not albums:
            return ["Add your first album", "Open this address in a browser:", address()]
        if not any(x["enabled"] for x in albums):
            return ["All albums are switched off", "Switch one on at:", address()]
        if syncer.busy:
            return ["Getting your photos…", "They'll appear here in a moment."]
        return ["Nothing to show yet", "Check your albums at:", address()]

    player = Player(store, Playlist(store, root), status, a.fullscreen)
    server = make_server(store, syncer, player, root, "0.0.0.0" if a.lan else "127.0.0.1", a.port)
    print(f"Settings page: {address()}")
    syncer.start()
    player.run()
    server.shutdown()


if __name__ == "__main__":
    main()
