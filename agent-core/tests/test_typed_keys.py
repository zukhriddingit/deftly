"""shotcut-trim-sonnet-6, Shotcut's player position field (a Qt spin box):

- the model pressed O (Set Out) with the caret still in the field, so the field took the key;
- "00:00:04.000\\n" never committed the position, because Qt ignores a line-feed character
  (the daemon now presses Return for a line break, so the core judges it as a Return);
- arm C's replays stopped with FOCUS_CHANGED: the spin box, not its text field, reports focus.
"""

import copy
from types import SimpleNamespace

import pytest
from test_full13_replay import dispatched
from test_full35_replay import node, scripted_menus
from test_service import Daemon, element_at, send

from handiwork_core.compiler.skill_compiler import selector_for
from handiwork_core.compiler.skill_executor import SkillExecutor
from handiwork_core.contracts import CoreError
from handiwork_core.grounding.hybrid_grounder import (
    Target,
    keyboard_field,
    move_for,
    spin_box_field,
    types_return,
)
from handiwork_core.runner import HYBRID, PURE, field_holds, key_into_field

FRAME = {"x": -480, "y": 35, "w": 320, "h": 180}


def player(focused="box", value="00:00:10.000", extra=()):
    """Shotcut's player toolbar: the position spin box and its text field, and the Source tab."""
    tree = [
        node(0, "AXWindow", (-480, 35, 320, 180), title="Untitled - Shotcut", focused=focused == "window"),
        node(1, "AXIncrementor", (-460, 65, 120, 27), 0, title="Current position", focused=focused == "box"),
        node(2, "AXTextField", (-457, 68, 97, 21), 1, value=value, focused=focused == "field"),
        node(3, "AXRadioButton", (-330, 65, 60, 22), 0, title="Source"),
        *extra,
    ]
    return {
        "bundle_id": "com.Meltytech.Shotcut",
        "app_name": "Shotcut",
        "window_title": "Untitled - Shotcut",
        "window_frame": FRAME,
        "ax_tree_json": {"bundle_id": "com.Meltytech.Shotcut", "nodes": tree, "truncated": False},
    }


def nodes_of(obs):
    return obs["ax_tree_json"]["nodes"]


# --- Which field takes the keys -----------------------------------------------------------------


def test_a_focused_spin_box_types_into_its_text_field():
    obs = player()
    assert spin_box_field(obs) is nodes_of(obs)[2]
    assert keyboard_field(obs) is nodes_of(obs)[2]
    # The field itself reporting focus is the field; a focused window or tab has no field.
    own = player("field")
    assert keyboard_field(own) is nodes_of(own)[2]
    assert spin_box_field(player("window")) is None and keyboard_field(player("window")) is None
    # A spin box holding two text fields does not say which one takes the keys.
    two = player(extra=[node(4, "AXTextField", (-400, 68, 30, 21), 1)])
    assert spin_box_field(two) is None


# --- A key with no modifier is text in a focused field --------------------------------------------


@pytest.mark.parametrize(
    "key,mods,focused,expected",
    [
        ("o", [], "box", ("O", 'the field "Current position"')),
        ("O", [], "field", ("O", 'the field "Current position"')),
        ("a", ["shift"], "box", ("Shift+A", 'the field "Current position"')),
        ("space", [], "box", ("Space", 'the field "Current position"')),
        ("]", [], "box", ("]", 'the field "Current position"')),
        ("o", [], "window", None),  # focus left the field: the shortcut reaches the app
        ("o", ["cmd"], "box", None),  # a real shortcut
        ("o", ["option"], "box", None),
        ("return", [], "box", None),  # commits the field; not text
        ("tab", [], "box", None),
        ("escape", [], "box", None),
        ("backspace", [], "box", None),
    ],
)
def test_a_text_key_into_the_focused_field_is_known(key, mods, focused, expected):
    answer = {"action": "hotkey", "key": key, "modifiers": mods}
    assert key_into_field(answer, player(focused)) == expected
    assert key_into_field(answer | {"action": "type"}, player(focused)) is None


def test_a_nameless_focused_field_is_named_a_text_field():
    obs = player("field")
    nodes_of(obs)[1]["title"] = None
    assert key_into_field({"action": "hotkey", "key": "x", "modifiers": []}, obs) == ("X", "a text field")


class Player(Daemon):
    """O sets the out point only when the position field does not have keyboard focus."""

    def reset(self):
        super().reset()
        self.where = "window"
        self.position = "00:00:10.000"
        self.out = False

    def snapshot(self):
        extra = [node(4, "AXStaticText", (-470, 150, 100, 20), 0, value="Out set")] if self.out else []
        obs = copy.deepcopy(self.obs) | player(self.where, self.position, extra)
        return obs

    def act(self, p):
        assert p["confirmed"] or p["risk_level"] != "destructive"
        if p["action"] == "type":
            if self.where != "box":
                return False
            self.position = p["text"].rstrip("\n")
        elif p["action"] == "hotkey":
            if p["key"] == "o" and self.where == "window":
                self.out = True
        else:
            hit = element_at(self.snapshot(), p["x"], p["y"])
            if hit is None:
                return False
            self.where = "box" if hit["role"] in {"AXIncrementor", "AXTextField"} else "window"
        return True


PRESS_O = {"action": "hotkey", "key": "o", "modifiers": [], "ax_id": None, "label": None}
PRESS_O["risk_level"] = "caution"
FIELD = {"action": "click", "ax_id": 1, "label": "Time field"}  # arm B numbers the field, not the box
TYPE = {"action": "type", "text": "00:00:04.000\n", "ax_id": None, "label": None, "risk_level": "caution"}


def test_o_in_the_position_field_is_not_sent_and_the_model_is_told(
    client, observation, monkeypatch, answer
):
    prompts = scripted_menus(monkeypatch, answer, [FIELD, TYPE, PRESS_O, "Source", PRESS_O])
    d = Player(observation)
    with client.websocket_connect("/ws") as ws:
        result = d.run(client, ws, arm=HYBRID)
    assert result["ok"] and d.out and d.position == "00:00:04.000", result
    sent = [(p["action"], p.get("key") or p.get("text")) for p in dispatched(d)]
    assert sent == [("click", None), ("type", "00:00:04.000\n"), ("click", None), ("hotkey", "o")]
    note = 'the field "Current position" has keyboard focus, so O would be typed into it'
    assert note not in prompts[2] and note in prompts[3]


def test_arm_a_still_sends_o_its_tree_serves_only_the_safety_gate(
    client, observation, monkeypatch, answer
):
    field = {"action": "click", "x": 0.25, "y": 0.24, "ax_id": None, "label": "position"}
    source = {"action": "click", "x": 0.5625, "y": 0.23, "ax_id": None, "label": "Source"}
    scripted_menus(monkeypatch, answer, [field, TYPE, PRESS_O, source, PRESS_O])
    d = Player(observation)
    with client.websocket_connect("/ws") as ws:
        result = d.run(client, ws, arm=PURE)
    assert result["ok"] and d.out, result
    assert [p["action"] for p in dispatched(d)] == ["click", "type", "hotkey", "click", "hotkey"]


# --- A line break in typed text is a Return -------------------------------------------------------


def test_typed_text_with_a_line_break_is_judged_like_return():
    step = {"step_id": "s1", "action": "type", "text": "00:00:04.000\n", "modifiers": []}
    assert types_return(step) and types_return(step | {"text": "a\rb"})
    assert not types_return(step | {"text": "00:00:04.000"}) and not types_return(step | {"action": "hotkey"})
    native = player()
    assert move_for(step, Target(), native, 1).preview["risk_level"] == "caution"
    # Where Return runs a command or sends a message, or with no tree to judge it by.
    terminal = native | {"app_name": "Terminal", "bundle_id": "com.apple.Terminal"}
    assert move_for(step, Target(), terminal, 1).preview["risk_level"] == "destructive"
    assert move_for(step, Target(), native | {"ax_tree_json": None}, 1).preview["risk_level"] == "destructive"
    # The same text without the line break types on autopilot, in Terminal too.
    plain = step | {"text": "00:00:04.000"}
    assert move_for(plain, Target(), terminal, 1).preview["risk_level"] == "caution"


def test_a_single_line_field_does_not_keep_the_line_break_it_was_sent():
    assert field_holds("00:00:04.000", "00:00:04.000\n")
    assert field_holds("00:00:04.000", "00:00:04.000\r\n")
    assert field_holds("two\nlines\n", "two\nlines\n")  # a text area keeps it
    assert not field_holds("00:00:10.000", "00:00:04.000\n")
    assert field_holds("00:00:04.000", "00:00:04.000")
    assert not field_holds("00:00:04.000\n", "00:00:04.000")  # a kept line break was not typed


# --- Replays type into a spin box's field ---------------------------------------------------------


