"""Session-local evidence from physical cursor ticks. Never retain raw AX nodes."""

from collections import Counter
from dataclasses import dataclass, field

FRUSTRATED_ON = 0.75
FRUSTRATED_OFF = 0.60
RECENT_SECONDS = 30
SIGNAL_KINDS = {
    "blocked_press": "blocked",
    "repeat_press": "frustrated",
    "undo": "frustrated",
    "hover": "lost",
    "app_switch": "lost",
}


@dataclass(frozen=True)
class Element:
    role: str
    name: str
    disabled: bool

    @classmethod
    def from_node(cls, node):
        if node:
            return cls(
                node["role"], node.get("title") or node.get("description") or "", node.get("enabled") is False
            )
        return None

    def describe(self):
        return f"“{self.name or self.role}”" + (" (disabled)" if self.disabled else "")


@dataclass
class StuckEpisode:
    bundle_id: str
    window: str | None
    start: float
    end: float | None = None
    pressed: Element | None = None
    cursor: Element | None = None
    visits: Counter = field(default_factory=Counter)
    strengths: Counter = field(default_factory=Counter)

    def observe(self, tick, pressed):
        if pressed:
            self.pressed = pressed
        cursor = Element.from_node(tick.get("ax_node_under_cursor"))
        if cursor:
            key = (cursor.role, cursor.name)
            if not self.cursor or key != (self.cursor.role, self.cursor.name):
                self.visits[key] += 1
        self.cursor = cursor
        self.strengths.update(tick.get("frustration_signals", {}))

    @property
    def dominant(self):
        signal = max(SIGNAL_KINDS, key=self.strengths.__getitem__)
        return signal if self.strengths[signal] else None

    @property
    def kind(self):
        return SIGNAL_KINDS.get(self.dominant, "unknown")

    def context(self, now):
        data = {
            "kind": self.kind,
            "dominant_signal": self.dominant,
            "window": self.window,
            "ongoing": self.end is None,
            "seconds_ago": round(now - self.end) if self.end is not None else 0,
            "duration_seconds": round((now if self.end is None else self.end) - self.start),
            "most_visited": [
                {"role": role, "name": name, "visits": count}
                for (role, name), count in self.visits.most_common(3)
            ],
        }
        for key, element in (("pressed", self.pressed), ("under_cursor", self.cursor)):
            if element:
                data[key] = {"role": element.role, "name": element.name, "disabled": element.disabled}
        return data

    def memory_line(self, prompt, steps, success):
        point = self.pressed or self.cursor
        revisited = [(name or role) for (role, name), n in self.visits.most_common(2) if n > 1]
        if self.kind == "lost" and revisited:
            where = "returning to " + " and ".join(f"“{name}”" for name in revisited)
        elif point:
            where = "at " + point.describe()
        elif self.visits:
            (role, name), _ = self.visits.most_common(1)[0]
            where = f"at “{name or role}”"
        else:
            where = f"in “{self.window or self.bundle_id}”"
        line = f"For “{prompt.rstrip('.')}”, the user seemed stuck {where}"
        last = next((s for s in reversed(steps) if s["ok"]), None)
        if success and last:
            label = (
                "typing in the focused field"
                if last["action"] == "type"
                else last.get("label") or last["action"]
            )
            line += f" and finished with “{label}”"
        return line + "."


class StuckTracker:
    def __init__(self):
        self.open = None
        self.frustrated = False
        self.closed = {}
        self.location = None
        self.last_press = None
        self.carried_press = None

    def update(self, tick, now):
        location = (tick["bundle_id"], tick.get("window_title"))
        score = tick["frustration_score"]
        self.frustrated = score >= (FRUSTRATED_OFF if self.frustrated else FRUSTRATED_ON)
        pressed = Element.from_node(tick.get("pressed_node"))
        if location != self.location:
            # A daemon tick can repeat the previous window's last physical press for 12 s.
            self.carried_press = self.last_press
        if pressed != self.carried_press:
            self.carried_press = None
        self.last_press = pressed
        self.closed = {app: e for app, e in self.closed.items() if now - e.end <= RECENT_SECONDS}
        if self.open and (not self.frustrated or location != self.location):
            self.open.end = now
            self.closed[self.open.bundle_id] = self.open
            self.open = None
        self.location = location
        if self.open is None and score >= FRUSTRATED_ON:
            self.open = StuckEpisode(*location, now)
        if self.open:
            self.open.observe(tick, pressed if pressed != self.carried_press else None)

    def recent(self, bundle_id, now):
        if self.open and self.open.bundle_id == bundle_id:
            return self.open
        episode = self.closed.get(bundle_id)
        if episode and now - episode.end <= RECENT_SECONDS:
            return episode
        return None


def help_only(prompt):
    return " ".join(prompt.casefold().split()).strip(" .?!") in {
        "",
        "help",
        "help me",
        "please help",
        "please help me",
        "can you help",
        "can you help me",
        "what now",
        "stuck",
        "i'm stuck",
        "i’m stuck",
        "i am stuck",
    }


def element_names(context):
    elements = [context.get("pressed"), context.get("under_cursor"), *context["most_visited"]]
    return list(dict.fromkeys(e["name"] for e in elements if e and e["name"]))
