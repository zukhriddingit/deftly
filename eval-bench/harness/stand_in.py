"""A stand-in user for the confirmations a task's own prompt asks for (VM runs only).

Handiwork waits for Space before a destructive step (Replace overwrites a file) and before a Return
that could run or send something (a browser page, a console). In the benchmark nobody sits at the
guest, so such a run could only time out. A task may list the confirmations its prompt asks for
(`stand_in_confirms`). With `--stand-in-confirm`, this watcher reads the daemon's
`plan awaiting Space` log line and presses Space only when every step that line names is on the
task's list. Anything else is left to time out, as it would for a user who did not expect it.
Each press is counted in runs_meta.jsonl (`stand_in_confirmations`), so unattended success stays
measurable: a row with no presses needed no human.
"""

from __future__ import annotations

import re
import subprocess
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

AWAITING = re.compile(r"plan awaiting Space id=(?P<plan>\S+): (?P<why>.*)$")
STEP = re.compile(
    r"^(?P<step>\S+) (?P<action>\w+)(?: key=(?P<key>\S+))?(?: mods=(?P<mods>\S+))? "
    r"'(?P<label>.*?)'(?= at '| marked by the core$)"
)
SPACE_SCRIPT = 'tell application "System Events" to key code 49'
# The daemon sends "enter" and "return" as the same key (key code 0x24), so a task that declares
# Return also accepts a step the model named "enter".
KEY_ALIASES = {"enter": "return"}


def key_name(key: str | None) -> str:
    k = (key or "").casefold()
    return KEY_ALIASES.get(k, k)


def parse_awaiting(line: str) -> tuple[str, list[dict]] | None:
    """The plan id and the steps that need Space, or None for a line that is not one, or that
    names a reason this stand-in never accepts (autopilot off, an unreadable step)."""
    m = AWAITING.search(line.rstrip("\n"))
    if not m:
        return None
    steps = []
    for part in m["why"].split("; "):
        s = STEP.match(part)
        if not s:
            return m["plan"], []
        steps.append({k: s[k] for k in ("step", "action", "key", "mods", "label")})
    return m["plan"], steps


def expected(steps: list[dict], confirms: list[dict]) -> bool:
    """Every step that needs Space is one the task's prompt asked for.

    A label must equal the declared one (ignoring case and surrounding spaces): "Replace" never
    covers "Replace All". A key covers only the bare key: a shortcut with modifiers (the daemon
    names them as `mods=cmd+shift` after the key) is a different command, and a hotkey is never
    covered by a label."""

    def ok(step: dict) -> bool:
        for c in confirms:
            if "key" in c:
                if (
                    step["action"] == "hotkey"
                    and not step.get("mods")
                    and key_name(step["key"]) == key_name(c["key"])
                ):
                    return True
            elif (
                "label" in c
                and step["action"] != "hotkey"
                and c["label"].strip().casefold() == step["label"].strip().casefold()
            ):
                return True
        return False

    return bool(steps) and all(ok(s) for s in steps)


def press_space() -> None:
    subprocess.run(["osascript", "-e", SPACE_SCRIPT], check=False, capture_output=True, timeout=10)


@dataclass
class Watch:
    presses: int = 0
    declined: list[str] = field(default_factory=list)


class StandIn:
    def __init__(self, log_path: Path, press: Callable[[], None] = press_space, poll_s: float = 0.2):
        self.log_path = Path(log_path)
        self.press = press
        self.poll_s = poll_s

    def watch(self, confirms: list[dict]) -> _Watching:
        return _Watching(self, confirms)


class _Watching:
    def __init__(self, stand_in: StandIn, confirms: list[dict]):
        self.stand_in = stand_in
        self.confirms = confirms
        self.result = Watch()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._offset = 0
        self._seen: set[str] = set()

    def __enter__(self) -> Watch:
        try:
            self._offset = self.stand_in.log_path.stat().st_size
        except OSError:
            self._offset = 0
        if self.confirms:
            self._thread = threading.Thread(target=self._run, daemon=True)
            self._thread.start()
        return self.result

    def __exit__(self, *exc) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=2)

    def _run(self) -> None:
        pending = ""
        while not self._stop.wait(self.stand_in.poll_s):
            try:
                with open(self.stand_in.log_path, errors="replace") as f:
                    f.seek(self._offset)
                    chunk = f.read()
                    self._offset = f.tell()
            except OSError:
                continue
            pending += chunk
            *lines, pending = pending.split("\n")
            for line in lines:
                self.consider(line)

    def consider(self, line: str) -> None:
        parsed = parse_awaiting(line)
        if not parsed or parsed[0] in self._seen:
            return
        plan, steps = parsed
        self._seen.add(plan)
        if expected(steps, self.confirms):
            self.stand_in.press()
            self.result.presses += 1
        else:
            self.result.declined.append(line.split(": ", 1)[-1][:300])
