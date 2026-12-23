"""Decides when the screen should be on, and switches the monitor off and on."""
import ctypes
import os
import re
import subprocess
import threading
import time
from datetime import datetime, timedelta

DAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
DEFAULT = {"enabled": False, "days": [{"use": True, "on": "07:00", "off": "22:00"}] * 7}
CLOCK = re.compile(r"([01]\d|2[0-3]):[0-5]\d")


def check_schedule(value):
    """A clean copy of a schedule, or ValueError."""
    try:
        days = [{"use": d["use"], "on": d["on"], "off": d["off"]} for d in value["days"]]
        good = len(days) == 7 and isinstance(value["enabled"], bool) and all(
            isinstance(d["use"], bool) and CLOCK.fullmatch(d["on"]) and CLOCK.fullmatch(d["off"])
            for d in days)
    except (KeyError, TypeError):
        good = False
    if not good:
        raise ValueError("Check the screen times: each day needs an on and an off time.")
    return {"enabled": value["enabled"], "days": days}


def window(schedule, date):
    """(start, end) of the time the screen is on for the day that begins at `date`."""
    day = schedule["days"][date.weekday()]
    if not day["use"]:
        return None
    start, end = (datetime.combine(date.date(), datetime.strptime(day[k], "%H:%M").time())
                  for k in ("on", "off"))
    return start, end if end > start else end + timedelta(days=1)     # runs past midnight


def is_on(schedule, now):
    if not schedule["enabled"]:
        return True
    return any(w and w[0] <= now < w[1] for w in
               (window(schedule, now - timedelta(days=back)) for back in (0, 1)))


def next_change(schedule, now):
    """When the schedule next switches the screen, or None if it never does."""
    if not schedule["enabled"]:
        return None
    times = {t for d in range(-1, 9) for t in window(schedule, now + timedelta(days=d)) or ()}
    before = is_on(schedule, now)
    return next((t for t in sorted(times) if t > now and is_on(schedule, t) != before), None)


class Screen:
    """on() says whether the picture should be showing at this moment."""

    def __init__(self, store, clock=datetime.now, trusted=None):
        self.store, self.clock = store, clock
        self.manual = None              # (on or off by hand, what the schedule said then)
        # A Pi has no battery clock: until it hears the time from the network it may be
        # hours out, so the schedule waits rather than switching off at the wrong moment.
        self.trusted = (os.environ.get("SDL_VIDEODRIVER") != "kmsdrm"
                        if trusted is None else trusted)
        if not self.trusted:
            threading.Thread(target=self.wait_for_time, daemon=True).start()

    def wait_for_time(self):
        while not self.trusted:
            try:
                r = subprocess.run(["timedatectl", "show", "-p", "NTPSynchronized", "--value"],
                                   capture_output=True, text=True, timeout=20)
                self.trusted = r.stdout.strip() == "yes"
            except (OSError, subprocess.TimeoutExpired):
                pass
            if not self.trusted:
                time.sleep(10)

    def scheduled(self):
        return not self.trusted or is_on(self.store.get()["schedule"], self.clock())

    def on(self):
        planned, manual = self.scheduled(), self.manual
        if manual and manual[1] == planned:
            return manual[0]
        self.manual = None              # the schedule has moved on, so it takes over again
        return planned

    def turn(self, on):
        """Switch by hand. It lasts until the schedule's next change."""
        planned = self.scheduled()
        self.manual = None if on == planned else (on, planned)

    def public(self):
        now, on = self.clock(), self.on()
        schedule = self.store.get()["schedule"]
        change = next_change(schedule, now) if self.trusted else None
        return {"on": on, "clock": f"{DAYS[now.weekday()]} {now:%H:%M}", "trusted": self.trusted,
                "next": change and f"{DAYS[change.weekday()]} {change:%H:%M}",
                "next_on": bool(change and is_on(schedule, change))}


# --- the monitor itself ---------------------------------------------------
class _Resources(ctypes.Structure):
    _fields_ = [(n, t) for name in ("fbs", "crtcs", "connectors", "encoders")
                for n, t in (("count_" + name, ctypes.c_int),
                             (name, ctypes.POINTER(ctypes.c_uint32)))] + [
        (n, ctypes.c_uint32) for n in ("min_width", "max_width", "min_height", "max_height")]


class _Properties(ctypes.Structure):
    _fields_ = [("count", ctypes.c_uint32), ("ids", ctypes.POINTER(ctypes.c_uint32)),
                ("values", ctypes.POINTER(ctypes.c_uint64))]


class _Property(ctypes.Structure):          # only the start of it, which is all we read
    _fields_ = [("prop_id", ctypes.c_uint32), ("flags", ctypes.c_uint32),
                ("name", ctypes.c_char * 32)]


CONNECTOR = 0xC0C0C0C0
ON, OFF = 0, 3


def monitor_power(fd, on, library="libdrm.so.2"):
    """Tell the monitor to wake or sleep. fd: SDL's own connection to the display driver,
    because only the program that is drawing may change this. Returns True if it worked."""
    try:
        drm = ctypes.CDLL(library)
    except OSError:
        return False
    pointer, u32 = ctypes.c_void_p, ctypes.c_uint32
    drm.drmModeGetResources.restype = ctypes.POINTER(_Resources)
    drm.drmModeObjectGetProperties.argtypes = [ctypes.c_int, u32, u32]
    drm.drmModeObjectGetProperties.restype = ctypes.POINTER(_Properties)
    drm.drmModeGetProperty.argtypes = [ctypes.c_int, u32]
    drm.drmModeGetProperty.restype = ctypes.POINTER(_Property)
    drm.drmModeConnectorSetProperty.argtypes = [ctypes.c_int, u32, u32, ctypes.c_uint64]
    for free in (drm.drmModeFreeResources, drm.drmModeFreeObjectProperties,
                 drm.drmModeFreeProperty):
        free.argtypes, free.restype = [pointer], None
    resources = drm.drmModeGetResources(fd)
    if not resources:
        return False
    worked = False
    for n in range(resources.contents.count_connectors):
        connector = resources.contents.connectors[n]
        properties = drm.drmModeObjectGetProperties(fd, connector, CONNECTOR)
        if not properties:
            continue
        for k in range(properties.contents.count):
            prop = drm.drmModeGetProperty(fd, properties.contents.ids[k])
            if not prop:
                continue
            if prop.contents.name == b"DPMS" and drm.drmModeConnectorSetProperty(
                    fd, connector, prop.contents.prop_id, ON if on else OFF) == 0:
                worked = True
            drm.drmModeFreeProperty(prop)
        drm.drmModeFreeObjectProperties(properties)
    drm.drmModeFreeResources(resources)
    return worked
