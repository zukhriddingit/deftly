"""Regressions from the full-haiku-24 guest traces (events-sub26, dumps-sub26)."""

from unittest.mock import AsyncMock

import pytest
from test_full21_replay import at, content_executor, editor_page, heal_answer

from handiwork_core.compiler.skill_compiler import Trace, compile_trace, compress
from handiwork_core.compiler.skill_executor import resolve
from handiwork_core.contracts import CoreError
from handiwork_core.grounding.hybrid_grounder import Target


@pytest.mark.parametrize("stored,answered", [("click", "double_click"), ("double_click", "click")])
async def test_a_repair_that_changes_click_kind_runs_the_stored_action(monkeypatch, stored, answered):
    """Toolbar editor, moved: the skill clicks the word "This"; the repair double-clicked it."""
    monkeypatch.setattr("asyncio.sleep", AsyncMock())
    obs = editor_page()
    nx, ny = at(obs, 50, 320)
    answer = heal_answer(action=answered, label="Body text word This", x=nx, y=ny)
    replay, step = content_executor(obs, "Body text word This", stored, answer)
    trace, *_ = await replay.model_repair(step, 1, may_dismiss=False)
    move = replay.execute_move.await_args.args[0]
    assert move.step["action"] == stored and (round(trace.target.x), round(trace.target.y)) == (50, 320)


async def test_a_repair_that_types_instead_of_clicking_is_still_refused(monkeypatch):
    monkeypatch.setattr("asyncio.sleep", AsyncMock())
    obs = editor_page()
    answer = heal_answer(action="type", label="Body text word This", text="x")
    replay, step = content_executor(obs, "Body text word This", "click", answer)
    with pytest.raises(CoreError, match="HEAL_ACTION_CHANGED"):
        await replay.model_repair(step, 1, may_dismiss=False)


def palette(rows):
    """VS Code's command palette as Electron exposes it: pressable groups with unnamed text."""
    window = {"x": 0, "y": 30, "w": 750, "h": 560}
    nodes = [
        {"idx": 0, "parent": -1, "depth": 0, "role": "AXWindow", "title": "ports.txt", "frame": window},
        {"idx": 1, "parent": 0, "depth": 1, "role": "AXWebArea", "title": "ports.txt", "frame": window,
         "actions": ["AXShowMenu", "AXScrollToVisible"]},
        {"idx": 2, "parent": 1, "depth": 2, "role": "AXList", "description": "Type the name of a command",
         "frame": {"x": 150, "y": 74, "w": 453, "h": 22 * len(rows)}, "actions": ["AXPress"]},
    ]
    for i, text in enumerate(rows):
        y = 74 + 22 * i
        row = {"idx": len(nodes), "parent": 2, "depth": 3, "role": "AXGroup",
               "frame": {"x": 150, "y": y, "w": 453, "h": 22}, "actions": ["AXPress", "AXShowMenu"]}
        nodes.append(row)
        nodes.append({"idx": len(nodes), "parent": row["idx"], "depth": 4, "role": "AXStaticText",
                      "value": text + "recently used", "frame": {"x": 150, "y": y, "w": 453, "h": 22}})
        nodes.append({"idx": len(nodes), "parent": row["idx"], "depth": 5, "role": "AXStaticText",
                      "value": text, "frame": {"x": 159, "y": y + 4, "w": 129, "h": 15}})
    return {
        "bundle_id": "com.microsoft.VSCode", "app_name": "Code", "window_title": "ports.txt",
        "window_frame": window, "ax_tree_json": {"nodes": nodes},
    }


@pytest.mark.parametrize(
    "rows,point,accepted",
    [
        (["Sort Lines Ascending", "Sort Lines Descending"], (225, 85), True),
        (["Sort Lines Descending", "Sort Lines Ascending"], (225, 85), False),  # the other row
        (["Sort Lines Ascending", "Sort Lines Ascending"], (225, 85), False),  # ambiguous text
        # full-haiku-32: on the row's highlight, 3 points above the text.
        (["Sort Lines Ascending", "Sort Lines Descending"], (214, 75), True),
        (["Sort Lines Descending", "Sort Lines Ascending"], (214, 75), False),  # the other row
    ],
)
async def test_a_palette_row_is_repaired_only_onto_the_text_that_reads_its_label(
    monkeypatch, rows, point, accepted
):
    """VS Code sort, moved: the stored click on "Sort Lines Ascending" had no selector, and every
    pressable group under the point made the content rule refuse the model's identical answer."""
    monkeypatch.setattr("asyncio.sleep", AsyncMock())
    obs = palette(rows)
    nx, ny = at(obs, *point)
    answer = heal_answer(action="click", label="Sort Lines Ascending", x=nx, y=ny)
    replay, step = content_executor(obs, "Sort Lines Ascending", "click", answer)
    if accepted:
        trace, *_ = await replay.model_repair(step, 1, may_dismiss=False)
        assert (round(trace.target.x), round(trace.target.y)) == point
    else:
        with pytest.raises(CoreError, match="HEAL_ACTION_CHANGED"):
            await replay.model_repair(step, 1, may_dismiss=False)


