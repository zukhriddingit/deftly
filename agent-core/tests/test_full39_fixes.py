"""Offline regressions from full-haiku-39."""

import base64
import copy
import io
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from PIL import Image, ImageDraw
from test_full13_replay import dispatched
from test_full21_replay import at, canvas, content_executor, heal_answer
from test_full35_replay import Menus, node, scripted_menus
from test_runner_gate import FRAME, Session, WaitingRouter, _no_sleep, pure_run
from test_service import Daemon, element_at

from handiwork_core.compiler.skill_compiler import Trace, offset_point, text_offset
from handiwork_core.compiler.skill_executor import MissingPostcondition, SkillExecutor
from handiwork_core.contracts import CoreError
from handiwork_core.grounding.hybrid_grounder import (
    Target,
    center,
    fractions,
    move_for,
    table,
)
from handiwork_core.runner import HYBRID, IMAGE_RETRIES


class LateImageSession(Session):
    """The first `empty` window captures come back without an image (dense canvas, arm A)."""

    def __init__(self, empty):
        super().__init__(None)
        self.empty = empty

    async def observe(self, include=("window",)):
        obs = await super().observe(include)
        if len(self.calls) > self.empty:
            obs |= {"window_b64": "aGk=", "window_frame": FRAME, "app_name": "Example"}
        return obs


def blind_run(session, monkeypatch, tmp_path):
    monkeypatch.setattr("asyncio.sleep", _no_sleep)
    monkeypatch.setenv("HANDIWORK_EVENT_LOG", str(tmp_path / "events.jsonl"))
    run = pure_run(session)
    run.obs = {k: v for k, v in run.obs.items() if k != "window_b64"}
    run.router = WaitingRouter(0)
    return run


def events(tmp_path, kind):
    log = tmp_path / "events.jsonl"
    lines = log.read_text().splitlines() if log.exists() else []
    return [e for e in map(json.loads, lines) if e["event"] == kind]


@pytest.mark.parametrize("empty", [0, 1, IMAGE_RETRIES - 1])
async def test_arm_a_looks_again_when_the_window_image_is_missing(monkeypatch, tmp_path, empty):
    session = LateImageSession(empty)
    run = blind_run(session, monkeypatch, tmp_path)
    await run.model()
    assert run.router.calls == 1 and run.obs["window_b64"] == "aGk="
    assert session.calls == [["window"]] * (empty + 1)  # still the screenshot alone
    assert [e["attempt"] for e in events(tmp_path, "window_image_missing")] == list(range(1, empty + 2))


async def test_arm_a_still_stops_when_no_image_ever_comes(monkeypatch, tmp_path):
    session = LateImageSession(IMAGE_RETRIES)
    run = blind_run(session, monkeypatch, tmp_path)
    with pytest.raises(CoreError, match="MISSING_WINDOW_IMAGE"):
        await run.model()
    assert run.router.calls == 0 and len(session.calls) == IMAGE_RETRIES


async def test_an_image_already_there_is_not_taken_again(monkeypatch, tmp_path):
    session = LateImageSession(0)
    run = blind_run(session, monkeypatch, tmp_path)
    run.obs["window_b64"] = "aGk="
    await run.model()
    assert session.calls == [] and not events(tmp_path, "window_image_missing")


async def test_other_arms_and_heals_never_wait_for_an_image(monkeypatch, tmp_path):
    session = LateImageSession(IMAGE_RETRIES)
    run = blind_run(session, monkeypatch, tmp_path)
    await run.ensure_image("heal")  # a heal shows the marked tree view, not the bare screenshot
    run.options["arm"] = HYBRID
    await run.ensure_image("next_action")
    assert session.calls == []


# --- A repair click that changed nothing (dense canvas, arm C, moved) ------------------------------

BLUE = (829, 566)  # inside the moved blue rectangle
MISS = (716.8, 504.6)  # run-20261127-3347215031: 0.7, 0.7 of the window, 3 points left of it


def b64(image):
    buf = io.BytesIO()
    image.save(buf, format="PNG")
    return base64.b64encode(buf.getvalue()).decode()


BLANK = b64(Image.new("RGB", (64, 48), "#eeeeee"))
def drawn():
    image = Image.new("RGB", (64, 48), "#eeeeee")
    ImageDraw.Draw(image).rectangle([30, 10, 50, 30], fill="red")  # a selection drawn on the canvas
    return b64(image)


DRAWN = drawn()


def shot(selected, image=BLANK, **extra):
    return canvas(selected) | {"window_b64": image} | extra


def canvas_repair(monkeypatch, answers, outcomes, later=()):
    """`outcomes`: per dispatched repair, None (the postcondition shows) or the screen it left.
    `later`: what each look after a click reads, in order (then the screen the click left)."""
    monkeypatch.setattr("asyncio.sleep", AsyncMock())
    obs = shot("Nothing selected")
    replay, step = content_executor(obs, "Blue rectangle on canvas", "click", None)
    step["postcondition_ax_contains"] = "Selected shape-blue"
    replay.run.model = AsyncMock(side_effect=answers)
    left = iter(outcomes)
    clicked = []

    async def execute_move(move, source, resolver, **_):
        clicked.append(move)
        screen = next(left)
        if screen is None:
            replay.run.obs = shot("Selected shape-blue")
            return True
        replay.run.obs = screen
        raise MissingPostcondition("POSTCONDITION_FAILED")

    looks = list(later)

    async def refresh(include):
        if looks and clicked:  # the looks after the click, not the repair's first
            replay.run.obs = looks.pop(0)

    replay.execute_move = execute_move
    replay.run.refresh = refresh
    replay.run.late_success = Mock()
    replay.clicked = clicked
    return replay, step, obs


def click_at(obs, point):
    nx, ny = at(obs, *point)
    return heal_answer(action="click", label="Blue rectangle on canvas", x=nx, y=ny)


