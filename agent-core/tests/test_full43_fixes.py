"""Regression tests for the failures traced in `full-haiku-43` (README section 25)."""

import copy
import json
from unittest.mock import AsyncMock

import pytest
from test_full13_replay import dispatched
from test_full21_replay import canvas, click
from test_full35_replay import node, table
from test_full39_fixes import BLANK, drawn
from test_service import Daemon, element_at

from handiwork_core.compiler.skill_compiler import Trace, compile_recording, compile_trace, compress
from handiwork_core.contracts import CoreError
from handiwork_core.grounding.hybrid_grounder import Target
from handiwork_core.grounding.prompting import render_request
from handiwork_core.runner import (
    COMPILED,
    HYBRID,
    LISTED_AGAIN,
    PURE,
    Run,
    controls_at,
    tree_window,
    trusted_control,
)

FRAME = {"x": -480, "y": 35, "w": 320, "h": 180}
SHEET = (-440, 100, 260, 100)
POINT = (-300, 162)  # on the sheet's pop-up, and on the pane's pop-up behind it
NORMALIZED = ((POINT[0] - FRAME["x"]) / FRAME["w"], (POINT[1] - FRAME["y"]) / FRAME["h"])
POPUP = "Bottom Right Hot Corner"
SETTINGS = "com.apple.systempreferences"


def pane(sheet, chosen="-", rooted=False):
    """Desktop & Dock with its Hot Corners button and a pane pop-up, and the sheet when open.
    `rooted`: the daemon reports the sheet as the window, as in the VM (full-haiku-43 dumps: no
    title, the sheet's own frame, the tree rooted at the AXSheet)."""
    popup = node(11, "AXPopUpButton", (-350, 150, 100, 24), 10, title=POPUP, value=chosen)
    if sheet and rooted:
        return [node(10, "AXSheet", SHEET), popup]
    tree = [
        node(0, "AXWindow", (-480, 35, 320, 180), title="Desktop & Dock"),
        node(1, "AXButton", (-460, 65, 90, 32), 0, title="Hot Corners…"),
        node(2, "AXPopUpButton", (-360, 150, 120, 24), 0, title="Minimize windows using"),
    ]
    if sheet:
        tree += [node(10, "AXSheet", SHEET, 0), popup]
    return tree


class HotCorners(Daemon):
    """The sheet shows on screen at once, but its tree arrives only once `caught` is set (the model
    answers from the screenshot before that)."""

    rooted = True

    def reset(self):
        super().reset()
        self.open = False
        self.chosen = "-"
        self.caught = True

    def look(self, sheet):
        obs = copy.deepcopy(self.obs) | {"window_title": "Desktop & Dock", "bundle_id": SETTINGS}
        if sheet and self.rooted:
            x, y, w, h = SHEET
            obs |= {"window_title": None, "window_frame": {"x": x, "y": y, "w": w, "h": h}}
        tree = pane(sheet, self.chosen, self.rooted)
        obs["ax_tree_json"] = {"bundle_id": SETTINGS, "nodes": tree, "truncated": False}
        return obs

    def snapshot(self):
        return self.look(self.open and self.caught)

    def act(self, p):
        assert p["confirmed"] or p["risk_level"] != "destructive"
        hit = element_at(self.look(self.open), p["x"], p["y"])
        if hit is None:
            return False
        if hit["idx"] == 1 and not self.open:
            self.open = True
            return True
        if hit["idx"] == 11:
            self.chosen = "Lock Screen"
            return True
        return False


def fake_behind(monkeypatch, verdicts):
    """Replace the freshness check: each call is held (True) or not (False) in turn; a held call
    reports the current look as the read that held it, so the refresh agrees with it."""
    calls = []
    verdicts = iter(verdicts)

    async def behind(self, answer, points):
        calls.append(answer)
        return self.obs if next(verdicts) else None

    monkeypatch.setattr(Run, "look_was_behind", behind)
    monkeypatch.setattr(Run, "moved_on", lambda self, trigger, seen, points, answer: True)
    return calls


def scripted(monkeypatch, answer, daemon, plan, lag=True, verdicts=None):
    """The model answers `plan` in order: "hot" and "popup" by number, "point" by the pop-up's
    place in the screenshot, then done. With `lag`, the tree shows the sheet only once the model
    has answered a point. Goal checks answer `verdicts` in order (True by default), and their
    instructions go to `verdicts.systems`. Returns the prompts."""
    from handiwork_core.vlm.router import MockProvider

    monkeypatch.setenv("HANDIWORK_MEMORY", "off")
    prompts = []

    async def complete(self, request, model, usage):
        ctx = request.context
        if ctx["purpose"] == "verify_goal":
            achieved = verdicts.pop(0) if verdicts else True
            if verdicts is not None:
                systems.append(request.system)
            return json.dumps({"observation": "checked", "goal_achieved": achieved})
        prompts.append(request.prompt)
        if len(prompts) == 1:
            daemon.caught = not lag
        step = plan[len(prompts) - 1] if len(prompts) <= len(plan) else "done"
        if isinstance(step, dict):
            if title := step.get("number_of"):  # by number, under the step's own label
                marks = table(ctx["observation"]).items()
                step = {k: v for k, v in step.items() if k != "number_of"}
                step["ax_id"] = next(i for i, n in marks if n.get("title") == title)
            return json.dumps(answer | step)
        if step == "done":
            return json.dumps(answer | {"action": None, "done": True, "ax_id": None})
        if step == "point":
            daemon.caught = True  # the tree catches up while the model answers
            x, y = NORMALIZED
            return json.dumps(
                answer
                | {"action": "click", "label": "Bottom-right corner dropdown", "ax_id": None, "x": x, "y": y}
            )
        title = {"hot": "Hot Corners…", "popup": POPUP}[step]
        ax_id = next(i for i, n in table(ctx["observation"]).items() if n.get("title") == title)
        return json.dumps(answer | {"action": "click", "label": title, "ax_id": ax_id})

    systems = []
    monkeypatch.setattr(MockProvider, "complete", complete)
    scripted.systems = systems
    return prompts


@pytest.mark.parametrize("rooted", [True, False])
def test_a_point_click_answered_before_the_sheet_reached_the_tree_is_asked_again(
    client, observation, monkeypatch, answer, rooted
):
    """full-haiku-43, Hot Corners, arm C: the model clicked "Bottom-right corner dropdown" by its
    place in the screenshot while the tree still held the pane. The step compiled with no control
    and no sheet; its Dark-mode replay missed by picture and its repair failed
    (DIALOG_REQUIRES_DISMISSAL). Now the tree is read again before such a click; it has changed
    under the point, so the click is not sent and the model is asked again on the fresh look,
    where it names the pop-up by number. An AX-only replay then needs no model call."""
    d = HotCorners(observation)
    d.rooted = rooted
    prompts = scripted(monkeypatch, answer, d, ["hot", "point", "popup"])
    with client.websocket_connect("/ws") as ws:
        learned = d.run(client, ws, arm=COMPILED)
        assert learned["ok"] and learned["compiled"] and d.chosen == "Lock Screen", learned
        assert len(dispatched(d)) == 2  # Hot Corners… and the pop-up: never the stale point click
        assert learned["telemetry"]["vlm_calls"] == 4
        assert LISTED_AGAIN in prompts[2] and LISTED_AGAIN not in prompts[3]
        (skill,) = client.get("/api/skills").json()
        selector = skill["steps"][1]["ax_selector"]
        assert selector["role"] == "AXPopUpButton" and selector["title"] == POPUP
        d.reset()
        replay = d.run(client, ws, arm=COMPILED, selector_signals=["ax"])
    assert replay["ok"] and replay["telemetry"]["vlm_calls"] == 0 and d.chosen == "Lock Screen", replay
    assert [(p["x"], p["y"]) for p in dispatched(d)][-1] == (-300, 162)  # the pop-up's center