def test_a_replay_types_into_the_field_of_the_focused_spin_box():
    obs = player()
    selector = selector_for(nodes_of(obs)[2], obs)
    executor = SkillExecutor(SimpleNamespace(obs=obs), {}, {}, "task")
    assert executor.focused_field(selector) is nodes_of(obs)[2]
    # Focus elsewhere (the window, or another spin box) is no evidence for this field.
    executor.run.obs = player("window")
    with pytest.raises(CoreError, match="FOCUS_CHANGED"):
        executor.focused_field(selector)
    duration = [
        node(5, "AXIncrementor", (-460, 120, 120, 27), 0, title="Duration", focused=True),
        node(6, "AXTextField", (-457, 123, 97, 21), 5, value="00:00:10.000"),
    ]
    other = player("window", extra=duration)
    executor.run.obs = other
    with pytest.raises(CoreError, match="FOCUS_CHANGED"):
        executor.focused_field(selector)


# --- The gate's tree and the daemon's refusal, for a typed line break -----------------------------


async def test_arm_a_fetches_the_tree_for_a_typed_line_break_only():
    from test_runner_gate import Session, pure_run, risk, tree

    typed = {"action": "type", "text": "report\n", "modifiers": [], "label": "type"}
    session = Session(tree("File name"))
    run = pure_run(session)
    assert risk(run, typed) == "destructive"  # no tree: unknown focus
    await run.focus_for_gate(typed)
    assert session.calls == [["ax_tree"]] and run.obs["window_b64"] == "aGk="
    assert risk(run, typed) == "caution"
    plain = pure_run(Session(tree("File name")))
    await plain.focus_for_gate(typed | {"text": "report"})
    assert plain.session.calls == []


class ChatBox(Player):
    """The daemon finds the focus is a message box when the step runs and refuses its line break
    without Space; the person then presses Space at the core's second preview."""

    def reset(self):
        super().reset()
        self.refused = 0

    def respond(self, ws, env):
        p = env["payload"]
        if env["type"] == "execute_step" and p["action"] == "type" and not p["confirmed"]:
            self.messages.append(env)
            self.refused += 1
            self.confirmation = "space"
            result = dict(plan_id=p["plan_id"], step_id=p["step_id"], ok=False, elapsed_ms=0)
            send(ws, "execution_result", result | {"error_code": "DESTRUCTIVE_NOT_CONFIRMED"}, env["id"])
            return
        return super().respond(ws, env)


def test_a_line_break_the_daemon_refuses_is_asked_for_with_space(
    client, observation, monkeypatch, answer
):
    scripted_menus(monkeypatch, answer, [FIELD, TYPE])
    d = ChatBox(observation)
    with client.websocket_connect("/ws") as ws:
        result = d.run(client, ws, arm=HYBRID)
    assert result["ok"] and d.refused == 1 and d.position == "00:00:04.000", result
    typed = [p for p in dispatched(d) if p["action"] == "type"]
    assert [(p["confirmed"], p["risk_level"]) for p in typed] == [(False, "caution"), (True, "destructive")]


def test_a_model_that_calls_a_typed_line_break_destructive_is_heeded_as_for_return():
    from test_runner_gate import Session, pure_run

    run = pure_run(Session(None))
    run.obs = player()
    typed = {"step_id": "s1", "action": "type", "text": "hi\n", "modifiers": [], "label": "type"}
    assert run.model_move(typed, Target(), run.obs, 1, "destructive").preview["risk_level"] == "destructive"
    # Without the line break the same advice raises typing to caution only, as before.
    plain = typed | {"text": "hi"}
    assert run.model_move(plain, Target(), run.obs, 1, "destructive").preview["risk_level"] == "caution"


# --- Codex's review of the above (review-typed-keys.md) -------------------------------------------


def test_a_key_spelled_as_a_control_character_is_the_named_key():
    from handiwork_core.grounding.hybrid_grounder import canonical_key
    from handiwork_core.runner import clean_action

    for raw, name in [("\r", "return"), ("\n", "return"), ("\r\n", "return"), ("\x03", "return"),
                      ("\t", "tab"), ("\x1b", "escape"), (" ", "space"), ("o", "o"), ("Return", "Return")]:
        assert canonical_key(raw) == name, repr(raw)
    answer = {"action": "hotkey", "key": "\r", "modifiers": [], "text": None, "dx": None, "dy": None}
    assert clean_action(answer)["key"] == "return"
    # A "type" with no text and a key is a key press: its "\r" is Return too.
    assert clean_action(answer | {"action": "type"})["key"] == "return"
    # move_for judges a raw "\r" (a recorded or compiled step) as Return.
    step = {"step_id": "s1", "action": "hotkey", "key": "\r", "modifiers": []}
    terminal = player() | {"app_name": "Terminal", "bundle_id": "com.apple.Terminal"}
    assert move_for(step, Target(), terminal, 1).preview["risk_level"] == "destructive"
    assert types_return({"action": "type", "text": "ok\x03"})


def test_a_literal_space_is_space_for_the_field_guard():
    answer = {"action": "hotkey", "key": " ", "modifiers": []}
    assert key_into_field(answer, player()) == ("Space", 'the field "Current position"')


def test_a_spin_box_without_an_index_or_with_a_cut_off_subtree_has_no_field():
    obs = player()
    nodes_of(obs)[1]["idx"] = None  # no index: parentless fields must not pass for its child
    for n in nodes_of(obs):
        if n is not nodes_of(obs)[1]:
            n.pop("parent", None)
    assert spin_box_field(obs) is None
    # Cut off right after the box's field: a second field could have been dropped.
    cut = player()
    for i, n in enumerate(nodes_of(cut)):
        n["depth"] = 0 if i == 0 else (2 if n["role"] == "AXTextField" else 1)
    cut["ax_tree_json"]["nodes"] = nodes_of(cut)[:3]
    cut["ax_tree_json"]["truncated"] = True
    assert spin_box_field(cut) is None
    # Cut later, after a node outside the box: still no proof, because the daemon's walker reads a
    # node's siblings before its children (Codex, round 3). A cut tree declines the inference.
    later = player()
    for i, n in enumerate(nodes_of(later)):
        n["depth"] = 0 if i == 0 else (2 if n["role"] == "AXTextField" else 1)
    later["ax_tree_json"]["truncated"] = True
    assert spin_box_field(later) is None
    later["ax_tree_json"]["truncated"] = False
    assert spin_box_field(later) is nodes_of(later)[2]


def test_a_replay_does_not_take_another_spin_box_s_field_for_the_learned_one():
    learned = player()
    nodes_of(learned)[2]["identifier"] = "TimeSpinBox.TimeSpinBoxLineEdit"
    selector = selector_for(nodes_of(learned)[2], learned)
    # The position box is gone; the duration box, with a field of the same identifier, has focus.
    other = player("window")
    tree = other["ax_tree_json"]["nodes"]
    tree[1].update(title="Duration", focused=True)
    tree[2]["identifier"] = "TimeSpinBox.TimeSpinBoxLineEdit"
    executor = SkillExecutor(SimpleNamespace(obs=other), {}, {}, "task")
    with pytest.raises(CoreError, match="FOCUS_CHANGED"):
        executor.focused_field(selector)
    # The learned box itself still passes.
    nodes_of(learned)[1]["focused"] = True
    executor.run.obs = learned
    assert executor.focused_field(selector) is nodes_of(learned)[2]


def quick_open(focused_row=True):
    """VS Code's Quick Open: the input keeps the keys while AX reports the highlighted row."""
    tree = [
        node(0, "AXWindow", (0, 0, 800, 600), title="VS Code"),
        node(1, "AXTextField", (200, 40, 400, 24), 0, title="Search files by name"),
        node(2, "AXList", (200, 70, 400, 300), 0, title="Search files by name"),
        node(3, "AXRow", (200, 70, 400, 22), 2, title="main.py", focused=focused_row),
    ]
    return {"bundle_id": "com.microsoft.VSCode", "app_name": "Code", "window_title": "VS Code",
            "window_frame": {"x": 0, "y": 0, "w": 800, "h": 600},
            "ax_tree_json": {"bundle_id": "com.microsoft.VSCode", "nodes": tree, "truncated": False}}


def test_the_text_box_of_a_focused_option_takes_the_key():
    obs = quick_open()
    assert keyboard_field(obs) is nodes_of(obs)[1]
    answer = {"action": "hotkey", "key": "o", "modifiers": []}
    assert key_into_field(answer, obs) == ("O", 'the field "Search files by name"')
    assert key_into_field(answer, quick_open(focused_row=False)) is None


def test_a_clicked_field_that_never_reports_focus_takes_the_key():
    obs = player("window")
    clicked = copy.deepcopy(nodes_of(obs)[2])
    answer = {"action": "hotkey", "key": "o", "modifiers": []}
    assert key_into_field(answer, obs, clicked) == ("O", 'the field "Current position"')
    assert key_into_field(answer, obs) is None
    # Something else reports focus now, or the field is gone: the click is no evidence.
    assert key_into_field(answer, player("box") | {"ax_tree_json": {**player()["ax_tree_json"], "nodes": [
        n | {"focused": n["role"] == "AXRadioButton"} for n in nodes_of(player())]}}, clicked) is None
    moved = copy.deepcopy(clicked) | {"frame": {"x": 0, "y": 0, "w": 10, "h": 10}}
    assert key_into_field(answer, obs, moved) is None