async def test_a_repair_click_that_changed_nothing_is_asked_about_once_more(monkeypatch):
    obs = shot("Nothing selected")
    replay, step, obs = canvas_repair(monkeypatch, [click_at(obs, MISS), click_at(obs, BLUE)], [obs, None])
    trace, *_ = await replay.model_repair(step, 1, may_dismiss=False)
    assert (round(trace.target.x), round(trace.target.y)) == BLUE
    first, second = (c.args[1] for c in replay.run.model.await_args_list)
    assert "missed_click" not in first
    assert "x=0.700, y=0.700" in second["missed_click"] and second["label"] == step["label"]


async def test_only_one_more_try(monkeypatch):
    obs = shot("Nothing selected")
    replay, step, obs = canvas_repair(monkeypatch, [click_at(obs, MISS)] * 3, [obs, obs])
    with pytest.raises(CoreError, match="POSTCONDITION_FAILED"):
        await replay.model_repair(step, 1, may_dismiss=False)
    assert replay.run.model.await_count == 2


@pytest.mark.parametrize(
    "after",
    [
        shot("Selected shape-red"),  # the click did something else: never repeated
        shot("Nothing selected", window_title="Other"),
        shot("Nothing selected", image=DRAWN),  # only the picture changed (Codex: a canvas)
        canvas("Nothing selected"),  # no picture to compare: assume it changed
    ],
)
async def test_a_repair_click_that_changed_the_screen_is_not_repeated(monkeypatch, after):
    obs = shot("Nothing selected")
    replay, step, obs = canvas_repair(monkeypatch, [click_at(obs, MISS), click_at(obs, BLUE)], [after, None])
    with pytest.raises(CoreError, match="POSTCONDITION_FAILED"):
        await replay.model_repair(step, 1, may_dismiss=False)
    assert replay.run.model.await_count == 1


async def test_a_click_whose_effect_came_late_is_not_repeated(monkeypatch):
    # Codex, sixth review: the learned text appeared just after the wait; the click had worked.
    obs = shot("Nothing selected")
    replay, step, obs = canvas_repair(
        monkeypatch,
        [click_at(obs, MISS), click_at(obs, BLUE)],
        [obs, None],
        later=[shot("Selected shape-blue")],
    )
    trace, *_ = await replay.model_repair(step, 1, may_dismiss=False)
    assert replay.run.model.await_count == 1 and (trace.target.x, trace.target.y) == MISS
    replay.run.late_success.assert_called_once_with("s1")  # the failed record is corrected


async def test_an_effect_that_shows_just_before_the_second_answer_ends_the_repair(monkeypatch):
    # Codex, seventh review: still nothing after 1 s, but the effect is there on the next look.
    obs = shot("Nothing selected")
    replay, step, obs = canvas_repair(
        monkeypatch,
        [click_at(obs, MISS), click_at(obs, BLUE)],
        [obs, None],
        later=[obs, shot("Selected shape-blue")],
    )
    trace, *_ = await replay.model_repair(step, 1, may_dismiss=False)
    assert replay.run.model.await_count == 1 and (trace.target.x, trace.target.y) == MISS


async def test_the_learned_text_in_another_window_is_not_the_effect(monkeypatch):
    # Codex, seventh review: a document of the same app came forward and holds the text.
    obs = shot("Nothing selected")
    replay, step, obs = canvas_repair(
        monkeypatch,
        [click_at(obs, MISS), click_at(obs, BLUE)],
        [obs, None],
        later=[shot("Selected shape-blue", window_title="Other canvas")],
    )
    with pytest.raises(CoreError, match="POSTCONDITION_FAILED"):
        await replay.model_repair(step, 1, may_dismiss=False)
    assert replay.run.model.await_count == 1
    replay.run.late_success.assert_not_called()


async def test_a_missed_control_is_never_clicked_again(monkeypatch):
    # Codex, seventh review: a button's click may have acted; only page content is retried.
    obs = shot("Nothing selected")
    duplicate = heal_answer(action="click", label="Duplicate", ax_id=next(
        i for i, n in table(obs).items() if n.get("title") == "Duplicate"))
    replay, step, obs = canvas_repair(monkeypatch, [duplicate, duplicate], [obs, None])
    step.update(label="Duplicate", ax_selector={"role": "AXButton", "title": "Duplicate", "page": True})
    with pytest.raises(CoreError, match="POSTCONDITION_FAILED"):
        await replay.model_repair(step, 1, may_dismiss=False)
    assert replay.run.model.await_count == 1


def test_a_color_change_of_equal_brightness_is_a_change():
    from handiwork_core.compiler.skill_executor import pixels_changed

    def solid(color):
        return {"window_b64": b64(Image.new("RGB", (8, 8), color))}

    red, green = (200, 0, 0), (0, 102, 0)  # nearly the same gray (60 and 60)
    assert pixels_changed(solid(red), solid(green))
    assert not pixels_changed(solid(red), solid(red))


def test_a_late_success_corrects_the_last_step_record(monkeypatch):
    run = pure_run(Session(None))
    run.result["steps"] = [{"step_id": "s1", "action": "click", "label": "Blue", "ok": False,
                            "error_code": "POSTCONDITION_FAILED"}]
    run.history = [{"action": "click", "label": "Blue", "ok": False}]
    run.late_success("s2")  # another step's record is left alone
    assert not run.result["steps"][0]["ok"]
    run.late_success("s1")
    assert run.result["steps"][0]["ok"] and run.result["steps"][0]["error_code"] is None
    assert run.history[0]["ok"]


async def test_the_one_extra_try_is_a_click(monkeypatch):
    # Codex, sixth and ninth reviews: a scroll on the extra try would earn another click, and its
    # look skipped the first click's late-effect check. The extra try may only click.
    obs = shot("Nothing selected")
    scroll = heal_answer(action="scroll", label="Canvas", x=0.5, y=0.5, dy=-3)
    replay, step, obs = canvas_repair(
        monkeypatch, [click_at(obs, MISS), scroll, click_at(obs, BLUE)], [obs, None]
    )
    replay.live_target = AsyncMock(return_value=None)
    with pytest.raises(CoreError, match="POSTCONDITION_FAILED"):
        await replay.model_repair(step, 1, may_dismiss=False)
    assert replay.run.model.await_count == 2
    replay.run.execute.assert_not_awaited()  # the scroll was not sent


# --- A word in a text area after the window shrank (VS Code edit JSON, arm C, moved) -------------