def sidebar(first_row):
    window = {"x": 150, "y": 57, "w": 723, "h": 625}
    rows = [
        {"idx": 3 + i, "parent": 2, "depth": 3, "role": "AXRow", "subrole": "AXOutlineRow",
         "frame": {"x": 158, "y": 155 + 32 * i, "w": 198, "h": 32}}
        for i in range(first_row, first_row + 16)
    ]
    return {
        "bundle_id": "com.apple.systempreferences", "app_name": "System Settings", "window_title": "",
        "window_frame": window,
        "ax_tree_json": {"nodes": [
            {"idx": 0, "parent": -1, "depth": 0, "role": "AXWindow", "frame": window},
            {"idx": 1, "parent": 0, "depth": 1, "role": "AXScrollArea",
             "frame": {"x": 158, "y": 155, "w": 215, "h": 519}},
            {"idx": 2, "parent": 1, "depth": 2, "role": "AXOutline", "description": "Sidebar",
             "frame": {"x": 158, "y": 155, "w": 215, "h": 519}},
            *rows,
        ]},
    }


def test_a_learned_scroll_is_bound_to_the_list_it_scrolled():
    """Dock autohide: the stored sidebar scroll matched only by picture; once the rows under the
    pointer differed, the replay healed it and the model answered with the next click."""
    scroll = Trace({"action": "scroll", "dy": -5}, sidebar(0), Target(258.45, 494.5, None, "vlm"))
    skill, _ = compile_trace("dock", "Turn on Dock hiding", [scroll])
    step = skill["steps"][0]
    assert step["ax_selector"]["role"] == "AXOutline" and step["ax_selector"]["description"] == "Sidebar"
    found = resolve(step, sidebar(3), ["ax", "phash", "relative_xy"])
    assert found.signal == "ax" and (round(found.x, 2), round(found.y, 2)) == (258.45, 494.5)


def test_a_scroll_outside_any_list_keeps_its_old_signals():
    scroll = Trace({"action": "scroll", "dy": -5}, sidebar(0), Target(600, 300, None, "vlm"))
    skill, _ = compile_trace("dock", "Scroll", [scroll])
    assert not skill["steps"][0]["ax_selector"]


def word(x, obs=None, modifiers=None):
    obs = obs or editor_page()
    action = {"action": "double_click", "label": "shipped"} | ({"modifiers": modifiers} if modifiers else {})
    return Trace(action, obs, Target(x, 320, None, "vlm"))


def test_a_word_selection_replaced_by_the_next_one_is_dropped():
    """Toolbar editor, combined: the learning run double-clicked beside "shipped", then on it."""
    kept = compress([word(204), word(172)])
    assert [round(e.target.x) for e in kept] == [172]


@pytest.mark.parametrize(
    "first,second",
    [
        (word(204, modifiers=["cmd"]), word(172)),  # a multi-selection keeps both
        (word(204), Trace({"action": "double_click", "label": "Design canvas"}, editor_page(),
                          Target(700, 500, None, "vlm"))),  # the second is on another element
    ],
)
def test_other_double_clicks_are_kept(first, second):
    assert len(compress([first, second])) == 2


def replace_sheet():
    """TextEdit after Save on an existing tide.txt (popup drift): the replace confirmation."""
    window = {"x": 0, "y": 30, "w": 800, "h": 600}
    sheet = {"x": 200, "y": 60, "w": 400, "h": 160}
    return {
        "bundle_id": "com.apple.TextEdit", "app_name": "TextEdit", "window_title": "Untitled",
        "window_frame": window,
        "ax_tree_json": {"nodes": [
            {"idx": 0, "parent": -1, "depth": 0, "role": "AXWindow", "title": "Untitled", "frame": window},
            {"idx": 1, "parent": 0, "depth": 1, "role": "AXButton", "title": "Save",
             "frame": {"x": 700, "y": 560, "w": 60, "h": 24}},
            {"idx": 2, "parent": 0, "depth": 1, "role": "AXSheet", "frame": sheet},
            {"idx": 3, "parent": 2, "depth": 2, "role": "AXButton", "title": "Replace",
             "frame": {"x": 500, "y": 180, "w": 80, "h": 24}},
            {"idx": 4, "parent": 2, "depth": 2, "role": "AXButton", "title": "Cancel",
             "frame": {"x": 410, "y": 180, "w": 80, "h": 24}},
        ]},
    }


def sheet_executor(answer):
    from test_full21_replay import content_executor as make

    replay, _ = make(replace_sheet(), "Save", "click", answer)
    replay.run.consent_guard = lambda answer, obs: answer
    return replay, {"step_id": "s14", "action": "click", "label": "Save"}


@pytest.mark.parametrize("point,dismissed", [((540, 192), True), ((730, 572), False)])
async def test_a_click_inside_the_blocking_sheet_dismisses_it(monkeypatch, point, dismissed):
    monkeypatch.setattr("asyncio.sleep", AsyncMock())
    nx, ny = at(replace_sheet(), *point)
    answer = heal_answer(action="click", label="Replace", x=nx, y=ny, dismiss=False)
    replay, step = sheet_executor(answer)
    options = dict(may_dismiss=True, dismiss_only={("AXSheet", None, None)}, dialog_baseline=set())
    if dismissed:
        await replay.model_repair(step, 14, **options)
        move = replay.run.execute.await_args.args[0]
        assert move.step["step_id"] == "s14_dismiss" and move.step["label"] == "Replace"
        assert move.preview["risk_level"] == "destructive"  # still waits for Space
    else:  # the Save button behind the sheet is not a dismissal
        with pytest.raises(CoreError, match="DIALOG_REQUIRES_DISMISSAL"):
            await replay.model_repair(step, 14, **options)