def test_without_the_look_again_the_stale_click_compiles_to_no_control(
    client, observation, monkeypatch, answer
):
    """The same run with the check switched off learns the step as before: the click is sent by
    its point, and the step has no control (the old failure)."""
    fake_behind(monkeypatch, iter(lambda: False, None))
    d = HotCorners(observation)
    scripted(monkeypatch, answer, d, ["hot", "point"])
    with client.websocket_connect("/ws") as ws:
        assert d.run(client, ws, arm=COMPILED)["ok"]
        (skill,) = client.get("/api/skills").json()
    assert not skill["steps"][1]["ax_selector"]


@pytest.mark.parametrize("third_behind", [False, True])
def test_a_step_is_held_at_most_twice(client, observation, monkeypatch, answer, third_behind):
    """A second hold checks the fresh look again (Codex: it may show the old pane again). When the
    third answer's look is current its click goes; when it is behind too, the run stops rather
    than send a click no look has confirmed (Codex)."""
    calls = fake_behind(monkeypatch, [True, True, third_behind])
    d = HotCorners(observation)
    prompts = scripted(monkeypatch, answer, d, ["hot", "point", "point", "point"])
    with client.websocket_connect("/ws") as ws:
        result = d.run(client, ws, arm=HYBRID)
    assert len(calls) == 3
    if third_behind:
        assert not result["ok"] and result["error"] == "LOOK_BEHIND" and len(dispatched(d)) == 1, result
        return
    assert result["ok"] and d.chosen == "Lock Screen" and len(dispatched(d)) == 2, result
    # Held twice in a row, then sent: the note stood for the second and third point answers.
    assert [LISTED_AGAIN in p for p in prompts] == [False, False, True, True, False]


@pytest.mark.parametrize("achieved", [False, True])
def test_a_done_right_after_a_held_click_is_checked(client, observation, monkeypatch, answer, achieved):
    """Codex: "point, held, done" finished with nothing carried out. The goal check decides."""
    d = HotCorners(observation)
    verdicts = [achieved]
    scripted(monkeypatch, answer, d, ["hot", "point", "done"], verdicts=verdicts)
    with client.websocket_connect("/ws") as ws:
        result = d.run(client, ws, arm=HYBRID)
    assert result["ok"] is achieved and (achieved or result["error"] == "NO_PROGRESS"), result
    assert "its click was held back" in scripted.systems[0]


@pytest.mark.parametrize(
    "step",
    [
        # By its point, on the control its label names: the look is trusted as it is.
        {"action": "click", "label": POPUP, "ax_id": None, "x": NORMALIZED[0], "y": NORMALIZED[1]},
        # By number: the model chose from the list it was given, whatever it called the control.
        {"action": "click", "label": "the dropdown", "number_of": POPUP},
        # A scroll moves its area, whatever control is under the point.
        {"action": "scroll", "label": "pane", "ax_id": None, "x": NORMALIZED[0], "y": NORMALIZED[1],
         "dy": 3},
    ],
)
def test_a_click_the_look_already_names_is_not_held(client, observation, monkeypatch, answer, step):
    behind = fake_behind(monkeypatch, iter(lambda: True, None))
    d = HotCorners(observation)
    d.rooted = False  # the window stays the root, so the point maps onto it
    scripted(monkeypatch, answer, d, ["hot", step], lag=False)
    with client.websocket_connect("/ws") as ws:
        d.run(client, ws, arm=HYBRID)
    assert not behind
    assert len(dispatched(d)) == 2 and dispatched(d)[-1]["action"] == step["action"]


def test_arm_a_never_looks_again(client, observation, monkeypatch, answer):
    """The pure-vision arm's tree serves the safety gate only."""
    behind = fake_behind(monkeypatch, iter(lambda: True, None))
    d = HotCorners(observation)
    from handiwork_core.vlm.router import MockProvider

    monkeypatch.setenv("HANDIWORK_MEMORY", "off")
    x, y = NORMALIZED
    plan = iter([{"action": "click", "label": "Hot Corners…", "ax_id": None, "x": 0.1, "y": 0.25},
                 {"action": "click", "label": "Bottom-right corner dropdown", "ax_id": None, "x": x, "y": y}])

    async def complete(self, request, model, usage):
        if request.context["purpose"] == "verify_goal":
            return json.dumps({"observation": "checked", "goal_achieved": True})
        step = next(plan, None)
        return json.dumps(answer | (step or {"action": None, "done": True, "ax_id": None}))

    monkeypatch.setattr(MockProvider, "complete", complete)
    with client.websocket_connect("/ws") as ws:
        d.run(client, ws, arm=PURE)
    assert not behind


# --- The check itself -----------------------------------------------------------------------------


CLICK = {"action": "click", "label": "Bottom-right corner dropdown", "ax_id": None, "x": NORMALIZED[0],
         "y": NORMALIZED[1]}


def run_on(obs, reads, arm=HYBRID):
    """A Run whose look is `obs`; each daemon read returns the next of `reads` (the last repeats)."""
    seen = []

    class Session:
        latest_tree = None
        aborted = {}

        async def observe(self, include):
            seen.append(include)
            return copy.deepcopy(reads[min(len(seen), len(reads)) - 1])

    run = Run(dict(arm=arm, task_id="hot"), Session(), None, None)
    run.observe(obs)
    return run, seen


def look(sheet, rooted=False, **extra):
    obs = {"bundle_id": SETTINGS, "window_title": "Desktop & Dock", "window_frame": FRAME}
    if sheet and rooted:
        x, y, w, h = SHEET
        obs |= {"window_title": None, "window_frame": {"x": x, "y": y, "w": w, "h": h}}
    return obs | {"ax_tree_json": {"nodes": pane(sheet, rooted=rooted), "truncated": False}} | extra


def other_window():
    obs = look(False, window_title="Mission Control")
    obs["ax_tree_json"]["nodes"][0]["title"] = "Mission Control"
    return obs


def shifted():
    obs = look(False)
    obs["ax_tree_json"]["nodes"][2]["frame"] = {"x": -359, "y": 150, "w": 120, "h": 24}
    return obs


def with_node(extra):
    obs = look(False)
    obs["ax_tree_json"]["nodes"].append(extra)
    return obs


def moved_away():
    obs = look(False)
    obs["ax_tree_json"]["nodes"][2]["frame"] = {"x": -360, "y": 190, "w": 120, "h": 24}
    return obs


@pytest.mark.parametrize(
    "reads,count",
    [
        ([look(True, rooted=True)], 1),  # the daemon now reports the sheet as the window
        ([look(False), look(True)], 2),  # a new control under the point, in the same window
        ([other_window()], 1),  # another window of the app
        ([look(False) | {"ax_tree_json": {"nodes": []}}, look(False), moved_away()], 3),  # moved off
        # A Finder icon the model can choose by number (Codex: not one of the control roles).
        ([with_node(node(30, "AXImage", (-320, 155, 40, 14), 0, title="draft.txt", actions=["AXOpen"]))], 1),
    ],
)
async def test_the_look_was_behind_when_the_tree_changed_under_the_point(monkeypatch, reads, count):
    monkeypatch.setattr("asyncio.sleep", AsyncMock())
    run, seen = run_on(look(False), reads)
    assert await run.look_was_behind(CLICK, [POINT])
    assert seen == [["ax_tree"]] * count  # the tree only; the caller takes the full look


@pytest.mark.parametrize(
    "first,reads,count",
    [
        (look(False), [look(False)], 3),  # nothing changed: three reads, then the click goes
        # The captured image's frame is a point off the tree's own window: the same window (Codex).
        (look(False, window_frame=FRAME | {"x": -481}), [look(False)], 3),
        (look(False), [look(False) | {"ax_tree_json": {"nodes": []}}], 3),  # no tree to compare
        (look(True), [look(True)], 3),  # the sheet was already in the look
        (look(False), [shifted()], 3),  # a control a point off, still under the point (Codex)
        (look(False), [with_node(node(30, "AXStaticText", (-320, 155, 60, 14), 0, value="Off"))], 3),
    ],
)
async def test_the_look_was_current_when_nothing_changed_under_the_point(monkeypatch, first, reads, count):
    monkeypatch.setattr("asyncio.sleep", AsyncMock())
    run, seen = run_on(first, reads)
    assert not await run.look_was_behind(CLICK, [POINT])
    assert len(seen) == count


