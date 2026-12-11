"""Regressions from the full-haiku-21 and fixes-haiku-22 guest traces."""

import copy
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from handiwork_core.compiler.skill_compiler import Trace, compile_trace
from handiwork_core.compiler.skill_executor import SkillExecutor
from handiwork_core.contracts import CoreError
from handiwork_core.grounding.hybrid_grounder import Target, center, fractions, move_for

FRAME = {"x": 0, "y": 30, "w": 800, "h": 500}


def finder(icon_xy=(300, 160), dark=False):
    x, y = icon_xy
    return {
        "bundle_id": "com.apple.finder",
        "app_name": "Finder",
        "window_title": "finder_task2",
        "window_frame": FRAME,
        "ax_tree_json": {
            "nodes": [
                {
                    "idx": 0, "parent": -1, "depth": 0, "role": "AXWindow", "title": "finder_task2",
                    "frame": FRAME,
                },
                {"idx": 1, "parent": 0, "depth": 1, "role": "AXScrollArea", "frame": FRAME},
                {
                    "idx": 2, "parent": 1, "depth": 2, "role": "AXImage", "title": "draft.txt",
                    "identifier": "draft.txt", "frame": {"x": x, "y": y, "w": 64, "h": 64},
                },
                {
                    "idx": 3, "parent": 1, "depth": 2, "role": "AXStaticText",
                    "value": "dark" if dark else "", "frame": {"x": x - 10, "y": y + 66, "w": 84, "h": 16},
                },
            ]
        },
    }


def click(label, obs, x, y):
    return Trace({"action": "click", "label": label}, obs, Target(x, y, None, "vlm"))


def test_a_coordinate_click_on_a_named_icon_compiles_to_that_icon():
    obs = finder()
    skill, _ = compile_trace("rename", "Rename draft.txt", [click("draft.txt", obs, 330, 190)])
    selector = skill["steps"][0]["ax_selector"]
    assert selector["role"] == "AXImage" and selector["title"] == "draft.txt"


@pytest.mark.parametrize("label", ["the file", "draft"])
def test_a_click_whose_label_does_not_name_the_icon_stays_unbound(label):
    obs = finder()
    skill, _ = compile_trace("rename", "Rename draft.txt", [click(label, obs, 330, 190)])
    assert not skill["steps"][0]["ax_selector"]


def test_the_compiled_icon_is_found_by_name_after_it_moves():
    from handiwork_core.compiler.skill_executor import resolve

    skill, _ = compile_trace("rename", "Rename draft.txt", [click("draft.txt", finder(), 330, 190)])
    moved = finder(icon_xy=(520, 300), dark=True)
    target = resolve(skill["steps"][0], moved, ["ax", "phash", "relative_xy"])
    assert target.signal == "ax" and target.node["title"] == "draft.txt"


def settings(sidebar_offset):
    row_y = 560 + sidebar_offset
    frame = {"x": 0, "y": 30, "w": 700, "h": 500}
    return {
        "bundle_id": "com.apple.systempreferences",
        "app_name": "System Settings",
        "window_title": "General",
        "window_frame": frame,
        "ax_tree_json": {
            "nodes": [
                {"idx": 0, "parent": -1, "depth": 0, "role": "AXWindow", "title": "General",
                 "frame": frame},
                {
                    "idx": 1, "parent": 0, "depth": 1, "role": "AXScrollArea", "title": "Sidebar",
                    "frame": {"x": 0, "y": 80, "w": 200, "h": 440},
                },
                {
                    "idx": 2, "parent": 1, "depth": 2, "role": "AXButton", "title": "General",
                    "frame": {"x": 10, "y": 100, "w": 180, "h": 24},
                },
            ]
            # The sidebar loads rows lazily: one scrolled out of view is not in the tree at all.
            + ([] if row_y > 500 else [{
                "idx": 3, "parent": 1, "depth": 2, "role": "AXButton", "title": "Desktop & Dock",
                "frame": {"x": 10, "y": row_y, "w": 180, "h": 24},
            }])
        },
    }


