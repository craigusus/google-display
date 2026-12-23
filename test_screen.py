"""Checks the screen times: python -m unittest"""
import copy
import unittest
from datetime import datetime

from screen import DEFAULT, Screen, check_schedule, is_on, next_change


def at(text):                      # 21 Dec 2026 is a Monday
    return datetime.strptime("2026-12-" + text, "%Y-%m-%d %H:%M")


def plan(**days):
    p = copy.deepcopy(DEFAULT)
    p["days"] = [dict(d) for d in p["days"]]
    p["enabled"] = True
    for name, value in days.items():
        n = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"].index(name)
        p["days"][n] = {"use": False, "on": "07:00", "off": "22:00"} if value is None \
            else {"use": True, "on": value[0], "off": value[1]}
    return p


class FakeStore:
    def __init__(self, schedule):
        self.schedule = schedule

    def get(self):
        return {"schedule": self.schedule}


class ScreenTest(unittest.TestCase):
    def test_different_days(self):
        p = plan(tue=("09:30", "17:00"), wed=None)
        for when, want in (("21 06:59", False), ("21 07:00", True), ("21 21:59", True),
                           ("21 22:00", False), ("22 09:00", False), ("22 09:30", True),
                           ("22 17:00", False), ("23 12:00", False), ("24 12:00", True)):
            self.assertEqual(is_on(p, at(when)), want, when)
        self.assertEqual(next_change(p, at("22 18:00")), at("24 07:00"))     # skips Wednesday

    def test_past_midnight_and_all_day(self):
        p = plan(fri=("08:00", "01:00"), sat=None, sun=("00:00", "00:00"))
        for when, want in (("25 23:59", True), ("26 00:59", True), ("26 01:00", False),
                           ("27 00:00", True), ("27 23:59", True), ("28 00:00", False)):
            self.assertEqual(is_on(p, at(when)), want, when)

    def test_no_change_when_always_on(self):
        always = plan(**{d: ("00:00", "00:00") for d in
                         ("mon", "tue", "wed", "thu", "fri", "sat", "sun")})
        self.assertIsNone(next_change(always, at("21 12:00")))
        self.assertIsNone(next_change(dict(always, enabled=False), at("21 12:00")))

    def test_by_hand_lasts_until_next_change(self):
        now = [at("21 23:00")]
        s = Screen(FakeStore(plan()), lambda: now[0], trusted=True)
        self.assertFalse(s.on())
        s.turn(True)
        self.assertTrue(s.on())
        now[0] = at("22 08:00")
        self.assertTrue(s.on())
        now[0] = at("22 22:30")
        self.assertFalse(s.on())             # back on schedule
        now[0] = at("23 12:00")
        s.turn(False)
        self.assertFalse(s.on())
        now[0] = at("23 22:30")
        self.assertFalse(s.on())
        now[0] = at("24 07:30")
        self.assertTrue(s.on())

    def test_stays_on_until_the_time_is_known(self):
        s = Screen(FakeStore(plan()), lambda: at("21 03:00"), trusted=True)
        s.trusted = False
        self.assertTrue(s.on())
        s.trusted = True
        self.assertFalse(s.on())

    def test_bad_schedules_are_refused(self):
        good = plan()
        self.assertEqual(check_schedule(good), good)
        for spoil in (lambda p: p["days"].pop(), lambda p: p["days"][0].update(on="25:00"),
                      lambda p: p["days"][0].update(off=""), lambda p: p.update(enabled=1),
                      lambda p: p["days"][3].pop("use"), lambda p: p.update(days=None)):
            p = plan()
            spoil(p)
            with self.assertRaises(ValueError):
                check_schedule(p)


if __name__ == "__main__":
    unittest.main()