async def test_a_look_with_no_tree_is_behind_a_read_with_one(monkeypatch):
    """Codex: an empty first look made no reads at all, though the next read held the sheet."""
    monkeypatch.setattr("asyncio.sleep", AsyncMock())
    run, seen = run_on(look(False) | {"ax_tree_json": None}, [look(True, rooted=True)])
    assert await run.look_was_behind(CLICK, [POINT]) and len(seen) == 1


async def test_another_app_in_front_stops_the_run_before_the_stale_click(monkeypatch):
    """Codex: a read that shows another app must never let the old click through."""
    monkeypatch.setattr("asyncio.sleep", AsyncMock())
    run, _ = run_on(look(False), [look(False, bundle_id="com.apple.finder")])
    with pytest.raises(CoreError, match="FRONTMOST_APP_CHANGED"):
        await run.look_was_behind(CLICK, [POINT])


async def test_the_step_after_a_look_again_has_no_stale_hash(monkeypatch):
    """Codex: the hash the last step's ACK carried is of a screen older than the look asked again
    on, so the step taken from that look does not compare with it."""
    monkeypatch.setattr("asyncio.sleep", AsyncMock())
    sheet = look(True, rooted=True)
    run, _ = run_on(look(False), [sheet])
    run.bundle = SETTINGS
    run.check_plan = lambda: None
    x, y = NORMALIZED
    point = {"action": "click", "label": "Bottom-right corner dropdown", "ax_id": None, "x": x, "y": y}
    answers = iter([point, {"action": "click", "label": POPUP, "ax_id": 1}, {"done": True}])
    base = {"done": False, "dismiss": False, "action": None, "label": None, "ax_id": None, "x": None,
            "y": None, "text": None, "key": None, "modifiers": [], "risk_level": "safe"}

    async def model(*_, **__):
        return base | next(answers)

    async def execute(move, source, resolver, **_):
        return "after-popup"

    run.model, run.execute = model, execute
    run.trace = [Trace({"action": "click", "label": "Hot Corners…"}, look(False), Target(-415, 81),
                       post_hash="pane")]
    await run.model_loop()
    assert run.trace[-1].action["label"] == POPUP and run.trace[-1].before_hash is None


@pytest.mark.parametrize("page_changed", [True, False, "tab"])
async def test_a_click_after_a_look_again_is_a_repeat_only_on_the_same_screen(monkeypatch, page_changed):
    """(A countdown ticking between the two looks does not make it another screen; Codex.)"""
    """Codex: "Next" left the ACK hash unchanged while the page loaded; after the look again the
    new page's own "Next" (same identity, same title) was blocked as a repeat (NO_PROGRESS). The
    guard is lifted only when the look again shows another screen than the last step began on;
    on the same screen it still applies (Codex, eighteenth round)."""
    monkeypatch.setattr("asyncio.sleep", AsyncMock())
    sheet = look(True, rooted=True)
    sheet["ax_tree_json"]["nodes"].append(node(8, "AXStaticText", (-430, 110, 60, 14), 10, value="00:08"))
    earlier = copy.deepcopy(sheet)
    earlier["ax_tree_json"]["nodes"][-1]["value"] = "00:09"
    if page_changed == "tab":  # only a tab outside the sheet differed: the same page (Codex)
        earlier["ax_tree_json"]["nodes"].append(node(9, "AXTab", (-480, 20, 100, 14), title="Memory 19.5 MB"))
    elif page_changed:  # the page it began on had other controls
        earlier["ax_tree_json"]["nodes"].append(node(9, "AXButton", (-430, 170, 60, 20), 10, title="Back"))
    popup = Target(-300, 162, earlier["ax_tree_json"]["nodes"][1], "ax")
    run, _ = run_on(look(False), [sheet])
    run.check_plan = lambda: None
    run.goal_achieved = AsyncMock(return_value=False)
    x, y = NORMALIZED
    point = {"action": "click", "label": "Bottom-right corner dropdown", "ax_id": None, "x": x, "y": y}
    answers = iter([point, {"action": "click", "label": POPUP, "ax_id": 1}, {"done": True}])
    base = {"done": False, "dismiss": False, "action": None, "label": None, "ax_id": None, "x": None,
            "y": None, "text": None, "key": None, "modifiers": [], "risk_level": "safe"}
    sent = []

    async def model(*_, **__):
        return base | next(answers)

    async def execute(move, source, resolver, **_):
        sent.append(move.step["label"])
        return "after"

    run.model, run.execute = model, execute
    run.trace = [Trace({"action": "click", "label": POPUP}, earlier, popup, before_hash="h", post_hash="h")]
    if page_changed is True:
        await run.model_loop()
        assert sent == [POPUP] and not run.goal_achieved.await_count
    else:
        with pytest.raises(CoreError, match="NO_PROGRESS"):
            await run.model_loop()
        assert not sent and run.goal_achieved.await_count


@pytest.mark.parametrize(
    "label,role,title,value,trusted",
    [
        ("Minimize windows using", "AXPopUpButton", "Minimize windows using", None, True),
        ("Bottom-right corner dropdown", "AXPopUpButton", "Minimize windows using", None, False),
        ("Bottom-right corner dropdown", "AXPopUpButton", None, None, False),  # unnamed (Codex)
        (None, "AXPopUpButton", "Minimize windows using", None, False),  # no label to read it by
        ("west", "AXTextArea", None, '{"region": "west"}', True),  # the word it lands on, in its text
        ("west in survey.json text area", "AXTextArea", None, '{"region": "west"}', False),  # checked
        ("Search field", "AXTextField", "Search settings", None, True),  # its name
        ("Billing address field", "AXTextField", "Shipping address field", None, False),  # (Codex)
        ("First address field", "AXTextField", "Second address", None, False),  # ordinals kept (Codex)
        ("Bottom-right corner dropdown", "AXTextField", "Search settings", None, False),  # another (Codex)
        ("Minimize windows using", "AXGroup", "Minimize windows using", None, False),  # not a control
    ],
)
def test_a_point_click_is_checked_unless_its_control_is_named_by_the_label(
    label, role, title, value, trusted
):
    control = node(2, role, (-360, 150, 120, 24), 0, title=title, value=value)
    assert trusted_control({"label": label}, control) is trusted
    assert not trusted_control({"label": label}, None)


def captioned(switch_x=-290):
    """A named checkbox with its caption on the same row, in one group."""
    obs = look(False)
    obs["ax_tree_json"]["nodes"] += [
        node(20, "AXGroup", (-470, 190, 300, 24), 0),
        node(21, "AXStaticText", (-460, 192, 150, 20), 20, value="Show seconds"),
        node(22, "AXCheckBox", (switch_x, 192, 20, 20), 20, title="Show seconds", value="0"),
    ]
    return obs


async def test_the_toggle_a_click_would_move_to_is_checked_too(monkeypatch):
    """Codex: the model's point on a row caption stayed the same while the checkbox the click
    would be moved to had moved; the click went to the checkbox's old center."""
    monkeypatch.setattr("asyncio.sleep", AsyncMock())
    seen = captioned()
    on_caption = Target(-420, 202, None, "vlm")
    run, _ = run_on(seen, [captioned(switch_x=-250)])
    points = run.click_points({"action": "click", "label": "Show seconds"}, on_caption)
    assert points == [(-420, 202), (-280, 202)]
    caption_click = {"action": "click", "label": "Show seconds", "ax_id": None}
    assert await run.look_was_behind(caption_click, points)
    still, _ = run_on(seen, [seen])
    assert not await still.look_was_behind(caption_click, points)
    by_number, _ = run_on(seen, [seen])
    hit = Target(-280, 202, seen["ax_tree_json"]["nodes"][-1], "vlm")
    assert by_number.click_points({"action": "click", "label": "x"}, hit) == [(-280, 202)]