LINE = '{"station":"west","depth":12}'
AREA = (119, 120, 210, 18)  # the editor line's text area, the same in both windows
WEST = (200, 236)  # the word's x span in the fake editor
LEARNED = {"x": 0, "y": 30, "w": 1024, "h": 680}  # run-20261127-c379f5b2bb
MOVED = {"x": 0, "y": 30, "w": 750, "h": 560}  # run-20261127-0a0d7a861e


class Editor(Daemon):
    """A one-line editor: a double-click inside the word selects it, typing replaces it."""

    def reset(self):
        super().reset()
        self.value, self.selected, self.saved = LINE, False, False
        self.area_x = AREA[0]

    def snapshot(self):
        obs = copy.deepcopy(self.obs)
        x, y, w, h = AREA
        obs["window_title"] = "survey.json"
        obs["ax_tree_json"]["nodes"] = [
            node(0, "AXWindow", tuple(obs["window_frame"].values()), title="survey.json"),
            node(1, "AXTextArea", (self.area_x, y, len(self.value) * w / len(LINE), h), 0,
                 title="survey.json", value=self.value, focused=True),
        ]
        return obs

    def act(self, p):
        if p["action"] == "double_click":
            hit = element_at(self.snapshot(), p["x"], p["y"])
            offset = self.area_x - AREA[0]
            self.selected = bool(hit) and WEST[0] + offset <= p["x"] < WEST[1] + offset
        elif p["action"] == "type" and self.selected:
            self.value, self.selected = self.value.replace("west", p["text"]), False
        elif p["action"] == "hotkey":
            self.saved = True
        return True


def editor(observation, frame):
    obs = copy.deepcopy(observation) | {"window_frame": dict(frame), "window_b64": None, "crop_b64": None}
    return Editor(obs)


def learn_word(client, ws, observation, monkeypatch, answer):
    d = editor(observation, LEARNED)
    area = next(i for i, n in table(d.snapshot()).items() if n["role"] == "AXTextArea")
    # The model's answer in the learning run: the text area's mark and the word's point.
    nx, ny = 0.2, 0.14
    plan = [
        {"action": "double_click", "label": "west", "ax_id": area, "x": nx, "y": ny},
        {"action": "type", "text": "east", "label": None, "ax_id": None},
        {"action": "hotkey", "key": "s", "modifiers": ["cmd"], "label": None, "ax_id": None},
    ]
    scripted_menus(monkeypatch, answer, plan)
    result = d.run(client, ws, task_id="dense_vscode_edit_json", prompt="Replace west with east and save.",
                   parameters={})
    assert result["ok"] and result["compiled"] and d.value == LINE.replace("west", "east"), result
    point = dispatched(d)[0]
    assert (point["x"], point["y"]) == (204.8, 30 + 0.14 * 680)
    return d


def replay_word(client, ws, observation, frame, area_x=AREA[0]):
    d = editor(observation, frame)
    d.area_x = area_x
    result = d.run(client, ws, task_id="dense_vscode_edit_json", prompt="Replace west with east and save.",
                   parameters={})
    return d, result


@pytest.mark.parametrize("area_x", [AREA[0], AREA[0] + 40])  # the line also moved with a sidebar
def test_a_word_is_found_in_its_text_area_after_the_window_shrank(
    client, observation, monkeypatch, answer, area_x
):
    with client.websocket_connect("/ws") as ws:
        learn_word(client, ws, observation, monkeypatch, answer)
        d, result = replay_word(client, ws, observation, MOVED, area_x)
    assert result["ok"] and result["telemetry"]["vlm_calls"] == 0, result
    assert d.value == LINE.replace("west", "east") and d.saved
    first = dispatched(d)[0]
    where = (first["action"], round(first["x"], 1), round(first["y"], 1))
    assert where == ("double_click", round(204.8 + area_x - AREA[0], 1), 125.2)


def area_node(value=LINE, x=AREA[0], w=AREA[2]):
    return {"frame": {"x": x, "y": AREA[1], "w": w, "h": AREA[3]}, "value": value}


def test_other_text_in_the_area_is_not_given_the_old_offset():
    stored = text_offset(Target(204.8, 125.2), area_node())
    assert (stored["dx"], stored["dy"], stored["w"], stored["h"]) == (85.8, 5.2, 210, 18) and stored["text"]
    assert offset_point(stored, area_node()) == (204.8, 125.2)
    assert offset_point(stored, area_node(w=240)) is None  # a longer line
    # Codex, sixth review: the same size with other text puts another word there.
    assert offset_point(stored, area_node('{"station":"east","depth":12}')) is None
    assert offset_point(stored, area_node(None)) is None  # no text to compare
    assert offset_point(text_offset(Target(204.8, 125.2), area_node(None)), area_node(None)) is None
    # Text at the daemon's 200-character cap may be cut: no digest, so the offset is never used.
    long = "x" * 200
    assert text_offset(Target(204.8, 125.2), area_node(long))["text"] is None
    assert offset_point(None, area_node()) is None
    # The first stored format, a list with the digest, is still read (Codex, eighth review).
    assert offset_point([85.8, 5.2, 210, 18, stored["text"]], area_node()) == (204.8, 125.2)
    first = [85.8, 5.2, 210, 18, stored["text"]]
    assert offset_point(first, area_node('{"station":"east","depth":12}')) is None


ON_WEST = list(fractions(MOVED, 204.8, 125.2))  # a stored fraction that lands on the word here

WORD_STEP = {
    "step_id": "s1", "action": "double_click", "label": "west", "relative_window_xy": [0.2, 0.14],
    "ax_selector": {"role": "AXTextArea", "title": "survey.json", "page": False},
}


def word_replay(area, frame=MOVED, evidence=True, fraction=None):
    window_node = node(0, "AXWindow", tuple(frame.values()), title="survey.json")
    text_area = node(
        1, "AXTextArea", tuple(area["frame"].values()), 0, title="survey.json", value=area["value"]
    )
    obs = {"bundle_id": "com.microsoft.VSCode", "window_title": "survey.json", "window_frame": dict(frame),
           "window_b64": None, "ax_tree_json": {"nodes": [window_node, text_area]}}
    step = dict(WORD_STEP, relative_window_xy=fraction or WORD_STEP["relative_window_xy"])
    context = {"text_area_points": {"s1": True}}
    if evidence:
        context["text_area_offsets"] = {"s1": text_offset(Target(204.8, 125.2), area_node())}
    replay = SkillExecutor(SimpleNamespace(obs=obs, options={"allow_heal": True}), {}, context, "word")
    return replay, step


