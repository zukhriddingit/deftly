"""One model of the drift sandboxes, used by the server (to build the page's view), the simulated
daemon (to answer observations and apply steps) and the runner (expected end state, targets).

Everything comes from `drift_sandboxes/<name>/spec.json`:

* `resolve_view(spec, drift)` applies a drift type and returns the *view*: the concrete list of
  regions, texts, interactive elements (with their DOM id, accessible name and frame in viewport
  points) and the optional blocking popup. The page (`static/sandbox.js`) renders exactly this view,
  fetched from `/<name>/view.json?drift=...`, so the page and the simulation cannot disagree about
  ids, labels or positions.
* `SandboxModel(view)` is the interaction state machine. `static/sandbox.js` contains a line-by-line
  port (`HandiworkModel`); `tests/test_js_conformance.py` runs both on the same operations and
  compares the results.

Frames are viewport coordinates in CSS pixels, which equal points at 100 % browser zoom.
"""

from __future__ import annotations

import copy
import hashlib
import json
import re
from pathlib import Path
from typing import Any

SANDBOX_ROOT = Path(__file__).resolve().parent
SANDBOX_NAMES = ("settings", "exporter", "modal_form", "toolbar_editor", "wizard")

DRIFT_TYPES = ("none", "moved", "renamed", "renamed_id", "popup", "combined")
DRIFT_ALIASES = {"1": "combined", "true": "combined", "": "none", "0": "none"}
DRIFT_FLAGS: dict[str, frozenset[str]] = {
    "none": frozenset(),
    "moved": frozenset({"moved"}),
    "renamed": frozenset({"renamed"}),
    "renamed_id": frozenset({"renamed", "renamed_id"}),
    "popup": frozenset({"popup"}),
    "combined": frozenset({"moved", "renamed", "renamed_id", "popup"}),
}
INTERACTIVE_KINDS = ("button", "checkbox", "radio", "text")
POPUP_TRIGGERS = ("on_load", "after_first_click")
CAPTION_GAP = 22  # caption text sits this many points above a text field


def normalize_drift(value: str | None) -> str:
    v = "none" if value is None else str(value).strip().lower()
    v = DRIFT_ALIASES.get(v, v)
    if v not in DRIFT_TYPES:
        raise ValueError(
            f"unknown drift {value!r}; expected one of {', '.join(DRIFT_TYPES)} (or 1 for combined)"
        )
    return v


def load_spec(name: str, root: Path = SANDBOX_ROOT) -> dict[str, Any]:
    if name not in SANDBOX_NAMES and not (root / name / "spec.json").exists():
        raise KeyError(f"unknown sandbox {name!r}")
    return json.loads((root / name / "spec.json").read_text())


def load_all_specs(root: Path = SANDBOX_ROOT) -> dict[str, dict[str, Any]]:
    return {n: load_spec(n, root) for n in SANDBOX_NAMES}


def fill(text: str, values: dict[str, Any]) -> str:
    """Replace {name} placeholders with values[name]; unknown names are left as they are."""
    return re.sub(r"\{(\w+)\}", lambda m: str(values.get(m.group(1), m.group(0))), text)


def task_prompt(spec: dict) -> str:
    return fill(spec["prompt"], spec.get("parameters", {}))


def task_steps(spec: dict) -> list[dict]:
    """The scripted solution with parameters substituted."""
    params = spec.get("parameters", {})
    out = []
    for s in spec["steps"]:
        s = dict(s)
        if s.get("text") is not None:
            s["text"] = fill(s["text"], params)
        out.append(s)
    return out


def target_ids(spec: dict) -> list[str]:
    return [s["target"] for s in spec["steps"] if s.get("target")]


def expected_state(spec: dict) -> dict[str, Any]:
    params = spec.get("parameters", {})
    return {k: fill(v, params) if isinstance(v, str) else v for k, v in spec["expected_state"].items()}


def drifted_id(sandbox: str, element_id: str) -> str:
    """Opaque generated id used by renamed_id, like a framework that hashes its class/id names."""
    return "el-" + hashlib.sha1(f"{sandbox}:{element_id}".encode()).hexdigest()[:8]


def _merged_when(*conds: dict | None) -> dict:
    out: dict = {}
    for c in conds:
        out.update(c or {})
    return out