def test_the_tree_window_is_its_root_not_the_menu_bar():
    obs = look(True, rooted=True)
    obs["ax_tree_json"]["nodes"].insert(0, node(99, "AXMenuBar", (0, 0, 1024, 30)))
    assert tree_window(obs)[0] == "AXSheet"
    assert tree_window({"ax_tree_json": {"nodes": []}}) is None
    under = controls_at(look(True), *POINT)
    assert {c[2] for c in under} == {POPUP, "Minimize windows using"}
    behind = look(True)
    behind["ax_tree_json"]["nodes"][2]["frame"] = {"x": -360, "y": 190, "w": 120, "h": 24}
    assert {c[2] for c in controls_at(behind, *POINT)} == {POPUP}  # only what covers the point


# --- Canvas: a click that missed, redone at the shape ---------------------------------------------


def shot(selected, image=BLANK):
    return canvas(selected) | {"window_b64": image}


def faint_mark():
    """A two-point tool's anchor drawn 12 levels off the background: below PIXEL_NOISE."""
    import base64
    import io

    from PIL import Image

    image = Image.new("RGB", (64, 48), "#eeeeee")
    image.putpixel((10, 10), (0xE2, 0xEE, 0xEE))
    out = io.BytesIO()
    image.save(out, format="PNG")
    return base64.b64encode(out.getvalue()).decode()


def canvas_trace(miss_at=(614, 355), retry_label="Blue rectangle", between="Nothing selected",
                 selected="Selected shape-blue", miss_node=None, retry_action="click", condition=None,
                 drawn_between=False, hashes=(None, None), right_after=None, faint=False, no_after=False,
                 flagged=False):
    miss = click("Blue rectangle", shot("Nothing selected"), *miss_at)
    miss.target.node = miss_node
    miss.before_hash, miss.post_hash = hashes
    if condition:
        miss.action["postcondition_ax_contains"] = condition  # a recorded step that said what it shows
    seen = shot(between, (faint_mark() if faint else drawn()) if drawn_between or faint else BLANK)
    miss.after = shot(right_after) if right_after else seen
    if faint:
        seen = shot(between)
    if no_after:
        miss.after = None
    if flagged:  # Duplicate became enabled right after it (the daemon sends "enabled")
        miss.observation = copy.deepcopy(miss.observation)
        miss.observation["ax_tree_json"]["nodes"][3]["enabled"] = False
    retry = click(retry_label, seen, 569, 446)
    retry.action["action"] = retry_action
    retry.after = shot(selected)
    done = shot(selected)
    duplicate = Trace({"action": "click", "label": "Duplicate"}, done,
                      Target(84, 147, done["ax_tree_json"]["nodes"][3], "ax"), after=done)
    return [miss, retry, duplicate]


def test_a_missed_canvas_click_redone_on_the_shape_is_dropped():
    """full-haiku-43, canvas duplicate shape, arm C: the skill kept the click that missed the blue
    rectangle and the one that selected it. The moved replay's repair of the first selected the
    shape, so the second's repair proposed Duplicate and was refused (HEAL_ACTION_CHANGED). In
    that run's looks the miss changed neither the tree nor a single pixel."""
    entries = canvas_trace()
    assert compress(entries) == entries[1:]
    skill, _ = compile_trace("duplicate", "Select the blue rectangle and click Duplicate", entries)
    assert [s["label"] for s in skill["steps"]] == ["Blue rectangle", "Duplicate"]
    assert skill["steps"][0]["postcondition_ax_contains"] == "Selected shape-blue"


@pytest.mark.parametrize(
    "change",
    [
        dict(miss_at=(571, 448)),  # a second press on (nearly) the same point
        dict(retry_label="Red circle"),  # another thing
        dict(between="Selected shape-red"),  # the first click did something
        dict(selected="Nothing selected"),  # the retry selected nothing either
        dict(miss_node=node(9, "AXButton", (600, 340, 40, 30), 1, title="Blue")),  # hit a control
        dict(retry_action="double_click"),  # another kind of click
        dict(condition="Selected shape-blue"),  # the first click said what it would show
        dict(drawn_between=True),  # it drew something the tree does not show (Codex: an anchor)
        dict(hashes=("pane", "anchor")),  # its tree hash changed
        dict(right_after="First point set"),  # it said something, gone again by the retry (Codex)
        dict(faint=True),  # a faint anchor, under the noise level of the usual pixel check (Codex)
        dict(selected="Blue rectangle unavailable"),  # an error naming the shape is no selection
        dict(selected="Blue rectangle not selected"),  # says selected, and not
        dict(selected="Blue rectangle must be selected first"),  # asks for it (Codex)
        dict(selected="Red rectangle selected"),  # another shape, by a shared word (Codex)
        dict(selected="Selected red rectangle"),  # says selected first, but of another shape (Codex)
        dict(flagged=True),  # it enabled a button, and nothing else changed (Codex)
        dict(no_after=True),  # nothing was seen right after the first click
    ],
)
def test_a_canvas_click_that_was_not_a_plain_miss_is_kept(change):
    entries = canvas_trace(**change)
    assert compress(entries)[0] is entries[0]


def test_a_retry_in_another_window_keeps_the_miss():
    entries = canvas_trace()
    for entry in entries[1:]:
        entry.observation = entry.observation | {"window_title": "Other canvas"}
    assert compress(entries)[0] is entries[0]


def test_a_recording_of_two_clicks_known_by_selector_alone_still_compiles():
    """Codex: a Watch-Once record may carry a selector and no point; the rule must not do sums
    with a missing point."""
    record = dict(action_type="click", bundle_id="test", ax_selector={"role": "AXButton", "title": "Blue"})
    skill, _ = compile_recording("Blue", [record | {"seq": 1}, record | {"seq": 2}])
    assert len(skill["steps"]) == 2


# --- The consent rule holds for a click by its point ----------------------------------------------


def test_accept_clicked_by_its_point_is_swapped_like_one_clicked_by_number():
    """Codex: the consent guard returned at once for an answer with no number, so "Accept all
    cookies" clicked by its place went through as safe."""
    from handiwork_core.grounding.hybrid_grounder import least_sharing

    buttons = [("Export", 0), ("Accept all cookies", 100), ("Reject all", 200)]
    screen = {
        "window_frame": {"x": 0, "y": 0, "w": 400, "h": 40},
        "ax_tree_json": {"nodes": [
            {"role": "AXButton", "title": t, "frame": {"x": x, "y": 10, "w": 80, "h": 20}} for t, x in buttons
        ]},
    }
    accept = {"action": "click", "ax_id": None, "x": 0.35, "y": 0.5, "label": "Accept", "dismiss": False}
    out = least_sharing(accept, screen)
    assert out["ax_id"] == 3 and out["x"] is None and out["dismiss"] is True
    export = accept | {"x": 0.1}
    assert least_sharing(export, screen) is export
    for odd in (accept | {"x": None}, accept | {"x": 1.5}, accept | {"action": "right_click"}):
        assert least_sharing(odd, screen) is odd
    # A double-click presses the left button twice: one press on Reject instead (Codex).
    twice = least_sharing(accept | {"action": "double_click"}, screen)
    assert twice["action"] == "click" and twice["ax_id"] == 3
    zero = accept | {}  # a window of no width would put every point on Accept's column
    assert least_sharing(zero, screen | {"window_frame": {"x": 140, "y": 0, "w": 0, "h": 40}}) is zero
    framed = accept | {}
    assert least_sharing(framed, screen | {"window_frame": None}) is framed
    # A point past the window's edge is not read as the control that happens to lie there.
    beyond = copy.deepcopy(screen)
    beyond["ax_tree_json"]["nodes"].append(
        {"role": "AXButton", "title": "Accept all cookies", "frame": {"x": 560, "y": 10, "w": 80, "h": 20}}
    )
    outside = accept | {"x": 1.5}
    assert least_sharing(outside, beyond) is outside