def test_a_word_whose_text_changed_is_repaired_not_guessed():
    # Codex, seventh review: other text of the same size ("west" became "east"), and the stored
    # window fraction lands inside the line: with the word's text recorded, that is a repair.
    swapped = area_node('{"station":"east","depth":12}')
    replay, step = word_replay(swapped, fraction=ON_WEST)
    assert replay.target(step, ["ax", "phash"]) is None
    # A step learned without the text's digest still uses its window fraction, as before.
    replay, step = word_replay(swapped, evidence=False, fraction=ON_WEST)
    assert round(replay.target(step, ["ax", "phash"]).x, 1) == 204.8


def test_every_word_point_must_be_inside_the_window():
    # Codex, sixth and seventh reviews: a text area clipped by the window's right edge.
    clipped = area_node(x=720)
    replay, step = word_replay(clipped)
    assert replay.target(step, ["ax"]) is None  # the offset point, x 805.8
    replay, step = word_replay(clipped, evidence=False, fraction=[1.0, ON_WEST[1]])
    assert replay.target(step, ["ax"]) is None  # the stored fraction, x 750 (the edge itself)
    replay, step = word_replay(area_node())
    assert replay.target(step, ["ax"]).x == 204.8


async def test_a_repair_may_name_the_text_area_and_point_at_the_word(monkeypatch):
    # Codex, sixth review: model_target keeps a point inside the text area's mark; the repair
    # refused it as if it were the bare mark.
    monkeypatch.setattr("asyncio.sleep", AsyncMock())
    replay, step = word_replay(area_node())
    obs = replay.run.obs
    mark = next(i for i, n in table(obs).items() if n["role"] == "AXTextArea")
    run = replay.run
    run.fresh, run.result = True, {"run_id": "r"}
    run.refresh, run.settle_tree = AsyncMock(), AsyncMock(return_value=False)
    run.model_include, run.limit = Mock(return_value=["ax_tree"]), Mock()
    run.model_move = lambda step, target, obs, i, *_a, **_k: move_for(step, target, obs, i)
    replay.execute_move = AsyncMock(return_value=True)
    nx, ny = fractions(obs["window_frame"], 204.8, 125.2)
    word = heal_answer(action="double_click", label="west", ax_id=mark, x=nx, y=ny)
    run.model = AsyncMock(return_value=word)
    trace, *_ = await replay.model_repair(step, 1, may_dismiss=False)
    assert (round(trace.target.x, 1), round(trace.target.y, 1)) == (204.8, 125.2)
    run.model = AsyncMock(return_value=heal_answer(action="double_click", label="west", ax_id=mark))
    with pytest.raises(CoreError, match="HEAL_TARGET_MISSING"):  # the bare mark still cannot
        await replay.model_repair(step, 1, may_dismiss=False)


def healing(observation, context):
    d = editor(observation, MOVED)
    obs = d.snapshot()
    area = obs["ax_tree_json"]["nodes"][1]
    step = dict(WORD_STEP)
    run = SimpleNamespace(obs=obs, options={"allow_heal": True, "persist_heal": False},
                          usage={"heals": 0}, session=SimpleNamespace(halo=AsyncMock()))
    replay = SkillExecutor(run, {"steps": [step]}, context, "word")
    return replay, step, obs, area


async def test_a_healed_word_position_replaces_the_learned_offset(observation):
    old = {"dx": 1.0, "dy": 1.0, "w": 210, "h": 18, "text": "x"}
    context = {"text_area_points": {"s1": True}, "text_area_offsets": {"s1": old}}
    replay, step, obs, area = healing(observation, context)
    replay.model_repair = AsyncMock(return_value=(Trace(step, obs, Target(220.0, 128.0, area, "vlm")),
                                                  "safe", False, set()))
    await replay.heal(step, step, 1, may_dismiss=False)
    new = context["text_area_offsets"]["s1"]
    assert (new["dx"], new["dy"], new["w"], new["h"]) == (101.0, 8.0, 210, 18) and new["text"]
    context["text_area_points"]["s1"] = False  # a caret click at the center keeps no offset
    context["text_area_offsets"]["s1"] = None
    await replay.heal(step, step, 1, may_dismiss=False)
    assert context["text_area_offsets"]["s1"] is None


async def test_a_recording_learns_the_offset_from_its_first_word_repair(observation):
    # Codex, sixth review: a recording has no text_area_points flag; an off-center repair is a word.
    context = {}
    replay, step, obs, area = healing(observation, context)
    replay.model_repair = AsyncMock(return_value=(Trace(step, obs, Target(220.0, 128.0, area, "vlm")),
                                                  "safe", False, set()))
    await replay.heal(step, step, 1, may_dismiss=False)
    assert context["text_area_points"]["s1"] is True
    learned = context["text_area_offsets"]["s1"]
    assert (learned["dx"], learned["dy"]) == (101.0, 8.0)
    context.clear()  # a repair at the area's center (a caret click) learns no word
    caret = Trace(step, obs, Target(*center(area["frame"]), area, "ax"))
    replay.model_repair = AsyncMock(return_value=(caret, "safe", False, set()))
    await replay.heal(step, step, 1, may_dismiss=False)
    assert "s1" not in context.get("text_area_offsets", {})


# --- Cmd+H for Replace (VS Code edit JSON, arm A, fix39-check-1) -----------------------------------

HIDE = {"action": "hotkey", "key": "h", "modifiers": ["cmd"], "ax_id": None, "label": None}