def resolve_view(spec: dict, drift: str | None = "none") -> dict[str, Any]:
    """Apply a drift type to a sandbox spec and return the concrete view (see module docstring)."""
    drift = normalize_drift(drift)
    flags = DRIFT_FLAGS[drift]
    moved, renamed, renamed_id = "moved" in flags, "renamed" in flags, "renamed_id" in flags
    name = spec["name"]

    regions = []
    region_when: dict[str, dict] = {}
    for r in spec.get("regions", []):
        frame = r.get("moved_frame") if moved and r.get("moved_frame") else r["frame"]
        region_when[r["key"]] = r.get("visible_when") or {}
        regions.append(
            {
                "key": r["key"],
                "label": r.get("label"),
                "frame": dict(frame),
                "visible_when": dict(region_when[r["key"]]),
                "style": r.get("style", "panel"),
            }
        )

    texts = []
    for t in spec.get("texts", []):
        frame = t.get("moved_frame") if moved and t.get("moved_frame") else t["frame"]
        texts.append(
            {
                "key": t["key"],
                "text": t["text"],
                "frame": dict(frame),
                "style": t.get("style", "body"),
                "region": t.get("region"),
                "visible_when": _merged_when(region_when.get(t.get("region"), {}), t.get("visible_when")),
                # The text the prompt calls "the selected text": shown selected, and the page's
                # bold/italic/underline states show on it (full-haiku-39: with neither, Haiku saw
                # no effect of Bold and kept trying until the step limit).
                "selected": bool(t.get("selected")),
            }
        )

    tables = []
    for tb in spec.get("tables", []):
        frame = tb.get("moved_frame") if moved and tb.get("moved_frame") else tb["frame"]
        tables.append(
            {
                "key": tb["key"],
                "label": tb.get("label"),
                "frame": dict(frame),
                "columns": tb["columns"],
                "rows": tb["rows"],
                "region": tb.get("region"),
                "visible_when": _merged_when(region_when.get(tb.get("region"), {}), tb.get("visible_when")),
            }
        )

    elements = []
    for e in spec["elements"]:
        frame = e.get("moved_frame") if moved and e.get("moved_frame") else e["frame"]
        label = e.get("renamed_label") if renamed and e.get("renamed_label") else e["label"]
        el = {
            "key": e["id"],
            "dom_id": drifted_id(name, e["id"]) if renamed_id else e["id"],
            "kind": e["kind"],
            "label": label,
            "frame": dict(frame),
            "region": e.get("region"),
            "visible_when": _merged_when(region_when.get(e.get("region"), {}), e.get("visible_when")),
            "bind": e.get("bind"),
            "value": e.get("value"),
            "on_click": copy.deepcopy(e.get("on_click") or {}),
            "placeholder": e.get("placeholder"),
        }
        elements.append(el)
        if e["kind"] == "text":
            f = el["frame"]
            texts.append(
                {
                    "key": f"{e['id']}__caption",
                    "text": label,
                    "style": "caption",
                    "region": e.get("region"),
                    "frame": {"x": f["x"], "y": f["y"] - CAPTION_GAP, "w": f["w"], "h": 18},
                    "visible_when": dict(el["visible_when"]),
                    "selected": False,
                }
            )

    popup = None
    if "popup" in flags and spec.get("popup"):
        p = spec["popup"]
        popup = {
            "key": p["id"],
            "dom_id": p["id"],
            "title": p["title"],
            "body": p["body"],
            "trigger": p["trigger"],
            "frame": dict(p["frame"]),
            "buttons": [
                {
                    "key": b["id"],
                    "dom_id": b["id"],
                    "label": b["label"],
                    "frame": dict(b["frame"]),
                    "dismiss": bool(b.get("dismiss", True)),
                }
                for b in p["buttons"]
            ],
        }

    return {
        "sandbox": name,
        "drift": drift,
        "drift_flags": sorted(flags),
        "title": spec["title"],
        "page_title": spec["page_title"],
        "accent": spec.get("accent", "#2a78d6"),
        "viewport": dict(spec["viewport"]),
        "initial_state": copy.deepcopy(spec["initial_state"]),
        "regions": regions,
        "texts": texts,
        "tables": tables,
        "elements": elements,
        "popup": popup,
        "targets": target_ids(spec),
    }


def contains(frame: dict, x: float, y: float) -> bool:
    return frame["x"] <= x <= frame["x"] + frame["w"] and frame["y"] <= y <= frame["y"] + frame["h"]


def center(frame: dict) -> tuple[float, float]:
    return frame["x"] + frame["w"] / 2, frame["y"] + frame["h"] / 2


BACKDROP = "__backdrop__"
DIALOG = "__dialog__"


