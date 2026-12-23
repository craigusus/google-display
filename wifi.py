"""Gets the frame onto WiFi. If it can't connect, it opens its own hotspot with a setup page.

The Pi has one WiFi radio, so the hotspot and your home WiFi can't both be on. Joining a
network therefore means closing the hotspot, trying, and opening it again if that failed.
"""
import json
import secrets
import subprocess
import threading
import time
from pathlib import Path

PORTAL = "10.42.0.1"
HOTSPOT = "google-display-setup"
BOOT_WAIT = 60          # after power-on, time allowed for a known network to appear
OFFLINE_WAIT = 180      # how long WiFi may be missing before the hotspot opens
RETRY_EVERY = 300       # while the hotspot is up, how often to try known networks again
RETRY_WAIT = 40
LETTERS = "abcdefghjkmnpqrstuvwxyz23456789"     # nothing that looks like something else


class WifiError(Exception):
    pass


def split(line):
    r"""Split one line of `nmcli -t` output, where ':' inside a value is written '\:'."""
    parts, i = [""], 0
    while i < len(line):
        if line[i] == "\\" and i + 1 < len(line):
            i += 1
            parts[-1] += line[i]
        elif line[i] == ":":
            parts.append("")
        else:
            parts[-1] += line[i]
        i += 1
    return parts


class NetworkManager:
    """Everything that talks to the operating system, through nmcli."""

    def run(self, *args, wait=20):
        try:
            r = subprocess.run(["nmcli", "--wait", str(wait), *args], capture_output=True,
                               text=True, timeout=wait + 15, env={"LC_ALL": "C.UTF-8",
                                                                  "PATH": "/usr/bin:/bin"})
        except (OSError, subprocess.TimeoutExpired) as e:
            raise WifiError(f"nmcli: {type(e).__name__}") from None
        if r.returncode:
            raise WifiError((r.stderr or r.stdout).strip() or f"nmcli error {r.returncode}")
        return r.stdout

    def rows(self, *args, **kw):
        return [split(x) for x in self.run("-t", *args, **kw).splitlines() if x]

    def device(self):
        for name, kind in self.rows("-f", "DEVICE,TYPE", "device"):
            if kind == "wifi":
                return name
        raise WifiError("no WiFi adapter found")

    def online(self):
        """Name of the connection in use (WiFi or cable), or None. Our hotspot doesn't count."""
        found = None
        for kind, state, name in self.rows("-f", "TYPE,STATE,CONNECTION", "device"):
            if state == "connected" and name != HOTSPOT:
                if kind == "wifi":
                    return self.ssid(name)
                if kind == "ethernet":
                    found = "a network cable"
        return found

    def ssid(self, name):
        try:
            return self.run("-g", "802-11-wireless.ssid", "connection", "show", "id",
                            name).strip().replace("\\:", ":").replace("\\\\", "\\") or name
        except WifiError:
            return name

    def saved(self):
        """{connection name: network name} for remembered WiFi networks."""
        return {name: self.ssid(name) for name, kind in
                self.rows("-f", "NAME,TYPE", "connection", "show")
                if kind == "802-11-wireless" and name != HOTSPOT}

    def scan(self):
        best = {}
        for name, signal, security in self.rows(
                "-f", "SSID,SIGNAL,SECURITY", "device", "wifi", "list", "--rescan", "yes", wait=25):
            if not name or "802.1X" in security or "WEP" in security:
                continue        # hidden, or a kind the setup page can't handle
            strength = int(signal or 0)
            if strength >= best.get(name, {}).get("signal", -1):
                best[name] = {"ssid": name, "signal": strength, "security": security}
        return sorted(best.values(), key=lambda n: -n["signal"])

    def hotspot_profile(self, device, ssid, password):
        # pmf disable: on Raspberry Pi OS "trixie" the Pi's WiFi driver refuses the
        # management-frame key in hotspot mode, and the hotspot never starts without this.
        return ["connection", "add", "save", "no", "type", "wifi", "ifname", device,
                "con-name", HOTSPOT, "autoconnect", "no", "ssid", ssid,
                "802-11-wireless.mode", "ap", "802-11-wireless.band", "bg",
                "802-11-wireless-security.key-mgmt", "wpa-psk",
                "802-11-wireless-security.proto", "rsn",
                "802-11-wireless-security.pairwise", "ccmp",
                "802-11-wireless-security.group", "ccmp",
                "802-11-wireless-security.pmf", "disable",
                "802-11-wireless-security.psk", password,
                "ipv4.method", "shared", "ipv4.addresses", PORTAL + "/24",
                "ipv6.method", "disabled"]

    def hotspot_up(self, ssid, password):
        self.hotspot_down()
        self.run(*self.hotspot_profile(self.device(), ssid, password))
        self.run("connection", "up", "id", HOTSPOT, wait=40)

    def hotspot_down(self):
        try:
            self.run("connection", "delete", "id", HOTSPOT)
        except WifiError:
            pass                # it wasn't there

    def hotspot_running(self):
        return any(name == HOTSPOT and state == "connected" for state, name in
                   self.rows("-f", "STATE,CONNECTION", "device"))

    def client_profile(self, device, name, ssid, password, security, hidden):
        args = ["connection", "add", "type", "wifi", "ifname", device, "con-name", name,
                "ssid", ssid, "connection.autoconnect", "yes",
                "connection.autoconnect-priority", "10"]
        if hidden:
            args += ["802-11-wireless.hidden", "yes"]
        if password:
            only_wpa3 = "WPA3" in security and "WPA2" not in security and "WPA1" not in security
            args += ["802-11-wireless-security.key-mgmt", "sae" if only_wpa3 else "wpa-psk",
                     "802-11-wireless-security.psk", password]
        return args

    def join(self, ssid, password, security="", hidden=False):
        name = "frame-" + secrets.token_hex(3)
        old = [n for n, s in self.saved().items() if s == ssid]
        self.run(*self.client_profile(self.device(), name, ssid, password, security, hidden))
        try:
            self.run("connection", "up", "id", name, wait=60)
        except WifiError as e:
            try:
                self.run("connection", "delete", "id", name)
            except WifiError:
                pass
            text = str(e).lower()
            if "secrets were required" in text or "supplicant" in text:
                raise WifiError("That password didn't work.") from None
            if "could not be found" in text:
                raise WifiError(f"{ssid} is out of range.") from None
            print(f"wifi: {e}")
            raise WifiError(f"Couldn't connect to {ssid}. Check the password "
                            "and move the frame closer to the router.") from None
        for n in old:
            try:
                self.run("connection", "delete", "id", n)
            except WifiError:
                pass