# --- The goal check judges the result -------------------------------------------------------------


def test_the_goal_check_judges_the_result_not_a_message_for_each_action(observation):
    """VS Code sort lines: the goal check saw Alpha, Lima, Zulu and no unsaved dot, and said not
    achieved because nothing confirmed the sort or the save (full-haiku-41 to -43: six runs, one
    learning run lost its skill). The choices for an export are still not the export (Codex)."""
    options = dict(arm=HYBRID, task_id="t", prompt="Sort the lines and save")
    system = render_request(options, observation, [], [], "verify_goal", 3).system
    assert "even though it could look the same had it been so before" in system
    assert "unsaved changes on the document's own tab (a dot or an asterisk), that tab must be" in system
    assert "with no mark the document is saved, with one it is not" in system
    assert "a title without Edited means saved and Edited means not saved" in system
    assert "The choices made for an action that creates or sends something (a format, a file name" in system
    assert "are not its result" in system and "only when the screen shows it happened" in system
    assert "shows nothing about its result" in system  # a missing result still fails
    assert "a value in a dialog whose Apply or OK is still to be pressed is not applied yet" in system


# --- Consent, round 18 ----------------------------------------------------------------------------


def banner(*buttons, decline_elsewhere=False):
    """A page with a cookie banner (its text and buttons in one group) and, optionally, an
    invitation's Decline button outside it."""
    obs = look(False)
    tree = obs["ax_tree_json"]["nodes"]
    tree += [node(40, "AXGroup", (-470, 60, 300, 70), 0),
             node(41, "AXStaticText", (-460, 62, 200, 14), 40, value="We use cookies on this site")]
    for i, (title, x) in enumerate(buttons):
        tree.append(node(42 + i, "AXButton", (x, 100, 90, 20), 40, title=title))
    if decline_elsewhere:
        tree.insert(1, node(50, "AXButton", (-460, 180, 90, 20), 0, title="Decline invitation"))
    return obs


def at_button(obs, title):
    n = next(n for n in obs["ax_tree_json"]["nodes"] if n.get("title") == title)
    f, w = n["frame"], obs["window_frame"]
    x, y = f["x"] + f["w"] / 2, f["y"] + f["h"] / 2
    return {"action": "click", "label": title, "ax_id": None, "x": (x - w["x"]) / w["w"],
            "y": (y - w["y"]) / w["h"]}


@pytest.mark.parametrize("by_number", [False, True])
async def test_an_accept_click_is_held_when_a_refusal_has_come_up_since(monkeypatch, by_number):
    """Codex: the model's look showed only Accept; the next reads showed Accept and Reject, and the
    click went to Accept because nothing under its point had changed. The consent rule is asked
    again on each read, by point or by number."""
    from handiwork_core.grounding.hybrid_grounder import table

    monkeypatch.setattr("asyncio.sleep", AsyncMock())
    seen = banner(("Accept all cookies", -460))
    later = banner(("Accept all cookies", -460), ("Reject all", -360))
    click_ = at_button(seen, "Accept all cookies")
    if by_number:
        number = next(i for i, n in table(seen).items() if n.get("title") == "Accept all cookies")
        click_ = click_ | {"ax_id": number, "x": None, "y": None}
    point = (-415, 110)
    run, _ = run_on(seen, [later])
    assert await run.look_was_behind(click_, [point])
    alone, seen_reads = run_on(seen, [seen])
    assert not await alone.look_was_behind(click_, [point]) and len(seen_reads) == 3


def shop():
    """A web page with the step's next button gone and a cookie banner holding Accept and Reject."""
    tree = [node(0, "AXWindow", (0, 30, 1024, 678), title="Shop"),
            node(1, "AXWebArea", (0, 100, 1024, 600), 0, title="Shop"),
            node(2, "AXButton", (400, 500, 100, 30), 1, title="Next step"),
            node(3, "AXGroup", (0, 600, 1024, 100), 1),
            node(4, "AXStaticText", (10, 610, 400, 20), 3, value="We use cookies to improve this site"),
            node(5, "AXButton", (600, 650, 150, 30), 3, title="Accept all cookies"),
            node(6, "AXButton", (800, 650, 150, 30), 3, title="Reject all")]
    return {"bundle_id": "com.google.Chrome", "window_title": "Shop",
            "window_frame": {"x": 0, "y": 30, "w": 1024, "h": 678}, "ax_tree_json": {"nodes": tree}}


async def test_a_repair_never_learns_an_accept_button_for_the_step(monkeypatch):
    """Codex: with no blocker the step was not learned with, the consent rule was not applied to a
    repair, which took "Accept all cookies" for the missing Continue button (a page button, like
    it) and would have saved it as the step's control."""
    from test_full21_replay import content_executor, heal_answer

    from handiwork_core.grounding.hybrid_grounder import table

    monkeypatch.setattr("asyncio.sleep", AsyncMock())
    obs = shop()
    number = next(i for i, n in table(obs).items() if n.get("title") == "Accept all cookies")
    answer = heal_answer(action="click", label="Accept all cookies", ax_id=number)
    replay, step = content_executor(obs, "Continue", "click", answer)
    step["ax_selector"] = {
        "role": "AXButton", "title": "Continue", "ancestor_roles": ["AXWebArea", "AXWindow"]
    }
    with pytest.raises(CoreError, match="HEAL_ACTION_CHANGED"):
        await replay.model_repair(step, 1, may_dismiss=False)
    replay.execute_move.assert_not_called()


async def test_an_accept_click_by_number_waits_for_a_refusal_that_comes_up(monkeypatch):
    """The model's look listed only "Accept all cookies"; the tree read before the click lists
    "Reject all" too. The click is held, and on the fresh look the consent rule clicks Reject."""
    from handiwork_core.grounding.hybrid_grounder import table

    monkeypatch.setattr("asyncio.sleep", AsyncMock())
    seen = banner(("Accept all cookies", -460))
    later = banner(("Accept all cookies", -460), ("Reject all", -360))
    run, _ = run_on(seen, [later])
    run.check_plan = lambda: None

    def by_number(obs):
        return next(i for i, n in table(obs).items() if n.get("title") == "Accept all cookies")

    answers = iter([by_number(seen), by_number(later), None])
    base = {"done": False, "dismiss": False, "action": "click", "label": "Accept all cookies", "x": None,
            "y": None, "text": None, "key": None, "modifiers": [], "risk_level": "safe"}
    sent = []

    async def model(*_, **__):
        number = next(answers)
        return base | ({"ax_id": number} if number else {"done": True, "action": None, "ax_id": None})

    async def execute(move, source, resolver, **_):
        sent.append(move.step["label"])
        return "after"

    run.model, run.execute = model, execute
    await run.model_loop()
    assert sent == ["Reject all"]


def test_a_switch_the_list_does_not_number_still_counts_at_its_point():
    """Codex: Settings' AXSwitch is not numbered, so a switch moved off the old center went unseen."""
    obs = look(False)
    obs["ax_tree_json"]["nodes"].append(node(60, "AXSwitch", (-200, 192, 30, 20), 0))
    assert ("AXSwitch", None, None, None, None) in controls_at(obs, -185, 202)