@pytest.mark.parametrize(
    "key,mods,left",
    [
        ("h", ["cmd"], ("Cmd+H", "hides")),
        ("H", ["command"], ("Cmd+H", "hides")),
        ("q", ["cmd"], ("Cmd+Q", "quits")),
        ("q", ["cmd", "shift"], ("Cmd+Q", "logs out of or locks")),
        ("q", ["cmd", "ctrl"], ("Cmd+Q", "logs out of or locks")),
        ("h", ["cmd", "option"], None),  # hides the other apps
        ("h", ["cmd", "shift"], None),  # Finder's Home folder
        ("h", [], None),
        ("w", ["cmd"], None),
    ],
)
def test_keys_that_leave_the_app_are_known(key, mods, left):
    # Codex, eighth and ninth reviews: the goal's wording is no permission ("hide and show the
    # Dock", "lock the screen", "do not quit TextEdit"); these keys are never sent.
    from handiwork_core.runner import leaves_app

    assert leaves_app({"action": "hotkey", "key": key, "modifiers": mods}) == left
    assert leaves_app({"action": "click", "key": key, "modifiers": mods}) is None


async def test_a_repair_may_not_dismiss_an_alert_with_cmd_h(monkeypatch):
    # Codex, eighth review: a dismissal hotkey comes from the repair, not the model loop.
    monkeypatch.setattr("asyncio.sleep", AsyncMock())
    obs = drawer_settings()
    replay = drawer_replay(obs, heal_answer(action="hotkey", key="h", modifiers=["cmd"], dismiss=True))
    with pytest.raises(CoreError, match="HEAL_ACTION_CHANGED"):
        await replay.model_repair(DRAWER_STEP, 3, may_dismiss=True)
    replay.execute_move.assert_not_awaited()


def test_cmd_h_is_not_sent_and_the_model_is_told_why(client, observation, monkeypatch, answer):
    prompts = scripted_menus(monkeypatch, answer, [HIDE, "Tools", "Adjust Size…"])
    d = Menus(observation)
    with client.websocket_connect("/ws") as ws:
        result = d.run(client, ws, arm=HYBRID)
    assert result["ok"] and d.adjusted, result
    assert [p["action"] for p in dispatched(d)] == ["click", "click"]  # nothing was hidden
    assert "Cmd+H hides" not in prompts[0] and "Cmd+H hides the app this task is in" in prompts[1]


def test_cmd_h_twice_ends_the_run(client, observation, monkeypatch, answer):
    scripted_menus(monkeypatch, answer, [HIDE, HIDE, "Tools"])
    d = Menus(observation)
    with client.websocket_connect("/ws") as ws:
        result = d.run(client, ws, arm=HYBRID)
    assert not result["ok"] and result["error"] == "INVALID_MODEL_HOTKEY", result
    assert dispatched(d) == []


# --- A drawer the replay opened (Chrome download prompt, arm C, moved, fix39-check-1) -------------

DRAWER = ("AXGroup", "AXApplicationDialog", "Settings menu")


def drawer_settings(other=False):
    frame = {"x": 0, "y": 30, "w": 760, "h": 640}
    tree = [
        node(0, "AXWindow", (0, 30, 760, 640), title="Settings - Google Chrome"),
        node(1, "AXWebArea", (0, 117, 760, 553), 0, title="Settings"),
        node(2, "AXGroup", (0, 117, 260, 553), 1, subrole="AXApplicationDialog", title="Settings menu",
             identifier="dialog"),
        node(3, "AXMenuItem", (20, 280, 180, 40), 2, title="Downloads", identifier="downloads"),
    ]
    if other:  # a real blocker that came with the drawer (Codex, eighth review)
        tree.append(node(4, "AXSheet", (200, 200, 300, 120), 0, title="Session expiring"))
    return {
        "bundle_id": "com.google.Chrome", "app_name": "Google Chrome",
        "window_title": "Settings - Google Chrome", "window_frame": frame, "window_b64": None,
        "ax_tree_json": {"nodes": tree},
    }


DRAWER_STEP = {"step_id": "s3", "action": "click", "label": "Downloads", "ax_selector": {
    "role": "AXMenuItem", "title": "Downloads", "identifier": "downloads", "page": True}}


def drawer_replay(obs, answer):
    options = {"allow_heal": True, "selector_signals": ["ax"], "prompt": "Open Downloads"}
    run = SimpleNamespace(obs=obs, fresh=True, result={"run_id": "r"}, options=options)
    run.refresh, run.settle_tree = AsyncMock(), AsyncMock(return_value=False)
    run.model_include, run.limit = Mock(return_value=["ax_tree"]), Mock()
    run.model_move = lambda step, target, obs, i, *_a, **_k: move_for(step, target, obs, i)
    run.consent_guard = lambda answer, obs: answer
    run.model = AsyncMock(return_value=answer)
    replay = SkillExecutor(run, {}, {"dialogs": {"s3": []}}, "dense_chrome_download_prompt")
    replay.execute_move = AsyncMock(return_value=True)
    return replay


def downloads_click(obs):
    mark = next(i for i, n in table(obs).items() if n.get("title") == "Downloads")
    return heal_answer(action="click", label="Downloads", ax_id=mark)


async def test_a_dialog_the_replay_opened_is_not_in_the_way(monkeypatch):
    # The repair after a missed Downloads click saw the drawer (opened by the replay's own reveal)
    # as a blocking dialog, and answered a plain click: DIALOG_REQUIRES_DISMISSAL.
    from handiwork_core.compiler.skill_executor import revealing_owners

    monkeypatch.setattr("asyncio.sleep", AsyncMock())
    obs = drawer_settings()
    replay = drawer_replay(obs, downloads_click(obs))
    with pytest.raises(CoreError, match="DIALOG_REQUIRES_DISMISSAL"):
        await replay.model_repair(DRAWER_STEP, 3, may_dismiss=True)
    replay.revealed_owners |= revealing_owners(obs, "Downloads")
    assert not replay.in_the_way(obs, "s3")
    trace, *_ = await replay.model_repair(DRAWER_STEP, 3, may_dismiss=True)
    assert trace.target.node["title"] == "Downloads"


