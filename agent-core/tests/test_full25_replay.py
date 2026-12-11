"""Regressions from the full-haiku-25 guest traces (events-sub27, dumps-sub27)."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from handiwork_core.compiler.skill_compiler import Trace, compile_trace, learned_pointer
from handiwork_core.compiler.skill_executor import SkillExecutor, resolve
from handiwork_core.contracts import CoreError
from handiwork_core.grounding.hybrid_grounder import Target, fractions, move_for

PANES = [
    ("Appearance", "com.apple.Appearance-Settings.extension"),
    ("Desktop & Dock", "com.apple.Desktop-Settings.extension"),
    ("Displays", "com.apple.Displays-Settings.extension"),
]


def settings(identifiers=True, web=False):
    """System Settings' sidebar as the daemon dumped it: unnamed rows, cells and texts, nested
    deeper than the five ancestors a selector stores."""
    window = {"x": 150, "y": 57, "w": 723, "h": 625}
    nodes = [
        {"idx": 0, "parent": -1, "depth": 0, "role": "AXWindow", "subrole": "AXStandardWindow",
         "identifier": "main", "frame": window},
        {"idx": 1, "parent": 0, "depth": 1, "role": "AXGroup", "subrole": "AXHostingView", "frame": window},
        {"idx": 2, "parent": 1, "depth": 2, "role": "AXSplitGroup", "identifier": "main", "frame": window},
        {"idx": 3, "parent": 2, "depth": 3, "role": "AXGroup", "subrole": "AXHostingView",
         "frame": {"x": 158, "y": 65, "w": 215, "h": 609}},
        {"idx": 4, "parent": 3, "depth": 4, "role": "AXWebArea" if web else "AXScrollArea",
         "frame": {"x": 158, "y": 155, "w": 215, "h": 519}},
        {"idx": 5, "parent": 4, "depth": 5, "role": "AXOutline", "title": "Sidebar", "description": "Sidebar",
         "frame": {"x": 158, "y": 155, "w": 215, "h": 519}},
    ]
    for i, (name, identifier) in enumerate(PANES):
        y = 426.5 + 32 * i
        row = len(nodes)
        nodes += [
            {"idx": row, "parent": 5, "depth": 6, "role": "AXRow", "subrole": "AXOutlineRow",
             "frame": {"x": 158, "y": y, "w": 198, "h": 32}},
            {"idx": row + 1, "parent": row, "depth": 7, "role": "AXCell",
             "frame": {"x": 168, "y": y, "w": 178, "h": 32}},
            {"idx": row + 2, "parent": row + 1, "depth": 8, "role": "AXStaticText", "value": name,
             "identifier": identifier if identifiers else None,
             "frame": {"x": 172, "y": y + 4, "w": 125, "h": 24}},
        ]
    return {
        "bundle_id": "com.apple.systempreferences", "app_name": "System Settings", "window_title": "",
        "window_frame": window, "ax_tree_json": {"nodes": nodes},
    }


def dock_click(obs, label="Desktop & Dock", point=(222.3, 475.9375)):
    return Trace({"action": "click", "label": label}, obs, Target(*point, None, "vlm"))


def test_a_sidebar_click_compiles_to_the_identified_text_it_landed_on():
    """Dock autohide, appearance: the stored click had no selector and the dark sidebar defeated
    its image fingerprint, so the replay had to repair a step it could not check."""
    skill, _ = compile_trace("dock", "Turn on Dock hiding", [dock_click(settings())])
    selector = skill["steps"][0]["ax_selector"]
    assert selector["role"] == "AXStaticText" and selector["value"] == "Desktop & Dock"
    assert selector["identifier"] == "com.apple.Desktop-Settings.extension"
    found = resolve(skill["steps"][0], settings(), ["ax", "phash", "relative_xy"])
    assert found.signal == "ax" and found.node["value"] == "Desktop & Dock"


@pytest.mark.parametrize(
    "obs,label",
    [
        (settings(identifiers=False), "Desktop & Dock"),  # an unidentified text is not bound
        (settings(), "Dock"),  # the label does not read the text
        (settings(web=True), "Desktop & Dock"),  # a page's text keeps the content rule
    ],
)
def test_other_text_clicks_stay_unbound(obs, label):
    skill, _ = compile_trace("dock", "Turn on Dock hiding", [dock_click(obs, label)])
    assert not skill["steps"][0]["ax_selector"]


def repair(answer_point, label="Desktop & Dock", entry=None, obs=None):
    """full-haiku-26: the text was bound, but its five stored ancestors stop short of the window,
    so the repair was refused as page_side_unknown although it hit the very same text."""
    entry = entry or dock_click(settings())
    skill, context = compile_trace("task", "Do the task", [entry])
    pointer = learned_pointer(entry, skill["steps"][0]["ax_selector"])  # as the runner stores it
    assert pointer["page"] is False
    context.setdefault("pointer_targets", {})["s1"] = pointer
    obs = obs or settings()
    nx, ny = fractions(obs["window_frame"], *answer_point)
    answer = dict(
        observation="System Settings.", remaining_steps=[], done=False, dismiss=False, action="click",
        label=label, ax_id=None, x=nx, y=ny, text=None, key=None, modifiers=[], dx=None, dy=None,
        risk_level="safe",
    )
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
    replay = SkillExecutor(run, skill, context, "dock")
    replay.execute_move = AsyncMock(return_value=True)
    return replay, skill["steps"][0]


async def test_a_repair_lands_only_on_the_text_that_reads_the_stored_pane(monkeypatch):
    monkeypatch.setattr("asyncio.sleep", AsyncMock())
    replay, step = repair((222, 476))
    trace, *_ = await replay.model_repair(step, 1, may_dismiss=False)
    assert trace.target.node["value"] == "Desktop & Dock"

    replay, step = repair((222, 508))  # the Displays row, still named as the stored pane
    with pytest.raises(CoreError, match="HEAL_ACTION_CHANGED"):
        await replay.model_repair(step, 1, may_dismiss=False)


def test_a_click_named_with_the_icons_kind_compiles_to_that_icon():
    """full-haiku-26, Finder rename, appearance: the learned click was labeled "draft.txt icon",
    so it stayed unbound and the dark replay's repair was refused (no_stored_role)."""
    from test_full21_replay import click, finder

    skill, _ = compile_trace("rename", "Rename draft.txt", [click("draft.txt icon", finder(), 330, 190)])
    assert skill["steps"][0]["ax_selector"]["title"] == "draft.txt"
    skill, _ = compile_trace("rename", "Rename draft.txt", [click("draft.txt copy", finder(), 330, 190)])
    assert not skill["steps"][0]["ax_selector"]