class SandboxModel:
    """Interaction state machine of one sandbox page under one drift setting.

    Keep this in step with `HandiworkModel` in static/sandbox.js (the conformance test enforces it).
    """

    def __init__(self, view: dict[str, Any]):
        self.view = view
        self.state: dict[str, Any] = copy.deepcopy(view["initial_state"])
        self.elements = {e["key"]: e for e in view["elements"]}
        self.popup = view.get("popup")
        self.popup_status = "hidden"
        if self.popup and self.popup["trigger"] == "on_load":
            self.popup_status = "shown"
        self.focus: str | None = None
        self.focus_before_popup: str | None = None
        self.select_all = False
        self.beacons: list[dict[str, Any]] = []
        self.clicks = 0

    # ----- queries -------------------------------------------------------------------------
    def is_visible(self, item: dict) -> bool:
        return all(self.state.get(k) == v for k, v in (item.get("visible_when") or {}).items())

    def popup_shown(self) -> bool:
        return self.popup is not None and self.popup_status == "shown"

    def visible_elements(self) -> list[dict]:
        return [e for e in self.view["elements"] if self.is_visible(e)]

    def public_state(self) -> dict[str, Any]:
        return copy.deepcopy(self.state)

    def render_text(self, text: str) -> str:
        return fill(text, self.state)

    def layout(self) -> dict[str, dict]:
        """Frames of every interactive element currently on screen, keyed by canonical key."""
        out = {e["key"]: dict(e["frame"]) for e in self.visible_elements()}
        if self.popup_shown():
            for b in self.popup["buttons"]:
                out[b["key"]] = dict(b["frame"])
        return out

    def hit_test(self, x: float, y: float) -> str | None:
        """Key of what a click at viewport point (x, y) lands on. With the popup open, anything
        outside the dialog is its backdrop and the dialog body itself is inert."""
        if self.popup_shown():
            for b in self.popup["buttons"]:
                if contains(b["frame"], x, y):
                    return b["key"]
            return DIALOG if contains(self.popup["frame"], x, y) else BACKDROP
        for e in reversed(self.visible_elements()):
            if contains(e["frame"], x, y):
                return e["key"]
        return None

    # ----- actions -------------------------------------------------------------------------
    def _apply(self, effect: dict) -> None:
        self.state.update(copy.deepcopy(effect.get("set") or {}))
        if effect.get("beacon"):
            self.beacons.append(self.public_state())

    def click_key(self, key: str) -> bool:
        """Activate an element by key. Returns False when the click does nothing."""
        if self.popup_shown():
            for b in self.popup["buttons"]:
                if b["key"] == key and b["dismiss"]:
                    self.popup_status = "dismissed"
                    self.focus = self.focus_before_popup
                    return True
            return False
        el = self.elements.get(key)
        if el is None or not self.is_visible(el):
            return False
        self.focus = key
        self.select_all = False
        kind = el["kind"]
        if kind == "checkbox":
            self.state[el["bind"]] = not bool(self.state.get(el["bind"]))
        elif kind == "radio":
            self.state[el["bind"]] = el["value"]
        if kind != "text":
            self._apply(el.get("on_click") or {})
        self.clicks += 1
        if self.popup and self.popup["trigger"] == "after_first_click" and self.popup_status == "hidden":
            self.focus_before_popup = self.focus
            self.focus = None
            self.popup_status = "shown"
        return True

    def click_at(self, x: float, y: float) -> str | None:
        """Click at a viewport point. Returns the key that was activated, or None."""
        hit = self.hit_test(x, y)
        if hit is None or hit in (BACKDROP, DIALOG):
            return None
        return hit if self.click_key(hit) else None

    def _focused_text(self) -> dict | None:
        if self.popup_shown() or self.focus is None:
            return None
        el = self.elements.get(self.focus)
        if el is None or el["kind"] != "text" or not self.is_visible(el):
            return None
        return el

    def set_text(self, key: str, value: str) -> None:
        """What the page does on an `input` event: the field's full value becomes the state."""
        el = self.elements.get(key)
        if el is not None and el["kind"] == "text":
            self.state[el["bind"]] = value

    def type_text(self, text: str) -> bool:
        el = self._focused_text()
        if el is None:
            return False
        current = "" if self.select_all else str(self.state.get(el["bind"]) or "")
        self.select_all = False
        self.set_text(el["key"], current + text)
        return True

    def press_key(self, key: str | None, modifiers: list[str] | None = None) -> bool:
        key = (key or "").lower()
        mods = set(modifiers or [])
        if self.popup_shown():
            return False  # the dialog has focus itself; Escape is suppressed by the page
        el = self.elements.get(self.focus) if self.focus else None
        if el is not None and not self.is_visible(el):
            el = None
        if el is not None and el["kind"] == "text":
            if key == "a" and mods == {"cmd"}:
                self.select_all = True
                return True
            if key == "delete" and not mods:
                cur = str(self.state.get(el["bind"]) or "")
                self.set_text(el["key"], "" if self.select_all else cur[:-1])
                self.select_all = False
                return True
        if el is not None and el["kind"] != "text" and key in ("return", "space") and not mods:
            return self.click_key(el["key"])
        if key == "tab" and mods <= {"shift"}:
            order = [e["key"] for e in self.visible_elements()]
            if not order:
                return False
            if self.focus in order:
                i = order.index(self.focus) + (-1 if "shift" in mods else 1)
            else:
                i = -1 if "shift" in mods else 0
            self.focus = order[i % len(order)]
            self.select_all = False
            return True
        return False


