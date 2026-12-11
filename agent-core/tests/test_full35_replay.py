"""Offline regressions from full-haiku-35."""

import copy
import json

import pytest
from test_full13_replay import Toggle, dispatched, toggle_ui
from test_service import Daemon, element_at, send

from handiwork_core.compiler.skill_compiler import Trace, compile_trace, compress
from handiwork_core.grounding.hybrid_grounder import Target, center, fractions, nodes, table
from handiwork_core.runner import HYBRID
from handiwork_core.vlm.mock import MockProvider


def node(idx, role, frame, parent=-1, **fields):
    x, y, w, h = frame
    return {"idx": idx, "parent": parent, "role": role, "frame": {"x": x, "y": y, "w": w, "h": h}} | fields


def vscode(*extra, title="vscode_nav", focus_editor=False):
    tree = [
        node(0, "AXWindow", (0, 30, 1024, 680), title=title),
        node(1, "AXButton", (450, 40, 125, 18), 0, title="Open Quick Access"),
        node(2, "AXGroup", (309, 66, 458, 611), 0, title="Editor Group 1 (empty)", focused=focus_editor),
        node(3, "AXTextArea", (780, 600, 230, 60), 0, title="Chat Input", focused=not focus_editor),
        *extra,
    ]
    return {
        "bundle_id": "com.microsoft.VSCode",
        "window_title": title,
        "window_frame": {"x": 0, "y": 30, "w": 1024, "h": 680},
        "ax_tree_json": {"nodes": tree},
    }


def palette(value=None):
    field = node(10, "AXTextField", (220, 44, 586, 23), 0, title="Search files by name", focused=True)
    if value is None:
        return vscode(field)
    field["value"] = value
    row = node(11, "AXStaticText", (219, 74, 588, 22), 0, value="target_module.py src/app/core")
    name = node(12, "AXStaticText", (250, 78, 116, 15), 11, value="target_module.py")
    return vscode(field, row, name)


def opened():
    tab = node(20, "AXRadioButton", (309, 66, 166, 31), 0, subrole="AXTabButton", title="target_module.py")
    return vscode(tab, title="target_module.py — vscode_nav")


def quick_open_learning():
    """The learning run of run-20261127-3e47e4e1f7: a miss below the result, then the same three
    steps again from the starting screen (only focus moved), this time on the row."""
    start, missed = vscode(), vscode(focus_editor=True)
    button = start["ax_tree_json"]["nodes"][1]
    open_qa = {"action": "click", "label": "Open Quick Access"}
    typing = {"action": "type", "label": "Search files by name field", "text": "target_module.py"}
    result = {"action": "click", "label": "target_module.py src/app/core"}
    steps = [
        (open_qa, start, Target(512.5, 49.0, button, "ax"), palette()),
        (typing, palette(), Target(), palette("target_module.py")),
        (result, palette("target_module.py"), Target(512.0, 213.6, None, "vlm"), missed),
        (open_qa, missed, Target(512.5, 49.0, missed["ax_tree_json"]["nodes"][1], "ax"), palette()),
        (typing, palette(), Target(), palette("target_module.py")),
        (result, palette("target_module.py"), Target(344.1, 85.1, None, "vlm"), opened()),
    ]
    entries = []
    for action, before, target, after in steps:
        entry = Trace(dict(action), before, target)
        entry.after = after
        entries.append(entry)
    return entries


def test_a_first_attempt_redone_from_the_same_screen_is_dropped():
    entries = quick_open_learning()
    kept = compress(entries)
    assert kept == entries[3:]
    skill, _ = compile_trace("dense_vscode_quick_open", "Open target_module.py", entries)
    assert [s["label"] for s in skill["steps"]] == [
        "Open Quick Access",
        "Search files by name field",
        "target_module.py src/app/core",
    ]
    click = skill["steps"][-1]
    # The tab that appeared under the point is what the click opened, not what it clicked.
    assert not click["ax_selector"]
    assert click["relative_window_xy"]