async def test_only_the_dialog_around_the_revealed_target_is_exempt(monkeypatch):
    # Codex, eighth review: a "Session expiring" sheet that came with the drawer still blocks, and
    # the exemption ends with the drawer it was given to.
    from handiwork_core.compiler.skill_executor import revealing_owners

    monkeypatch.setattr("asyncio.sleep", AsyncMock())
    obs = drawer_settings(other=True)
    replay = drawer_replay(obs, downloads_click(obs))
    replay.revealed_owners |= revealing_owners(obs, "Downloads")
    assert replay.in_the_way(obs, "s3") == {("AXSheet", None, "Session expiring")}
    with pytest.raises(CoreError, match="DIALOG_REQUIRES_DISMISSAL"):
        await replay.model_repair(DRAWER_STEP, 3, may_dismiss=True)
    moved = drawer_settings()  # a drawer at another place is another drawer
    moved["ax_tree_json"]["nodes"][2]["frame"]["x"] = 40
    assert replay.in_the_way(moved, "s3") == {DRAWER}


def test_an_untitled_dialog_beside_the_drawer_still_blocks():
    # Codex, ninth review: two untitled dialogs share role, subrole and title; only the drawer,
    # by owner, is exempt. A sheet that only mentions "Downloads" is not the revealed target's.
    from handiwork_core.compiler.skill_executor import revealing_owners

    obs = drawer_settings()
    tree = obs["ax_tree_json"]["nodes"]
    tree[2]["title"] = None
    tree += [
        node(5, "AXGroup", (300, 150, 300, 200), 1, subrole="AXApplicationDialog", identifier="perm"),
        node(6, "AXStaticText", (310, 160, 280, 20), 5, value="Allow access to Downloads?"),
    ]
    replay = drawer_replay(obs, None)
    owners = revealing_owners(obs, "Downloads")
    assert {o[3] for o in owners} == {"dialog"}  # the drawer only
    replay.revealed_owners |= owners
    assert replay.in_the_way(obs, "s3") == {("AXGroup", "AXApplicationDialog", None)}  # the other one
    tree.append(node(7, "AXMenuItem", (20, 330, 180, 40), 2, title="Downloads"))  # two of them
    assert revealing_owners(obs, "Downloads") == set()



async def test_the_late_effect_is_checked_before_the_step_budget(monkeypatch):
    # Codex, eighth review: the first click used the last step; its late effect must still count.
    obs = shot("Nothing selected")
    replay, step, obs = canvas_repair(
        monkeypatch, [click_at(obs, MISS), click_at(obs, BLUE)], [obs, None],
        later=[obs, shot("Selected shape-blue")],
    )

    def limit():
        if replay.clicked:
            raise CoreError("MAX_STEPS")

    replay.run.limit = limit
    trace, *_ = await replay.model_repair(step, 1, may_dismiss=False)
    assert (trace.target.x, trace.target.y) == MISS and replay.run.model.await_count == 1


async def test_the_second_click_is_decided_on_the_last_look(monkeypatch):
    # Codex, eighth review: unchanged after 1 s, but changed (another canvas) on the look the
    # second answer would be based on: no second click.
    obs = shot("Nothing selected")
    replay, step, obs = canvas_repair(
        monkeypatch, [click_at(obs, MISS), click_at(obs, BLUE)], [obs, None],
        later=[obs, shot("Nothing selected", image=DRAWN)],
    )
    with pytest.raises(CoreError, match="POSTCONDITION_FAILED"):
        await replay.model_repair(step, 1, may_dismiss=False)
    assert replay.run.model.await_count == 1


def with_sheet(screen, identifier):
    tree = screen["ax_tree_json"]["nodes"]
    sheet = node(9, "AXSheet", (300, 200, 400, 300), 0, title="", identifier=identifier)
    return screen | {"ax_tree_json": {"nodes": [*tree, sheet]}}


async def test_a_replacement_sheet_does_not_certify_the_click(monkeypatch):
    # Codex, eighth review: the Export sheet replaced by an Import sheet of the same title and frame.
    obs = with_sheet(shot("Nothing selected"), "export")
    replay, step, _ = canvas_repair(
        monkeypatch, [click_at(obs, MISS), click_at(obs, BLUE)], [obs, None],
        later=[with_sheet(shot("Selected shape-blue"), "import")],
    )
    replay.run.obs = obs
    replay.context["dialogs"] = {"s1": [["AXSheet", None, ""]]}  # the step was learned over a sheet
    with pytest.raises(CoreError, match="POSTCONDITION_FAILED"):
        await replay.model_repair(step, 1, may_dismiss=True)
    replay.run.late_success.assert_not_called()


# --- full-haiku-40 ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "role,title,label,risk",
    [
        ("AXButton", "Toggle Replace", "Toggle Replace", "safe"),  # VS Code's find widget
        ("AXButton", "Replace", "Replace", "destructive"),  # replaces the match
        ("AXButton", "Replace All", "Replace All", "destructive"),
        ("AXButton", "Toggle Delete", "Toggle Delete", "destructive"),  # only "replace" is relaxed
        (None, None, "Toggle Replace", "destructive"),  # arm A: no tree, only the model's words
        ("AXMenuItem", "Toggle Replace", "Toggle Replace", "destructive"),
    ],
)
def test_a_toggle_named_replace_is_not_destructive(role, title, label, risk):
    from handiwork_core.grounding.hybrid_grounder import risk_for

    node = {"role": role, "title": title} if role else None
    assert risk_for({"action": "click", "label": label}, node) == risk


def test_the_captured_frame_does_not_split_one_screen_in_two():
    # full-haiku-40, Preview resize: the alert's image frame was its window-list bounds (1 point of
    # border) on one look and its AX frame on the next, so the OK/Return loop was never a cycle.
    from handiwork_core.compiler.skill_compiler import screen_state

    alert = node(0, "AXWindow", (382, 142, 260, 234), subrole="AXDialog", title="alert")
    ok = node(1, "AXButton", (397, 331, 230, 30), 0, title="OK")
    first = {"bundle_id": "com.apple.Preview", "window_title": "", "ax_tree_json": {"nodes": [alert, ok]},
             "window_frame": {"x": 381, "y": 141, "w": 262, "h": 236}}
    second = first | {"window_frame": {"x": 382, "y": 142, "w": 260, "h": 234}}
    assert screen_state(first) == screen_state(second)
    shifted = dict(alert, frame={"x": 400, "y": 142, "w": 260, "h": 234})
    moved = first | {"ax_tree_json": {"nodes": [shifted, ok]}}
    assert screen_state(moved) != screen_state(first)  # the tree's window node still moves


