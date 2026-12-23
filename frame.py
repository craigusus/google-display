#!/usr/bin/env python3
"""Google Display: a slideshow of Google Photos shared albums.

    python frame.py                 window on this PC, settings on this PC only
    python frame.py --lan           settings page open to phones on your network
    python frame.py --fullscreen    fill the screen
    python frame.py --wifi-demo     try the WiFi setup screens with pretend networks

Keys: right arrow or space = next, F = full screen, Esc or Q = quit.
"""
import argparse
import os
import subprocess
import threading
import time
from pathlib import Path

import album_sync
from media import Playlist, library, thumbnail
from player import Player
from screen import Screen
from store import Store
from updater import Updater
from web import lan_address, make_server
from wifi import PORTAL, DemoNetwork, NetworkManager, WifiManager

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
            self.make_previews()
            self.wake.wait(self.store.get()["sync_hours"] * 3600 if ok else RETRY_SECONDS)
            self.wake.clear()

    def make_previews(self):
        """Get thumbnails ready ahead of time, gently, so the settings page opens fast."""
        for _, path, _ in library(self.store.get(), self.root):
            if self.wake.is_set():
                return
            if not (path.parent / "thumbs" / (path.name + ".jpg")).exists():
                try:
                    thumbnail(path)
                except Exception as e:       # the page shows a plain tile instead
                    print(f"no preview for {path.name}: {e}")
                time.sleep(0.3)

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


def screen_problem(drm=Path("/sys/class/drm")):
    """Why the Pi's screen can't be used, in words someone can act on."""
    screens = {p.parent.name: p.read_text().strip() for p in sorted(drm.glob("card*-*/status"))}
    found = ", ".join(f"{name} {state}" for name, state in screens.items()) or "none"
    if "connected" not in screens.values():
        return f"No screen detected ({found}). Check the HDMI cable and that the screen is on."
    try:
        desktop = subprocess.run(["systemctl", "is-active", "--quiet", "display-manager"],
                                 timeout=10).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        desktop = False
    if desktop:
        return "The Raspberry Pi desktop is using the screen. Run: sudo bash install.sh"
    return f"Another program may be using the screen ({found})."


def open_player(*args):
    """On the Pi, wait for the screen: it may be off, or still in use while starting up."""
    said = None
    while True:
        try:
            return Player(*args)
        except RuntimeError as e:
            if os.environ.get("SDL_VIDEODRIVER") != "kmsdrm":
                raise
            problem = f"{screen_problem()} [{e}]"
            if problem != said:
                print(problem, flush=True)
                said = problem
            time.sleep(5)


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--fullscreen", action="store_true")
    ap.add_argument("--lan", action="store_true",
                    help="let other devices on your network open the settings page")
    ap.add_argument("--port", type=int, default=8080)
    ap.add_argument("--data", type=Path, default=HERE,
                    help="where config.json and frame_media are kept")
    ap.add_argument("--wifi", action="store_true",
                    help="on the Pi: open a setup hotspot when there is no WiFi")
    ap.add_argument("--wifi-demo", action="store_true")
    a = ap.parse_args()

    # Only on the Pi, where the service starts the program again after it exits.
    updater = None
    if a.wifi and Updater.possible(HERE):
        try:
            updater = Updater(HERE, a.data)
            if updater.guard():
                return
        except Exception as e:
            print(f"update: {e}")

    root = a.data / "frame_media"
    store = Store(a.data / "config.json")
    syncer = Syncer(store, root)
    wifi = None
    if a.wifi or a.wifi_demo:
        wifi = WifiManager(DemoNetwork() if a.wifi_demo else NetworkManager(), a.data,
                           on_online=syncer.wake.set)

    def address(host=None):
        host = host or (a.lan and lan_address()) or "localhost"
        return f"http://{host}" + ("" if a.port == 80 else f":{a.port}")

    def wifi_steps():
        """What to say while WiFi needs attention, or None."""
        if wifi is None or wifi.state in ("online", "offline"):
            return None
        if wifi.state == "checking":
            return ["Connecting to WiFi…"], None
        if wifi.state == "joining":
            return ["Connecting to your WiFi…", "This can take a minute."], None
        portal = address("localhost" if a.wifi_demo else PORTAL)
        return [wifi.error or "Connect this frame to WiFi",
                "1. Scan the code with your phone, or join this WiFi:",
                f"{wifi.ssid}   password: {wifi.password}",
                f"2. If a setup page doesn't open, go to {portal}"], wifi.qr

    def status():
        steps = wifi_steps()
        if steps:
            return steps
        if wifi and wifi.state == "offline":
            return ["Waiting for WiFi\u2026"], None
        albums = store.get()["albums"]
        link = address()
        qr = link if a.lan else None
        if not albums:
            return ["Add your first album", "Open this address in a browser:", link], qr
        if not any(x["enabled"] for x in albums):
            return ["All albums are switched off", "Switch one on at:", link], qr
        if syncer.busy:
            return ["Getting your photos…", "They'll appear here in a moment."], None
        return ["Nothing to show yet", "Check your albums at:", link], qr

    def notice():
        steps = wifi_steps()
        if steps:
            return None if wifi.state == "checking" else steps
        if wifi and wifi.state == "online" and time.monotonic() - wifi.joined_at < 20:
            return [f"Connected to {wifi.network}", f"Settings: {address()}"], None
        return None

    screen = Screen(store)
    player = open_player(store, Playlist(store, root), status, notice, a.fullscreen,
                         (1280, 720), screen)
    server = make_server(store, syncer, player, root, "0.0.0.0" if a.lan else "127.0.0.1",
                         a.port, wifi, updater, screen)
    print(f"Settings page: {address()}")
    if wifi:
        wifi.start()
    syncer.start()
    if updater:
        def restart():
            player.running = False
        updater.restart = restart
        updater.start()
    player.run()
    server.shutdown()


if __name__ == "__main__":
    main()