@pytest.mark.parametrize("same_screen", [True, False])
def test_the_same_click_twice_compiles_once_only_from_the_same_screen(same_screen):
    """Codex: two "Next" clicks on successive wizard pages (same identity, same window) compiled to
    one, though the look again had shown the page change. A repeat is dropped only when both
    began on the same screen."""
    first_page = look(True, rooted=True)
    second_page = copy.deepcopy(first_page)
    second_page["ax_tree_json"]["nodes"][1]["value"] = "Lock Screen"  # text alone: the same screen
    if not same_screen:
        back = node(9, "AXButton", (-430, 170, 60, 20), 10, title="Back")
        second_page["ax_tree_json"]["nodes"].append(back)
    popup = first_page["ax_tree_json"]["nodes"][1]
    nxt = Trace({"action": "click", "label": POPUP}, first_page, Target(-300, 162, popup, "ax"),
                before_hash="h", post_hash="h", after=second_page)
    again = Trace({"action": "click", "label": POPUP}, second_page,
                  Target(-300, 162, second_page["ax_tree_json"]["nodes"][1], "ax"), after=second_page)
    assert len(compress([nxt, again])) == (1 if same_screen else 2)


# --- Round 19 -------------------------------------------------------------------------------------


def base_answer(**fields):
    return {"done": False, "dismiss": False, "action": None, "label": None, "ax_id": None, "x": None,
            "y": None, "text": None, "key": None, "modifiers": [], "risk_level": "safe"} | fields


@pytest.mark.parametrize("caught_up_by", [2, None])
async def test_the_look_asked_again_on_is_not_older_than_the_read_that_held_the_click(
    monkeypatch, caught_up_by
):
    """Codex: the tree read showed the sheet, the full refresh came back with the old pane, and the
    model's next answer chose from that pane by number. The refresh is taken again until it shows
    what the held read showed; if it never does, the run stops."""
    monkeypatch.setattr("asyncio.sleep", AsyncMock())
    sheet = look(True, rooted=True)
    reads = [sheet, look(False), sheet, sheet] if caught_up_by else [sheet, look(False)]
    run, seen = run_on(look(False), reads)
    run.check_plan = lambda: None
    x, y = NORMALIZED
    looks = []
    answers = iter([base_answer(action="click", label="Bottom-right corner dropdown", x=x, y=y),
                    base_answer(done=True)])

    async def model(*_, **__):
        looks.append(run.obs)
        return next(answers)

    run.model = model
    run.goal_achieved = AsyncMock(return_value=True)
    if caught_up_by:
        await run.model_loop()
        assert tree_window(looks[-1])[0] == "AXSheet"  # asked again on the sheet, not the old pane
    else:
        with pytest.raises(CoreError, match="LOOK_BEHIND"):
            await run.model_loop()
        assert len(looks) == 1


def moved_banner():
    return banner(("Accept all cookies", -440), ("Reject all", -340))


async def test_a_rewrite_to_reject_is_checked_where_it_will_click(monkeypatch):
    """Codex: the consent rule turned a click on Accept into Reject's number from the model's look;
    the banner had moved, and Reject's old place was Accept's. The rewrite is checked at the place
    it will click, as the model's own Accept choice."""
    monkeypatch.setattr("asyncio.sleep", AsyncMock())
    seen = banner(("Accept all cookies", -460), ("Reject all", -360))
    accept = at_button(seen, "Accept all cookies")
    reject_center = (-315, 110)
    run, _ = run_on(seen, [moved_banner()])
    assert await run.look_was_behind(accept, [reject_center]) is not None
    steady, reads = run_on(seen, [seen])
    assert await steady.look_was_behind(accept, [reject_center]) is None and len(reads) == 3


async def test_an_accept_choice_needs_a_usable_read_and_a_twin_elsewhere_is_not_a_change(monkeypatch):
    """Codex: three empty replies let an accept-style click through unchecked; and two identical
    Accept buttons in different rows ended a run that nothing had changed in."""
    monkeypatch.setattr("asyncio.sleep", AsyncMock())
    seen = banner(("Accept all cookies", -460), ("Reject all", -360))
    accept = at_button(seen, "Accept all cookies")
    empty = seen | {"ax_tree_json": {"nodes": []}}
    run, _ = run_on(seen, [empty])
    assert await run.look_was_behind(accept, [(-415, 110)]) is run.obs
    twins = copy.deepcopy(seen)
    twin = node(70, "AXButton", (-460, 200, 90, 20), 0, title="Accept all cookies")
    twins["ax_tree_json"]["nodes"].append(twin)
    still, _ = run_on(twins, [twins])
    assert await still.look_was_behind(at_button(twins, "Accept all cookies"), [(-415, 110)]) is None
    # Each twin is told apart by where it starts, so a refusal that comes up beside one counts.
    lone = copy.deepcopy(twins)
    kept = [n for n in lone["ax_tree_json"]["nodes"] if n.get("title") != "Reject all"]
    lone["ax_tree_json"]["nodes"] = kept
    later, _ = run_on(lone, [twins])
    assert await later.look_was_behind(at_button(lone, "Accept all cookies"), [(-415, 110)]) is not None


async def test_another_control_hit_at_the_point_is_a_change(monkeypatch):
    """Codex: two overlapping controls both still covered the point after a resize, but the click
    now hit the other one."""
    monkeypatch.setattr("asyncio.sleep", AsyncMock())
    resized = look(False)
    resized["ax_tree_json"]["nodes"][2]["frame"] = {"x": -330, "y": 155, "w": 60, "h": 14}  # now the smaller
    resized["ax_tree_json"]["nodes"].append(node(31, "AXButton", (-360, 150, 120, 24), 0, title="Next"))
    before = look(False)
    before["ax_tree_json"]["nodes"].append(node(31, "AXButton", (-360, 150, 120, 24), 0, title="Next"))
    before["ax_tree_json"]["nodes"][2]["frame"] = {"x": -370, "y": 140, "w": 140, "h": 40}  # was the larger
    run, _ = run_on(before, [resized])
    assert await run.look_was_behind(CLICK, [POINT]) is not None


async def test_an_esc_during_a_read_stops_before_another_look(monkeypatch):
    """Codex: an Esc while the tree was read led to a full look and another model call."""
    monkeypatch.setattr("asyncio.sleep", AsyncMock())
    run, seen = run_on(look(False), [look(True)])

    def stop():
        raise CoreError("USER_ABORT")

    run.check_plan = stop
    with pytest.raises(CoreError, match="USER_ABORT"):
        await run.look_was_behind(CLICK, [POINT])
    assert len(seen) == 1


async def test_a_lone_accept_button_is_never_a_repair_for_another_step(monkeypatch):
    """Codex: with no Reject listed, "Accept all cookies" passed as the renamed Continue button."""
    from test_full21_replay import content_executor, heal_answer

    from handiwork_core.grounding.hybrid_grounder import table

    monkeypatch.setattr("asyncio.sleep", AsyncMock())
    obs = shop()
    obs["ax_tree_json"]["nodes"].pop()  # no Reject
    number = next(i for i, n in table(obs).items() if n.get("title") == "Accept all cookies")
    replay, step = content_executor(obs, "Continue", "click", heal_answer(
        action="click", label="Accept all cookies", ax_id=number))
    step["ax_selector"] = {
        "role": "AXButton", "title": "Continue", "ancestor_roles": ["AXWebArea", "AXWindow"]
    }
    with pytest.raises(CoreError, match="HEAL_ACTION_CHANGED"):
        await replay.model_repair(step, 1, may_dismiss=False)
    replay.execute_move.assert_not_called()


async def test_a_rewrite_to_reject_in_the_loop_waits_for_the_banner_to_settle(monkeypatch):
    """The model clicks Accept by its place; the consent rule turns that into Reject's number on
    the model's look; the banner has moved since. The click is held, and the model is asked again
    on the moved banner, where the rule clicks Reject at its new place."""
    monkeypatch.setattr("asyncio.sleep", AsyncMock())
    seen = banner(("Accept all cookies", -460), ("Reject all", -360))
    moved = moved_banner()
    run, _ = run_on(seen, [moved])
    run.check_plan = lambda: None
    asked = []
    sent = []

    async def model(*_, **__):
        asked.append(run.obs)
        if len(asked) <= 2:
            place = at_button(run.obs, "Accept all cookies")
            return base_answer(action="click", **{k: place[k] for k in ("label", "x", "y")})
        return base_answer(done=True)

    async def execute(move, source, resolver, **_):
        sent.append((move.step["label"], move.target.x))
        return "after"

    run.model, run.execute = model, execute
    await run.model_loop()
    assert sent == [("Reject all", -295)] and len(asked) == 3  # Reject at its moved place