def test_told_once_a_model_that_presses_the_same_key_in_the_same_field_again_means_it(
    client, observation, monkeypatch, answer
):
    # A shortcut recorder field takes a bare key on purpose.
    prompts = scripted_menus(monkeypatch, answer, [FIELD, PRESS_O, PRESS_O])
    d = Player(observation)
    with client.websocket_connect("/ws") as ws:
        d.run(client, ws, arm=HYBRID)
    sent = [(p["action"], p.get("key")) for p in dispatched(d)]
    assert sent == [("click", None), ("hotkey", "o")]
    note = 'the field "Current position" has keyboard focus, so O would be typed into it'
    assert sum(note in p for p in prompts) >= 1 and note not in prompts[1]


def sheet(buttons, focused_field=True):
    """A sheet with a name field and the given buttons."""
    tree = [
        node(0, "AXWindow", (0, 0, 800, 600), title="Untitled"),
        node(1, "AXSheet", (200, 0, 400, 200), 0),
        node(2, "AXGroup", (210, 10, 380, 180), 1),
        node(3, "AXTextField", (220, 40, 300, 24), 2, title="Project name", focused=focused_field),
        *[node(4 + i, "AXButton", (300 + 90 * i, 150, 80, 24), 2, title=b) for i, b in enumerate(buttons)],
    ]
    return {"bundle_id": "com.example.App", "app_name": "App", "window_title": "Untitled",
            "window_frame": {"x": 0, "y": 0, "w": 800, "h": 600},
            "ax_tree_json": {"bundle_id": "com.example.App", "nodes": tree, "truncated": False}}


def test_a_return_in_a_sheet_that_can_delete_is_destructive():
    typed = {"step_id": "s1", "action": "type", "text": "draft\n", "modifiers": []}
    press = {"step_id": "s1", "action": "hotkey", "key": "return", "modifiers": []}
    for step in (typed, press):
        assert move_for(step, Target(), sheet(["Cancel", "Delete"]), 1).preview["risk_level"] == "destructive"
        assert move_for(step, Target(), sheet(["Cancel", "Save"]), 1).preview["risk_level"] == "caution"
        # Nothing in the sheet reports focus: the Return still lands in the sheet.
        unfocused = sheet(["Cancel", "Move to Trash"], focused_field=False)
        assert move_for(step, Target(), unfocused, 1).preview["risk_level"] == "destructive"
    plain = typed | {"text": "draft"}
    assert move_for(plain, Target(), sheet(["Cancel", "Delete"]), 1).preview["risk_level"] == "caution"
    # A later step of a compiled plan is left to the daemon's check where it lands.
    assert move_for(typed, Target(), sheet(["Delete"]), 2, future=True).preview["risk_level"] == "caution"


def test_a_typed_line_break_the_daemon_refused_is_learned_as_destructive(
    client, observation, monkeypatch, answer
):
    from handiwork_core.runner import COMPILED

    scripted_menus(monkeypatch, answer, [FIELD, TYPE])
    d = ChatBox(observation)
    with client.websocket_connect("/ws") as ws:
        result = d.run(client, ws, arm=COMPILED)
    assert result["ok"] and result["compiled"] and d.refused == 1, result
    steps = client.get("/api/skills").json()[0]["steps"]
    typed = next(s for s in steps if s["action"] == "type")
    assert typed["risk_level"] == "destructive"


async def test_a_repair_that_would_type_its_shortcut_into_a_field_is_refused(monkeypatch):
    from unittest.mock import AsyncMock, Mock

    from test_full21_replay import heal_answer

    monkeypatch.setattr("asyncio.sleep", AsyncMock())
    obs = player()
    step = {"step_id": "s1", "action": "hotkey", "key": "o", "modifiers": [], "label": "Set Out"}
    options = {"allow_heal": True, "persist_heal": False, "arm": "arm_c_compiled_self_heal"}
    session = SimpleNamespace(halo=AsyncMock())
    run = SimpleNamespace(
        obs=obs, options=options, usage={"heals": 0}, session=session, fresh=True, result={"run_id": "r"}
    )
    run.refresh, run.settle_tree = AsyncMock(), AsyncMock(return_value=False)
    run.model_include, run.limit = Mock(return_value=["ax_tree"]), Mock()
    run.model_move = lambda step, target, obs, i, *_a, **_k: move_for(step, target, obs, i)
    run.model = AsyncMock(return_value=heal_answer(action="hotkey", key="o", label="Set Out"))
    replay = SkillExecutor(run, {"steps": [step]}, {}, "trim")
    replay.execute_move = AsyncMock(return_value=True)
    with pytest.raises(CoreError, match="HEAL_ACTION_CHANGED"):
        await replay.model_repair(step, 1, may_dismiss=False)
    # With focus out of the field the same key goes through.
    run.obs = player("window")
    await replay.model_repair(step, 1, may_dismiss=False)


class QmlPlayer(Player):
    """A Qt Quick field: a click puts the caret in it, but only the window ever reports focus."""

    def reset(self):
        super().reset()
        self.caret = False

    def snapshot(self):
        extra = [node(4, "AXStaticText", (-470, 150, 100, 20), 0, value="Out set")] if self.out else []
        return copy.deepcopy(self.obs) | player("window", self.position, extra)

    def act(self, p):
        if p["action"] == "hotkey":
            if p["key"] == "o" and not self.caret:
                self.out = True
            return True
        if p["action"] == "type":
            return super().act(p)
        hit = element_at(self.snapshot(), p["x"], p["y"])
        self.caret = bool(hit) and hit["role"] in {"AXIncrementor", "AXTextField"}
        return hit is not None


def test_a_key_after_a_click_into_a_field_that_never_reports_focus_is_held_back(
    client, observation, monkeypatch, answer
):
    prompts = scripted_menus(monkeypatch, answer, [FIELD, PRESS_O, "Source", PRESS_O])
    d = QmlPlayer(observation)
    with client.websocket_connect("/ws") as ws:
        result = d.run(client, ws, arm=HYBRID)
    assert result["ok"] and d.out, result
    sent = [(p["action"], p.get("key")) for p in dispatched(d)]
    assert sent == [("click", None), ("click", None), ("hotkey", "o")]
    note = 'the field "Current position" has keyboard focus, so O would be typed into it'
    assert note in prompts[2]


WAIT = {"action": None, "done": False, "ax_id": None, "label": None}


@pytest.mark.parametrize("achieved", [True, False])
def test_a_model_that_keeps_waiting_after_the_task_is_done_finishes_on_the_goal_check(
    client, observation, monkeypatch, answer, achieved
):
    # shotcut-trim-sonnet-7: the export had started and the model waited for the job three times.
    scripted_menus(monkeypatch, answer, [FIELD, TYPE, "Source", PRESS_O, WAIT, WAIT, WAIT], [achieved])
    d = Player(observation)
    with client.websocket_connect("/ws") as ws:
        result = d.run(client, ws, arm=HYBRID)
    assert d.out
    if achieved:
        assert result["ok"], result
    else:
        assert not result["ok"] and result["error"] == "INVALID_MODEL_ACTION", result


# --- Codex's second review (review-typed-keys-2.md) -----------------------------------------------


def test_control_m_and_control_j_run_a_shell_command_line():
    from handiwork_core.grounding.hybrid_grounder import presses_return

    for key in ("m", "j", "M"):
        assert presses_return({"action": "hotkey", "key": key, "modifiers": ["ctrl"]})
    assert presses_return({"action": "hotkey", "key": "\r", "modifiers": []})
    assert not presses_return({"action": "hotkey", "key": "m", "modifiers": []})
    assert not presses_return({"action": "hotkey", "key": "k", "modifiers": ["ctrl"]})
    terminal = player() | {"app_name": "Terminal", "bundle_id": "com.apple.Terminal"}
    step = {"step_id": "s1", "action": "hotkey", "key": "m", "modifiers": ["ctrl"]}
    assert move_for(step, Target(), terminal, 1).preview["risk_level"] == "destructive"


def test_a_stored_raw_return_is_sent_and_retried_as_return():
    step = {"step_id": "s1", "action": "hotkey", "key": "\r", "modifiers": []}
    move = move_for(step, Target(), player(), 1)
    assert move.step["key"] == "return" and move.preview["key"] == "return"


def test_a_dialog_whose_message_names_the_consequence_makes_return_destructive():
    typed = {"step_id": "s1", "action": "type", "text": "draft\n", "modifiers": []}
    warned = sheet(["Cancel", "OK"])
    warned["ax_tree_json"]["nodes"].append(
        node(9, "AXStaticText", (220, 80, 300, 20), 2, value="This will permanently delete the project.")
    )
    assert move_for(typed, Target(), warned, 1).preview["risk_level"] == "destructive"
    assert move_for(typed, Target(), sheet(["Cancel", "OK"]), 1).preview["risk_level"] == "caution"
    discard = sheet(["Cancel", "Discard Changes"])
    assert move_for(typed, Target(), discard, 1).preview["risk_level"] == "destructive"