def test_an_attempt_that_changed_the_screen_is_kept():
    entries = quick_open_learning()
    # The first click opened something: the retry starts from a different screen.
    changed = copy.deepcopy(entries[3].observation)
    changed["window_title"] = "other.py — vscode_nav"
    entries[3].observation = changed
    assert compress(entries) == entries
    # Steps that only resemble each other are not a retry.
    entries = quick_open_learning()
    entries[4].action["text"] = "other_module.py"
    assert compress(entries) == entries
    # The daemon's hashes, where both are known, must agree too.
    entries = quick_open_learning()
    entries[0].before_hash, entries[3].before_hash = "start", "changed"
    assert compress(entries) == entries
    entries[3].before_hash = "start"
    assert compress(entries) == entries[3:]


def test_a_tree_read_before_a_sheet_still_adopts_the_control_after():
    """The fix-1 rule holds where the earlier tree showed nothing the label reads."""
    entries = quick_open_learning()
    last = entries[-1]
    last.observation = vscode()  # stale: the palette and its row are not in this read
    skill, _ = compile_trace("t", "t", [last])
    selector = skill["steps"][0]["ax_selector"]
    assert (selector["role"], selector["title"]) == ("AXRadioButton", "target_module.py")


# --- A checkbox click that raises a dialog (settings sandbox, combined drift) ----------------------





class PopupToggle(Toggle):
    """The sandbox's "Session expiring" dialog: it opens on the first click and hides the page."""

    armed = False  # the drifted page: the dialog opens on the first click
    swallow = False  # the dialog opens before the click lands, so the checkbox keeps its state
    shown = False

    def snapshot(self):
        obs = super().snapshot()
        if self.shown:
            root = nodes(obs)[0]
            sheet = {"idx": 30, "parent": 0, "role": "AXSheet", "title": "Session expiring",
                     "frame": {"x": -440, "y": 80, "w": 200, "h": 90}}
            stay = {"idx": 31, "parent": 30, "role": "AXButton", "title": "Stay signed in",
                    "frame": {"x": -400, "y": 130, "w": 120, "h": 30}}
            obs["ax_tree_json"]["nodes"] = [root, sheet, stay]
        return obs

    def act(self, p):
        if self.shown:
            if (p["x"], p["y"]) == (-340, 145):
                self.shown = False
                return True
            return False
        if self.armed and (p["x"], p["y"]) == center(nodes(self.obs)[1]["frame"]):
            self.armed, self.shown = False, True
            if self.swallow:
                return True
        return super().act(p)


def popup_model(monkeypatch, answer, observation):
    monkeypatch.setenv("HANDIWORK_MEMORY", "off")
    frame = observation["window_frame"]
    control = nodes(observation)[1]
    purposes = []

    def click(label, x, y, **extra):
        nx, ny = fractions(frame, x, y)
        return answer | {"action": "click", "label": label, "ax_id": None, "x": nx, "y": ny} | extra

    async def complete(self, request, model, usage):
        ctx = request.context
        purposes.append(ctx["purpose"])
        if ctx["purpose"] == "heal" and any(n["role"] == "AXSheet" for n in nodes(ctx["observation"])):
            response = click("Stay signed in", -340, 145, dismiss=True)
        elif ctx["purpose"] == "heal" or ctx["steps_completed"] == 0:
            response = click(control["title"], *center(control["frame"]))
        else:
            response = answer | {"action": None, "done": True, "ax_id": None}
        return json.dumps(response)

    monkeypatch.setattr(MockProvider, "complete", complete)
    return purposes


