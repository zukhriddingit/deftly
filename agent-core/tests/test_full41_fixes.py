"""Regression tests for the failures traced in `full-haiku-41` (README section 24)."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from test_full35_replay import node

from handiwork_core.compiler import skill_executor
from handiwork_core.compiler.skill_executor import SkillExecutor

FRAME = {"x": 0, "y": 40, "w": 1024, "h": 700}
SHEET = ["AXSheet", None, None]


def settings(sheet):
    """System Settings' Desktop & Dock pane, with or without its Hot Corners sheet."""
    tree = [node(0, "AXWindow", (0, 40, 1024, 700), title="Desktop & Dock")]
    if sheet:
        tree += [
            node(1, "AXSheet", (197, 273, 630, 193), 0),
            node(2, "AXPopUpButton", (570, 348, 228, 24), 1, title="Bottom Right Hot Corner"),
        ]
    return {
        "bundle_id": "com.apple.systempreferences",
        "window_title": "Desktop & Dock",
        "window_frame": FRAME,
        "ax_tree_json": {"nodes": tree, "truncated": False},
    }


STEP = {"step_id": "s7", "action": "click", "label": "bottom-right corner dropdown",
        "ax_selector": {"role": "AXPopUpButton", "title": "Bottom Right Hot Corner"}}


@pytest.mark.parametrize("learned,found", [([SHEET], True), ([], False)])
async def test_a_replay_waits_longer_for_the_sheet_a_step_was_learned_in(monkeypatch, learned, found):
    """full-haiku-41, Hot Corners replay: the sheet reached the tree 2 to 3 s after the click that
    opened it, past the 1 s reread, so the picture match (taken mid-animation) clicked 6 points
    below the pop-up. The sheet then counted as a blocker the click raised, the repair "dismissed"
    it by clicking the pop-up inside it, and the run ended DIALOG_REQUIRES_DISMISSAL. A step
    learned in a sheet the tree does not show yet now waits for it; any other step keeps the 1 s."""
    monkeypatch.setattr(skill_executor, "SELECTOR_WAIT_S", 1.0)
    monkeypatch.setattr(skill_executor, "DIALOG_WAIT_S", 3.0)
    monkeypatch.setattr("asyncio.sleep", AsyncMock())
    clock = iter(range(1000))
    monkeypatch.setattr(skill_executor.time, "monotonic", lambda: next(clock) * 0.25)
    reads = []
    run = SimpleNamespace(obs=settings(sheet=False), fresh=True, options={"allow_heal": True})

    async def refresh(include):
        reads.append(include)
        run.obs = settings(sheet=len(reads) >= 7)  # about 1.75 s after the first look

    run.refresh, run.settle_tree = refresh, AsyncMock(return_value=False)
    executor = SkillExecutor(run, {}, {"dialogs": {"s7": learned}}, "settings")
    target = await executor.live_target(STEP, ["ax"])
    if found:
        assert target.signal == "ax" and target.node["title"] == "Bottom Right Hot Corner"
    else:
        assert target is None and len(reads) < 7  # no learned sheet: the 1 s reread only


async def test_a_learned_sheet_already_shown_keeps_the_short_reread(monkeypatch):
    monkeypatch.setattr(skill_executor, "SELECTOR_WAIT_S", 1.0)
    monkeypatch.setattr(skill_executor, "DIALOG_WAIT_S", 3.0)
    monkeypatch.setattr("asyncio.sleep", AsyncMock())
    clock = iter(range(1000))
    monkeypatch.setattr(skill_executor.time, "monotonic", lambda: next(clock) * 0.25)
    shown = settings(sheet=True)
    shown["ax_tree_json"]["nodes"].pop()  # the sheet is there, its pop-up is not
    reads = []
    run = SimpleNamespace(obs=shown, fresh=True, options={"allow_heal": True})

    async def refresh(include):
        reads.append(include)

    run.refresh, run.settle_tree = refresh, AsyncMock(return_value=False)
    executor = SkillExecutor(run, {}, {"dialogs": {"s7": [SHEET]}}, "settings")
    assert await executor.live_target(STEP, ["ax"]) is None
    assert len(reads) < 7


async def test_a_lookalike_shown_before_the_learned_sheet_does_not_end_the_wait(monkeypatch):
    """Codex, on the longer wait: a window's own OK that appears before the learned sheet must not
    be taken for the sheet's OK the step was learned on."""
    from handiwork_core.compiler.skill_compiler import selector_for

    monkeypatch.setattr(skill_executor, "SELECTOR_WAIT_S", 1.0)
    monkeypatch.setattr(skill_executor, "DIALOG_WAIT_S", 3.0)
    monkeypatch.setattr("asyncio.sleep", AsyncMock())
    clock = iter(range(1000))
    monkeypatch.setattr(skill_executor.time, "monotonic", lambda: next(clock) * 0.25)

    def look(own_ok, sheet):
        obs = settings(sheet=False)
        tree = obs["ax_tree_json"]["nodes"]
        if own_ok:
            tree.append(node(3, "AXButton", (900, 680, 60, 24), 0, title="OK"))
        if sheet:
            tree += [node(4, "AXSheet", (197, 273, 630, 193), 0),
                     node(5, "AXButton", (700, 430, 60, 24), 4, title="OK")]
        return obs

    learned_at = look(own_ok=False, sheet=True)
    ok = {"step_id": "s7", "action": "click", "label": "OK",
          "ax_selector": selector_for(learned_at["ax_tree_json"]["nodes"][-1], learned_at)}
    reads = []
    run = SimpleNamespace(obs=look(False, False), fresh=True, options={"allow_heal": True})

    async def refresh(include):
        reads.append(include)
        run.obs = look(own_ok=len(reads) >= 2, sheet=len(reads) >= 6)

    run.refresh, run.settle_tree = refresh, AsyncMock(return_value=False)
    executor = SkillExecutor(run, {}, {"dialogs": {"s7": [SHEET]}}, "settings")
    target = await executor.live_target(ok, ["ax"])
    assert target.node["idx"] == 5  # the sheet's OK, not the window's