def scrolling_executor(reads, answers):
    obs = reads[0]
    run = SimpleNamespace(
        obs=obs, fresh=True, options={"allow_heal": True, "selector_signals": ["ax"]}, result={"run_id": "r"}
    )
    later = iter(reads[1:])

    async def refresh(include):
        run.obs = next(later, run.obs)

    run.refresh = refresh
    run.settle_tree = AsyncMock(return_value=False)
    run.model_include, run.limit = Mock(return_value=["ax_tree"]), Mock()
    run.model = AsyncMock(side_effect=answers)
    run.execute = AsyncMock()
    run.model_move = lambda step, target, obs, i, *_a, **_k: move_for(step, target, obs, i)
    replay = SkillExecutor(run, {}, {}, "dock")
    replay.execute_move = AsyncMock(return_value=True)
    return replay, run


def heal_answer(**fields):
    base = dict(
        observation="", remaining_steps=[], done=False, dismiss=False, action=None, label=None, ax_id=None,
        x=None, y=None, text=None, key=None, modifiers=[], dx=None, dy=None, risk_level="safe",
    )
    return base | fields


STEP = {
    "step_id": "s1", "action": "click", "label": "Desktop & Dock",
    "ax_selector": {
        "role": "AXButton", "title": "Desktop & Dock", "ancestor_roles": ["AXScrollArea", "AXWindow"]
    },
}


async def test_a_repair_may_scroll_the_stored_target_into_view(monkeypatch):
    monkeypatch.setattr("asyncio.sleep", AsyncMock())
    hidden, shown = settings(0), settings(-300)
    nx, ny = fractions(hidden["window_frame"], 100, 300)
    replay, run = scrolling_executor(
        [hidden, hidden, shown], [heal_answer(action="scroll", label="Sidebar", x=nx, y=ny, dy=-5)]
    )
    trace, risk, dismissed, blockers = await replay.model_repair(copy.deepcopy(STEP), 1, may_dismiss=False)
    assert run.execute.await_args.args[0].step["action"] == "scroll"  # the scroll ran first
    move = replay.execute_move.await_args.args[0]
    assert move.step["step_id"] == "s1" and trace.target.node["title"] == "Desktop & Dock"
    assert not dismissed and run.model.await_count == 1


async def test_scrolling_in_a_repair_is_bounded(monkeypatch):
    monkeypatch.setattr("asyncio.sleep", AsyncMock())
    hidden = settings(0)
    nx, ny = fractions(hidden["window_frame"], 100, 300)
    scroll = heal_answer(action="scroll", label="Sidebar", x=nx, y=ny, dy=-5)
    replay, run = scrolling_executor([hidden], [scroll, scroll, scroll])
    with pytest.raises(CoreError, match="HEAL_ACTION_CHANGED"):
        await replay.model_repair(copy.deepcopy(STEP), 1, may_dismiss=False)
    assert run.execute.await_count == 2 and run.model.await_count == 3


async def test_a_scroll_outside_the_window_is_refused(monkeypatch):
    monkeypatch.setattr("asyncio.sleep", AsyncMock())
    hidden = settings(0)
    outside = heal_answer(action="scroll", label="Desktop", x=1.0, y=1.0, dy=-5)
    replay, run = scrolling_executor([hidden], [outside])
    run.obs = dict(hidden, window_frame={"x": 0, "y": 30, "w": 700, "h": 500})
    with pytest.raises(CoreError, match="HEAL_ACTION_CHANGED"):
        await replay.model_repair(copy.deepcopy(STEP), 1, may_dismiss=False)
    run.execute.assert_not_awaited()