def test_a_spin_box_field_reporting_focus_itself_still_needs_the_learned_box():
    learned = player()
    nodes_of(learned)[2]["identifier"] = "TimeSpinBox.TimeSpinBoxLineEdit"
    selector = selector_for(nodes_of(learned)[2], learned)
    other = player("field")  # the field itself reports focus
    nodes_of(other)[1]["title"] = "Duration"
    nodes_of(other)[2]["identifier"] = "TimeSpinBox.TimeSpinBoxLineEdit"
    executor = SkillExecutor(SimpleNamespace(obs=other), {}, {}, "task")
    with pytest.raises(CoreError, match="FOCUS_CHANGED"):
        executor.focused_field(selector)
    own = player("field")
    nodes_of(own)[2]["identifier"] = "TimeSpinBox.TimeSpinBoxLineEdit"
    executor.run.obs = own
    assert executor.focused_field(selector) is nodes_of(own)[2]


def test_a_root_after_a_cut_off_box_proves_nothing():
    cut = player()
    for i, n in enumerate(nodes_of(cut)):
        n["depth"] = 0 if i == 0 else (2 if n["role"] == "AXTextField" else 1)
    tree = nodes_of(cut)[:3] + [node(9, "AXMenuBar", (0, 0, 800, 24), title="Menu", depth=0)]
    cut["ax_tree_json"] |= {"nodes": tree, "truncated": True}
    assert spin_box_field(cut) is None


async def test_a_repair_is_checked_on_the_key_it_will_send(monkeypatch):
    from unittest.mock import AsyncMock, Mock

    from test_full21_replay import heal_answer

    monkeypatch.setattr("asyncio.sleep", AsyncMock())

    def repairing(obs, caret=None):
        step = {"step_id": "s1", "action": "hotkey", "key": "o", "modifiers": [], "label": "Set Out"}
        options = {"allow_heal": True, "persist_heal": False, "arm": "arm_c_compiled_self_heal"}
        run = SimpleNamespace(
            obs=obs, options=options, usage={"heals": 0}, session=SimpleNamespace(halo=AsyncMock()),
            fresh=True, result={"run_id": "r"}, caret_field=caret,
        )
        run.refresh, run.settle_tree = AsyncMock(), AsyncMock(return_value=False)
        run.model_include, run.limit = Mock(return_value=["ax_tree"]), Mock()
        run.model_move = lambda step, target, obs, i, *_a, **_k: move_for(step, target, obs, i)
        replay = SkillExecutor(run, {"steps": [step]}, {}, "trim")
        replay.execute_move = AsyncMock(return_value=True)
        return replay, run, step

    # The model proposes Escape; the stored O is what a repair of this step sends.
    replay, run, step = repairing(player())
    run.model = AsyncMock(return_value=heal_answer(action="hotkey", key="escape", label="Set Out"))
    with pytest.raises(CoreError, match="HEAL_ACTION_CHANGED"):
        await replay.model_repair(step, 1, may_dismiss=False)
    # Only the window reports focus, but the last click put the caret in the field.
    clicked = copy.deepcopy(nodes_of(player())[2])
    replay, run, step = repairing(player("window"), clicked)
    run.model = AsyncMock(return_value=heal_answer(action="hotkey", key="o", label="Set Out"))
    with pytest.raises(CoreError, match="HEAL_ACTION_CHANGED"):
        await replay.model_repair(step, 1, may_dismiss=False)


def test_the_key_note_is_for_the_very_next_answer_and_each_field_has_its_own(
    client, observation, monkeypatch, answer
):
    # O refused; a click elsewhere in between; O in the field again is refused again, not sent.
    space = PRESS_O | {"key": "space"}
    prompts = scripted_menus(monkeypatch, answer, [FIELD, PRESS_O, TYPE, FIELD, PRESS_O, space, space])
    d = Player(observation)
    with client.websocket_connect("/ws") as ws:
        d.run(client, ws, arm=HYBRID)
    sent = [(p["action"], p.get("key")) for p in dispatched(d)]
    assert ("hotkey", "o") not in sent and sent.count(("hotkey", "space")) == 1
    o_note = "so O would be typed into it"
    assert sum(o_note in p for p in prompts) >= 2  # each refusal got its own note
    assert any("so Space would be typed into it" in p for p in prompts)


class EscAtCheck(Player):
    """The person presses Esc while the goal check runs (as the core looks at the screen for it)."""

    def reset(self):
        super().reset()
        self.esc_next = False
        self.last_plan = None

    def respond(self, ws, env):
        if env["type"] == "flight_path_preview":
            self.last_plan = env["payload"]["plan_id"]
        if env["type"] == "observe_request" and self.esc_next:
            self.esc_next = False
            send(ws, "user_confirm_plan", dict(plan_id=self.last_plan, approved=False, reason="esc"))
        return super().respond(ws, env)


def test_the_goal_check_after_waits_sees_a_fresh_screen_its_reason_and_an_abort(
    client, observation, monkeypatch, answer
):
    import json

    from handiwork_core.vlm.router import MockProvider

    monkeypatch.setenv("HANDIWORK_MEMORY", "off")
    plan = [FIELD, TYPE, "Source", PRESS_O, WAIT, WAIT, WAIT]
    asked, systems = [], []
    d = EscAtCheck(observation)

    async def complete(self, request, model, usage):
        ctx = request.context
        if ctx["purpose"] == "verify_goal":
            systems.append(request.system)
            return json.dumps({"observation": "exported", "goal_achieved": True})
        asked.append(1)
        if len(asked) > len(plan):
            return json.dumps(answer | {"action": None, "done": True, "ax_id": None})
        step = plan[len(asked) - 1]
        if step is WAIT and len(asked) == len(plan):
            d.esc_next = True  # the refresh before the check carries the Esc
        if isinstance(step, dict):
            return json.dumps(answer | step)
        from test_full35_replay import table

        marks = table(ctx["observation"])
        ax_id = next(i for i, n in marks.items() if n.get("title") == step)
        return json.dumps(answer | {"action": "click", "label": step, "ax_id": ax_id})

    monkeypatch.setattr(MockProvider, "complete", complete)
    with client.websocket_connect("/ws") as ws:
        result = d.run(client, ws, arm=HYBRID)
    assert not result["ok"] and result["error"] == "USER_ABORT", result
    assert systems and "asked three times in a row to wait" in systems[-1]


def test_a_saved_keyboard_dismissal_is_not_replayed_into_a_field():
    executor = SkillExecutor(SimpleNamespace(obs=player(), caret_field=None), {}, {}, "task")
    key = {"action": "hotkey", "key": "y", "modifiers": [], "step_id": "s1_dismiss"}
    assert executor.types_into_field(key)
    assert not executor.types_into_field(key | {"key": "escape"})
    executor.run.obs = player("window")
    assert not executor.types_into_field(key)
    executor.run.caret_field = copy.deepcopy(nodes_of(player())[2])
    assert executor.types_into_field(key)


def test_a_clicked_field_of_another_window_is_no_caret():
    clicked = copy.deepcopy(nodes_of(player())[2]) | {"window_title": "Export - Shotcut"}
    answer = {"action": "hotkey", "key": "o", "modifiers": []}
    assert key_into_field(answer, player("window"), clicked) is None
    same = clicked | {"window_title": "Untitled - Shotcut"}
    assert key_into_field(answer, player("window"), same) == ("O", 'the field "Current position"')


def test_key_notes_are_capped(client, observation, monkeypatch, answer):
    keys = [PRESS_O | {"key": k} for k in "opqr"]
    scripted_menus(monkeypatch, answer, [FIELD, *keys])
    d = Player(observation)
    with client.websocket_connect("/ws") as ws:
        result = d.run(client, ws, arm=HYBRID)
    assert not result["ok"] and result["error"] == "INVALID_MODEL_HOTKEY", result
    assert [p["action"] for p in dispatched(d)] == ["click"]


async def test_a_repair_never_lowers_what_the_step_was_learned_as(observation):
    from unittest.mock import AsyncMock

    from test_full39_fixes import healing

    from handiwork_core.compiler.skill_compiler import Trace

    replay, step, obs, area = healing(observation, {})
    step["risk_level"] = "destructive"
    replay.model_repair = AsyncMock(return_value=(Trace(step, obs, Target(220.0, 128.0, area, "vlm")),
                                                  "caution", False, set()))
    await replay.heal(step, step, 1, may_dismiss=False)
    assert step["risk_level"] == "destructive"


def test_a_dispatched_move_keeps_the_risk_the_run_raised():
    from handiwork_core.compiler.skill_executor import acted_risk

    typed = {"step_id": "s1", "action": "type", "text": "hi\n", "modifiers": []}
    move = move_for(typed, Target(), player(), 1)
    assert acted_risk(move) == "caution"
    move.step["risk_level"] = "destructive"  # the daemon refused it without Space; Space came later
    assert acted_risk(move) == "destructive"


def test_a_step_the_daemon_held_for_space_under_autopilot_is_learned_as_destructive(
    client, observation, monkeypatch, answer
):
    from handiwork_core.runner import COMPILED

    scripted_menus(monkeypatch, answer, [FIELD, TYPE])
    d = Player(observation)
    d.confirmation = "space"  # the daemon judged the step destructive and the person pressed Space
    with client.websocket_connect("/ws") as ws:
        result = d.run(client, ws, arm=COMPILED)
    assert result["ok"] and result["compiled"], result
    risks = [s["risk_level"] for s in client.get("/api/skills").json()[0]["steps"]]
    assert risks and set(risks) == {"destructive"}