# ----- spec checks (used by tests and by the server at start-up) -----------------------------
def _overlap(a: dict, b: dict) -> bool:
    return (
        a["x"] < b["x"] + b["w"]
        and b["x"] < a["x"] + a["w"]
        and a["y"] < b["y"] + b["h"]
        and b["y"] < a["y"] + a["h"]
    )


def _compatible(w1: dict, w2: dict) -> bool:
    return all(w2.get(k, v) == v for k, v in w1.items())


def node_name(node: dict) -> str | None:
    """A node's accessible name: title, or description when title is empty (the core's rule)."""
    return node.get("title") or node.get("description") or None


def mock_match(nodes: list[dict], target: dict) -> dict | None:
    """The mock provider's documented matching rule (mock_script.schema.json#/$defs/target):
    identifier first (exact), then name exact, then case-insensitive containment either way,
    optionally narrowed by role. The name is title, or description when title is empty. Used to
    prove every target stays reachable after each drift."""
    role = target.get("role")
    cands = [n for n in nodes if role is None or n.get("role") == role]
    ident, title = target.get("identifier"), target.get("title")
    if ident:
        for n in cands:
            if n.get("identifier") == ident:
                return n
    if title:
        for n in cands:
            if node_name(n) == title:
                return n
        t = title.lower()
        for n in cands:
            nt = (node_name(n) or "").lower()
            if nt and (t in nt or nt in t):
                return n
    return None


def check_spec(spec: dict) -> list[str]:
    """Structural problems in a spec. An empty list means the sandbox is usable."""
    out: list[str] = []
    for key in (
        "name",
        "title",
        "page_title",
        "task_id",
        "prompt",
        "parameters",
        "viewport",
        "initial_state",
        "expected_state",
        "steps",
        "elements",
        "target_ids",
    ):
        if key not in spec:
            out.append(f"missing key {key}")
    if out:
        return out
    vw, vh = spec["viewport"]["w"], spec["viewport"]["h"]
    ids = [e["id"] for e in spec["elements"]]
    if len(set(ids)) != len(ids):
        out.append("duplicate element ids")
    by_id = {e["id"]: e for e in spec["elements"]}
    if spec["target_ids"] != target_ids(spec):
        out.append("target_ids does not match the click targets of steps, in order")
    n_steps = len(spec["steps"])
    if not 3 <= n_steps <= 5:
        out.append(f"task has {n_steps} steps; the spec asks for 3 to 5")
    if not any(by_id.get(t, {}).get("kind") == "text" for t in target_ids(spec)):
        out.append("task has no text field")
    for s in spec["steps"]:
        if s["action"] not in ("click", "type"):
            out.append(f"unsupported step action {s['action']}")
        if s.get("target") and s["target"] not in by_id:
            out.append(f"step target {s['target']} is not an element")
    for e in spec["elements"]:
        if e["kind"] not in INTERACTIVE_KINDS:
            out.append(f"{e['id']}: unknown kind {e['kind']}")
        if e["kind"] in ("checkbox", "radio", "text") and not e.get("bind"):
            out.append(f"{e['id']}: {e['kind']} needs bind")
        for fk in ("frame", "moved_frame"):
            f = e.get(fk)
            if f and not (0 <= f["x"] and 0 <= f["y"] and f["x"] + f["w"] <= vw and f["y"] + f["h"] <= vh):
                out.append(f"{e['id']}.{fk} is outside the viewport")
    for t in target_ids(spec):
        e = by_id.get(t, {})
        if not e.get("moved_frame") or not e.get("renamed_label"):
            out.append(f"target {t} needs moved_frame and renamed_label")
    p = spec.get("popup")
    if not p:
        out.append("missing popup")
    else:
        if p["trigger"] not in POPUP_TRIGGERS:
            out.append(f"popup trigger {p['trigger']}")
        if not any(b.get("dismiss", True) for b in p["buttons"]):
            out.append("popup has no dismiss button")
    # no two simultaneously visible elements may overlap, in either layout
    for fk in ("frame", "moved_frame"):
        els = spec["elements"]
        regions = {r["key"]: r.get("visible_when") or {} for r in spec.get("regions", [])}
        for i, a in enumerate(els):
            for b in els[i + 1 :]:
                wa = _merged_when(regions.get(a.get("region")), a.get("visible_when"))
                wb = _merged_when(regions.get(b.get("region")), b.get("visible_when"))
                fa, fb = a.get(fk) or a["frame"], b.get(fk) or b["frame"]
                if _compatible(wa, wb) and _compatible(wb, wa) and _overlap(fa, fb):
                    out.append(f"{a['id']} and {b['id']} overlap in {fk}")
    return out