@pytest.mark.parametrize("swallow", [False, True])
def test_a_dialog_raised_by_a_repaired_checkbox_click_is_dismissed(
    client, observation, monkeypatch, answer, swallow
):
    control, label = toggle_ui(observation)
    purposes = popup_model(monkeypatch, answer, observation)
    d = PopupToggle(observation)
    with client.websocket_connect("/ws") as ws:
        assert d.run(client, ws)["compiled"] and d.checked
        # Combined drift: the checkbox is renamed and the first click raises the dialog.
        control.update(title="Email notification", identifier="new-email")
        label["value"] = "Email notification"
        d.reset()
        d.checked, d.armed, d.swallow = False, True, swallow
        result = d.run(client, ws, selector_signals=["ax"], allow_heal=True)
        assert result["ok"] and d.checked and not d.shown, result
        assert purposes[-2:] == ["heal", "heal"]  # the repair, then the dismissal
        assert result["telemetry"]["vlm_calls"] == 2
        # Clicked once, plus once more when the dialog took the click.
        assert sum(p["x"] == center(control["frame"])[0] for p in dispatched(d)) == 1 + swallow
        # The repaired selector and the saved dismissal replay the same page with no model call.
        d.reset()
        d.checked, d.armed, d.swallow = False, True, swallow
        again = d.run(client, ws, selector_signals=["ax"], allow_heal=True)
    assert again["ok"] and d.checked and not d.shown, again
    assert again["telemetry"]["vlm_calls"] == 0


# --- A click on another menu's title while a menu is open (Preview, Tools after File) --------------



TITLES = {"File": (-460, 40), "Tools": (-410, 50)}


class Menus(Daemon):
    """Preview in the VM: with a menu open, a click on another menu's title closes the open menu
    and opens nothing; Escape closes it; a click with no menu open opens that menu."""

    def reset(self):
        super().reset()
        self.open = None
        self.adjusted = False

    def snapshot(self):
        obs = copy.deepcopy(self.obs)
        root = nodes(obs)[0]
        tree = [root]
        for i, (title, (x, w)) in enumerate(TITLES.items()):
            tree.append(node(50 + i, "AXMenuBarItem", (x, 0, w, 22), 0, title=title))
        if self.open:
            bar = 50 + list(TITLES).index(self.open)
            x = TITLES[self.open][0]
            tree.append(node(60, "AXMenu", (x, 22, 200, 60), bar))
            names = ["Export…", "Print…"] if self.open == "File" else ["Show Inspector", "Adjust Size…"]
            tree += [
                node(61 + k, "AXMenuItem", (x, 24 + 22 * k, 200, 22), 60, title=t)
                for k, t in enumerate(names)
            ]
        if self.adjusted:
            tree.append(node(70, "AXStaticText", (-460, 120, 100, 20), 0, value="Adjusted"))
        obs["ax_tree_json"]["nodes"] = tree
        return obs

    def act(self, p):
        if p["action"] == "hotkey":
            if p.get("key") == "escape":
                self.open = None
            return True
        hit = element_at(self.snapshot(), p["x"], p["y"])
        if hit is None:
            return False
        if hit["role"] == "AXMenuBarItem":
            self.open = None if self.open else hit["title"]
        elif hit.get("title") == "Adjust Size…":
            self.open, self.adjusted = None, True
        else:
            self.open = None
        return True


def menu_model(monkeypatch, answer, titles):
    monkeypatch.setenv("HANDIWORK_MEMORY", "off")

    async def complete(self, request, model, usage):
        ctx = request.context
        if ctx["steps_completed"] == len(titles):
            return json.dumps(answer | {"action": None, "done": True, "ax_id": None})
        marks = table(ctx["observation"])
        want = titles[ctx["steps_completed"]]
        ax_id = next(i for i, n in marks.items() if n.get("title") == want)
        return json.dumps(answer | {"action": "click", "label": want, "ax_id": ax_id})

    monkeypatch.setattr(MockProvider, "complete", complete)


def test_a_click_on_another_menus_title_closes_the_open_menu_first(
    client, observation, monkeypatch, answer
):

    menu_model(monkeypatch, answer, ["File", "Tools", "Adjust Size…"])
    d = Menus(observation)
    with client.websocket_connect("/ws") as ws:
        result = d.run(client, ws, arm=HYBRID)
    assert result["ok"] and d.adjusted, result
    sent = [(p["action"], p.get("label"), p.get("key")) for p in dispatched(d)]
    assert [(a, k) for a, _, k in sent] == [
        ("click", None),
        ("hotkey", "escape"),
        ("click", None),
        ("click", None),
    ]
    previews = [m["payload"]["steps"] for m in d.messages if m["type"] == "flight_path_preview"]
    # The Escape and the click it serves were approved together.
    assert any([s["action"] for s in steps] == ["hotkey", "click"] for steps in previews)
    assert result["telemetry"]["vlm_calls"] == 4


