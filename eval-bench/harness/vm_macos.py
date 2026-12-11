"""Operations for a disposable Aqua session. All Apple events here target System Events."""

from __future__ import annotations

import hashlib
import json
import plistlib
import re
import shutil
import tempfile
import time
from pathlib import Path

from PIL import Image, ImageDraw, ImageOps

from harness.macos import MacOS, osa, q
from harness.paths import inside_tmp
from harness.tasks import QUITTABLE_APPS, SAVE_FOLDER_APPS, SERVICE_NAME

# Shotcut, the open-source video editor (Qt, MLT). Its bundle carries the ffmpeg, ffprobe and melt
# it uses; the setup draws clips and the check measures exports with the same tools.
SHOTCUT_BIN = "/Applications/Shotcut.app/Contents/MacOS"
SHOTCUT_DOMAIN = "com.meltytech.Shotcut"


def shotcut_settings(export_folder):
    """The settings every Shotcut run starts with. The rest of its domain is cleared first, so a
    layout, a window size or an option one run left behind never reaches the next."""
    return [
        # The Export dialog opens in this folder (Shotcut's last export folder).
        ("encode.path", "-string", str(export_folder)),
        # The clone's disk is small: Shotcut asked "The drive you chose only has 13268 MiB of free
        # space. Do you still want to continue?" before every export (probe 6).
        ("encode.freeSpaceCheck", "-bool", "false"),
        # No "Click here to check for a new version of Shotcut" button in the status bar.
        ("noupgrade", "-bool", "true"),
    ]


SHOTCUT_EXE = f"{SHOTCUT_BIN}/Shotcut"
MELT_EXE = f"{SHOTCUT_BIN}/melt"

# Video checks compare every frame of the export with the clip it was made from, as 32x18 grey
# thumbnails (ffmpeg rawvideo). Shotcut's export maps levels differently from the source (a mean
# absolute difference of about 13 grey levels on unchanged frames), so frames are compared after
# normalising each one to zero mean and unit spread.
THUMB_W, THUMB_H = 32, 18
FRAME_BYTES = THUMB_W * THUMB_H
# Both files are resampled to this rate, so frames line up by time whatever rate an export used.
FRAME_RATE = 30
# Worst normalised difference a frame of a right export may have against its source frame.
# Shotcut exports of the test clip: 0.153 to 0.158 per frame (its level mapping); a black
# frame 0.86.
FRAME_MATCH_LIMIT = 0.4


def file_digest(path) -> str | None:
    try:
        return hashlib.sha256(Path(path).read_bytes()).hexdigest()
    except OSError:
        return None


def split_frames(raw: bytes) -> list[bytes]:
    return [raw[i : i + FRAME_BYTES] for i in range(0, len(raw) - FRAME_BYTES + 1, FRAME_BYTES)]


def frame_mean(frame: bytes) -> float:
    return sum(frame) / len(frame)


def normalised(frame: bytes) -> list[float]:
    mean = frame_mean(frame)
    spread = (sum((v - mean) ** 2 for v in frame) / len(frame)) ** 0.5 or 1.0
    return [(v - mean) / spread for v in frame]


def best_offset(export: list[bytes], source: list[bytes], step: int = 5) -> tuple[int | None, float | None]:
    """The source frame where the export starts (the offset whose frames match best, every
    `step`-th export frame compared), and its mean difference. In the test clip a Shotcut export
    of the first 4 s matched best at 0 and one from 3 s at 90; a copy one frame late at 1."""
    if not export or len(export) > len(source):
        return None, None
    ex = [normalised(f) for f in export[::step]]
    src = [normalised(f) for f in source]
    best = None
    for k in range(len(source) - len(export) + 1):
        score = sum(
            sum(abs(a - b) for a, b in zip(e, src[k + i * step], strict=True)) / FRAME_BYTES
            for i, e in enumerate(ex)
        ) / len(ex)
        if best is None or score < best[1]:
            best = (k, score)
    return best[0], round(best[1], 4)


def frame_differences(export: list[bytes], source: list[bytes], offset: int) -> list[float]:
    """Every export frame's normalised difference from the source frame it should be. The offset
    search samples frames; this compares all of them (a run of black frames between the samples
    otherwise went unseen)."""
    src = source[offset : offset + len(export)]
    return [frame_difference(e, f) for e, f in zip(export, src, strict=False)]


def frame_difference(a: bytes, b: bytes) -> float:
    """Normalised difference of two thumbnails: their pictures, whatever their brightness."""
    return sum(abs(x - y) for x, y in zip(normalised(a), normalised(b), strict=True)) / FRAME_BYTES