class OtherWindowAfterClick(QmlPlayer):
    """After the click, another window of the app (same layout, another title) is in front."""

    def snapshot(self):
        obs = super().snapshot()
        if self.caret:
            obs["window_title"] = "Export - Shotcut"
        return obs


def test_a_click_in_another_window_does_not_hold_back_a_key_here(client, observation, monkeypatch, answer):
    scripted_menus(monkeypatch, answer, [FIELD, PRESS_O])
    d = OtherWindowAfterClick(observation)
    with client.websocket_connect("/ws") as ws:
        d.run(client, ws, arm=HYBRID)
    assert [(p["action"], p.get("key")) for p in dispatched(d)] == [("click", None), ("hotkey", "o")]


# --- Codex's third review (review-typed-keys-3.md) ------------------------------------------------


def test_shifted_control_m_and_j_are_return_too():
    from handiwork_core.grounding.hybrid_grounder import presses_return

    assert presses_return({"action": "hotkey", "key": "m", "modifiers": ["ctrl", "shift"]})
    assert presses_return({"action": "hotkey", "key": "j", "modifiers": ["control", "shift"]})
    assert not presses_return({"action": "hotkey", "key": "m", "modifiers": ["ctrl", "option"]})
    terminal = player() | {"app_name": "Terminal", "bundle_id": "com.apple.Terminal"}
    step = {"step_id": "s1", "action": "hotkey", "key": "m", "modifiers": ["ctrl", "shift"]}
    assert move_for(step, Target(), terminal, 1).preview["risk_level"] == "destructive"


def test_a_warning_in_a_static_text_s_description_counts():
    typed = {"step_id": "s1", "action": "type", "text": "copy\n", "modifiers": []}
    warned = sheet(["Cancel", "OK"])
    warned["ax_tree_json"]["nodes"].append(
        node(9, "AXStaticText", (220, 80, 300, 20), 2, title="Warning",
             description="Permanently delete this copy?")
    )
    assert move_for(typed, Target(), warned, 1).preview["risk_level"] == "destructive"


def test_a_repair_keeps_the_canonical_key():
    from test_runner_gate import Session, pure_run

    run = pure_run(Session(None))
    run.obs = player()
    stored = {"step_id": "s1", "action": "hotkey", "key": "\r", "modifiers": [], "label": "key"}
    move = run.model_move(stored, Target(), run.obs, 1, "caution", stored=True)
    assert move.step["key"] == "return" and move.preview["key"] == "return"


async def test_an_esc_during_any_goal_check_ends_the_run_aborted():
    from test_runner_gate import Session, pure_run

    from handiwork_core.vlm.provider import Reply

    class Achieved:
        mode = "anthropic"

        async def call(self, request, model=None):
            return Reply({"observation": "saved", "goal_achieved": True})

    session = Session(None)
    session.abort_error = lambda plan: CoreError("USER_ABORT")
    run = pure_run(session)
    run.router = Achieved()
    run.plan = "p1"
    session.aborted = {"p1": "esc"}
    with pytest.raises(CoreError, match="USER_ABORT"):
        await run.goal_achieved()
    session.aborted = {}
    assert await run.goal_achieved()


def test_a_wait_uses_up_the_key_exemption(client, observation, monkeypatch, answer):
    prompts = scripted_menus(monkeypatch, answer, [FIELD, PRESS_O, WAIT, PRESS_O])
    d = Player(observation)
    with client.websocket_connect("/ws") as ws:
        d.run(client, ws, arm=HYBRID)
    assert [p["action"] for p in dispatched(d)] == ["click"]  # neither O was sent
    note = "so O would be typed into it"
    assert sum(note in p for p in prompts) >= 2


async def test_a_saved_keyboard_dismissal_after_a_step_is_not_typed_into_a_field():
    from unittest.mock import AsyncMock

    options = {"allow_heal": False, "selector_signals": ["ax"]}
    with_sheet = player(extra=[node(5, "AXSheet", (-470, 100, 200, 80), 0, title="Save?")])
    run = SimpleNamespace(obs=with_sheet, caret_field=None, options=options)
    run.refresh, run.settle_tree, run.execute = AsyncMock(), AsyncMock(), AsyncMock()
    executor = SkillExecutor(run, {"steps": []}, {}, "task")
    blockers = {("AXSheet", None, "Save?")}
    key = {"action": "hotkey", "key": "y", "modifiers": [], "step_id": "s1_dismiss", "label": "Yes"}
    saved = {"dialogs": [list(b) for b in blockers], "step": key}
    with pytest.raises(CoreError, match="POSTCONDITION_FAILED"):
        await executor.dismiss_blockers({"step_id": "s1", "action": "click"}, 1, blockers, saved)
    assert run.execute.await_count == 0
    # The sheet went away before the key was due: its key is not sent to the window behind.
    run.obs = player("window")
    assert await executor.dismiss_blockers({"step_id": "s1", "action": "click"}, 1, blockers, saved) is None
    assert run.execute.await_count == 0


class InField(Player):
    """The caret is already in the position field."""

    def reset(self):
        super().reset()
        self.where = "box"


def test_a_one_step_replay_the_daemon_held_for_space_is_learned_as_destructive(
    client, observation, monkeypatch, answer
):
    from handiwork_core.runner import COMPILED

    # A typing step: its replay types a copy of the stored step with the parameters bound in, so the
    # escalation must be carried back to the stored one.
    scripted_menus(monkeypatch, answer, [TYPE])
    d = InField(observation)
    with client.websocket_connect("/ws") as ws:
        learned = d.run(client, ws, arm=COMPILED)
        assert learned["compiled"], learned
        assert client.get("/api/skills").json()[0]["steps"][0]["risk_level"] != "destructive"
        d.reset()
        d.confirmation = "space"  # the replay's one-step plan waited for Space
        replay = d.run(client, ws, arm=COMPILED, persist_heal=True)
    assert replay["ok"] and replay["telemetry"]["vlm_calls"] == 0, replay
    assert client.get("/api/skills").json()[0]["steps"][0]["risk_level"] == "destructive"


class ShiftsWhileAsked(Player):
    """The field moves (the layout changed) while the model is asked again."""

    def reset(self):
        super().reset()
        self.shifted = False

    def snapshot(self):
        obs = super().snapshot()
        if self.shifted:
            for n in obs["ax_tree_json"]["nodes"]:
                if n["role"] in {"AXIncrementor", "AXTextField"}:
                    n["frame"] = n["frame"] | {"y": n["frame"]["y"] + 40}
        return obs


def test_the_exemption_is_honored_only_after_a_fresh_look(client, observation, monkeypatch, answer):
    import json

    from test_full35_replay import table

    from handiwork_core.vlm.router import MockProvider

    monkeypatch.setenv("HANDIWORK_MEMORY", "off")
    d = ShiftsWhileAsked(observation)
    plan, asked = [FIELD, PRESS_O, PRESS_O], []

    async def complete(self, request, model, usage):
        if request.context["purpose"] == "verify_goal":
            return json.dumps({"observation": "checked", "goal_achieved": False})
        asked.append(request.prompt)
        if len(asked) > len(plan):
            return json.dumps(answer | {"action": None, "done": True, "ax_id": None})
        step = plan[len(asked) - 1]
        if len(asked) == 3:
            d.shifted = True  # moved while the model chose to press O again
        if isinstance(step, dict):
            return json.dumps(answer | step)
        marks = table(request.context["observation"])
        ax_id = next(i for i, n in marks.items() if n.get("title") == step)
        return json.dumps(answer | {"action": "click", "label": step, "ax_id": ax_id})

    monkeypatch.setattr(MockProvider, "complete", complete)
    with client.websocket_connect("/ws") as ws:
        d.run(client, ws, arm=HYBRID)
    assert [p["action"] for p in dispatched(d)] == ["click"]  # the moved field is another field


# --- Codex's fourth review (review-typed-keys-4.md) -----------------------------------------------


async def test_a_space_under_autopilot_raises_the_preview_too():
    from test_runner_gate import Session, pure_run

    class Approving(Session):
        timeouts = SimpleNamespace(confirm=5)
        active_plan = None

        async def ask(self, kind, payload, reply, timeout, message_id=None):
            return {"plan_id": payload["plan_id"], "approved": True, "reason": "space"}

    run = pure_run(Approving(None))
    run.result = {"run_id": "r"}
    typed = {"step_id": "s1", "action": "type", "text": "draft\n", "modifiers": [], "label": "type"}
    move = move_for(typed, Target(), player(), 1)
    await run.preview([move], "hybrid_vlm")
    assert move.step["risk_level"] == "destructive" and move.preview["risk_level"] == "destructive"


def test_an_alert_dialog_group_with_an_unframed_warning_is_a_dialog():
    tree = [
        node(0, "AXWindow", (0, 0, 800, 600), title="Notes"),
        node(1, "AXGroup", (200, 100, 400, 200), 0, subrole="AXApplicationAlertDialog"),
        node(2, "AXTextField", (220, 140, 300, 24), 1, title="Name", focused=True),
        node(3, "AXButton", (300, 250, 80, 24), 1, title="OK"),
        {"idx": 4, "parent": 1, "role": "AXStaticText", "description": "Permanently delete the file?"},
    ]
    obs = {"bundle_id": "com.example.Notes", "app_name": "Notes", "window_title": "Notes",
           "window_frame": {"x": 0, "y": 0, "w": 800, "h": 600},
           "ax_tree_json": {"bundle_id": "com.example.Notes", "nodes": tree, "truncated": False}}
    typed = {"step_id": "s1", "action": "type", "text": "x\n", "modifiers": []}
    assert move_for(typed, Target(), obs, 1).preview["risk_level"] == "destructive"