def editor_page():
    """The editor sandbox as Chrome exposed it in fixes-haiku-23 (body text is not a text area)."""
    window = {"x": 0, "y": 30, "w": 1024, "h": 678}
    page = {"x": 0, "y": 117, "w": 1024, "h": 591}
    nodes = [
        {"idx": 0, "parent": -1, "depth": 0, "role": "AXWindow", "title": "Editor sandbox", "frame": window},
        {"idx": 1, "parent": 0, "depth": 1, "role": "AXButton", "title": "Reload",
         "frame": {"x": 80, "y": 70, "w": 28, "h": 28}, "actions": ["AXPress"]},
        {"idx": 2, "parent": 0, "depth": 1, "role": "AXWebArea", "title": "Editor sandbox", "frame": page,
         "actions": ["AXShowMenu", "AXScrollToVisible"]},
        {"idx": 3, "parent": 2, "depth": 2, "role": "AXCheckBox", "title": "Bold text", "value": 0,
         "frame": {"x": 24, "y": 140, "w": 60, "h": 28}, "actions": ["AXPress"]},
        {"idx": 4, "parent": 2, "depth": 2, "role": "AXGroup", "subrole": "AXApplicationGroup",
         "title": "Document", "frame": {"x": 24, "y": 291, "w": 838, "h": 325},
         "actions": ["AXShowMenu", "AXScrollToVisible"]},
        {"idx": 5, "parent": 4, "depth": 3, "role": "AXStaticText",
         "value": "This week the team shipped the new onboarding flow",
         "frame": {"x": 42, "y": 312, "w": 471, "h": 15}, "actions": ["AXShowMenu", "AXScrollToVisible"]},
        {"idx": 6, "parent": 4, "depth": 3, "role": "AXLink", "title": "release notes",
         "frame": {"x": 42, "y": 360, "w": 120, "h": 15}, "actions": ["AXPress"]},
        {"idx": 7, "parent": 2, "depth": 2, "role": "AXImage", "title": "Design canvas",
         "frame": {"x": 520, "y": 420, "w": 400, "h": 250}, "actions": ["AXPress", "AXShowMenu"]},
        {"idx": 8, "parent": 2, "depth": 2, "role": "AXTextArea", "title": "survey.json",
         "frame": {"x": 24, "y": 640, "w": 400, "h": 60}},
    ]
    return {
        "bundle_id": "com.google.Chrome", "app_name": "Google Chrome", "window_title": "Editor sandbox",
        "window_frame": window, "ax_tree_json": {"nodes": nodes},
    }


def content_executor(obs, label, action, answer):
    run = SimpleNamespace(
        obs=obs, fresh=True, options={"allow_heal": True, "selector_signals": ["ax"]}, result={"run_id": "r"}
    )

    async def refresh(include):
        return None

    run.refresh = refresh
    run.settle_tree = AsyncMock(return_value=False)
    run.model_include, run.limit = Mock(return_value=["ax_tree"]), Mock()
    run.model = AsyncMock(return_value=answer)
    run.execute = AsyncMock()
    run.model_move = lambda step, target, obs, i, *_a, **_k: move_for(step, target, obs, i)
    context = {"pointer_targets": {"s1": {"page": True}}}
    replay = SkillExecutor(run, {}, context, "editor")
    replay.execute_move = AsyncMock(return_value=True)
    step = {"step_id": "s1", "action": action, "label": label, "relative_window_xy": [0.12, 0.42]}
    return replay, step


def at(obs, x, y):
    return fractions(obs["window_frame"], x, y)


@pytest.mark.parametrize(
    "stored,answered,point,action,accepted",
    [
        ("team", "team", (124, 320), "double_click", True),  # a word in the body text
        ("Body text in editor", "Body text word 'shipped' in editor", (240, 320), "click", True),
        ("Blue rectangle", "Blue rectangle on canvas", (829, 566), "click", True),  # the canvas image
        ("Editor text word", "Editor text word", (50, 150), "double_click", False),  # lands on Bold
        ("Select first body paragraph text", "Chrome in Dock", (124, 320), "click", False),
        ("release notes text", "release notes", (60, 365), "click", False),  # a link is a control
        ("team", "team", (94, 84), "click", False),  # Reload: outside the page
    ],
)
async def test_a_click_that_hit_no_control_is_repaired_only_onto_content(
    monkeypatch, stored, answered, point, action, accepted
):
    monkeypatch.setattr("asyncio.sleep", AsyncMock())
    obs = editor_page()
    nx, ny = at(obs, *point)
    answer = heal_answer(action=action, label=answered, x=nx, y=ny)
    replay, step = content_executor(obs, stored, action, answer)
    if accepted:
        trace, *_ = await replay.model_repair(step, 1, may_dismiss=False)
        assert (round(trace.target.x), round(trace.target.y)) == point
    else:
        with pytest.raises(CoreError, match="HEAL_ACTION_CHANGED"):
            await replay.model_repair(step, 1, may_dismiss=False)