def test_a_click_on_the_open_menus_own_title_is_sent_as_is(client, observation, monkeypatch, answer):
    menu_model(monkeypatch, answer, ["File", "File", "Tools", "Adjust Size…"])
    d = Menus(observation)
    with client.websocket_connect("/ws") as ws:
        result = d.run(client, ws, arm=HYBRID)
    assert result["ok"] and d.adjusted, result
    assert [p["action"] for p in dispatched(d)] == ["click"] * 4  # no Escape anywhere


# --- Review findings (Codex, on the first version of these fixes) ---------------------------------


def test_repeated_work_with_no_missed_click_is_kept():
    """A canvas the tree cannot see: two duplicates and two saves look like a retry, but both
    clicks hit their buttons, so nothing shows the first pair missed."""
    obs = vscode(node(5, "AXButton", (20, 40, 80, 20), 0, title="Duplicate"),
                 node(6, "AXButton", (110, 40, 60, 20), 0, title="Save"))
    dup, save = obs["ax_tree_json"]["nodes"][4:6]
    entries = []
    for _ in range(2):
        for label, button in (("Duplicate", dup), ("Save", save)):
            target = Target(*center(button["frame"]), button, "ax")
            entries.append(Trace({"action": "click", "label": label}, obs, target))
    assert compress(entries) == entries


def test_a_window_named_like_the_label_does_not_veto_the_control_found_after():
    window = node(0, "AXWindow", (100, 100, 400, 300), title="Export")
    stale = {"bundle_id": "com.example", "window_title": "Export",
             "window_frame": {"x": 100, "y": 100, "w": 400, "h": 300}, "ax_tree_json": {"nodes": [window]}}
    popup = node(1, "AXPopUpButton", (200, 200, 150, 22), 0, title="Export format")
    after = copy.deepcopy(stale)
    after["ax_tree_json"]["nodes"].append(popup)
    click = Trace({"action": "click", "label": "Export format"}, stale, Target(260, 210, None, "vlm"))
    click.after = after
    skill, _ = compile_trace("t", "t", [click])
    assert skill["steps"][0]["ax_selector"]["title"] == "Export format"


def menu_run(obs, arm=HYBRID, steps=0, max_steps=20):
    from handiwork_core.grounding.hybrid_grounder import move_for
    from handiwork_core.runner import Run

    run = Run(dict(arm=arm, task_id="menus", max_steps=max_steps), None, None, None)
    run.obs = obs
    run.result = {"steps": [{}] * steps}
    tools = next(n for n in nodes(obs) if n.get("title") == "Tools")
    move = move_for({"step_id": "s1", "action": "click", "label": "Tools"},
                    Target(*center(tools["frame"]), tools, "ax"), obs, steps + 1)
    return run, move


def menus_open(observation, web=False):
    d = Menus(observation)
    d.open = "File"
    obs = d.snapshot()
    if web:
        # Chrome Settings: the page's sidebar is a menu of its own, open all the time.
        d.open = None
        obs = d.snapshot()
        obs["ax_tree_json"]["nodes"] += [
            node(80, "AXWebArea", (-470, 40, 300, 160), 0, title="Settings"),
            node(81, "AXMenu", (-470, 40, 100, 100), 80),
            node(82, "AXMenuItem", (-470, 40, 100, 22), 81, title="Downloads"),
        ]
    return obs


def test_escape_only_for_an_open_native_menu_and_never_in_arm_a(observation):
    from handiwork_core.runner import PURE

    run, move = menu_run(menus_open(observation))
    assert run.menu_in_the_way(move).step["key"] == "escape"
    run, move = menu_run(menus_open(observation, web=True))
    assert run.menu_in_the_way(move) is None
    run, move = menu_run(menus_open(observation), arm=PURE)
    assert run.menu_in_the_way(move) is None


