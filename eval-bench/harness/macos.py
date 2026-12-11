"""Real-mode side effects on this Mac: opening apps and pages, task setup/undo, postcondition checks.

NOT EXERCISED: nothing in this module has been run against real applications. It is only used by
`runner.py --mode real`. Tests drive it with a recording command runner that executes nothing, to
check which commands would be issued and that file operations stay inside eval-bench/tmp.

Checks are read-only (they query state through `osascript`/System Events or read files in tmp).
Reading other apps' windows through System Events needs the Accessibility permission for the
process that runs the runner.

Browser pages are opened with `open` only (`open -na <browser> --args --new-window <url>` for the
first page, `open -a <browser> <url>` after), which brings the browser to the front without any
consent prompt. Scripting the browser with AppleScript (window bounds, closing tabs) triggers a
macOS Automation consent prompt the first time, so those steps are off unless the runner is given
--window-bounds / --close-tabs.
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import shutil
import subprocess
import time
from collections.abc import Callable
from typing import Any

import httpx

from harness.paths import inside_tmp
from harness.tasks import Task

CommandRunner = Callable[[list[str]], str]


def subprocess_runner(cmd: list[str]) -> str:
    out = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
    if out.returncode != 0:
        raise RuntimeError(f"{cmd[0]} failed ({out.returncode}): {out.stderr.strip()[:300]}")
    return out.stdout.strip()


def q(s: Any) -> str:
    """AppleScript string literal."""
    return '"' + str(s).replace("\\", "\\\\").replace('"', '\\"') + '"'


def osa(script: str) -> list[str]:
    return ["osascript", "-e", script]


def _menu_item(process: str, menu: str, item: str) -> str:
    return f"menu item {q(item)} of menu {q(menu)} of menu bar item {q(menu)} of menu bar 1"


def search_fields_script(process: str, body: str) -> str:
    """AppleScript that binds `fields` to the search text fields of the app's front window, then
    runs `body`. It walks UI elements itself: on macOS 26 `entire contents` of a Notes window comes
    back empty, so a check built on it never sees the search field."""
    return (
        "on searchFields(el, depth)\n"
        "set found to {}\n"
        "if depth > 12 then return found\n"
        'tell application "System Events"\n'
        'try\nif subrole of el is "AXSearchField" and role of el is "AXTextField" then return {el}\nend try\n'
        "try\nset kids to UI elements of el\non error\nset kids to {}\nend try\n"
        "end tell\n"
        "repeat with c in kids\nset found to found & my searchFields(c, depth + 1)\nend repeat\n"
        "return found\n"
        "end searchFields\n"
        f'tell application "System Events" to set w to front window of process {q(process)}\n'
        "set fields to my searchFields(w, 0)\n"
        f'tell application "System Events"\n{body}\nend tell'
    )


def detached_spawn(cmd: list[str]) -> None:
    """Start a long-lived process (a browser) without waiting for it."""
    subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)


class MacOS:
    def __init__(
        self,
        run: CommandRunner = subprocess_runner,
        browser: str = "Google Chrome",
        close_tabs: bool = False,
        profile_dir: str | None = None,
        window: tuple[int, int, int, int] = (80, 60, 1280, 900),
        spawn: Callable[[list[str]], None] = detached_spawn,
    ):
        self.run = run
        self.browser = browser
        self.close_tabs = close_tabs  # AppleScript against the browser: Automation consent prompt
        # A separate browser profile keeps the benchmark away from the user's own tabs, extensions,
        # bookmarks and zoom settings: a model that clicks the wrong pixel then cannot touch them.
        self.profile_dir = profile_dir
        self.window = window
        self.spawn = spawn

    def browser_binary(self, browser: str | None = None) -> str:
        b = browser or self.browser
        return f"/Applications/{b}.app/Contents/MacOS/{b}"

    def profile_command(self, url: str, new_window: bool, browser: str | None = None) -> list[str]:
        x, y, w, h = self.window
        cmd = [
            self.browser_binary(browser),
            f"--user-data-dir={self.profile_dir}",
            "--no-first-run",
            "--no-default-browser-check",
            f"--window-position={x},{y}",
            f"--window-size={w},{h}",
        ]
        if new_window:
            cmd.append("--new-window")
        return [*cmd, url]

    # ----- primitives --------------------------------------------------------------------
    def open_url(self, url: str, browser: str | None = None, new_window: bool = False) -> None:
        """Open a page and bring the browser to the front, with no AppleScript."""
        b = browser or self.browser
        if self.profile_dir:
            # Chromium keeps one instance per profile folder: the first call starts it, later calls
            # hand the URL to that instance and exit.
            self.spawn(self.profile_command(url, new_window, browser))
        elif new_window:
            self.run(["open", "-na", b, "--args", "--new-window", url])
        else:
            self.run(["open", "-a", b, url])

    def activate(self, app: str) -> None:
        self.run(osa(f"tell application {q(app)} to activate"))

    def set_browser_bounds(self, x: int, y: int, w: int, h: int, browser: str | None = None) -> None:
        b = browser or self.browser
        self.run(
            osa(f"tell application {q(b)} to set bounds of front window to {{{x}, {y}, {x + w}, {y + h}}}")
        )

    def close_browser_tabs(self, url_contains: str, browser: str | None = None) -> None:
        if not self.close_tabs:
            return  # opt-in (--close-tabs): AppleScript against the browser needs Automation consent
        b = browser or self.browser
        script = (
            f"tell application {q(b)}\n repeat with w in windows\n"
            f"  repeat with t in (tabs of w whose URL contains {q(url_contains)})\n   close t\n  end repeat\n"
            " end repeat\nend tell"
        )
        self.run(osa(script))

    def press_sheet_button(self, process: str, button: str, wait_s: float) -> bool:
        """Press `button` on a sheet of any of the app's windows, waiting up to `wait_s` for it."""
        tries = max(1, round(wait_s / 0.2))
        script = (
            f'tell application "System Events" to tell process {q(process)}\n'
            f"repeat {tries} times\nrepeat with w in windows\ntry\n"
            f'click button {q(button)} of sheet 1 of w\nreturn "pressed"\n'
            'end try\nend repeat\ndelay 0.2\nend repeat\nend tell\nreturn "none"'
        )
        return self.run(osa(script)) == "pressed"

    def front_window_title(self, process: str) -> str:
        return self.run(
            osa(f'tell application "System Events" to tell process {q(process)} to get name of front window')
        )

    def menu_item_checked(self, process: str, menu: str, item: str) -> bool:
        mark = self.run(
            osa(
                f'tell application "System Events" to tell process {q(process)} to get value of '
                f'attribute "AXMenuItemMarkChar" of {_menu_item(process, menu, item)}'
            )
        )
        return mark not in ("", "missing value")

    def click_menu_item(self, process: str, menu: str, item: str) -> None:
        self.run(
            osa(
                f'tell application "System Events" to tell process {q(process)} to click '
                f"{_menu_item(process, menu, item)}"
            )
        )

    def app_installed(self, app: str) -> bool:
        try:
            self.run(["open", "-Ra", app])
        except RuntimeError as exc:
            if "unable to find application" in str(exc).lower():
                return False
            raise
        return True

    def force_quit(self, app: str) -> None:
        """Quit an app by process name without asking it (VM undo's last resort)."""
        try:
            self.run(["pkill", "-x", app])
        except RuntimeError:
            pass  # not running

    def app_running(self, process: str) -> bool:
        return (
            self.run(osa(f'tell application "System Events" to (name of processes) contains {q(process)}'))
            == "true"
        )

    def front_window_size(self, process: str) -> tuple[int, int]:
        out = self.run(
            osa(f'tell application "System Events" to tell process {q(process)} to get size of front window')
        )
        w, h = (int(float(v)) for v in out.split(","))
        return w, h

    def resize_front_window(self, process: str, w: int, h: int) -> None:
        self.run(
            osa(
                f'tell application "System Events" to tell process {q(process)} to set size of front window '
                f"to {{{w}, {h}}}"
            )
        )

    def close_window_named(self, process: str, contains: str) -> None:
        self.run(
            osa(
                f'tell application "System Events" to tell process {q(process)} to click (first button of '
                f'(first window whose name contains {q(contains)}) whose subrole is "AXCloseButton")'
            )
        )

    def search_field_has(self, process: str, value: str) -> bool:
        body = (
            "set hit to false\nrepeat with f in fields\n"
            f"try\nif (value of f as text) is {q(value)} then set hit to true\nend try\n"
            "end repeat\nreturn hit"
        )
        return self.run(osa(search_fields_script(process, body))) == "true"

    # ----- task vocabulary ---------------------------------------------------------------
    def capture(self, task: Task, early: bool) -> dict[str, Any]:
        """early=True: only `app_running` captures (taken before setup); early=False: the others."""
        out: dict[str, Any] = {}
        for name, spec in task.capture.items():
            ((kind, arg),) = spec.items()
            if (kind == "app_running") != early:
                continue
            if kind == "menu_checked_among":
                out[name] = next(
                    (i for i in arg["items"] if self.menu_item_checked(arg["process"], arg["menu"], i)), None
                )
            elif kind == "app_running":
                out[name] = self.app_running(arg)
            elif kind == "front_window_size":
                out[name] = self.front_window_size(arg["process"])
        return out

    def open_retrying(self, cmd: list[str], attempts: int = 4, wait: float = 1.5) -> str:
        """`open` an app, retrying while LaunchServices still holds a just-quit copy.

        Right after an app is force-quit, `open` can fail with -600 (procNotFound) or -609
        (connection invalid) for a second or two. Any other failure is raised at once.
        """
        for attempt in range(attempts):
            try:
                return self.run(cmd)
            except RuntimeError as exc:
                if attempt == attempts - 1 or not any(code in str(exc) for code in ("-600", "-609")):
                    raise
                time.sleep(wait)
        raise AssertionError("unreachable")

    def do_steps(self, steps: list[dict], ctx: dict[str, Any]) -> None:
        for step in steps:
            ((kind, arg),) = step.items()
            self.do_step(kind, arg, ctx)

    def do_step(self, kind: str, arg: Any, ctx: dict[str, Any]) -> None:
        def sub(v: Any) -> Any:
            return v.format(**ctx) if isinstance(v, str) else v

        if kind in ("save_folder", "restore_save_folder"):
            return  # only a disposable guest changes an app's last-used folder (GuestMacOS)
        if kind == "reset_tmp_dir":
            p = inside_tmp(arg)
            if p.exists():
                shutil.rmtree(p)
            p.mkdir(parents=True)
        elif kind == "remove_tmp_dir":
            p = inside_tmp(arg)
            if p.exists():
                shutil.rmtree(p)
        elif kind == "write_tmp_file":
            p = inside_tmp(arg["path"])
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(arg["text"])
        elif kind == "make_tmp_pdf":
            make_pdf(inside_tmp(arg["path"]), int(arg.get("pages", 3)))
        elif kind == "open_settings_general":
            general = "x-apple.systempreferences:com.apple.systempreferences.GeneralSettings"
            self.open_retrying(["open", general])
        elif kind == "reset_notes_search":
            # Change only search text fields. Never set the value of the note editor.
            body = 'repeat with f in fields\ntry\nset value of f to ""\nend try\nend repeat'
            self.run(osa(search_fields_script("Notes", body)))
        elif kind == "dismiss_first_run":
            # A sheet that follows another one (Notes: Welcome, then Turn On iCloud) appears a
            # moment after the first closes, so wait longer for the next button once one was pressed.
            pressed = False
            for button in arg["buttons"]:
                pressed = self.press_sheet_button(arg["process"], button, 3.0 if pressed else 1.0)
        elif kind == "open_app":
            self.open_retrying(["open", "-a", arg])
        elif kind == "open_in_app":
            self.open_retrying(["open", "-a", arg["app"], str(inside_tmp(arg["path"]))])
        elif kind == "open_url":
            self.open_url(sub(arg["url"]), arg.get("browser"))
        elif kind == "activate_app":
            self.activate(arg)
        elif kind == "wait_ms":
            import time

            time.sleep(int(arg) / 1000)
        elif kind == "click_menu_item":
            item = sub(arg["item"])
            if item and item != "None":
                self.click_menu_item(arg["process"], arg["menu"], item)
        elif kind == "resize_front_window":
            self.resize_front_window(arg["process"], int(arg["w"]), int(arg["h"]))
        elif kind == "restore_front_window":
            size = ctx.get("front_window_size")
            if size:
                self.resize_front_window(arg["process"], *size)
        elif kind == "close_window_named":
            self.close_window_named(arg["process"], sub(arg["contains"]))
        elif kind == "close_browser_tabs":
            self.close_browser_tabs(sub(arg["url_contains"]), arg.get("browser"))
        elif kind == "quit_app_if_launched":
            if ctx.get("was_running") is False:
                self.run(osa(f"tell application {q(arg)} to quit"))
        else:
            raise ValueError(f"unknown step type {kind}")

    def check(self, task: Task, sandbox_url: str, run_id: str) -> tuple[bool, dict[str, Any]]:
        """Deterministic postcondition for native/dense tasks. Returns (success, evidence)."""
        c = task.check
        kind = c["type"]
        if kind == "beacon_state":
            r = httpx.get(f"{sandbox_url}/state", params={"run": run_id}, timeout=5)
            state = r.json().get("state") if r.status_code == 200 else None
            ok = state is not None and all(state.get(k) == v for k, v in c["expected"].items())
            return ok, {"state": state}
        if kind == "path_exists":
            p = inside_tmp(c["path"])
            ok = p.is_dir() if c.get("kind") == "dir" else p.is_file()
            if ok and c.get("magic"):
                ok = p.read_bytes()[: len(bytes.fromhex(c["magic"]))] == bytes.fromhex(c["magic"])
            return ok, {"path": str(p), "exists": p.exists()}
        if kind == "file_equals":
            p = inside_tmp(c["path"])
            data = p.read_bytes() if p.is_file() else None
            return data == c["text"].encode("utf-8"), {
                "path": str(p),
                "text": None if data is None else data[:200].decode("utf-8", errors="replace"),
            }
        if kind == "front_window_title":
            title = self.front_window_title(c["process"])
            ok = (title == c["equals"]) if "equals" in c else (str(c["contains"]) in title)
            return ok, {"title": title}
        if kind == "menu_item_checked":
            ok = self.menu_item_checked(c["process"], c["menu"], c["item"])
            return ok, {"checked": ok}
        if kind == "search_field_value":
            ok = self.search_field_has(c["process"], c["value"])
            return ok, {"found": ok}
        raise ValueError(f"check type {kind} is not a native/dense check")

    async def acheck(self, task: Task, sandbox_url: str, run_id: str) -> tuple[bool, dict[str, Any]]:
        return await asyncio.to_thread(self.check, task, sandbox_url, run_id)


