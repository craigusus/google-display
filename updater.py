"""Updates the frame from GitHub: checks, tests the new version, installs it, and undoes it
if it won't run. Needs no password, because the service restarts itself when it exits.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

BRANCH = "main"
CHECK_EVERY = 6 * 3600
FRESH_FOR = 600         # opening the settings page checks again if the last look is older
SETTLED_AFTER = 60      # an update counts as working once it has run this long
MAX_STARTS = 3
NEEDS_INSTALL = {"install.sh"}      # changes here need the installer, which needs a password


class UpdateError(Exception):
    pass


class Updater(threading.Thread):
    def __init__(self, app, data, restart=lambda: None):
        super().__init__(daemon=True)
        self.app, self.restart = Path(app), restart
        self.record = Path(data) / "update.json"
        self.lock, self.wake = threading.Lock(), threading.Event()
        self.state, self.error, self.checked_at = "idle", "", None
        self.changes, self.manual, self.target = [], False, None
        self.version = self.git("log", "-1", "--format=%h, %cd", "--date=format:%d %b %Y")
        self.commit = self.git("rev-parse", "HEAD")

    @staticmethod
    def possible(app):
        return shutil.which("git") is not None and (Path(app) / ".git").exists()

    def git(self, *args, timeout=60):
        env = dict(os.environ, GIT_TERMINAL_PROMPT="0", LC_ALL="C.UTF-8",
                   GIT_SSH_COMMAND="ssh -oBatchMode=yes")
        try:
            r = subprocess.run(["git", "-C", str(self.app), *args], capture_output=True,
                               text=True, timeout=timeout, env=env)
        except (OSError, subprocess.TimeoutExpired) as e:
            raise UpdateError(f"git {args[0]}: {type(e).__name__}") from None
        if r.returncode:
            raise UpdateError(f"git {args[0]}: {r.stderr.strip() or r.returncode}")
        return r.stdout.strip()

    # --- what happened last time ---
    def read(self):
        try:
            data = json.loads(self.record.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def write(self, data):
        tmp = self.record.with_name(self.record.name + ".part")
        tmp.write_text(json.dumps(data), encoding="utf-8")
        os.replace(tmp, self.record)

    def guard(self):
        """Call first thing at start-up. Returns True if a bad update was undone, in which
        case the program should exit so that the old version starts."""
        note = self.read()
        if note.get("trying") != self.commit:
            return False
        note["starts"] = note.get("starts", 0) + 1
        if note["starts"] <= MAX_STARTS:
            self.write(note)
            return False
        print(f"update: {note['trying'][:7]} keeps stopping, going back to {note['from'][:7]}")
        self.git("reset", "--hard", note["from"])
        self.write({"bad": note["trying"]})
        return True

    def settled(self):
        note = self.read()
        if note.get("trying") == self.commit:
            self.write({})

    # --- used by the settings page ---
    def public(self):
        return {"state": self.state, "version": self.version, "commit": self.commit,
                "changes": self.changes, "manual": self.manual, "error": self.error,
                "checked": self.checked_at is not None}

    def look(self, stale_only=False):
        if stale_only and self.checked_at and time.monotonic() - self.checked_at < FRESH_FOR:
            return
        self.wake.set()

    def ask_install(self):
        with self.lock:
            if self.state != "idle":
                raise ValueError("The frame is already busy with an update.")
            if not self.target or self.manual:
                raise ValueError("There is no update to install from here.")
            self.state, self.error = "updating", ""
        threading.Thread(target=self.install, daemon=True).start()

    # --- the work ---
    def check(self):
        with self.lock:
            if self.state != "idle":
                return
            self.state = "checking"
        try:
            self.git("fetch", "--quiet", "origin", BRANCH, timeout=180)
            new = self.git("rev-parse", "FETCH_HEAD")
            changes, manual, target, error = [], False, None, ""
            ahead = self.git("rev-list", "--count", f"{new}..HEAD") != "0"
            if new == self.commit:
                pass
            elif ahead:
                behind = self.git("rev-list", "--count", f"HEAD..{new}") != "0"
                if behind:
                    error = ("GitHub's history was rewritten, so this frame can't update "
                             "itself. Download the project again on the Pi.")
            elif new == self.read().get("bad"):
                error = ("The latest version wouldn't run on this frame, so the previous one "
                         "was put back. The next update will be offered as usual.")
            else:
                changes = self.git("log", "--format=%s", "-20", f"HEAD..{new}").splitlines()
                files = set(self.git("diff", "--name-only", "HEAD", new).splitlines())
                manual, target = bool(files & NEEDS_INSTALL), new
            self.changes, self.manual, self.target, self.error = changes, manual, target, error
        except UpdateError as e:
            print(f"update: {e}")
            self.error = "Couldn't check for updates. Is the frame online?"
        finally:
            self.checked_at = time.monotonic()
            self.state = "idle"

    def try_out(self, commit):
        """Load the new version in a scratch folder first; the running one isn't touched."""
        scratch = Path(tempfile.mkdtemp(prefix="google-display-"))
        try:
            copy = scratch / "new"
            self.git("worktree", "add", "--quiet", "--detach", str(copy), commit)
            r = subprocess.run([sys.executable, "-B", "-c", "import frame"], cwd=copy,
                               capture_output=True, text=True, timeout=180)
            if r.returncode:
                print("update: the new version doesn't load:\n" + r.stderr.strip()[-1500:])
                raise UpdateError("The new version has a fault, so it wasn't installed.")
        except subprocess.TimeoutExpired:
            raise UpdateError("The new version took too long to load, so it "
                              "wasn't installed.") from None
        finally:
            shutil.rmtree(scratch, ignore_errors=True)
            try:
                self.git("worktree", "prune")
            except UpdateError:
                pass

    def install(self):
        try:
            if self.git("status", "--porcelain", "--untracked-files=no"):
                raise UpdateError("Files on the frame were edited by hand, so it can't "
                                  "update itself.")
            self.try_out(self.target)
            self.write({"from": self.commit, "trying": self.target, "starts": 0})
            self.git("merge", "--ff-only", "--quiet", self.target)
        except (UpdateError, OSError) as e:
            print(f"update: {e}")
            text = str(e)
            self.error = "The update didn't install. Try again later." \
                if text.startswith("git ") or not isinstance(e, UpdateError) else text
            self.state = "idle"
            return
        print(f"update: {self.commit[:7]} -> {self.target[:7]}, restarting")
        self.state = "restarting"
        time.sleep(1)               # let the settings page hear about it
        self.restart()

    def run(self):
        timer = threading.Timer(SETTLED_AFTER, self.settled)
        timer.daemon = True
        timer.start()
        self.wake.wait(20)              # let the slideshow start first
        while True:
            self.wake.clear()
            try:
                self.check()
            except Exception as e:      # updating must never stop the slideshow
                print(f"update: {e}")
            self.wake.wait(CHECK_EVERY)