def test_the_last_step_is_not_spent_on_the_escape(observation):
    import asyncio

    from handiwork_core.contracts import CoreError

    run, move = menu_run(menus_open(observation), steps=19, max_steps=20)
    with pytest.raises(CoreError, match="MAX_STEPS"):
        asyncio.run(run.execute(move, "vlm", "ax"))  # no session: it must stop before any preview
    assert len(run.result["steps"]) == 19


class ReplacedPopup(PopupToggle):
    """Dismissing the first dialog opens a second one with a checkbox of the same name."""

    def snapshot(self):
        obs = super().snapshot()
        if getattr(self, "second", False):
            root, control = nodes(obs)[0], nodes(obs)[1]
            sheet = {"idx": 40, "parent": 0, "role": "AXSheet", "title": "Another notice",
                     "frame": {"x": -440, "y": 80, "w": 200, "h": 90}}
            twin = control | {"idx": 41, "parent": 40, "value": "0"}
            obs["ax_tree_json"]["nodes"] = [root, sheet, twin]
        return obs

    def act(self, p):
        if self.shown and (p["x"], p["y"]) == (-340, 145):
            self.shown, self.second = False, True
            return True
        if getattr(self, "second", False):
            self.clicked_twin = True
            return True
        return super().act(p)


def test_a_checkbox_is_not_rechecked_inside_a_dialog_that_replaced_the_first(
    client, observation, monkeypatch, answer
):
    control, label = toggle_ui(observation)
    popup_model(monkeypatch, answer, observation)
    d = ReplacedPopup(observation)
    with client.websocket_connect("/ws") as ws:
        assert d.run(client, ws)["compiled"] and d.checked
        d.reset()
        d.checked, d.armed, d.swallow = False, True, True
        result = d.run(client, ws, selector_signals=["ax"], allow_heal=True)
    assert not result["ok"] and result["error"] == "POSTCONDITION_FAILED"
    assert not getattr(d, "clicked_twin", False)


# --- Codex's second review ---------------------------------------------------------------------


class ClosingBoth(PopupToggle):
    """The checkbox sits in an Options sheet; dismissing the popup closes that sheet too, and the
    window behind it has a checkbox of the same name and identifier."""

    closed_all = False
    clicked_twin = False

    def snapshot(self):
        obs = super().snapshot()
        tree = nodes(obs)
        root = tree[0]
        if self.closed_all:
            twin = copy.deepcopy(nodes(self.obs)[1]) | {"idx": 60, "parent": 0, "value": "0",
                                                       "frame": {"x": -300, "y": 160, "w": 18, "h": 20}}
            obs["ax_tree_json"]["nodes"] = [root, twin]
        elif not self.shown:
            sheet = {"idx": 50, "parent": 0, "role": "AXSheet", "title": "Options",
                     "frame": {"x": -470, "y": 50, "w": 300, "h": 120}}
            for n in tree[1:]:
                n["parent"] = 50
            obs["ax_tree_json"]["nodes"] = [root, sheet, *tree[1:]]
        return obs

    def act(self, p):
        if self.shown and (p["x"], p["y"]) == (-340, 145):
            self.shown, self.closed_all = False, True
            return True
        if self.closed_all:
            self.clicked_twin = (p["x"], p["y"]) == (-291, 170)
            return False
        return super().act(p)


def test_a_checkbox_is_not_rechecked_after_its_own_sheet_closed(client, observation, monkeypatch, answer):
    toggle_ui(observation)
    popup_model(monkeypatch, answer, observation)
    d = ClosingBoth(observation)
    with client.websocket_connect("/ws") as ws:
        assert d.run(client, ws)["compiled"] and d.checked
        d.reset()
        d.checked, d.armed, d.swallow, d.closed_all = False, True, True, False
        result = d.run(client, ws, selector_signals=["ax"], allow_heal=True)
    assert not result["ok"]
    assert not d.clicked_twin


