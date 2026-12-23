"""Checks the WiFi logic without any WiFi: python -m unittest"""
import tempfile
import unittest

from wifi import RETRY_EVERY, RETRY_WAIT, OFFLINE_WAIT, WifiError, WifiManager, split


class FakeNet:
    def __init__(self, known=(), in_range=()):
        self.known, self.in_range = dict(known), set(in_range)
        self.now, self.up, self.log = None, False, []

    def online(self):
        if not self.up and self.now not in self.in_range:
            self.now = next((n for n in self.known if n in self.in_range), None)
        return None if self.up else self.now

    def saved(self):
        return self.known

    def scan(self):
        assert not self.up, "can't scan while the hotspot is on"
        return [{"ssid": "Home", "signal": 80, "security": "WPA2"}]

    def hotspot_up(self, ssid, password):
        self.up, self.now = True, None

    def hotspot_down(self):
        self.up = False

    def hotspot_running(self):
        return self.up

    def join(self, ssid, password, security="", hidden=False):
        assert not self.up, "hotspot must be closed first"
        if password != "rightpass":
            raise WifiError("That password didn't work.")
        self.known[ssid] = ssid
        self.in_range.add(ssid)
        self.now = ssid


class WifiTest(unittest.TestCase):
    def make(self, net):
        self.t = 0.0
        self.came_online = 0

        def on_online():
            self.came_online += 1
        m = WifiManager(net, tempfile.mkdtemp(), on_online, clock=lambda: self.t)

        def pause(seconds):
            self.t += seconds
            m.wake.clear()
        m.pause, m.lost_at = pause, 0.0
        return m

    def advance(self, m, seconds):
        end = self.t + seconds
        while self.t < end:
            m.step()
            m.pause(m.tick)

    def test_first_setup_wrong_then_right_password(self):
        net = FakeNet()
        m = self.make(net)
        m.open_setup()
        self.assertEqual((m.state, net.up), ("setup", True))
        with self.assertRaises(ValueError):
            m.ask_join("Home", "short")
        with self.assertRaises(ValueError):
            m.ask_join("Home", "")
        m.ask_join("Home", "wrongpass")
        m.step()
        self.assertEqual((m.state, net.up, m.error), ("setup", True, "That password didn't work."))
        m.ask_join("Home", "rightpass")
        m.step()
        self.assertEqual((m.state, m.network, net.up, m.error), ("online", "Home", False, ""))
        self.assertEqual(self.came_online, 1)

    def test_short_dropout_does_not_open_hotspot(self):
        net = FakeNet({"Home": "Home"}, {"Home"})
        m = self.make(net)
        m.step()
        net.in_range.clear()
        self.advance(m, OFFLINE_WAIT - 20)
        self.assertEqual((m.state, net.up, m.network), ("offline", False, None))
        net.in_range.add("Home")
        m.step()
        self.assertEqual(m.state, "online")

    def test_router_returns_after_long_outage(self):
        net = FakeNet({"Home": "Home"}, {"Home"})
        m = self.make(net)
        m.step()
        net.in_range.clear()
        self.advance(m, OFFLINE_WAIT + 20)
        self.assertEqual((m.state, net.up), ("setup", True))
        self.advance(m, RETRY_EVERY + RETRY_WAIT + 20)
        self.assertEqual((m.state, net.up), ("setup", True))      # tried, still nothing
        net.in_range.add("Home")
        self.advance(m, RETRY_EVERY + 20)
        self.assertEqual((m.state, net.up), ("online", False))

    def test_no_retry_while_someone_is_using_setup(self):
        net = FakeNet({"Home": "Home"}, {"Home"})
        m = self.make(net)
        m.step()
        m.ask_setup()
        m.step()
        self.assertTrue(net.up)
        for _ in range(8):
            self.advance(m, 60)
            m.touched()
        self.assertEqual(m.state, "setup")
        self.advance(m, 200)
        self.assertEqual((m.state, m.network), ("online", "Home"))   # gave up, went back

    def test_identity_is_kept(self):
        m = self.make(FakeNet())
        folder = tempfile.mkdtemp()
        a = WifiManager(FakeNet(), folder)
        b = WifiManager(FakeNet(), folder)
        self.assertEqual((a.ssid, a.password), (b.ssid, b.password))
        self.assertNotEqual(a.password, m.password)

    def test_split(self):
        self.assertEqual(split(r"My\:Net\\x:80:WPA2"), ["My:Net\\x", "80", "WPA2"])


if __name__ == "__main__":
    unittest.main()