async def test_a_step_that_is_itself_an_accept_button_may_still_be_repaired(monkeypatch):
    """The consent refusal is for another step's control: a step learned on "Accept invite" (an
    invitation, not a consent prompt) may be repaired onto its renamed "Accept invitation"."""
    from test_full21_replay import content_executor, heal_answer

    from handiwork_core.grounding.hybrid_grounder import table

    monkeypatch.setattr("asyncio.sleep", AsyncMock())
    obs = shop()
    tree = obs["ax_tree_json"]["nodes"]
    del tree[3:]  # no banner
    tree.append(node(7, "AXButton", (600, 650, 150, 30), 1, title="Accept invitation"))
    number = next(i for i, n in table(obs).items() if n.get("title") == "Accept invitation")
    replay, step = content_executor(obs, "Accept invite", "click", heal_answer(
        action="click", label="Accept invitation", ax_id=number))
    step["ax_selector"] = {
        "role": "AXButton", "title": "Accept invite", "ancestor_roles": ["AXWebArea", "AXWindow"]
    }
    await replay.model_repair(step, 1, may_dismiss=False)
    replay.execute_move.assert_awaited()


# --- Round 20 -------------------------------------------------------------------------------------


def test_the_refusal_comes_from_the_accept_buttons_own_prompt():
    """Codex: a click on "Accept all cookies" was turned into "Decline invitation", the first
    refusal in the tree, though "Reject all" sat in the cookie banner. With no refusal in the
    banner, an invitation's Decline elsewhere is not one either."""
    from handiwork_core.grounding.hybrid_grounder import least_sharing

    obs = banner(("Accept all cookies", -460), ("Reject all", -360), decline_elsewhere=True)
    assert least_sharing(at_button(obs, "Accept all cookies"), obs)["label"] == "Reject all"
    lone = banner(("Accept all cookies", -460), decline_elsewhere=True)
    accept = at_button(lone, "Accept all cookies")
    assert least_sharing(accept, lone) is accept


async def test_a_reject_covered_by_another_control_is_never_clicked(monkeypatch):
    """Codex: a smaller "Allow" over Reject's center took the rewritten click; every read agreed."""
    monkeypatch.setattr("asyncio.sleep", AsyncMock())
    seen = banner(("Accept all cookies", -460), ("Reject all", -360))
    seen["ax_tree_json"]["nodes"].append(node(48, "AXButton", (-330, 105, 30, 10), 40, title="Allow"))
    run, _ = run_on(seen, [seen])
    run.check_plan = lambda: None
    place = at_button(seen, "Accept all cookies")
    answers = iter([base_answer(action="click", **{k: place[k] for k in ("label", "x", "y")})])

    async def model(*_, **__):
        return next(answers)

    run.model, run.execute = model, AsyncMock()
    with pytest.raises(CoreError, match="CONSENT_REFUSAL_COVERED"):
        await run.model_loop()
    run.execute.assert_not_called()


async def test_the_answer_after_a_hold_is_checked_even_by_number(monkeypatch):
    """Codex: after a hold, a numbered answer from a look that had gone old again was sent
    unchecked. The answer after a hold is read against the tree whatever it is."""
    monkeypatch.setattr("asyncio.sleep", AsyncMock())
    sheet = look(True, rooted=True)
    run, _ = run_on(look(False), [sheet])
    run.check_plan = lambda: None
    calls = []
    real = Run.look_was_behind

    async def spy(self, answer, points):
        calls.append(answer.get("ax_id"))
        return await real(self, answer, points)

    monkeypatch.setattr(Run, "look_was_behind", spy)
    x, y = NORMALIZED
    answers = iter([base_answer(action="click", label="Bottom-right corner dropdown", x=x, y=y),
                    base_answer(action="click", label=POPUP, ax_id=1), base_answer(done=True)])

    async def model(*_, **__):
        return next(answers)

    run.model, run.execute = model, AsyncMock(return_value="after")
    await run.model_loop()
    assert calls == [None, 1] and run.execute.await_count == 1


def test_a_sheet_still_filling_in_is_past_the_stale_look_and_the_old_pane_is_not(monkeypatch):
    """Codex: a sheet that loads in stages ended a valid run with LOOK_BEHIND, because the full
    look had more of the sheet than the read that held the click."""
    stale = look(False)
    partial = look(True, rooted=True)
    partial["ax_tree_json"]["nodes"] = partial["ax_tree_json"]["nodes"][:1]  # the sheet, still empty
    full = look(True, rooted=True)
    run, _ = run_on(full, [full])
    assert run.moved_on(partial, stale, [POINT], CLICK)
    back, _ = run_on(stale, [stale])
    assert not back.moved_on(partial, stale, [POINT], CLICK)
    shifted_read = moved_away()  # same window, the control under the point moved off
    assert not back.moved_on(shifted_read, stale, [POINT], CLICK)
    assert run_on(full, [full])[0].moved_on(shifted_read, stale, [POINT], CLICK)
    empty_seen, _ = run_on(stale, [stale])
    assert empty_seen.moved_on(stale, stale, [POINT], CLICK)  # no usable read before: any tree


def test_a_tab_title_outside_the_page_does_not_make_another_page():
    """Codex: Chrome's tab title gained "Memory usage - 19.5 MB" while the wizard's Next stayed;
    the repeat guard was lifted and both clicks compiled. The page holding Next decides."""
    from handiwork_core.compiler.skill_compiler import owner_state

    page = shop()
    nxt = page["ax_tree_json"]["nodes"][2]
    tab = copy.deepcopy(page)
    tab_title = "Shop - Memory usage 19.5 MB"
    tab["ax_tree_json"]["nodes"].insert(1, node(90, "AXTab", (0, 40, 200, 30), 0, title=tab_title))
    assert owner_state(tab, tab["ax_tree_json"]["nodes"][3]) == owner_state(page, nxt)
    advanced = copy.deepcopy(page)
    advanced["ax_tree_json"]["nodes"].append(node(91, "AXButton", (100, 500, 100, 30), 1, title="Back"))
    assert owner_state(advanced, advanced["ax_tree_json"]["nodes"][2]) != owner_state(page, nxt)
    assert owner_state(page, None) != owner_state(advanced, None)  # no node: the whole window


@pytest.mark.parametrize(
    "step_label,button,repaired",
    [
        ("Turn on Wi-Fi", "Enable Wi-Fi", False),  # accept-style for a step that did not accept: fails safe
        ("Accept invite", "Accept invitation", True),  # the step accepts, and this is no consent grant
        ("Accept invite", "Accept all cookies", False),  # a consent grant for another step (Codex)
        ("Continue", "Accept invitation", False),  # accepting on the user's behalf (Codex)
    ],
)
async def test_a_repair_refuses_consent_grants_only(monkeypatch, step_label, button, repaired):
    from test_full21_replay import content_executor, heal_answer

    from handiwork_core.grounding.hybrid_grounder import table

    monkeypatch.setattr("asyncio.sleep", AsyncMock())
    obs = shop()
    tree = obs["ax_tree_json"]["nodes"]
    if button in ("Enable Wi-Fi", "Accept invitation"):
        del tree[3:]
        tree.append(node(7, "AXButton", (600, 650, 150, 30), 1, title=button))
    else:
        tree.pop()  # no Reject: a lone Accept in the cookie banner
    number = next(i for i, n in table(obs).items() if n.get("title") == button)
    answer = heal_answer(action="click", label=button, ax_id=number)
    replay, step = content_executor(obs, step_label, "click", answer)
    step["ax_selector"] = {
        "role": "AXButton", "title": step_label, "ancestor_roles": ["AXWebArea", "AXWindow"]
    }
    if repaired:
        await replay.model_repair(step, 1, may_dismiss=False)
        replay.execute_move.assert_awaited()
    else:
        with pytest.raises(CoreError, match="HEAL_ACTION_CHANGED"):
            await replay.model_repair(step, 1, may_dismiss=False)