def test_an_unnamed_first_click_is_no_evidence_of_a_miss():
    """Codex: the first Duplicate hit a button known only by its identifier."""
    # Both buttons on one screen: the toolbar's icon (identifier only) and the menu's named one.
    obs = vscode(node(5, "AXButton", (20, 40, 80, 20), 0, title="Duplicate"),
                 node(6, "AXButton", (110, 40, 60, 20), 0, title="Save"),
                 node(7, "AXButton", (200, 40, 24, 20), 0, identifier="duplicate"))
    dup, save, unnamed = obs["ax_tree_json"]["nodes"][4:7]
    entries = []
    for first in (unnamed, dup):
        for label, button in (("Duplicate", first), ("Save", save)):
            target = Target(*center(button["frame"]), button, "ax")
            entries.append(Trace({"action": "click", "label": label}, obs, target))
    assert compress(entries) == entries


def test_a_named_row_under_the_click_vetoes_the_tab_it_opened():
    """Codex: a Finder-style row titled like the label, with no text child, opened its file."""
    before = vscode(node(30, "AXRow", (20, 120, 260, 22), 0, title="notes.py"))
    after = vscode(node(31, "AXRadioButton", (20, 112, 166, 31), 0, subrole="AXTabButton", title="notes.py"),
                   title="notes.py — vscode_nav")
    click = Trace({"action": "click", "label": "notes.py"}, before, Target(100, 130, None, "vlm"))
    click.after = after
    skill, _ = compile_trace("t", "t", [click])
    assert (skill["steps"][0]["ax_selector"] or {}).get("role") != "AXRadioButton"


class MovingMenus(Menus):
    """Escape also shifts the menu bar's titles by 50 points (an app whose title width changes)."""

    def reset(self):
        super().reset()
        self.shift = 0

    def snapshot(self):
        obs = super().snapshot()
        for n in nodes(obs):
            if n["role"] == "AXMenuBarItem":
                n["frame"] = n["frame"] | {"x": n["frame"]["x"] + self.shift}
        return obs

    def act(self, p):
        if p["action"] == "hotkey" and p.get("key") == "escape" and self.open:
            self.open, self.shift = None, 50
            return True
        return super().act(p)


def test_the_click_after_the_escape_goes_where_the_title_is_now(client, observation, monkeypatch, answer):
    menu_model(monkeypatch, answer, ["File", "Tools", "Adjust Size…"])
    d = MovingMenus(observation)
    with client.websocket_connect("/ws") as ws:
        result = d.run(client, ws, arm=HYBRID)
    assert result["ok"] and d.adjusted, result
    tools = [p for p in dispatched(d) if p["step_id"] == "s2"]  # the model's second step
    assert [p["x"] for p in tools] == [TITLES["Tools"][0] + 50 + TITLES["Tools"][1] / 2]


def test_the_open_menu_note_is_for_native_menus_only(observation):
    from handiwork_core.grounding.prompting import control_sections

    def note(obs):
        return any(s.startswith("A menu is open") for s in control_sections(obs))

    assert note(menus_open(observation))
    assert not note(menus_open(observation, web=True))


# --- A repeated shortcut whose effect does not show (check-2, Finder: Cmd+C twice) ---------------


class HashedMenus(Menus):
    """Reports a window hash, as the real daemon does; the clipboard is not in it."""

    def respond(self, ws, env):
        if env["type"] != "execute_step":
            return super().respond(ws, env)
        self.messages.append(env)
        p = env["payload"]
        ok = self.act(p)
        state = json.dumps([self.open, self.adjusted])
        result = dict(plan_id=p["plan_id"], step_id=p["step_id"], ok=ok, elapsed_ms=1, post_ax_hash=state,
                      error_code=None if ok else "ACTUATION_FAILED")
        send(ws, "execution_result", result, env["id"])