def test_a_replays_own_select_all_is_not_a_task_step():
    run = pure_run(Session(None))
    run.options["max_steps"] = 3
    run.result["steps"] = [{"step_id": "s1"}, {"step_id": "s2_select_all"}, {"step_id": "s2"}]
    with pytest.raises(CoreError, match="MAX_STEPS"):
        run.limit()  # only a select-all the executor itself ran is not counted (Codex)
    run.helper_rows.append(run.result["steps"][1])
    assert run.taken() == 2
    run.limit()
    # A task step that happens to share the id is still counted (Codex, eleventh review).
    run.result["steps"].append({"step_id": "s2_select_all"})
    with pytest.raises(CoreError, match="MAX_STEPS"):
        run.limit()


# --- A Backspace in a text field (VS Code edit JSON, arm B, fix40-check-1) -------------------------

def focused_on(role):
    tree = [node(0, "AXWindow", (0, 30, 750, 560), title="survey.json"),
            node(1, role, (119, 120, 210, 18), 0, title="survey.json", focused=True)]
    return {"bundle_id": "com.microsoft.VSCode", "app_name": "Code", "window_title": "survey.json",
            "window_frame": {"x": 0, "y": 30, "w": 750, "h": 560}, "ax_tree_json": {"nodes": tree}}


@pytest.mark.parametrize(
    "role,mods,future,risk",
    [
        ("AXTextArea", [], False, "caution"),  # removes characters in the editor
        ("AXTextField", [], False, "caution"),
        ("AXTextArea", ["cmd"], False, "destructive"),  # Cmd+Backspace is Move to Trash in Finder
        ("AXOutline", [], False, "destructive"),  # a Finder list: deletes the selected item
        ("AXTextArea", [], True, "caution"),  # a later step: the daemon judges it when it runs
    ],
)
def test_a_plain_delete_in_a_focused_text_field_edits_text(role, mods, future, risk):
    from handiwork_core.grounding.hybrid_grounder import move_for

    for key in ("backspace", "delete", "forward_delete"):
        step = {"step_id": "s1", "action": "hotkey", "key": key, "modifiers": mods, "label": None}
        assert move_for(step, Target(), focused_on(role), 1, future=future).preview["risk_level"] == risk
    unknown = focused_on(role) | {"ax_tree_json": None}  # no tree: not known to be a field
    step = {"step_id": "s1", "action": "hotkey", "key": "backspace", "modifiers": [], "label": None}
    assert move_for(step, Target(), unknown, 1).preview["risk_level"] == "destructive"


async def test_arm_a_reads_the_tree_for_a_delete_key():
    session = Session({"nodes": focused_on("AXTextArea")["ax_tree_json"]["nodes"]}, bundle="com.example.app")
    run = pure_run(session)
    await run.focus_for_gate({"action": "hotkey", "key": "backspace", "modifiers": []})
    assert session.calls == [["ax_tree"]]



@pytest.mark.parametrize(
    "role,title,label,risk",
    [
        ("AXButton", "Toggle", "Replace All", "destructive"),  # Codex, tenth review
        ("AXButton", "Toggle Replace", "Replace All", "destructive"),  # another "replace" still counts
        ("AXButton", "Toggle Replace", "Toggle Replace", "safe"),
        ("AXButton", "Toggle Panel", "Toggle Replace", "destructive"),  # not the replace toggle by AX
    ],
)
def test_only_the_replace_toggle_itself_is_relaxed(role, title, label, risk):
    from handiwork_core.grounding.hybrid_grounder import risk_for

    assert risk_for({"action": "click", "label": label}, {"role": role, "title": title}) == risk


def test_a_delete_in_a_combo_box_is_not_a_text_edit():
    # Codex, tenth review: a recipient picker's Backspace removes a token.
    from handiwork_core.grounding.hybrid_grounder import move_for

    step = {"step_id": "s1", "action": "hotkey", "key": "backspace", "modifiers": [], "label": None}
    assert move_for(step, Target(), focused_on("AXComboBox"), 1).preview["risk_level"] == "destructive"


def test_a_learned_text_edit_keeps_its_rating_in_the_skill():
    # Codex, tenth review: compiling rated the bare key, so the replay waited for Space.
    from handiwork_core.compiler.skill_compiler import compile_trace

    key = {"action": "hotkey", "key": "backspace", "modifiers": [], "label": None}
    skill, _ = compile_trace("t", "Remove a character", [Trace(key, focused_on("AXTextArea"), Target())])
    assert skill["steps"][0]["risk_level"] == "caution"
    skill, _ = compile_trace("t", "Remove an item", [Trace(key, focused_on("AXOutline"), Target())])
    assert skill["steps"][0]["risk_level"] == "destructive"
    # A key the daemon refused and the user confirmed as destructive is learned so (Codex).
    refused = key | {"risk_level": "destructive"}
    skill, _ = compile_trace("t", "Remove", [Trace(refused, focused_on("AXTextArea"), Target())])
    assert skill["steps"][0]["risk_level"] == "destructive"


def test_a_screen_with_only_a_menu_bar_still_has_a_place():
    # Codex, tenth review: without a framed window in the tree, a window moved 900 points looked
    # unchanged. The captured frame then counts, to the nearest 8 points.
    from handiwork_core.compiler.skill_compiler import screen_state

    bar = {"bundle_id": "com.apple.Preview", "window_title": "",
           "ax_tree_json": {"nodes": [node(0, "AXMenuBar", (0, 0, 1024, 30))]},
           "window_frame": {"x": 100, "y": 40, "w": 800, "h": 600}}
    far = {"x": 1000, "y": 40, "w": 800, "h": 600}
    assert screen_state(bar) != screen_state(bar | {"window_frame": far})
    # 1 point either way, across what a grid would split (100 and 101; Codex, eleventh review).
    assert screen_state(bar) == screen_state(bar | {"window_frame": {"x": 101, "y": 41, "w": 799, "h": 599}})
    assert screen_state(bar) != screen_state(bar | {"window_frame": {"x": 104, "y": 40, "w": 800, "h": 600}})
    assert screen_state({"ax_tree_json": {"nodes": []}, "window_frame": {"x": 1}}) is None