def test_a_focused_spin_box_whose_field_cannot_be_told_takes_the_key_itself():
    cut = player()
    cut["ax_tree_json"]["truncated"] = True
    answer = {"action": "hotkey", "key": "o", "modifiers": []}
    assert spin_box_field(cut) is None
    assert key_into_field(answer, cut) == ("O", 'the field "Current position"')


def test_two_unnamed_fields_with_different_identifiers_are_different_fields():
    from handiwork_core.runner import field_identity_now

    one, two = player("field"), player("field")
    nodes_of(one)[2]["identifier"] = "start"
    nodes_of(two)[2]["identifier"] = "end"
    assert field_identity_now(one) != field_identity_now(two)


class NoTreeOnRecheck(Player):
    """The look before honoring the exemption comes back without a tree."""

    def reset(self):
        super().reset()
        self.blind = False

    def snapshot(self):
        obs = super().snapshot()
        return obs | {"ax_tree_json": None} if self.blind else obs


def test_the_exemption_is_not_honored_when_the_recheck_has_no_tree(client, observation, monkeypatch, answer):
    import json

    from test_full35_replay import table

    from handiwork_core.vlm.router import MockProvider

    monkeypatch.setenv("HANDIWORK_MEMORY", "off")
    d = NoTreeOnRecheck(observation)
    plan, asked = [FIELD, PRESS_O, PRESS_O], []

    async def complete(self, request, model, usage):
        if request.context["purpose"] == "verify_goal":
            return json.dumps({"observation": "checked", "goal_achieved": False})
        asked.append(1)
        if len(asked) > len(plan):
            return json.dumps(answer | {"action": None, "done": True, "ax_id": None})
        step = plan[len(asked) - 1]
        if len(asked) == 3:
            d.blind = True
        if isinstance(step, dict):
            return json.dumps(answer | step)
        marks = table(request.context["observation"])
        ax_id = next(i for i, n in marks.items() if n.get("title") == step)
        return json.dumps(answer | {"action": "click", "label": step, "ax_id": ax_id})

    monkeypatch.setattr(MockProvider, "complete", complete)
    with client.websocket_connect("/ws") as ws:
        result = d.run(client, ws, arm=HYBRID)
    assert not result["ok"] and result["error"] == "INVALID_MODEL_HOTKEY", result
    assert [p["action"] for p in dispatched(d)] == ["click"]


async def test_an_esc_during_a_failed_goal_check_is_the_person_s_stop():
    from test_runner_gate import Session, pure_run

    from handiwork_core.vlm.provider import Reply

    class TimingOut:
        mode = "anthropic"
        calls = 0

        async def call(self, request, model=None):
            self.calls += 1
            return Reply(None, error="MODEL_TIMEOUT")

    session = Session(None)
    session.abort_error = lambda plan: CoreError("USER_ABORT")
    run = pure_run(session)
    run.router = TimingOut()
    run.result = {"run_id": "r"}
    run.plan = "p1"
    session.aborted = {"p1": "esc"}
    with pytest.raises(CoreError, match="USER_ABORT"):
        await run.goal_achieved()
    assert run.router.calls == 1  # no second call after the person stopped the plan


def test_a_screen_that_does_not_change_while_waiting_is_said_so(client, observation, monkeypatch, answer):
    prompts = scripted_menus(monkeypatch, answer, [FIELD, TYPE, "Source", PRESS_O, WAIT, WAIT], [False])
    d = Player(observation)
    with client.websocket_connect("/ws") as ws:
        d.run(client, ws, arm=HYBRID)
    note = "the screen is the same as before waiting"
    assert note not in prompts[5] and note in prompts[6]


class Ticking(Player):
    """A job's elapsed time changes on every look."""

    def reset(self):
        super().reset()
        self.ticks = 0

    def snapshot(self):
        self.ticks += 1
        obs = super().snapshot()
        clock = node(9, "AXStaticText", (-470, 190, 80, 20), 0, value=f"00:00:0{self.ticks % 10}")
        obs["ax_tree_json"]["nodes"].append(clock)
        return obs


def test_a_screen_that_changes_while_waiting_gets_no_such_note(client, observation, monkeypatch, answer):
    prompts = scripted_menus(monkeypatch, answer, [FIELD, TYPE, "Source", PRESS_O, WAIT, WAIT], [False])
    d = Ticking(observation)
    with client.websocket_connect("/ws") as ws:
        d.run(client, ws, arm=HYBRID)
    assert not any("the screen is the same as before waiting" in p for p in prompts)


async def test_an_esc_during_a_goal_check_that_errs_without_a_retry_is_the_person_s_stop():
    from test_runner_gate import Session, pure_run

    from handiwork_core.vlm.provider import Reply

    class Refusing:
        mode = "anthropic"

        async def call(self, request, model=None):
            return Reply(None, error="MODEL_REFUSED")

    session = Session(None)
    session.abort_error = lambda plan: CoreError("USER_ABORT")
    run = pure_run(session)
    run.router = Refusing()
    run.result = {"run_id": "r"}
    run.plan = "p1"
    session.aborted = {"p1": "esc"}
    with pytest.raises(CoreError, match="USER_ABORT"):
        await run.goal_achieved()
    session.aborted = {}
    with pytest.raises(CoreError, match="MODEL_REFUSED"):
        await run.goal_achieved()


# --- Codex's fifth review (review-typed-keys-5.md) ------------------------------------------------


class Recording:
    """A session that approves every plan as told and acknowledges every step."""

    timeouts = SimpleNamespace(confirm=5)
    active_plan = None

    def __init__(self, reason="autopilot"):
        self.reason, self.sent, self.aborted = reason, [], {}
        self.latest_tree = None

    async def ask(self, kind, payload, reply, timeout=None, message_id=None):
        self.sent.append((kind, payload))
        if kind == "flight_path_preview":
            return {"plan_id": payload["plan_id"], "approved": True, "reason": self.reason}
        return {"plan_id": payload["plan_id"], "step_id": payload["step_id"], "ok": True}

    async def halo(self, state):
        return None


async def test_a_step_learned_as_destructive_is_never_sent_below_that():
    from test_runner_gate import pure_run

    typed = {"step_id": "s1", "action": "type", "text": "draft\n", "modifiers": [], "label": "type"}
    run = pure_run(Recording("autopilot"))
    run.result = {"run_id": "r", "steps": []}
    move = move_for(typed, Target(), player(), 1)
    move.step["risk_level"] = "destructive"  # raised earlier; the preview dict still says caution
    with pytest.raises(CoreError, match="DESTRUCTIVE_NOT_CONFIRMED"):
        await run.execute(move, "compiled", None)
    assert not [p for k, p in run.session.sent if k == "execute_step"]
    run = pure_run(Recording("space"))
    run.result = {"run_id": "r", "steps": []}
    await run.execute(move, "compiled", None)
    sent = [p for k, p in run.session.sent if k == "execute_step"]
    assert [(p["risk_level"], p["confirmed"]) for p in sent] == [("destructive", True)]


async def test_an_esc_while_the_model_is_asked_ends_the_run_even_on_done():
    from test_runner_gate import pure_run

    from handiwork_core.vlm.provider import Reply

    class Done:
        mode = "anthropic"

        async def call(self, request, model=None):
            return Reply(dict(observation="", remaining_steps=[], done=True, dismiss=False, action=None,
                              label=None, ax_id=None, x=None, y=None, text=None, key=None, modifiers=[],
                              dx=None, dy=None, risk_level="safe"))

    session = Recording()
    session.abort_error = lambda plan: CoreError("USER_ABORT")
    run = pure_run(session)
    run.router, run.result, run.plan = Done(), {"run_id": "r", "steps": []}, "p1"
    session.aborted = {"p1": "esc"}
    with pytest.raises(CoreError, match="USER_ABORT"):
        await run.model_loop()


def test_the_wait_note_is_for_the_next_answer_only(client, observation, monkeypatch, answer):
    plan = [FIELD, TYPE, "Source", PRESS_O, WAIT, WAIT, "Source"]
    prompts = scripted_menus(monkeypatch, answer, plan, [False])
    d = Player(observation)
    with client.websocket_connect("/ws") as ws:
        d.run(client, ws, arm=HYBRID)
    note = "the screen is the same as before waiting"
    assert note in prompts[6] and note not in prompts[7]


@pytest.mark.parametrize("achieved", [True, False])
def test_done_right_after_the_wait_note_is_checked(client, observation, monkeypatch, answer, achieved):
    done = {"action": None, "done": True, "ax_id": None}
    scripted_menus(monkeypatch, answer, [FIELD, TYPE, "Source", PRESS_O, WAIT, WAIT, done], [achieved])
    d = Player(observation)
    with client.websocket_connect("/ws") as ws:
        result = d.run(client, ws, arm=HYBRID)
    assert result["ok"] == achieved, result
    if not achieved:
        assert result["error"] == "NO_PROGRESS"


