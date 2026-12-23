"""Checks updating with throwaway git folders: python -m unittest"""
import subprocess
import tempfile
import unittest
from pathlib import Path

from updater import MAX_STARTS, Updater


def git(folder, *args):
    subprocess.run(["git", "-C", str(folder), "-c", "user.name=t", "-c", "user.email=t@t", *args],
                   check=True, capture_output=True)


class UpdaterTest(unittest.TestCase):
    def setUp(self):
        base = Path(tempfile.mkdtemp())
        self.dev, self.pi, self.data = base / "dev", base / "pi", base / "data"
        self.data.mkdir()
        subprocess.run(["git", "init", "-q", "-b", "main", str(self.dev)], check=True)
        self.publish("First", **{"frame.py": "x = 1\n", "install.sh": "a\n"})
        subprocess.run(["git", "clone", "-q", str(self.dev), str(self.pi)], check=True)

    def publish(self, message, **files):
        for name, text in files.items():
            (self.dev / name).write_text(text)
        git(self.dev, "add", ".")
        git(self.dev, "commit", "-qm", message)

    def updater(self):
        self.restarted = []
        u = Updater(self.pi, self.data, lambda: self.restarted.append(1))
        u.check()
        return u

    def code(self):
        return (self.pi / "frame.py").read_text()

    def install(self, u):
        u.state = "updating"
        u.install()

    def test_up_to_date(self):
        u = self.updater()
        self.assertEqual((u.changes, u.target, u.error), ([], None, ""))
        with self.assertRaises(ValueError):
            u.ask_install()

    def test_good_update(self):
        self.publish("Second", **{"frame.py": "x = 2\n"})
        u = self.updater()
        self.assertEqual((u.changes, u.manual), (["Second"], False))
        self.install(u)
        self.assertEqual((self.code(), self.restarted), ("x = 2\n", [1]))
        new = self.updater()
        self.assertFalse(new.guard())
        new.settled()
        self.assertEqual(new.read(), {})

    def test_version_that_does_not_load_is_refused(self):
        self.publish("Broken", **{"frame.py": "import nothing_like_this\n"})
        u = self.updater()
        self.install(u)
        self.assertEqual((self.code(), self.restarted, u.state), ("x = 1\n", [], "idle"))
        self.assertIn("fault", u.error)

    def test_version_that_keeps_crashing_is_undone(self):
        self.publish("Crashes", **{"frame.py": "x = 'crash'\n"})
        self.install(self.updater())
        for _ in range(MAX_STARTS):
            self.assertFalse(self.updater().guard())
        self.assertTrue(self.updater().guard())
        self.assertEqual(self.code(), "x = 1\n")
        u = self.updater()
        self.assertFalse(u.guard())
        self.assertEqual((u.changes, u.target), ([], None))
        self.assertIn("wouldn't run", u.error)
        self.publish("Mended", **{"frame.py": "x = 3\n"})
        u.check()
        self.assertEqual((len(u.changes), u.error), (2, ""))

    def test_installer_change_needs_the_pi(self):
        self.publish("New setup", **{"install.sh": "b\n"})
        u = self.updater()
        self.assertTrue(u.manual)
        with self.assertRaises(ValueError):
            u.ask_install()

    def test_edited_files_and_rewritten_history(self):
        self.publish("Second", **{"frame.py": "x = 2\n"})
        (self.pi / "frame.py").write_text("mine\n")
        u = self.updater()
        self.install(u)
        self.assertEqual(self.code(), "mine\n")
        self.assertIn("edited by hand", u.error)
        git(self.dev, "commit", "--amend", "-qm", "Rewritten")
        git(self.dev, "checkout", "-q", "--orphan", "new")
        git(self.dev, "commit", "-qm", "Fresh start")
        git(self.dev, "branch", "-M", "new", "main")
        u.check()
        self.assertIn("rewritten", u.error)

    def test_offline(self):
        self.publish("Second", **{"frame.py": "x = 2\n"})
        u = self.updater()
        self.dev.rename(self.dev.with_name("gone"))
        u.check()
        self.assertIn("online", u.error)
        self.assertEqual(u.changes, ["Second"])     # what we knew before still stands


if __name__ == "__main__":
    unittest.main()