async def test_a_missed_click_in_a_native_window_is_repaired_onto_the_named_content(monkeypatch):
    """fixes-haiku-27, Finder rename, appearance: the learning run first clicked empty space beside
    draft.txt. That step had no selector and no page side, so the dark replay's repair onto the
    icon itself was refused (no_stored_role)."""
    from test_full21_replay import click, finder

    monkeypatch.setattr("asyncio.sleep", AsyncMock())
    missed = click("draft.txt", finder(), 600, 180)
    replay, step = repair((332, 192), "draft.txt", missed, finder(dark=True))
    assert not step["ax_selector"]
    trace, *_ = await replay.model_repair(step, 1, may_dismiss=False)
    assert (round(trace.target.x), round(trace.target.y)) == (332, 192)  # on the icon

    replay, step = repair((332, 192), "Archive", missed, finder(dark=True))  # names something else
    with pytest.raises(CoreError, match="HEAL_ACTION_CHANGED"):
        await replay.model_repair(step, 1, may_dismiss=False)


def test_a_browser_window_without_its_page_keeps_an_unknown_side():
    """Chrome's page can be missing from the tree for a few seconds after it starts."""
    from test_full21_replay import finder

    from handiwork_core.compiler.skill_compiler import pointer_side

    obs = finder() | {"bundle_id": "com.google.Chrome"}
    assert pointer_side(None, obs, Target(600, 180)) is None
    assert pointer_side(None, finder(), Target(600, 180)) is False