def png(color):
    import base64
    import io

    from PIL import Image

    out = io.BytesIO()
    Image.new("RGB", (32, 32), color).save(out, format="PNG")
    return base64.b64encode(out.getvalue()).decode()


def test_a_screen_is_still_only_if_its_tree_and_its_image_are():
    from handiwork_core.runner import screen_still

    a, b = player() | {"window_b64": png("white")}, player() | {"window_b64": png("white")}
    assert screen_still(a, b)
    assert not screen_still(a, b | {"window_b64": png("black")})  # the same tree, another picture
    assert screen_still(a | {"ax_tree_json": None}, b | {"ax_tree_json": None})  # arm A: the image
    assert not screen_still(player() | {"ax_tree_json": None}, player() | {"ax_tree_json": None})


def test_a_dialog_named_for_its_consequence_or_shown_over_a_focused_field_counts():
    typed = {"step_id": "s1", "action": "type", "text": "x\n", "modifiers": []}
    named = sheet(["Cancel", "OK"])
    nodes_of(named)[1]["title"] = "Discard changes?"
    assert move_for(typed, Target(), named, 1).preview["risk_level"] == "destructive"
    # The alert is shown, but AX still names the search field behind it as focused.
    behind = player("field", extra=[
        node(5, "AXGroup", (-470, 90, 200, 80), 0, subrole="AXApplicationAlertDialog"),
        node(6, "AXStaticText", (-460, 100, 180, 20), 5, value="Delete the file?"),
        node(7, "AXButton", (-400, 140, 60, 24), 5, title="OK"),
    ])
    assert move_for(typed, Target(), behind, 1).preview["risk_level"] == "destructive"


class CutOnRecheck(NoTreeOnRecheck):
    """The look before honoring the exemption comes back cut, with only the window in it."""

    def snapshot(self):
        obs = Player.snapshot(self)
        if self.blind:
            window = obs["ax_tree_json"]["nodes"][0]
            obs["ax_tree_json"] = obs["ax_tree_json"] | {"nodes": [window], "truncated": True}
        return obs


def test_the_exemption_is_not_honored_when_the_recheck_cannot_place_the_key(
    client, observation, monkeypatch, answer
):
    import json

    from test_full35_replay import table

    from handiwork_core.vlm.router import MockProvider

    monkeypatch.setenv("HANDIWORK_MEMORY", "off")
    d = CutOnRecheck(observation)
    plan, asked = [FIELD, PRESS_O, PRESS_O], []

    async def complete(self, request, model, usage):
        if request.context["purpose"] == "verify_goal":
            return json.dumps({"observation": "checked", "goal_achieved": False})
        asked.append(1)
        if len(asked) > len(plan):
            return json.dumps(answer | {"action": None, "done": True, "ax_id": None})
        step = plan[len(asked) - 1]
        if len(asked) == 3:
            d.blind = True
        if isinstance(step, dict):
            return json.dumps(answer | step)
        marks = table(request.context["observation"])
        ax_id = next(i for i, n in marks.items() if n.get("title") == step)
        return json.dumps(answer | {"action": "click", "label": step, "ax_id": ax_id})

    monkeypatch.setattr(MockProvider, "complete", complete)
    with client.websocket_connect("/ws") as ws:
        result = d.run(client, ws, arm=HYBRID)
    assert not result["ok"] and result["error"] == "INVALID_MODEL_HOTKEY", result
    assert [p["action"] for p in dispatched(d)] == ["click"]


async def test_a_saved_dismissal_is_not_sent_when_another_dialog_joined_it():
    from unittest.mock import AsyncMock

    options = {"allow_heal": False, "selector_signals": ["ax"]}
    sheets = player("window", extra=[
        node(5, "AXSheet", (-470, 100, 200, 80), 0, title="Save?"),
        node(6, "AXSheet", (-470, 190, 200, 80), 0, title="Replace?"),
    ])
    run = SimpleNamespace(obs=sheets, caret_field=None, options=options)
    run.refresh, run.settle_tree, run.execute = AsyncMock(), AsyncMock(), AsyncMock()
    executor = SkillExecutor(run, {"steps": []}, {}, "task")
    blockers = {("AXSheet", None, "Save?")}
    key = {"action": "hotkey", "key": "escape", "modifiers": [], "step_id": "s1_dismiss", "label": "Cancel"}
    with pytest.raises(CoreError, match="POSTCONDITION_FAILED"):
        await executor.dismiss_blockers({"step_id": "s1", "action": "click"}, 1, blockers,
                                        {"dialogs": [list(b) for b in blockers], "step": key})
    assert run.execute.await_count == 0


async def test_a_step_raised_earlier_is_sent_at_its_higher_risk_without_autopilot():
    from test_runner_gate import pure_run

    typed = {"step_id": "s1", "action": "type", "text": "draft\n", "modifiers": [], "label": "type"}
    run = pure_run(Recording("space"))
    run.options["autopilot"] = False  # a person approves every plan: nothing is inferred
    run.result = {"run_id": "r", "steps": []}
    move = move_for(typed, Target(), player(), 1)
    move.step["risk_level"] = "destructive"
    await run.execute(move, "compiled", None)
    sent = [p for k, p in run.session.sent if k == "execute_step"]
    assert [(p["risk_level"], p["confirmed"]) for p in sent] == [("destructive", True)]


class RefusesUnconfirmedOnce(Recording):
    """The daemon judges the typed Return risky where it lands: it refuses it once without Space,
    and asks for Space for any plan whose step says destructive."""

    def __init__(self):
        super().__init__()
        self.refused = False

    async def ask(self, kind, payload, reply, timeout=None, message_id=None):
        self.sent.append((kind, payload))
        if kind == "flight_path_preview":
            risky = any(s["risk_level"] == "destructive" for s in payload["steps"])
            reason = "space" if risky else "autopilot"
            return {"plan_id": payload["plan_id"], "approved": True, "reason": reason}
        if not payload["confirmed"] and not self.refused:
            self.refused = True
            return {"plan_id": payload["plan_id"], "step_id": payload["step_id"], "ok": False,
                    "error_code": "DESTRUCTIVE_NOT_CONFIRMED"}
        return {"plan_id": payload["plan_id"], "step_id": payload["step_id"], "ok": True}


async def test_a_move_reused_after_an_escalation_is_previewed_as_destructive():
    from test_runner_gate import pure_run

    typed = {"step_id": "s1", "action": "type", "text": "draft\n", "modifiers": [], "label": "type"}
    run = pure_run(RefusesUnconfirmedOnce())
    run.result = {"run_id": "r", "steps": []}
    move = move_for(typed, Target(), player(), 1)
    await run.execute(move, "compiled", None)  # refused once, then sent with Space
    await run.execute(move, "compiled", None)  # reused, as a refocus retry does
    previews = [p for k, p in run.session.sent if k == "flight_path_preview"]
    assert previews[-1]["steps"][0]["risk_level"] == "destructive"
    sent = [p for k, p in run.session.sent if k == "execute_step"]
    assert [(p["risk_level"], p["confirmed"]) for p in sent][-1] == ("destructive", True)


# --- Codex's sixth review (review-typed-keys-6.md) ------------------------------------------------


def test_a_dialog_beside_the_focused_one_counts_too():
    typed = {"step_id": "s1", "action": "type", "text": "x\n", "modifiers": []}
    stacked = sheet(["Cancel", "Apply"])  # the Options sheet with the focused field
    stacked["ax_tree_json"]["nodes"] += [
        node(20, "AXSheet", (250, 50, 300, 120), 0, title="Discard changes?"),
        node(21, "AXButton", (400, 130, 60, 24), 20, title="OK"),
    ]
    assert move_for(typed, Target(), stacked, 1).preview["risk_level"] == "destructive"


def test_a_saved_key_fits_only_exactly_its_dialogs():
    from handiwork_core.compiler.skill_executor import keyboard_dismissal_fits

    notice = ("AXSheet", None, "Notice")
    obs = player("window", extra=[
        node(5, "AXSheet", (-470, 100, 200, 80), 0, title="Options"),
        node(6, "AXSheet", (-470, 190, 200, 80), 0, title="Notice"),
    ])
    assert keyboard_dismissal_fits(obs, {notice}, expected={("AXSheet", None, "Options")})
    assert not keyboard_dismissal_fits(obs, {notice})  # Options would be an extra dialog
    twins = player("window", extra=[
        node(5, "AXSheet", (-470, 100, 200, 80), 0, title="Notice"),
        node(6, "AXSheet", (-470, 190, 200, 80), 0, title="Notice"),
    ])
    assert not keyboard_dismissal_fits(twins, {notice})  # which Notice would get the key?


def test_any_done_after_the_wait_note_is_checked_until_a_step_runs(client, observation, monkeypatch, answer):
    done_clicking = {"action": "click", "done": True, "ax_id": 1, "label": "Time field"}
    scripted_menus(monkeypatch, answer, [FIELD, TYPE, "Source", PRESS_O, WAIT, WAIT, done_clicking], [False])
    d = Player(observation)
    with client.websocket_connect("/ws") as ws:
        result = d.run(client, ws, arm=HYBRID)
    assert not result["ok"] and result["error"] == "NO_PROGRESS", result