def test_a_repeated_shortcut_is_skipped_once_with_a_note(client, observation, monkeypatch, answer):
    monkeypatch.setenv("HANDIWORK_MEMORY", "off")
    copy_keys = {"action": "hotkey", "key": "c", "modifiers": ["cmd"], "ax_id": None, "label": None}
    # File opens and closes its menu (a known screen hash, as the click on draft.txt gave live).
    plan = ["File", "File", copy_keys, copy_keys, "Tools", "Adjust Size…"]
    prompts = []

    async def complete(self, request, model, usage):
        ctx = request.context
        if ctx["purpose"] == "verify_goal":
            return json.dumps({"observation": "not yet", "goal_achieved": False})
        prompts.append(request.prompt)
        if len(prompts) > len(plan):
            return json.dumps(answer | {"action": None, "done": True, "ax_id": None})
        step = plan[len(prompts) - 1]
        if isinstance(step, dict):
            return json.dumps(answer | step)
        marks = table(ctx["observation"])
        ax_id = next(i for i, n in marks.items() if n.get("title") == step)
        return json.dumps(answer | {"action": "click", "label": step, "ax_id": ax_id})

    monkeypatch.setattr(MockProvider, "complete", complete)
    d = HashedMenus(observation)
    with client.websocket_connect("/ws") as ws:
        result = d.run(client, ws, arm=HYBRID)
    assert result["ok"] and d.adjusted, result
    sent = [p["action"] for p in dispatched(d)]
    assert sent == ["click", "click", "hotkey", "click", "click"]  # one Cmd+C only
    assert "cmd+c again was not sent" in prompts[4]


# --- Codex's third review ---------------------------------------------------------------------


def scripted_menus(monkeypatch, answer, plan, verdicts=()):
    """The model answers `plan` in order (menu titles by number, dicts as given, then done);
    goal checks answer `verdicts` in order, then False."""
    monkeypatch.setenv("HANDIWORK_MEMORY", "off")
    prompts, verdicts = [], list(verdicts)

    async def complete(self, request, model, usage):
        ctx = request.context
        if ctx["purpose"] == "verify_goal":
            achieved = verdicts.pop(0) if verdicts else False
            return json.dumps({"observation": "checked", "goal_achieved": achieved})
        prompts.append(request.prompt)
        if len(prompts) > len(plan):
            return json.dumps(answer | {"action": None, "done": True, "ax_id": None})
        step = plan[len(prompts) - 1]
        if isinstance(step, dict):
            return json.dumps(answer | step)
        marks = table(ctx["observation"])
        ax_id = next(i for i, n in marks.items() if n.get("title") == step)
        return json.dumps(answer | {"action": "click", "label": step, "ax_id": ax_id})

    monkeypatch.setattr(MockProvider, "complete", complete)
    return prompts


COPY = {"action": "hotkey", "key": "c", "modifiers": ["cmd"], "ax_id": None, "label": None}
DONE = {"action": None, "done": True, "ax_id": None}


@pytest.mark.parametrize("second", [False, True])
def test_done_right_after_a_negative_verdict_is_checked_again(
    client, observation, monkeypatch, answer, second
):
    """Codex: the goal check said "not achieved", nothing was carried out since, and the model said
    done. The goal check decides again (a pane may have finished updating meanwhile). In a cold
    arm C run a "done" it refuses compiles nothing."""
    from handiwork_core.runner import COMPILED

    scripted_menus(monkeypatch, answer, ["File", "File", COPY, COPY, DONE], verdicts=[False, second])
    d = HashedMenus(observation)
    with client.websocket_connect("/ws") as ws:
        result = d.run(client, ws, arm=COMPILED)
    assert result["ok"] is second and result["compiled"] is second
    if not second:
        assert result["error"] == "NO_PROGRESS"


def test_a_step_with_no_visible_effect_keeps_its_attempt():
    """Codex: Duplicate (invisible on a canvas), a missed Save, then both again."""
    obs = vscode(node(5, "AXButton", (20, 40, 80, 20), 0, title="Duplicate"),
                 node(6, "AXButton", (110, 40, 60, 20), 0, title="Save"))
    dup, save = obs["ax_tree_json"]["nodes"][4:6]
    entries = [
        Trace({"action": "click", "label": "Duplicate"}, obs, Target(*center(dup["frame"]), dup, "ax")),
        Trace({"action": "click", "label": "Save"}, obs, Target(300, 300, None, "vlm")),  # a miss
        Trace({"action": "click", "label": "Duplicate"}, obs, Target(*center(dup["frame"]), dup, "ax")),
        Trace({"action": "click", "label": "Save"}, obs, Target(*center(save["frame"]), save, "ax")),
    ]
    assert compress(entries) == entries