@pytest.mark.parametrize("action,accepted", [("click", True), ("double_click", False)])
async def test_a_text_area_mark_places_the_caret_but_cannot_choose_a_word(monkeypatch, action, accepted):
    monkeypatch.setattr("asyncio.sleep", AsyncMock())
    obs = editor_page()
    answer = heal_answer(action=action, label="Editor text area", ax_id=None)
    replay, step = content_executor(obs, "Editor text area", action, answer)
    area = next(n for n in obs["ax_tree_json"]["nodes"] if n["role"] == "AXTextArea")
    monkeypatch.setattr(
        "handiwork_core.compiler.skill_executor.model_target",
        lambda answer, obs: Target(*center(area["frame"]), area, "ax"),
    )
    if accepted:
        trace, *_ = await replay.model_repair(step, 1, may_dismiss=False)
        assert trace.target.node is area
    else:
        with pytest.raises(CoreError):
            await replay.model_repair(step, 1, may_dismiss=False)


def canvas(selected):
    window = {"x": 0, "y": 30, "w": 1024, "h": 678}
    return {
        "bundle_id": "com.google.Chrome", "app_name": "Google Chrome", "window_title": "Canvas sandbox",
        "window_frame": window,
        "ax_tree_json": {"nodes": [
            {"idx": 0, "parent": -1, "depth": 0, "role": "AXWindow", "title": "Canvas sandbox",
             "frame": window},
            {"idx": 1, "parent": 0, "depth": 1, "role": "AXWebArea", "title": "Canvas sandbox",
             "frame": {"x": 0, "y": 117, "w": 1024, "h": 591}},
            {"idx": 2, "parent": 1, "depth": 2, "role": "AXStaticText", "value": selected,
             "frame": {"x": 24, "y": 130, "w": 200, "h": 16}},
            {"idx": 3, "parent": 1, "depth": 2, "role": "AXButton", "title": "Duplicate",
             "frame": {"x": 60, "y": 135, "w": 48, "h": 24}},
            {"idx": 4, "parent": 1, "depth": 2, "role": "AXImage", "title": "Design canvas",
             "frame": {"x": 300, "y": 300, "w": 600, "h": 380}, "actions": ["AXPress"]},
        ]},
    }


def test_a_content_click_learns_the_text_that_names_its_selection():
    entry = click("Blue rectangle on canvas", canvas("Nothing selected"), 614, 437)
    entry.after = canvas("Selected shape-blue")
    skill, _ = compile_trace("duplicate", "Duplicate the blue rectangle", [entry])
    assert skill["steps"][0]["postcondition_ax_contains"] == "Selected shape-blue"


def test_unrelated_new_text_is_not_a_postcondition():
    entry = click("Blue rectangle on canvas", canvas("Nothing selected"), 614, 437)
    entry.after = canvas("Saved at 10:42")
    skill, _ = compile_trace("duplicate", "Duplicate the blue rectangle", [entry])
    assert "postcondition_ax_contains" not in skill["steps"][0]


async def test_a_window_between_two_panes_is_read_again(monkeypatch):
    from handiwork_core.runner import HYBRID, PURE, Run

    monkeypatch.setattr("asyncio.sleep", AsyncMock())
    for arm, reads_expected in ((HYBRID, 3), (PURE, 0)):
        router = SimpleNamespace(mode="anthropic")
        run = SimpleNamespace(obs={"window_title": ""}, options={"arm": arm}, router=router)
        reads = iter([{"window_title": ""}, {"window_title": ""}, {"window_title": "Desktop & Dock"}])
        calls = []

        async def refresh(include, run=run, reads=reads, calls=calls):
            calls.append(include)
            run.obs = next(reads)

        run.refresh = refresh
        run.model_include = lambda run=run: Run.model_include(run)
        await Run.settle_title(run, "General")
        assert len(calls) == reads_expected
    run.obs = {"window_title": ""}
    await Run.settle_title(run, "")  # a window that had no title before is left alone