def test_a_page_with_no_consent_wording_keeps_an_invitations_decline_out():
    """Accept invitation beside Decline invitation, and no privacy text anywhere: no rewrite."""
    from handiwork_core.grounding.hybrid_grounder import least_sharing

    page = shop()
    tree = page["ax_tree_json"]["nodes"]
    del tree[3:]
    tree += [node(8, "AXGroup", (0, 600, 1024, 100), 1),
             node(9, "AXButton", (600, 650, 150, 30), 8, title="Accept invitation"),
             node(10, "AXButton", (800, 650, 150, 30), 8, title="Decline invitation")]
    choice = at_button(page, "Accept invitation")
    assert least_sharing(choice, page) is choice
    # Only the buttons say so: "Accept all cookies" beside "Reject all", no other text.
    tree[-2]["title"], tree[-1]["title"] = "Accept all cookies", "Reject all"
    assert least_sharing(at_button(page, "Accept all cookies"), page)["label"] == "Reject all"


def test_a_consent_grant_is_known_by_its_label_or_its_prompt():
    from handiwork_core.grounding.hybrid_grounder import consent_prompt

    page = shop()
    tree = page["ax_tree_json"]["nodes"]
    accept = tree[5]
    assert consent_prompt(accept, page)  # "Accept all cookies"
    tree[4]["value"] = "Team lunch"
    assert consent_prompt(accept, page)  # by its own label alone
    tree[4]["value"] = "We use cookies to improve this site"
    accept["title"] = "Accept all"
    assert consent_prompt(accept, page)  # by the banner's "We use cookies"
    tree[4]["value"] = "Team lunch"
    assert not consent_prompt(accept, page)
    assert not consent_prompt(node(1, "AXButton", (0, 0, 10, 10), title="Enable Wi-Fi"), {"ax_tree_json": {}})


def test_moved_on_needs_a_tree_another_window_or_another_consent_decision():
    stale = look(False)
    tree_less = stale | {"ax_tree_json": None}
    nothing, _ = run_on(tree_less, [tree_less])
    assert not nothing.moved_on(stale, stale, [POINT], CLICK)  # no usable read, no tree now
    other = other_window()
    in_other, _ = run_on(other, [other])
    assert in_other.moved_on(moved_away(), stale, [POINT], CLICK)  # same window held it; now another
    seen = banner(("Accept all cookies", -460))
    later = banner(("Accept all cookies", -460), ("Reject all", -360))
    accept = at_button(seen, "Accept all cookies")
    still, _ = run_on(seen, [seen])
    assert not still.moved_on(later, seen, [(-415, 110)], accept)
    now, _ = run_on(later, [later])
    assert now.moved_on(later, seen, [(-415, 110)], accept)


def test_compression_keeps_one_click_when_only_a_tab_outside_the_page_changed():
    page = shop()
    nxt = page["ax_tree_json"]["nodes"][2]
    tab = copy.deepcopy(page)
    tab["ax_tree_json"]["nodes"].insert(1, node(90, "AXTab", (0, 40, 200, 30), 0, title="Shop - 19.5 MB"))
    first = Trace({"action": "click", "label": "Next step"}, page, Target(450, 515, nxt, "ax"),
                  before_hash="h", post_hash="h", after=tab)
    again = Trace({"action": "click", "label": "Next step"}, tab,
                  Target(450, 515, tab["ax_tree_json"]["nodes"][3], "ax"), after=tab)
    assert len(compress([first, again])) == 1


# --- Round 21 -------------------------------------------------------------------------------------


def consent_page(*groups, notice="We use cookies on this site", flat_text=None):
    """A web page whose banner holds the notice and, in its own row, the buttons."""
    tree = [node(0, "AXWindow", (0, 30, 1024, 678), title="Shop"),
            node(1, "AXWebArea", (0, 100, 1024, 600), 0, title="Shop"),
            node(3, "AXGroup", (0, 560, 1024, 140), 1)]
    if notice:
        tree.append(node(4, "AXStaticText", (10, 570, 400, 20), 3, value=notice))
    tree.append(node(5, "AXGroup", (0, 640, 1024, 50), 3))  # the button row
    for i, title in enumerate(groups):
        tree.append(node(10 + i, "AXButton", (100 + 200 * i, 650, 150, 30), 5, title=title))
    return {"bundle_id": "com.google.Chrome", "window_title": "Shop",
            "window_frame": {"x": 0, "y": 30, "w": 1024, "h": 678}, "ax_tree_json": {"nodes": tree}}


@pytest.mark.parametrize(
    "buttons,notice,expected",
    [
        (("Accept all cookies", "Reject all"), "We use cookies on this site", "Reject all"),  # row (Codex)
        (("Accept all", "Only necessary"), None, "Only necessary"),  # only the labels say so (Codex)
        (("Accept invitation", "Decline invitation"), None, "Accept invitation"),  # no consent at all
    ],
)
def test_the_refusal_in_a_button_row_beside_the_notice(buttons, notice, expected):
    from handiwork_core.grounding.hybrid_grounder import least_sharing

    page = consent_page(*buttons, notice=notice)
    out = least_sharing(at_button(page, buttons[0]), page)
    assert out["label"] == expected


def test_a_consent_grant_is_found_under_any_number_of_wrappers():
    """Codex: "Allow" inside three nested groups, the location explanation just outside them."""
    from handiwork_core.grounding.hybrid_grounder import consent_prompt

    tree = [node(0, "AXWindow", (0, 0, 800, 600), title="Maps"),
            node(1, "AXStaticText", (10, 10, 400, 20), 0, value="Maps would like to access your location"),
            node(2, "AXGroup", (0, 100, 800, 200), 0), node(3, "AXGroup", (0, 100, 800, 200), 2),
            node(4, "AXGroup", (0, 100, 800, 200), 3),
            node(5, "AXButton", (100, 150, 80, 20), 4, title="Allow")]
    obs = {"ax_tree_json": {"nodes": tree}}
    assert consent_prompt(tree[-1], obs)


def test_an_empty_refresh_never_counts_as_past_the_stale_look():
    """Codex: a hold, then empty trees, and the repeated click on Accept went as "safe"."""
    stale = banner(("Accept all cookies", -460))
    trigger = banner(("Accept all cookies", -460), ("Reject all", -360))
    empty = stale | {"ax_tree_json": {"nodes": []}}
    run, _ = run_on(empty, [empty])
    assert not run.moved_on(trigger, stale, [(-415, 110)], at_button(stale, "Accept all cookies"))


def test_two_dialogs_with_one_approve_each_are_two_approvals():
    """Codex: "Approve report A" then "Approve report B", each with Approve; the second ACK came
    before any change was visible, and compression kept one approval."""
    def dialog(name):
        tree = [node(0, "AXWindow", (0, 0, 800, 600), title="Reports"),
                node(1, "AXSheet", (100, 100, 400, 200), 0, title=name),
                node(2, "AXButton", (300, 250, 80, 24), 1, title="Approve")]
        frame = {"x": 0, "y": 0, "w": 800, "h": 600}
        return {"bundle_id": "x", "window_title": "Reports", "window_frame": frame,
                "ax_tree_json": {"nodes": tree}}

    a, b = dialog("Approve report A"), dialog("Approve report B")
    approve = {"action": "click", "label": "Approve"}
    first = Trace(approve, a, Target(340, 262, a["ax_tree_json"]["nodes"][2], "ax"),
                  before_hash="h", post_hash="h", after=b)
    second = Trace(approve, b, Target(340, 262, b["ax_tree_json"]["nodes"][2], "ax"), after=b)
    assert len(compress([first, second])) == 2