class ReplacedUntitled(ClosingBoth):
    """Codex: an untitled Export Options sheet replaced by an untitled Import Options sheet with
    the same checkbox; only their identifiers differ."""

    def snapshot(self):
        obs = super().snapshot()
        for n in nodes(obs):
            if n.get("title") == "Options":
                n.update(title=None, identifier="export-options")
        if self.closed_all:
            root, twin = nodes(obs)
            sheet = {"idx": 50, "parent": 0, "role": "AXSheet", "title": None, "identifier": "import-options",
                     "frame": {"x": -470, "y": 50, "w": 300, "h": 120}}
            obs["ax_tree_json"]["nodes"] = [root, sheet, twin | {"parent": 50}]
        return obs


def test_a_checkbox_is_not_rechecked_in_another_untitled_sheet(client, observation, monkeypatch, answer):
    toggle_ui(observation)
    popup_model(monkeypatch, answer, observation)
    d = ReplacedUntitled(observation)
    with client.websocket_connect("/ws") as ws:
        assert d.run(client, ws)["compiled"] and d.checked
        d.reset()
        d.checked, d.armed, d.swallow, d.closed_all = False, True, True, False
        result = d.run(client, ws, selector_signals=["ax"], allow_heal=True)
    assert not result["ok"]
    assert not d.clicked_twin


class StickyMenus(Menus):
    """The first Escape closes only a submenu: File stays open. `escapes_needed` per open."""

    escapes_needed = 2

    def reset(self):
        super().reset()
        self.escapes = 0
        self.frameless = False

    def snapshot(self):
        obs = super().snapshot()
        if self.frameless:
            for n in nodes(obs):
                if n.get("title") == "Tools":
                    n.pop("frame")
        return obs

    def act(self, p):
        if p["action"] == "hotkey" and p.get("key") == "escape" and self.open:
            self.escapes += 1
            if self.escapes >= self.escapes_needed:
                self.open = None
            return True
        return super().act(p)


@pytest.mark.parametrize("needed", [2, 3])
def test_a_second_escape_when_the_first_left_the_menu_open(client, observation, monkeypatch, answer, needed):
    scripted_menus(monkeypatch, answer, ["File", "Tools", "Adjust Size…"])
    d = StickyMenus(observation)
    d.escapes_needed = needed
    with client.websocket_connect("/ws") as ws:
        result = d.run(client, ws, arm=HYBRID)
    keys = [p.get("key") for p in dispatched(d) if p["action"] == "hotkey"]
    assert keys == ["escape", "escape"]
    if needed == 2:
        assert result["ok"] and d.adjusted, result
    else:  # never more than two: stop instead of clicking into the open menu
        assert result["error"] == "MENU_STILL_OPEN"
        assert [p["action"] for p in dispatched(d)] == ["click", "hotkey", "hotkey"]


def test_a_menu_title_without_a_frame_stops_cleanly(client, observation, monkeypatch, answer):
    scripted_menus(monkeypatch, answer, ["File", "Tools", "Adjust Size…"])
    d = StickyMenus(observation)
    d.escapes_needed = 1
    original = d.act

    def act(p):
        done = original(p)
        if p["action"] == "hotkey":
            d.frameless = True  # the read after the Escape has no frame for Tools
        return done

    d.act = act
    with client.websocket_connect("/ws") as ws:
        result = d.run(client, ws, arm=HYBRID)
    assert result["error"] == "MENU_TITLE_MISSING"


def test_a_missing_read_is_no_evidence_that_a_step_changed_the_screen():
    """Codex: with the read between opening Quick Open and typing missing, known -> None -> known
    looked like two changes."""
    entries = quick_open_learning()
    entries[1].observation = {"bundle_id": "com.microsoft.VSCode", "window_title": "vscode_nav"}
    assert compress(entries) == entries