def fade_out_length(export: list[bytes], source: list[bytes], duration: float) -> dict:
    """How the export darkens against the source frame by frame (aligned at the start): the fade
    is the run of frames at the end below 97% of the source's brightness. Measured on Shotcut
    exports of the test clip: a 2 s Fade Out Video gave 1.97 s, a 2.5 s one 2.43 s."""
    n = min(len(export), len(source))
    ratios = [frame_mean(export[i]) / max(1.0, frame_mean(source[i])) for i in range(n)]
    # Frames past the clip's end (a longer export) are measured against its last frame.
    tail = [frame_mean(f) / max(1.0, frame_mean(source[-1])) for f in export[n:]] if source else []
    onset = n
    while onset > 0 and ratios[onset - 1] < 0.97:
        onset -= 1
    fade = ratios[onset:]
    # Shotcut's fade dims almost linearly: frame k of m sat within 0.09 of 1 - (k + 1) / m. A cut
    # to black, or a step down to half, is far from that line.
    off_line = max((abs(r - (1 - (k + 1) / len(fade))) for k, r in enumerate(fade)), default=None)
    # Each frame still shows the source's picture, its brightness aside, while bright enough to
    # tell (a frame near black has no picture left to compare).
    shown = [frame_difference(export[i], source[i]) for i in range(n) if ratios[i] > 0.15]
    last = (tail or ratios)[-1] if (tail or ratios) else None
    return {
        "seconds": round((n - onset) * duration / max(1, n), 3),
        "last_ratio": None if last is None else round(last, 3),
        "brightest_after_end": round(max(tail), 3) if tail else None,
        "lowest_before_fade": round(min(ratios[:onset]), 3) if onset else None,
        "midpoint_ratio": round(fade[len(fade) // 2], 3) if fade else None,
        "largest_rise": round(max((b - a for a, b in zip(fade, fade[1:], strict=False)), default=0.0), 3),
        "off_line": None if off_line is None else round(off_line, 3),
        "worst_frame": round(max(shown), 3) if shown else None,
    }


def fade_out_ok(measured: dict, seconds: float, tolerance: float = 0.2) -> bool:
    """The fade lasts the asked time, darkens steadily (close to a straight line) to near black,
    and every frame still shows the clip's picture; the frames before it are unchanged."""
    return (
        abs(measured["seconds"] - seconds) <= tolerance
        and measured["last_ratio"] is not None
        and measured["last_ratio"] <= 0.1
        and (measured["brightest_after_end"] is None or measured["brightest_after_end"] <= 0.1)
        and measured["lowest_before_fade"] is not None
        and measured["lowest_before_fade"] >= 0.95
        and measured["midpoint_ratio"] is not None
        and 0.25 <= measured["midpoint_ratio"] <= 0.75
        and measured["largest_rise"] <= 0.05
        and measured["off_line"] is not None
        and measured["off_line"] <= 0.2
        and measured["worst_frame"] is not None
        and measured["worst_frame"] <= FRAME_MATCH_LIMIT
    )


# A crash leaves macOS's "Shotcut quit unexpectedly" window up (Shotcut 26.11.15 crashed on the
# second export of one session, probe 6). OK closes it; it never presses Reopen or Report.
CLOSE_SHOTCUT_CRASH_REPORT = """tell application "System Events"
    if not (exists process "Problem Reporter") then return 0
    tell process "Problem Reporter"
        set n to 0
        repeat with w in (every window whose name contains "Shotcut")
            try
                click button "OK" of w
                set n to n + 1
            end try
        end repeat
        return n
    end tell
end tell"""

# Apps the clone dedicates to benchmark documents: undo closes every window, discarding unsaved ones.
# VS Code is one too (its own profile). Closing its window by the close button kept the window's
# editors, and fixes-haiku-34's next setup reopened the folder with target_module.py already open:
# Cmd+W closes the editors first.
SCRATCH_APPS = ("Preview", "TextEdit", "Code")

# Floating panels an agent can open from a scratch app's toolbar (Preview's Adjust Color and
# Inspector). Cmd+W does not close a panel, and the app shows it again over the next run: in
# sheetfix-2 an Adjust Color panel left by an arm A run covered arm C's Adjust Size sheet, and the
# click on its Width field landed on the panel. Close each by its own close button.
# Panels an agent can leave open. Preview's Adjust Color is a *system* floating window: it survives
# its document's Cmd+W while Preview keeps running, and comes back over the next run's document
# (fix38-check-1: an arm A run opened it, and arm C's learning run found it covering the Adjust Size
# sheet, where every click on the unit pop-up landed on the panel; checked in a VM clone).
CLOSE_PANELS = """repeat with w in windows
    try
        if subrole of w is in {"AXFloatingWindow", "AXSystemFloatingWindow"} then
            click (first button of w whose subrole is "AXCloseButton")
        end if
    end try
end repeat"""


def rotation_fixture():
    image = Image.new("RGB", (80, 48), "white")
    ImageDraw.Draw(image).rectangle((0, 0, 19, 15), fill="red")
    return image


def photo_fixture(width, height):
    """A photo-like test image: a sky gradient, a sun and hills, so a resize is easy to see."""
    image = Image.new("RGB", (width, height))
    draw = ImageDraw.Draw(image)
    for y in range(height):
        t = y / max(1, height - 1)
        draw.line([(0, y), (width, y)], fill=(int(70 + 110 * t), int(140 + 70 * t), int(230 - 40 * t)))
    r = height // 8
    sx, sy = width * 3 // 4, height // 4
    draw.ellipse((sx - r, sy - r, sx + r, sy + r), fill=(255, 214, 90))
    hills = [(0, height), (0, height * 2 // 3), (width // 3, height // 2)]
    hills += [(width * 2 // 3, height * 3 // 4), (width, height // 2), (width, height)]
    draw.polygon(hills, fill=(52, 120, 72))
    return image


# Shortcut strings in NSUserKeyEquivalents: @ Command, ^ Control, ~ Option, $ Shift, then the key.
def parse_key_equivalents(text):
    """{menu title: shortcut} from `defaults read DOMAIN NSUserKeyEquivalents` output."""
    pairs = re.findall(r'^\s*"?(.+?)"?\s*=\s*"(.*?)";\s*$', text or "", re.M)
    return {title.replace('\\"', '"'): value for title, value in pairs}


def set_dotted(data, key, value):
    *parents, leaf = key.split(".")
    for part in parents:
        data = data.setdefault(part, {})
    data[leaf] = value


def read_dotted(path, key):
    """A dotted key from a Chrome Preferences file, or None when the file or the key is missing."""
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    for part in key.split("."):
        if not isinstance(data, dict) or part not in data:
            return None
        data = data[part]
    return data


def same_shortcut(a, b):
    """Shortcut strings match when they hold the same modifiers and the same key, in any case or order."""

    def parts(v):
        mods = frozenset(c for c in v if c in "@^~$")
        return mods, "".join(c for c in v if c not in "@^~$").lower()

    return a is not None and b is not None and parts(a) == parts(b)


# Notification banners stack over the top right of the screen (software update, "What's new",
# a browser asking to send notifications). Handiwork refuses to click a target hidden under one,
# so a run must not start with banners up. Only Close and Clear All are pressed: a banner's other
# buttons (Allow, Don't Allow) answer its question.
DISMISS_NOTIFICATIONS = """
on closeAll(e)
	tell application "System Events"
		set sr to ""
		try
			set sr to subrole of e
		end try
		if sr is "AXNotificationCenterAlert" or sr is "AXNotificationCenterAlertStack" then
			repeat with a in actions of e
				if description of a is in {"Close", "Clear All"} then
					perform a
					return 1
				end if
			end repeat
			return 0
		end if
		set n to 0
		try
			repeat with c in UI elements of e
				set n to n + (my closeAll(c))
			end repeat
		end try
		return n
	end tell
end closeAll
set total to 0
repeat 20 times
	tell application "System Events" to tell process "NotificationCenter"
		if not (exists window "Notification Center") then exit repeat
		set w to window "Notification Center"
	end tell
	set closed to closeAll(w)
	if closed is 0 then exit repeat
	set total to total + closed
	delay 0.3
end repeat
return total
"""


VSCODE = "/Applications/Visual Studio Code.app/Contents/MacOS/Code"


def accessible_editor(profile: Path) -> None:
    """Turn on VS Code's screen-reader mode in the benchmark profile.

    On "auto", VS Code exposes its editor to accessibility only after it detects an assistive
    client, and that detection races the launch. In 6 of about 210 VS Code runs from
    `full-haiku-24` to `fixes-haiku-33`, the tree held only the placeholder "The editor is not
    accessible at this time", so a learning run compiled its clicks without selectors.
    """
    path = profile / "User" / "settings.json"
    try:
        settings = json.loads(path.read_text())
    except (OSError, ValueError):
        settings = {}
    if settings.get("editor.accessibilitySupport") != "on":
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(settings | {"editor.accessibilitySupport": "on"}, indent=2))


def user_service(services_dir, name):
    """The bundle of the Quick Action saved as `name` (Automator saves them in ~/Library/Services)."""
    if not SERVICE_NAME.fullmatch(name):
        raise PermissionError(f"not a plain Quick Action name: {name!r}")
    return Path(services_dir) / f"{name}.workflow"


def read_workflow(bundle):
    """The actions and input settings of a saved Automator workflow, or None when it is not there."""
    path = Path(bundle) / "Contents" / "document.wflow"
    try:
        with path.open("rb") as fh:
            doc = plistlib.load(fh)
    except (OSError, plistlib.InvalidFileException, ValueError):
        return None
    meta = doc.get("workflowMetaData") or {}
    return {
        "actions": [
            {
                "bundle_id": (a.get("action") or {}).get("BundleIdentifier"),
                "name": (a.get("action") or {}).get("ActionName"),
                # Plain values only: the check's details are written to the session's JSON.
                "parameters": {
                    k: v
                    for k, v in ((a.get("action") or {}).get("ActionParameters") or {}).items()
                    if isinstance(v, (str, int, float, bool))
                },
            }
            for a in doc.get("actions") or []
        ],
        # A Quick Action stores its input as both of these; older documents only the first.
        "input_type": meta.get("serviceInputTypeIdentifier") or meta.get("inputTypeIdentifier"),
        "application": meta.get("serviceApplicationBundleID") or meta.get("applicationBundleID"),
    }


def workflow_matches(found, check):
    """True when one action has the check's bundle id and parameters, and the input matches."""
    if not found:
        return False
    want = check["parameters"]
    has_action = any(
        a["bundle_id"] == check["action"] and all(a["parameters"].get(k) == v for k, v in want.items())
        for a in found["actions"]
    )
    return (
        has_action
        and check.get("input_type", found["input_type"]) == found["input_type"]
        and check.get("application", found["application"]) == found["application"]
    )


class GuestMacOS(MacOS):
    # Seconds a system-preference check waits for the expected value (see check()).
    pref_settle_s = 3.0
    # Where Automator saves Quick Actions (a test points this at a temporary folder).
    services_dir = Path.home() / "Library" / "Services"
    # Shotcut's data folder; its autosave subfolder is cleared before each launch.
    shotcut_support = Path.home() / "Library" / "Application Support" / "Meltytech" / "Shotcut"
    # Seconds a video check gives Shotcut to start the export it was just asked for, and at most
    # to finish it (a 10 s clip took about 3 s).
    export_start_s = 3.0
    export_finish_s = 90.0
    # Seconds to wait for Shotcut's window after each launch (a second launch if the first shows none).
    shotcut_window_waits = (30.0, 60.0)

    def open_vscode(self, path):
        # `open -a` waits on macOS's prompt for a downloaded app opened the first time; the
        # app's own binary starts without it (as Chrome does here). Its own profile skips VS Code's
        # welcome page and workspace-trust question.
        profile = Path(tempfile.gettempdir()) / "handiwork-vscode-profile"
        accessible_editor(profile)
        flags = ["--disable-workspace-trust", "--skip-welcome", "--skip-release-notes"]
        self.spawn([VSCODE, *flags, f"--user-data-dir={profile}", str(path)])
        for _ in range(60):
            try:
                if int(self._ui("Code", "get count of windows") or 0) > 0:
                    return
            except (RuntimeError, ValueError):
                pass
            time.sleep(0.5)
        raise RuntimeError("Visual Studio Code opened no window within 30 seconds")

    def front_window_size(self, process):
        # Right after the clone boots, an app's first document window can take several seconds
        # (Preview took longer than a task's 1.5 s wait when it was the session's first task).
        deadline = time.monotonic() + 8
        while True:
            try:
                out = self._ui(process, "get size of front window")
                w, h = (int(float(v)) for v in out.split(","))
                return w, h
            except RuntimeError as exc:
                if "Invalid index" not in str(exc) or time.monotonic() > deadline:
                    raise
                time.sleep(0.5)

    def resize_front_window(self, process, w, h):
        self._ui(process, f"set size of front window to {{{w}, {h}}}")

    def _exe_pids(self, exe: str) -> list[int]:
        """Processes running exactly this executable (full path), never a name or command-line
        match: `pkill -f .../melt` would also have hit `tail -f .../melt.log`."""
        out = self.run(["ps", "-axo", "pid=,comm="])
        pids = []
        for line in out.splitlines():
            pid, _, comm = line.strip().partition(" ")
            if pid.isdigit() and comm.strip() == exe:
                pids.append(int(pid))
        return pids

    def _shotcut_window_pid(self):
        """The Shotcut process that owns its windows, or None. Shotcut runs as a launcher process
        and a child that runs the app, both named Shotcut, and System Events' `process "Shotcut"`
        is the launcher: it has no window, so `set frontmost` and window sizes missed the app."""
        for pid in self._exe_pids(SHOTCUT_EXE):
            try:
                count = self.run(
                    osa(
                        'tell application "System Events" to count windows of '
                        f"(first process whose unix id is {pid})"
                    )
                )
            except RuntimeError:
                continue  # it quit in between
            if count.strip().isdigit() and int(count) > 0:
                return pid
        return None

    def visible_frame(self):
        """The main screen minus the menu bar and the Dock: (x, y, w, h), top-left points."""
        script = (
            'ObjC.import("AppKit"); var s = $.NSScreen.mainScreen, f = s.frame, v = s.visibleFrame;'
            "[v.origin.x, f.size.height - v.origin.y - v.size.height, v.size.width, v.size.height].join(',')"
        )
        out = self.run(["osascript", "-l", "JavaScript", "-e", script])
        x, y, w, h = (round(float(v)) for v in out.strip().split(","))
        return x, y, w, h

    def dismiss_notifications(self):
        """Close every notification banner; returns how many were closed."""
        try:
            return int(self.run(osa(DISMISS_NOTIFICATIONS)) or 0)
        except (RuntimeError, ValueError):
            return 0  # no Notification Center window, or a banner vanished mid-walk

    def activate(self, app):
        # Setup already opened the app. Reopening a document app can bring up its file chooser.
        process = "Code" if app == "Visual Studio Code" else app
        self._ui(process, "set frontmost to true")

    def open_url(self, url, browser=None, new_window=False):
        app = browser or self.browser
        if app == "Google Chrome":
            super().open_url(url, browser, new_window)
        else:
            self.run(["open", "-a", app, url])

    def _ui(self, process, body):
        if process == "Shotcut":
            pid = self._shotcut_window_pid()
            if pid is None:
                raise RuntimeError("Shotcut has no window")
            target = f"(first process whose unix id is {pid})"
        else:
            target = f"process {q(process)}"
        return self.run(osa(f'tell application "System Events" to tell {target}\n{body}\nend tell'))

    def set_browser_bounds(self, x, y, w, h, browser=None):
        self._ui(
            browser or self.browser,
            f"set position of front window to {{{x}, {y}}}\nset size of front window to {{{w}, {h}}}",
        )

    def close_browser_tabs(self, url_contains, browser=None):
        app = browser or self.browser
        if not self.app_running(app):
            return
        self.run(["pkill", "-TERM", "-x", app])
        for _ in range(50):
            if not self.app_running(app):
                return
            time.sleep(0.1)
        raise RuntimeError(f"{app} did not quit")

    def _preference(self, domain, key):
        try:
            return self.run(["defaults", "read", domain, key])
        except RuntimeError as exc:
            if "does not exist" in str(exc):
                return None
            raise

    def _chrome_prefs_path(self):
        if not self.profile_dir:
            raise RuntimeError("Chrome settings tasks need the session's own browser profile")
        return Path(self.profile_dir) / "Default" / "Preferences"

    def _typed_preference(self, domain, key):
        """(type, value) as `defaults` reports them, or None when the key is not set."""
        value = self._preference(domain, key)
        if value is None:
            return None
        kind = self.run(["defaults", "read-type", domain, key]).strip().removeprefix("Type is ")
        return kind, value

    def _write_typed_preference(self, domain, key, typed):
        if typed is None:
            if self._preference(domain, key) is not None:
                self.run(["defaults", "delete", domain, key])
            return
        kind, value = typed
        flags = {"integer": "-int", "boolean": "-bool", "string": "-string", "float": "-float"}
        if kind in flags:
            self.run(["defaults", "write", domain, key, flags[kind], value.strip()])
        else:
            # Dictionaries and arrays: `defaults read` prints a property list `defaults write` accepts.
            self.run(["defaults", "write", domain, key, value])

    def _restore_pref(self, ctx, domain, pref, *, key=None, kind="-bool"):
        key = key or pref
        if key not in ctx:
            return  # setup failed before capturing the original
        if ctx[key] is None:
            if self._preference(domain, pref) is not None:
                self.run(["defaults", "delete", domain, pref])
        else:
            self.run(["defaults", "write", domain, pref, kind, ctx[key]])

    def _close_workspace(self, process: str) -> None:
        # The clone dedicates these apps to benchmark documents. Dismiss a failed Save
        # dialog and discard any unsaved scratch document before removing its directory.
        if not self.app_running(process):
            return
        try:
            self._close_windows(process)
        except RuntimeError:
            # System Settings quits with its last window, and the script then cannot find the
            # process (full-haiku-49: 60 such "failed" undos). Only a process still open failed.
            if self.app_running(process):
                raise

    def _close_windows(self, process: str) -> None:
        self._ui(
            process,
            CLOSE_PANELS
            + '''
set frontmost to true
repeat 8 times
    if (count of windows) = 0 then return
    key code 53
    delay 0.1
    keystroke "w" using command down
    delay 0.25
    if (count of windows) > 0 then
        if exists sheet 1 of front window then
            key code 51 using command down
            delay 0.2
        end if
    end if
end repeat
if (count of windows) > 0 then error "Scratch windows still open"''',
        )

    def _launch_once(self, app: str) -> None:
        primed = self.__dict__.setdefault("primed_apps", set())
        if app in primed:
            return
        primed.add(app)
        if self.app_running(app):
            return
        self.run(["open", "-g", "-a", app])
        for _ in range(40):
            if self.app_running(app):
                time.sleep(1.0)  # let it finish launching before it is asked to quit
                return
            time.sleep(0.25)

    def _quit_app(self, process: str) -> None:
        if not self.app_running(process):
            return
        self._close_workspace(process)
        self._ui(process, 'set frontmost to true\nkeystroke "q" using command down')
        for _ in range(20):
            if not self.app_running(process):
                return
            time.sleep(0.25)
        self.run(["pkill", "-x", process])

    def _quit_discarding(self, process: str) -> None:
        # Closing Automator's windows one by one does not work: with its last window closed it
        # opens the template chooser again, so _close_workspace never reached zero windows (auto-3).
        # Escape closes the chooser, Cmd+Q quits, and Cmd+Delete answers "Don't Save" for an
        # unsaved document. Force-quit only if it is still running after three tries.
        for _ in range(3):
            if not self.app_running(process):
                return
            try:
                self._ui(
                    process,
                    """set frontmost to true
key code 53
delay 0.2
keystroke "q" using command down
delay 0.6
repeat with w in windows
    if exists sheet 1 of w then
        key code 51 using command down
        delay 0.3
    end if
end repeat""",
                )
            except RuntimeError:
                pass  # the app quit while the script was still walking its windows
            for _ in range(12):
                if not self.app_running(process):
                    return
                time.sleep(0.25)
        self.run(["pkill", "-x", process])

    def _quit_shotcut(self) -> None:
        """Force-quit Shotcut and any export job it started: only processes running Shotcut's own
        executables. Nothing in a run is worth keeping, its own Quit can stop on a "save
        changes?" question, and asking it to quit through Apple events waited past a minute
        (probe 2). Raises if one survives, before anything changes its settings under it."""
        for _ in range(40):
            pids = self._exe_pids(SHOTCUT_EXE) + self._exe_pids(MELT_EXE)
            if not pids:
                break
            try:
                self.run(["kill", "-9", *map(str, pids)])
            except RuntimeError:
                pass  # one exited in between; look again
            time.sleep(0.25)
        else:
            raise RuntimeError("Shotcut or its export job did not quit")
        try:
            self.run(osa(CLOSE_SHOTCUT_CRASH_REPORT))
        except RuntimeError:
            pass

    def force_quit(self, app: str) -> None:
        """The runner's last resort when an undo failed. Shotcut by its own executables only (and
        a failure to quit it is raised); other apps by name, as before."""
        if app == "Shotcut":
            self._quit_shotcut()
        else:
            super().force_quit(app)

    def _clear_domain(self, domain: str) -> None:
        try:
            self.run(["defaults", "delete", domain])
        except RuntimeError as exc:
            if "not found" not in str(exc):
                raise

    def _reset_shotcut_settings(self, ctx, export_folder) -> None:
        # Keep the clone's own settings, as they were before the first change, for undo.
        if "shotcut_settings" not in ctx:
            ctx["shotcut_settings"] = self.run(["defaults", "export", SHOTCUT_DOMAIN, "-"])
        self._clear_domain(SHOTCUT_DOMAIN)
        for key, kind, value in shotcut_settings(export_folder):
            self.run(["defaults", "write", SHOTCUT_DOMAIN, key, kind, value])
        # Auto-saved projects make the next launch ask "Auto-saved files exist. Do you want to
        # recover them now?". The clone's own are set aside for undo; a run's own are discarded.
        # The state is recorded only once that is done, so an undo after an earlier failure
        # leaves the folder alone.
        autosave, kept = self.shotcut_support / "autosave", self.shotcut_support / "autosave.handiwork-kept"
        if "shotcut_autosave" in ctx or kept.exists():
            # A setup ran before (this run's, or one whose undo never came): what is there now
            # was auto-saved during the runs, and the clone's own, if any, is kept already.
            if autosave.exists():
                shutil.rmtree(autosave)
        elif autosave.exists():
            autosave.rename(kept)
        ctx.setdefault("shotcut_autosave", "kept" if kept.exists() else "none")

    def _restore_shotcut_settings(self, ctx) -> None:
        """Undo: Shotcut's settings and autosave folder as they were before the setup."""
        saved = ctx.get("shotcut_settings")
        if saved is None:
            return  # the setup stopped before it changed anything
        self._quit_shotcut()  # a running Shotcut writes its settings back
        self._clear_domain(SHOTCUT_DOMAIN)  # `defaults import` merges; it never removes a key
        if plistlib.loads(saved.encode()):
            with tempfile.TemporaryDirectory() as d:
                path = Path(d) / "settings.plist"
                path.write_text(saved)
                self.run(["defaults", "import", SHOTCUT_DOMAIN, str(path)])
        # Only when the setup set the folder aside, and only once (a second undo leaves the restored
        # folder alone).
        state = ctx.get("shotcut_autosave")
        autosave, kept = self.shotcut_support / "autosave", self.shotcut_support / "autosave.handiwork-kept"
        if state is not None and autosave.exists():
            shutil.rmtree(autosave)  # the run's own
        if state == "kept" and kept.exists():
            kept.rename(autosave)
        ctx.pop("shotcut_autosave", None)  # done: a failure above leaves it for a retry

    def _open_in_shotcut(self, clip: Path, export_folder: Path, ctx) -> None:
        if not clip.is_file():
            raise RuntimeError(f"no clip at {clip}")
        self._quit_shotcut()
        self._reset_shotcut_settings(ctx, export_folder)
        # SDL's dummy audio driver. Shotcut plays sound through SDL, and opening SDL's CoreAudio
        # driver raised "Shotcut would like to access the Microphone" on this macOS, with or
        # without an audio track (probes 3 and 4). The prompt is never answered; with the dummy
        # driver it never appears (probe 5), and the clone's sound is muted anyway. `--args`
        # opens the clip in the Source player; `open -a Shotcut clip` opened an empty window.
        # shotcut-abc-4: after a run that left Shotcut's Open dialog up was force-quit, the next
        # launch showed no window within 30 s and the runner skipped the task. One relaunch, with
        # a longer wait; a second failure names the processes it found.
        for wait_s in self.shotcut_window_waits:
            launch = ["open", "--env", "SDL_AUDIODRIVER=dummy", "-a", "Shotcut", "--args", str(clip)]
            self.open_retrying(launch)
            deadline = time.monotonic() + wait_s
            while time.monotonic() < deadline and not self._shotcut_window_pid():
                time.sleep(0.25)
            if self._shotcut_window_pid():
                break
            found = self.run(["ps", "-axo", "pid=,ppid=,comm="])
            seen = [line.strip() for line in found.splitlines() if "Shotcut" in line or "SavePanel" in line]
            self._quit_shotcut()
        else:
            tries = len(self.shotcut_window_waits)
            raise RuntimeError(f"Shotcut opened no window after {tries} launches ({seen})")
        # Shotcut plays a clip it opens at launch and stops on the last frame. Start the run once
        # it has stopped, so every run, and every replay's screenshot, starts on the same picture.
        time.sleep((self._video_duration(clip) or 0) + 2.5)

    def _video_duration(self, path) -> float | None:
        """The duration of the file's video stream, or None when it has none: an audio-only file
        has a container duration too, and must not pass for a video."""
        try:
            out = self.run(
                [
                    f"{SHOTCUT_BIN}/ffprobe",
                    *("-v", "error", "-select_streams", "v:0"),
                    *("-show_entries", "stream=codec_type,duration:format=duration"),
                    *("-of", "json", str(path)),
                ]
            )
            data = json.loads(out)
        except (RuntimeError, ValueError):
            return None
        streams = [s for s in data.get("streams") or [] if s.get("codec_type") == "video"]
        if not streams:
            return None
        for value in (streams[0].get("duration"), (data.get("format") or {}).get("duration")):
            try:
                return round(float(value), 3)
            except (TypeError, ValueError):
                continue
        return None

    def _gray_frames(self, path) -> list[bytes]:
        """Every frame of the file as a 32x18 grey thumbnail; an empty list when it cannot be
        decoded (a file still being written has no index yet)."""
        with tempfile.TemporaryDirectory() as d:
            raw = Path(d) / "frames.gray"
            try:
                self.run(
                    [
                        f"{SHOTCUT_BIN}/ffmpeg",
                        *("-v", "error", "-y", "-i", str(path), "-an"),
                        *("-vf", f"fps={FRAME_RATE},scale={THUMB_W}:{THUMB_H},format=gray"),
                        *("-f", "rawvideo", str(raw)),
                    ]
                )
            except RuntimeError:
                return []
            return split_frames(raw.read_bytes()) if raw.is_file() else []

    def _wait_for_export(self, path: Path) -> tuple[bool, float]:
        """Wait while Shotcut's export job (its own melt) runs: up to export_start_s for a job
        that has not started yet, and up to export_finish_s in all. Returns (finished, seconds
        waited); a job still running at the deadline is not finished, whatever file exists."""
        start = time.monotonic()
        while time.monotonic() - start < self.export_finish_s:
            started = path.exists() or time.monotonic() - start >= self.export_start_s
            if started and not self._exe_pids(MELT_EXE):
                return True, round(time.monotonic() - start, 2)
            time.sleep(0.25)
        return False, round(time.monotonic() - start, 2)

    def do_step(self, kind, arg, ctx):
        scratch = kind == "close_window_named" and arg["process"] in SCRATCH_APPS
        if scratch and self.app_running(arg["process"]):
            # An agent can leave more than the task's window: Preview's File > Duplicate opens
            # "sample copy" documents, often with a Save sheet. Left open, the next run starts on
            # that sheet (a learning run once compiled two junk steps from it). Close them all.
            self._close_workspace(arg["process"])
            return
        if kind in ("open_url", "close_browser_tabs") and ctx.get("app"):
            # Auxiliary tasks declare their browser (DevTools requires Chrome).
            arg = {"browser": ctx["app"], **arg}
        if kind == "appearance":
            dark = "true" if arg == "dark" else "false"
            self.run(
                osa(
                    f'tell application "System Events" to tell appearance preferences '
                    f"to set dark mode to {dark}"
                )
            )
        elif kind == "dock_autohide":
            ctx["autohide"] = self._preference("com.apple.dock", "autohide")
            self.run(["defaults", "write", "com.apple.dock", "autohide", "-bool", "false"])
            self.run(["killall", "Dock"])
        elif kind == "restore_dock_autohide":
            if "autohide" in ctx:
                self._restore_pref(ctx, "com.apple.dock", "autohide")
                self.run(["killall", "Dock"])
        elif kind == "plain_text_default":
            ctx["RichText"] = self._preference("com.apple.TextEdit", "RichText")
            self.run(["defaults", "write", "com.apple.TextEdit", "RichText", "-bool", "false"])
        elif kind == "restore_text_default":
            self._restore_pref(ctx, "com.apple.TextEdit", "RichText")
        elif kind == "save_folder":
            # Save and Export sheets open in the folder the app used last (a fresh account: Documents);
            # start this one in the task folder.
            domain = SAVE_FOLDER_APPS[arg["app"]]
            # The app honors the folder only once it has run in this session: in full-haiku-24 and
            # -25 the session's first Preview export opened in Documents and every later one in the
            # task folder, whether or not Preview had stayed open in between. Launch it once, then
            # quit it so it reads the folder when the task opens its document.
            self._launch_once(arg["app"])
            self._quit_app(arg["app"])
            key = f"{domain}:NSNavLastRootDirectory"
            ctx[key] = self._preference(domain, "NSNavLastRootDirectory")
            folder = str(inside_tmp(arg["path"]))
            self.run(["defaults", "write", domain, "NSNavLastRootDirectory", "-string", folder])
        elif kind == "restore_save_folder":
            domain = SAVE_FOLDER_APPS[arg]
            self._restore_pref(
                ctx, domain, "NSNavLastRootDirectory", key=f"{domain}:NSNavLastRootDirectory", kind="-string"
            )
        elif kind == "open_in_app" and arg["app"] == "Visual Studio Code":
            self.open_vscode(inside_tmp(arg["path"]))
        elif kind == "open_in_app" and arg["app"] in SCRATCH_APPS:
            super().do_step(kind, arg, ctx)
            # A panel left open before this session's last quit comes back with the app's first window.
            for _ in range(2):
                time.sleep(0.75)
                if self.app_running(arg["app"]):
                    self._ui(arg["app"], CLOSE_PANELS)
        elif kind == "close_vm_workspace":
            self._close_workspace(arg)
        elif kind == "make_rotation_fixture":
            rotation_fixture().save(inside_tmp(arg))
        elif kind == "chrome_pref":
            prefs = self._chrome_prefs_path()
            if not prefs.is_file():
                # A profile Chrome has not started yet holds Chrome's defaults; a partial Preferences
                # file written now slowed its first start past the run's wait for the window.
                return
            # Chrome rewrites Preferences on exit: quit it first, then set the value for its next start.
            self.close_browser_tabs("", "Google Chrome")
            data = json.loads(prefs.read_text()) if prefs.is_file() else {}
            set_dotted(data, arg["key"], arg["value"])
            prefs.parent.mkdir(parents=True, exist_ok=True)
            prefs.write_text(json.dumps(data))
        elif kind == "make_photo_fixture":
            photo_fixture(int(arg["width"]), int(arg["height"])).save(inside_tmp(arg["path"]))
        elif kind in ("set_preference", "delete_preference"):
            domain, key = arg["domain"], arg["key"]
            # Keep the value from before the first change, so undo restores the clone's own value.
            ctx.setdefault(f"pref:{domain}:{key}", self._typed_preference(domain, key))
            if kind == "set_preference":
                value = str(arg["value"]).lower() if arg["type"] == "bool" else str(arg["value"])
                self.run(["defaults", "write", domain, key, f"-{arg['type']}", value])
            elif self._preference(domain, key) is not None:
                self.run(["defaults", "delete", domain, key])
            if arg.get("restart") == "Dock":
                self.run(["killall", "Dock"])
        elif kind == "restore_preference":
            domain, key = arg["domain"], arg["key"]
            if f"pref:{domain}:{key}" in ctx:
                self._write_typed_preference(domain, key, ctx[f"pref:{domain}:{key}"])
            if arg.get("restart") == "Dock":
                self.run(["killall", "Dock"])
        elif kind == "quit_vm_app":
            if arg not in QUITTABLE_APPS:
                raise PermissionError(f"quit_vm_app only for {QUITTABLE_APPS}")
            if arg == "Shotcut":
                self._quit_shotcut()
            else:
                self._quit_discarding(arg)
        elif kind == "make_video_fixture":
            path = inside_tmp(arg["path"])
            path.parent.mkdir(parents=True, exist_ok=True)
            # A test pattern with a tone, and a white bar that crosses the frame once over the
            # clip. testsrc2 alone nearly repeats: a 15 fps copy of its first 4 s matched it best
            # 3.9 s in; with the bar no two moments look alike and it matched at the start.
            seconds = int(arg["seconds"])
            speed = round(1200 / seconds)  # points per second: across 1200 of the 1280 points
            self.run(
                [
                    f"{SHOTCUT_BIN}/ffmpeg",
                    *("-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=1280x720:rate=30"),
                    *("-f", "lavfi", "-i", "sine=frequency=440"),
                    *("-f", "lavfi", "-i", "color=white:size=80x720:rate=30", "-t", str(seconds)),
                    *("-filter_complex", f"[0:v][2:v]overlay=x='t*{speed}':y=0:eval=frame:shortest=1[v]"),
                    *("-map", "[v]", "-map", "1:a"),
                    *("-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(path)),
                ]
            )
            # The check compares the export with this clip after the run: an agent that rewrote
            # the clip could make any export match it. Its digest says it is still the one drawn.
            self.__dict__.setdefault("fixture_digests", {})[str(path)] = file_digest(path)
        elif kind == "open_in_shotcut":
            self._open_in_shotcut(inside_tmp(arg["path"]), inside_tmp(arg["export_folder"]), ctx)
        elif kind == "restore_shotcut_settings":
            self._restore_shotcut_settings(ctx)
        elif kind == "place_front_window":
            script = f"set position of front window to {{{int(arg['x'])}, {int(arg['y'])}}}"
            if "w" in arg:
                script += f"\nset size of front window to {{{int(arg['w'])}, {int(arg['h'])}}}"
            self._ui(arg["process"], script)
        elif kind == "remove_user_service":
            bundle = user_service(self.services_dir, arg)
            if bundle.exists():
                shutil.rmtree(bundle)
                # Drop the removed Quick Action from the Services menu cache.
                try:
                    self.run(["/System/Library/CoreServices/pbs", "-flush"])
                except RuntimeError:
                    pass
        elif kind == "quit_app_if_launched":
            if ctx.get("was_running") is False and self.app_running(arg):
                self._ui(arg, 'set frontmost to true\nkeystroke "q" using command down')
        else:
            super().do_step(kind, arg, ctx)

    def check(self, task, sandbox_url, run_id):
        c = task.check
        kind = c["type"]
        if kind in ("dark_appearance", "dock_autohide"):
            domain, key, expected = (
                ("-g", "AppleInterfaceStyle", "Dark")
                if kind == "dark_appearance"
                else ("com.apple.dock", "autohide", "1")
            )
            # Settings writes the preference after the click lands, and an arm C replay ends on
            # that click. Wait briefly for the value; it still has to become the expected one.
            start = time.monotonic()
            value = self._preference(domain, key)
            while value != expected and time.monotonic() - start < self.pref_settle_s:
                time.sleep(0.25)
                value = self._preference(domain, key)
            return value == expected, {key: value, "settled_after_s": round(time.monotonic() - start, 2)}
        if kind in ("preference_equals", "user_key_equivalent"):
            # System Settings writes a preference after the control changes; give it a moment.
            start = time.monotonic()
            while True:
                if kind == "preference_equals":
                    value = self._preference(c["domain"], c["key"])
                    ok = value is not None and value.strip() == c["expected"]
                else:
                    shortcuts = parse_key_equivalents(self._preference(c["domain"], "NSUserKeyEquivalents"))
                    value = shortcuts.get(c["menu_title"])
                    ok = same_shortcut(value, c["expected"])
                if ok or time.monotonic() - start >= self.pref_settle_s:
                    break
                time.sleep(0.25)
            return ok, {"value": value, "settled_after_s": round(time.monotonic() - start, 2)}
        if kind == "chrome_pref_equals":
            # Chrome saves a changed setting within about ten seconds. Never quit it here: the runner
            # also calls this check before a run, to make sure the task is not already done.
            prefs = self._chrome_prefs_path()
            start = time.monotonic()
            value = read_dotted(prefs, c["key"])
            while value != c["expected"] and time.monotonic() - start < 4 * self.pref_settle_s:  # 12 s
                time.sleep(0.5)
                value = read_dotted(prefs, c["key"])
            return value == c["expected"], {
                "value": value,
                "settled_after_s": round(time.monotonic() - start, 2),
            }
        if kind == "automator_service":
            # Automator writes the bundle when the Save sheet closes; give it a moment.
            bundle = user_service(self.services_dir, c["name"])
            start = time.monotonic()
            found = read_workflow(bundle)
            while not workflow_matches(found, c) and time.monotonic() - start < self.pref_settle_s:
                time.sleep(0.25)
                found = read_workflow(bundle)
            return workflow_matches(found, c), {
                "exists": bundle.exists(),
                "workflow": found,
                "settled_after_s": round(time.monotonic() - start, 2),
            }
        if kind == "video_file":
            # Shotcut exports in the background: the Save button only queues the job.
            path = inside_tmp(c["path"])
            finished, waited = self._wait_for_export(path)
            evidence = {"exists": path.is_file(), "export_finished": finished, "waited_s": waited}
            if not (finished and path.is_file()):
                return False, evidence
            duration = self._video_duration(path)
            evidence["duration_s"] = duration
            span = c["duration"]
            ok = duration is not None and float(span["min"]) <= duration <= float(span["max"])
            if ok and (c.get("from_start") or c.get("fade_out")):
                source_path = inside_tmp(c["source"])
                drawn = self.__dict__.get("fixture_digests", {}).get(str(source_path))
                evidence["source_unchanged"] = drawn is not None and file_digest(source_path) == drawn
                if not evidence["source_unchanged"]:
                    return False, evidence
                export, source = self._gray_frames(path), self._gray_frames(source_path)
                evidence["frames"] = len(export)
                if c.get("from_start"):
                    # Any 4 s of the clip lasts 4 s: the frames must be the clip's own first ones.
                    offset, score = best_offset(export, source)
                    worst = None
                    if offset is not None:
                        worst = max(frame_differences(export, source, offset), default=None)
                    evidence.update(start_offset_frames=offset, start_match=score)
                    evidence["worst_frame"] = None if worst is None else round(worst, 3)
                    matched = worst is not None and worst <= FRAME_MATCH_LIMIT
                    ok = offset is not None and offset <= 1 and matched
                if ok and c.get("fade_out"):
                    fade = c["fade_out"]
                    measured = fade_out_length(export, source, duration)
                    evidence["fade_out"] = measured
                    ok = fade_out_ok(measured, float(fade["seconds"]), float(fade.get("tolerance", 0.2)))
            return ok, evidence
        if kind == "image_size":
            path = inside_tmp(c["path"])
            if not path.is_file():
                return False, {"exists": False}
            with Image.open(path) as saved:
                size, fmt = saved.size, saved.format
            ok = size == (int(c["width"]), int(c["height"])) and fmt == c.get("format", fmt)
            return ok, {"size": size, "format": fmt}
        if kind == "relocated_file":
            src, dest = inside_tmp(c["source"]), inside_tmp(c["path"])
            contents = dest.read_bytes() if dest.is_file() else None
            return not src.exists() and contents == c["text"].encode("utf-8"), {
                "source_exists": src.exists(),
                "text": None if contents is None else contents[:200].decode("utf-8", errors="replace"),
            }
        if kind == "rotated_image":
            expected = rotation_fixture().transpose(Image.Transpose.ROTATE_90)
            with Image.open(inside_tmp(c["path"])) as saved:
                actual = ImageOps.exif_transpose(saved).convert("RGB")
            return actual.size == expected.size and actual.tobytes() == expected.tobytes(), {
                "size": actual.size,
                "top_left": actual.getpixel((0, 0)),
            }
        return super().check(task, sandbox_url, run_id)
