"""Settings and album list, saved in config.json and shared between threads."""
import copy
import json
import os
import re
import threading
from pathlib import Path

from screen import DEFAULT as SCHEDULE, check_schedule

TRANSITIONS = ["crossfade", "slide", "wipe", "zoom", "black", "random", "none"]
ORDERS = ["shuffle", "newest", "oldest"]
DEFAULTS = {
    "albums": [],                # {"link", "title", "enabled"}
    "seconds": 10,               # how long each photo stays up
    "transition": "crossfade",
    "transition_seconds": 1.5,
    "order": "shuffle",
    "motion": True,              # slow zoom on photos
    "videos": True,
    "video_max_seconds": 60,
    "sync_hours": 6,
    "schedule": SCHEDULE,        # when the screen is on
}
RANGES = {"seconds": (3, 3600), "transition_seconds": (0.3, 5),
          "video_max_seconds": (5, 600), "sync_hours": (1, 168)}
LINK = re.compile(r"https://(photos\.app\.goo\.gl/[\w-]+|"
                  r"photos\.google\.com/share/[\w-]+\?key=[\w-]+)$")


class Store:
    def __init__(self, path):
        self.path = Path(path)
        self.lock = threading.RLock()
        self.version = 0         # goes up whenever the player needs to look again
        self.data = copy.deepcopy(DEFAULTS)
        if self.path.exists():
            try:
                saved = json.loads(self.path.read_text(encoding="utf-8"))
                albums = [a for a in saved.get("albums", []) if LINK.match(a.get("link", ""))]
                self.data["albums"] = [{"link": a["link"], "title": a.get("title") or "New album",
                                        "enabled": bool(a.get("enabled", True))} for a in albums]
            except (ValueError, AttributeError, TypeError) as e:
                print(f"config.json could not be read ({e}); using defaults")
                saved = {}
            for key, value in saved.items() if isinstance(saved, dict) else []:
                try:
                    self.data[key] = self._check(key, value)
                except ValueError:
                    pass

    @staticmethod
    def _check(key, value):
        if key in RANGES:
            low, high = RANGES[key]
            if isinstance(value, bool) or not isinstance(value, (int, float)) \
                    or not low <= value <= high:
                raise ValueError(f"{key} must be between {low} and {high}")
            return value
        if key in ("motion", "videos") and isinstance(value, bool):
            return value
        if key == "transition" and value in TRANSITIONS:
            return value
        if key == "schedule":
            return check_schedule(value)
        if key == "order" and value in ORDERS:
            return value
        raise ValueError(f"bad value for {key}")

    def _save(self):
        self.version += 1
        tmp = self.path.with_name(self.path.name + ".part")
        tmp.write_text(json.dumps(self.data, indent=2, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, self.path)

    def get(self):
        with self.lock:
            return copy.deepcopy(self.data)

    def touch(self):
        with self.lock:
            self.version += 1

    def update(self, changes):
        checked = {k: self._check(k, v) for k, v in changes.items()}
        with self.lock:
            self.data.update(checked)
            self._save()

    def _find(self, link):
        for album in self.data["albums"]:
            if album["link"] == link:
                return album
        raise ValueError("that album isn't on the list")

    def add_album(self, link):
        link = link.strip()
        if not LINK.match(link):
            raise ValueError("That doesn't look like a Google Photos sharing link. "
                             "It should start with https://photos.app.goo.gl/")
        with self.lock:
            if any(a["link"] == link for a in self.data["albums"]):
                raise ValueError("That album is already on the list.")
            self.data["albums"].append({"link": link, "title": "New album", "enabled": True})
            self._save()

    def set_enabled(self, link, enabled):
        with self.lock:
            self._find(link)["enabled"] = bool(enabled)
            self._save()

    def set_title(self, link, title):
        with self.lock:
            try:
                album = self._find(link)
            except ValueError:
                return               # removed while it was syncing
            if album["title"] != title:
                album["title"] = title
                self._save()

    def remove_album(self, link):
        with self.lock:
            self.data["albums"].remove(self._find(link))
            self._save()