class DemoNetwork:
    """Pretend WiFi, for trying the setup screens on a PC. The password "wrongpass" fails."""

    def __init__(self):
        self.current, self.up = None, False

    def online(self):
        return self.current

    def saved(self):
        return {}

    def scan(self):
        time.sleep(1)
        return [{"ssid": "Demo home WiFi", "signal": 82, "security": "WPA2"},
                {"ssid": "Demo neighbour", "signal": 41, "security": "WPA2"},
                {"ssid": "Demo café (open)", "signal": 30, "security": ""}]

    def hotspot_up(self, ssid, password):
        self.current, self.up = None, True

    def hotspot_down(self):
        self.up = False

    def hotspot_running(self):
        return self.up

    def join(self, ssid, password, security="", hidden=False):
        time.sleep(3)
        if password == "wrongpass":
            raise WifiError("That password didn't work.")
        self.current = ssid


class WifiManager(threading.Thread):
    """state: checking, online, offline, setup (hotspot open) or joining."""

    def __init__(self, network, data, on_online=lambda: None, clock=time.monotonic, tick=2):
        super().__init__(daemon=True)
        self.net, self.on_online, self.clock, self.tick = network, on_online, clock, tick
        self.state, self.network, self.error, self.networks = "checking", None, "", []
        self.wake, self.request, self.setup_wanted = threading.Event(), None, False
        self.active_at = float("-inf")      # when someone last used the setup page
        self.joined_at = None
        self.ssid, self.password = self.identity(Path(data) / "hotspot.json")

    @staticmethod
    def identity(path):
        """Each frame makes up its own hotspot name and password once, and keeps them."""
        try:
            saved = json.loads(path.read_text(encoding="utf-8"))
            return saved["ssid"], saved["password"]
        except (OSError, ValueError, KeyError, TypeError):
            new = {"ssid": "Google Display " + secrets.token_hex(2).upper(),
                   "password": "".join(secrets.choice(LETTERS) for _ in range(10))}
            path.write_text(json.dumps(new), encoding="utf-8")
            return new["ssid"], new["password"]

    @property
    def qr(self):
        return f"WIFI:T:WPA;S:{self.ssid};P:{self.password};;"

    # --- called by the settings pages ---
    def public(self):
        return {"state": self.state, "name": self.network, "error": self.error,
                "networks": self.networks}

    def ask_join(self, ssid, password, hidden=False):
        if self.state != "setup":
            raise ValueError("The frame isn't in setup mode.")
        if not isinstance(ssid, str) or not 1 <= len(ssid.encode()) <= 32 \
                or not ssid.isprintable():
            raise ValueError("Choose your WiFi network.")
        if not isinstance(password, str) or (password and (
                not 8 <= len(password.encode()) <= 63 or not password.isprintable())):
            raise ValueError("WiFi passwords are 8 to 63 characters long.")
        known = next((n for n in self.networks if n["ssid"] == ssid), None)
        security = known["security"] if known else ""
        if security and not password:
            raise ValueError("Enter the WiFi password.")
        self.request = (ssid, password, security, bool(hidden) or known is None)
        self.state, self.error = "joining", ""
        self.wake.set()

    def ask_setup(self):
        if self.state in ("setup", "joining"):
            raise ValueError("WiFi setup is already open.")
        self.setup_wanted = True
        self.wake.set()

    def touched(self):
        self.active_at = self.clock()

    # --- the thread ---
    def pause(self, seconds):
        self.wake.wait(seconds)
        self.wake.clear()

    def wait_online(self, seconds):
        end = self.clock() + seconds
        while True:
            name = self.net.online()
            if name or self.setup_wanted:
                return name
            if self.clock() >= end:
                return None
            self.pause(self.tick)

    def went_online(self, name):
        self.state, self.network, self.error = "online", name, ""
        self.joined_at = self.clock()
        self.on_online()

    def open_setup(self, scan=True):
        """Look for networks first: the radio can't search while it is a hotspot."""
        self.setup_wanted = False
        if scan:
            try:
                self.networks = self.net.scan() or self.networks
            except WifiError as e:
                print(f"wifi: scan failed: {e}")
        self.net.hotspot_up(self.ssid, self.password)
        self.network, self.state = None, "setup"
        self.retry_at = self.clock() + RETRY_EVERY

    def do_join(self):
        ssid, password, security, hidden = self.request
        self.request = None
        self.pause(2)                       # let the phone receive the reply first
        self.net.hotspot_down()
        try:
            self.net.join(ssid, password, security, hidden)
        except WifiError as e:
            self.error = str(e)
            self.open_setup(scan=False)
        else:
            self.went_online(ssid)

    def step(self):
        if self.request:
            return self.do_join()
        if self.setup_wanted:
            return self.open_setup()
        if self.state == "setup":
            now = self.clock()
            busy = now - self.active_at < 180
            if now >= self.retry_at and not busy and self.net.saved():
                self.net.hotspot_down()
                self.state = "checking"
                name = self.wait_online(RETRY_WAIT)
                return self.went_online(name) if name else self.open_setup()
            if not self.net.hotspot_running():
                self.open_setup(scan=False)
            return None
        name = self.net.online()
        if name:
            if self.state != "online":
                self.went_online(name)
            self.network = name
            return None
        if self.state == "online":
            self.state, self.network, self.lost_at = "offline", None, self.clock()
        elif self.clock() - self.lost_at >= OFFLINE_WAIT:
            self.open_setup()
        return None

    def run(self):
        self.lost_at = self.clock()
        started = False
        while True:
            try:
                if not started:
                    self.net.hotspot_down()     # left over from a crash or power cut
                    name = self.wait_online(BOOT_WAIT if self.net.saved() else 6)
                    started = True
                    if name:
                        self.went_online(name)
                    else:
                        self.open_setup()
                self.step()
                self.pause(self.tick)
            except Exception as e:              # WiFi trouble must never stop the slideshow
                print(f"wifi: {e}")
                if self.state != "online":
                    self.state, self.lost_at = "offline", self.clock() - OFFLINE_WAIT
                self.pause(10)