class EmptyOnRecheck(NoTreeOnRecheck):
    """The look before honoring the exemption comes back with an empty tree (a failed window read)."""

    def snapshot(self):
        obs = Player.snapshot(self)
        if self.blind:
            obs["ax_tree_json"] = obs["ax_tree_json"] | {"nodes": [], "truncated": False}
        return obs


def test_the_exemption_needs_a_window_on_the_recheck(client, observation, monkeypatch, answer):
    import json

    from test_full35_replay import table

    from handiwork_core.vlm.router import MockProvider

    monkeypatch.setenv("HANDIWORK_MEMORY", "off")
    d = EmptyOnRecheck(observation)
    plan, asked = [FIELD, PRESS_O, PRESS_O], []

    async def complete(self, request, model, usage):
        if request.context["purpose"] == "verify_goal":
            return json.dumps({"observation": "checked", "goal_achieved": False})
        asked.append(1)
        if len(asked) > len(plan):
            return json.dumps(answer | {"action": None, "done": True, "ax_id": None})
        step = plan[len(asked) - 1]
        if len(asked) == 3:
            d.blind = True
        if isinstance(step, dict):
            return json.dumps(answer | step)
        marks = table(request.context["observation"])
        ax_id = next(i for i, n in marks.items() if n.get("title") == step)
        return json.dumps(answer | {"action": "click", "label": step, "ax_id": ax_id})

    monkeypatch.setattr(MockProvider, "complete", complete)
    with client.websocket_connect("/ws") as ws:
        result = d.run(client, ws, arm=HYBRID)
    assert not result["ok"] and result["error"] == "INVALID_MODEL_HOTKEY", result


def test_a_control_becoming_available_or_a_changed_crop_is_a_change():
    from handiwork_core.runner import screen_still

    a = player() | {"window_b64": png("white")}
    b = copy.deepcopy(a)
    nodes_of(b)[3]["enabled"] = False
    assert not screen_still(a, b)
    assert screen_still(a | {"crop_b64": png("white")}, a | {"crop_b64": png("white")})
    assert not screen_still(a | {"crop_b64": png("white")}, a | {"crop_b64": png("black")})


async def test_an_esc_during_a_next_action_call_that_errs_is_the_person_s_stop():
    from test_runner_gate import pure_run

    from handiwork_core.vlm.provider import Reply

    class Refusing:
        mode = "anthropic"

        async def call(self, request, model=None):
            return Reply(None, error="MODEL_REFUSED")

    session = Recording()
    session.abort_error = lambda plan: CoreError("USER_ABORT")
    run = pure_run(session)
    run.router, run.result, run.plan = Refusing(), {"run_id": "r", "steps": []}, "p1"
    session.aborted = {"p1": "esc"}
    with pytest.raises(CoreError, match="USER_ABORT"):
        await run.model_loop()


async def test_a_dismissal_after_a_step_leaves_the_dialogs_from_before_it_out():
    from unittest.mock import AsyncMock

    options = {"allow_heal": False, "selector_signals": ["ax"]}
    shown = player("window", extra=[
        node(5, "AXSheet", (-470, 100, 200, 80), 0, title="Options"),
        node(6, "AXSheet", (-470, 190, 200, 80), 0, title="Notice"),
    ])
    key = {"action": "hotkey", "key": "escape", "modifiers": [], "step_id": "s1_dismiss", "label": "Close"}
    notice = ("AXSheet", None, "Notice")
    context = {"after_recoveries": {"s1": {"dialogs": [list(notice)], "step": key}}}
    for expected, sent in (({("AXSheet", None, "Options")}, 1), (None, 0)):
        run = SimpleNamespace(obs=shown, caret_field=None, options=options)
        run.refresh, run.settle_tree, run.execute = AsyncMock(), AsyncMock(), AsyncMock()
        executor = SkillExecutor(run, {"steps": []}, context, "task")
        move = move_for({"step_id": "s1", "action": "click", "label": "Apply"}, Target(), shown, 1)
        with pytest.raises(CoreError):
            await executor.dismiss_after(move, {notice}, expected=expected)
        assert run.execute.await_count == sent


def test_a_step_after_the_wait_note_ends_the_done_check(client, observation, monkeypatch, answer):
    plan = [FIELD, TYPE, "Source", PRESS_O, WAIT, WAIT, "Source"]
    scripted_menus(monkeypatch, answer, plan, [False])
    d = Player(observation)
    with client.websocket_connect("/ws") as ws:
        result = d.run(client, ws, arm=HYBRID)
    assert result["ok"], result  # done after a step since the note: no goal check


def test_a_saved_dismissal_before_a_step_needs_exactly_its_dialogs():
    notice = ["AXSheet", None, "Notice"]
    key = {"action": "hotkey", "key": "escape", "modifiers": [], "step_id": "s1_dismiss", "label": "Close"}
    guard = {"dialogs": [notice], "step": key}
    alone = player("window", extra=[node(5, "AXSheet", (-470, 100, 200, 80), 0, title="Notice")])
    executor = SkillExecutor(SimpleNamespace(obs=alone, caret_field=None), {}, {}, "task")
    assert executor.saved_recovery_usable(guard)
    executor.run.obs = player("window", extra=[
        node(5, "AXSheet", (-470, 100, 200, 80), 0, title="Notice"),
        node(6, "AXSheet", (-470, 190, 200, 80), 0, title="Replace?"),
    ])
    assert not executor.saved_recovery_usable(guard)  # another sheet may take the key
    click = guard | {"step": {"action": "click", "step_id": "s1_dismiss", "label": "OK"}}
    assert executor.saved_recovery_usable(click)  # a click finds its own button


# --- Codex's final check (review-typed-keys-7.md) -------------------------------------------------


def replaying(obs, steps, context, allow_heal=False):
    from unittest.mock import AsyncMock, Mock

    options = {"allow_heal": allow_heal, "selector_signals": ["ax"], "max_steps": 10, "parameters": {},
               "persist_heal": False, "arm": "arm_c_compiled_self_heal", "autopilot": True}
    run = SimpleNamespace(obs=obs, fresh=True, options=options, result={"run_id": "r", "steps": []},
                          session=SimpleNamespace(halo=AsyncMock()), compiled_estimate=None, caret_field=None,
                          approved={}, usage={"heals": 0})
    run.refresh, run.settle_tree = AsyncMock(), AsyncMock(return_value=False)
    run.limit, run.taken = Mock(), Mock(return_value=0)
    run.execute, run.preview = AsyncMock(), AsyncMock()
    skill = {"skill_id": "k", "steps": steps, "stats": {"runs": 0, "avg_ms": 0, "heals": 0}}
    return SkillExecutor(run, skill, context, "task"), run


def two_sheets():
    return player("window", extra=[
        node(5, "AXSheet", (-470, 100, 200, 80), 0, title="Notice"),
        node(6, "AXSheet", (-470, 190, 200, 80), 0, title="Replace?"),
        node(7, "AXButton", (-400, 220, 60, 24), 6, title="OK"),
    ])


async def test_a_step_is_not_done_behind_a_blocker_its_saved_dismissal_cannot_clear():
    source = {"step_id": "s1", "action": "click", "label": "Source",
              "ax_selector": {"role": "AXRadioButton", "title": "Source"}}
    key = {"action": "hotkey", "key": "escape", "modifiers": [], "step_id": "s1_dismiss", "label": "Close"}
    context = {"recoveries": {"s1": {"dialogs": [["AXSheet", None, "Notice"]], "step": key}}}
    replay, run = replaying(two_sheets(), [source], context)
    with pytest.raises(CoreError, match="DIALOG_STILL_PRESENT"):
        await replay.replay()
    assert run.execute.await_count == 0


async def test_a_learned_keyboard_dismissal_is_pressed_only_for_exactly_its_dialogs():
    escape = {"step_id": "s1", "action": "hotkey", "key": "escape", "modifiers": [], "label": "Close"}
    context = {"dismiss_if_present": {"s1": [["AXSheet", None, "Notice"]]}}
    replay, run = replaying(two_sheets(), [escape], context)
    with pytest.raises(CoreError, match="DIALOG_STILL_PRESENT"):
        await replay.replay()
    assert run.execute.await_count == 0
    alone = player("window", extra=[node(5, "AXSheet", (-470, 100, 200, 80), 0, title="Notice")])
    replay, run = replaying(alone, [escape], context)
    await replay.replay()
    assert run.execute.await_count == 1


def test_a_sheet_rooted_tree_or_a_menu_only_one_counts_as_evidence_correctly():
    menu_only = player()
    menu_only["ax_tree_json"]["nodes"] = [node(0, "AXMenuBar", (0, 0, 800, 24))]
    assert whole_field_selector_for(menu_only) is None


def whole_field_selector_for(before):
    from handiwork_core.compiler.skill_compiler import Trace, whole_field_selector

    action = {"step_id": "s1", "action": "type", "text": "00:00:04.000\n", "modifiers": [], "label": "type"}
    return whole_field_selector(Trace(action, before, Target(), after=player("field", value="00:00:04.000")))