def make_pdf(path, pages: int = 3) -> None:
    """A small multi-page PDF drawn with Pillow (used by the Preview task)."""
    from PIL import Image, ImageDraw, ImageFont

    path.parent.mkdir(parents=True, exist_ok=True)
    imgs = []
    for i in range(pages):
        img = Image.new("RGB", (850, 1100), "white")
        d = ImageDraw.Draw(img)
        d.text(
            (80, 80),
            f"Handiwork benchmark sample, page {i + 1} of {pages}",
            fill="black",
            font=ImageFont.load_default(size=32),
        )
        imgs.append(img)
    imgs[0].save(path, "PDF", save_all=True, append_images=imgs[1:])


def finder_metadata(name):
    """Finder writes .DS_Store (view settings) and ._ AppleDouble files on its own."""
    return name == ".DS_Store" or name.startswith("._")


def fixture_entries(root):
    """Relative paths, including directories and hidden entries other than Finder's own
    metadata. Never follow symlinks."""

    def fail(exc):
        raise exc

    if not root.is_dir() or root.is_symlink():
        raise ValueError(f"fixture directory is unavailable: {root}")
    return {
        str((directory / name).relative_to(root))
        for directory, dirs, files in root.walk(on_error=fail)
        for name in (*dirs, *files)
        if not finder_metadata(name)
    }