@pytest.mark.parametrize("confirmation", ["space", "esc"])
def test_a_refused_delete_key_asks_for_space_once(client, observation, confirmation, monkeypatch):
    # Codex, tenth review: like Return, a Delete key the daemon refuses at the live focus (it no
    # longer lands in a text field) is previewed alone as destructive, not ended outright.
    from dataclasses import replace

    from test_service import EXAMPLE, send

    from handiwork_core.compiler.skill_compiler import compile_recording

    task = EXAMPLE["task_id"]

    async def store_keys():
        skill, defaults = compile_recording(
            task,
            [dict(seq=i, bundle_id=observation["bundle_id"], action_type="hotkey", key=key)
             for i, key in enumerate(["tab", "backspace"])],
        )
        skill["steps"][1]["risk_level"] = "caution"  # learned in a text field
        client.app.state.service.store.save(skill, task, {"defaults": defaults})

    service = client.app.state.service
    monkeypatch.setattr(service, "timeouts", replace(service.timeouts, confirm=0.3))

    class Lister(Daemon):
        """The core sees a focused text area; the daemon, at the live focus, finds a list."""

        def snapshot(self):
            snap = super().snapshot()
            snap["ax_tree_json"]["nodes"][1].update(role="AXTextArea", focused=True)
            return snap

        def respond(self, ws, env):
            p = env["payload"]
            if env["type"] == "flight_path_preview" and len(p["steps"]) == 1:
                self.confirmation = confirmation
            if env["type"] == "execute_step" and p.get("key") == "backspace" and not p["confirmed"]:
                self.messages.append(env)
                refusal = dict(plan_id=p["plan_id"], step_id=p["step_id"], ok=False, elapsed_ms=0,
                               error_code="DESTRUCTIVE_NOT_CONFIRMED")
                send(ws, "execution_result", refusal, env["id"])
                return
            return super().respond(ws, env)

        def act(self, p):
            self.stage += 1
            return True

    d = Lister(observation)
    client.portal.call(store_keys)
    with client.websocket_connect("/ws") as ws:
        result = d.run(client, ws)
    plans = [m for m in d.messages if m["type"] == "flight_path_preview"]
    assert [[s["risk_level"] for s in m["payload"]["steps"]] for m in plans] == [
        ["caution", "caution"],
        ["destructive"],
    ]
    # The second preview names what the key would delete, read again (Codex, eleventh review).
    assert plans[1]["payload"]["steps"][0]["label"] == "backspace on Export"
    pressed = [m["payload"]["confirmed"] for m in d.messages
               if m["type"] == "execute_step" and m["payload"].get("key") == "backspace"]
    assert pressed == ([False, True] if confirmation == "space" else [False])
    assert result["error"] == (None if confirmation == "space" else "USER_ABORT")



async def test_the_replay_marks_its_select_all_as_a_helper():
    from handiwork_core.grounding.hybrid_grounder import move_for

    field = node(1, "AXTextField", (100, 100, 200, 24), 0, title="File name",
                 identifier="input-filename", value="Untitled", focused=True)
    obs = {"bundle_id": "com.example.app", "window_title": "Save", "window_frame": FRAME,
           "ax_tree_json": {"nodes": [node(0, "AXWindow", (0, 0, 800, 600), title="Save"), field]}}
    selector = {"role": "AXTextField", "title": "File name", "identifier": "input-filename", "page": False}
    run = SimpleNamespace(obs=obs, options={"selector_signals": ["ax"]})
    run.execute = AsyncMock()
    replay = SkillExecutor(run, {}, {"whole_fields": {"s3": selector}}, "t")
    replay.live_target = AsyncMock(return_value=Target(150, 112, field, "ax"))
    typing = {"step_id": "s3", "action": "type", "text": "tide", "label": "File name"}
    move = move_for(typing, Target(), obs, 3)
    await replay.dispatch(move, "compiled", None)
    select = run.execute.await_args_list[0].args[0].step
    assert select["step_id"] == "s3_select_all" and select["helper"] is True


def test_the_menu_escape_counts_steps_as_the_budget_does(observation):
    # Codex, tenth review: the Escape's reservation counted the replay's select-all, the budget
    # did not. One count now serves both.
    import asyncio

    from test_full35_replay import menu_run, menus_open

    run, move = menu_run(menus_open(observation), steps=19, max_steps=20)
    run.result["steps"] = [{"step_id": f"s{i}"} for i in range(1, 19)] + [{"step_id": "s18_select_all"}]
    run.helper_rows.append(run.result["steps"][-1])
    with pytest.raises(Exception) as caught:
        asyncio.run(run.execute(move, "vlm", "ax"))  # no session: it fails after the budget check
    assert str(caught.value) != "MAX_STEPS"


def test_a_replay_that_fills_its_budget_is_not_stopped_by_its_select_all(client, observation):
    # fix40-check-1, Preview resize: a skill learned in exactly its step budget ran past it with the
    # replay's own select-alls. With the budget at the skill's length, only an exempt select-all
    # lets the replay finish (Codex, eleventh review: by the record, and in the preview length too).
    from test_service import Daemon

    class SaveSheet(Daemon):
        value = "Untitled.txt"

        def snapshot(self):
            snap = super().snapshot()
            for n in snap["ax_tree_json"]["nodes"]:
                if n.get("identifier") == "input-filename":
                    n.update(focused=self.stage in (2, 3), value=self.value)
            return snap

        def act(self, p):
            if p.get("key") == "a":
                return True
            if p["action"] == "type":
                self.value = p["text"]
            return super().act(p)

    d = SaveSheet(observation)
    with client.websocket_connect("/ws") as ws:
        learned = d.run(client, ws)
        assert learned["compiled"], learned
        size = len(learned["steps"])
        d.reset()
        d.value = "Untitled.txt"
        result = d.run(client, ws, max_steps=size)
    selects = [s["step_id"] for s in result["steps"] if s["step_id"].endswith("_select_all")]
    assert selects and result["ok"], result