def fixture_snapshot(root):
    """Each entry from fixture_entries with what it holds: "dir", a symlink's target, or the
    SHA-256 of a file's bytes."""
    out = {}
    for rel in fixture_entries(root):
        path = root / rel
        if path.is_symlink():
            out[rel] = "link:" + os.readlink(path)
        elif path.is_dir():
            out[rel] = "dir"
        else:
            out[rel] = hashlib.sha256(path.read_bytes()).hexdigest()
    return out


def fixture_inventory(task):
    """Capture each outer task fixture just before the agent starts: every entry and its content.
    The check's target (`path`, which may appear or change) and a relocated file's `source` (which
    must go away) map to None, meaning the task itself may change them."""
    roots = {inside_tmp(step["reset_tmp_dir"]) for step in task.setup if "reset_tmp_dir" in step}
    expected = [inside_tmp(task.check[k]) for k in ("path", "source") if k in task.check]
    inventory = {}
    for root in roots:
        if any(parent in roots for parent in root.parents):
            continue
        original = dict(fixture_snapshot(root))
        for target in expected:
            if target.is_relative_to(root):
                original[str(target.relative_to(root))] = None
        inventory[root] = original
    return inventory


def fixture_changes(inventory):
    """What the run did to the fixtures besides its goal: entries it added (extra_files), original
    entries it removed (missing_files) and original files whose content changed (changed_files)."""
    extra, missing, changed = [], [], []
    for root, original in inventory.items():
        current = fixture_snapshot(root)
        extra.extend(rel for rel in current if rel not in original)
        for rel, digest in original.items():
            if digest is None:
                continue
            if rel not in current:
                missing.append(rel)
            elif current[rel] != digest:
                changed.append(rel)
    return {"extra_files": sorted(extra), "missing_files": sorted(missing), "changed_files": sorted(changed)}
