"""Regressions from the Automator Quick Action replays (auto-3, auto-4)."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from handiwork_core.compiler.skill_executor import SkillExecutor
from handiwork_core.contracts import CoreError
from handiwork_core.grounding.hybrid_grounder import Target, move_for

SHEET = {"x": 289, "y": 319, "w": 423, "h": 100}
NAME_FIELD = {"role": "AXTextField", "ancestor_roles": ["AXSheet"], "ancestor_titles": [None], "index": 0}
# Automator's action library shows each action's name as a text field inside a table row.
LIBRARY_ROW = {
    "step_id": "s3",
    "action": "double_click",
    "label": "Change Type of Images",
    "ax_selector": {
        "role": "AXTextField",
        "ancestor_roles": ["AXRow", "AXTable", "AXScrollArea"],
        "ancestor_titles": [None, "actions", None],
        "index": 39,
    },
}


def save_sheet(field_focused=True):
    """The "Save quick action as:" sheet as the daemon reported it in auto-3: the sheet is the
    focused window, and its name field holds a selected "Untitled"."""
    nodes = [
        {"idx": 0, "parent": -1, "depth": 0, "role": "AXSheet", "frame": SHEET},
        {"idx": 1, "parent": 0, "depth": 1, "role": "AXStaticText", "value": "Save quick action as:",
         "frame": {"x": 300, "y": 333, "w": 150, "h": 16}},
        {"idx": 2, "parent": 0, "depth": 1, "role": "AXTextField", "value": "Untitled",
         "focused": field_focused, "frame": {"x": 430, "y": 330, "w": 270, "h": 24}},
        {"idx": 3, "parent": 0, "depth": 1, "role": "AXButton", "title": "Save",
         "frame": {"x": 610, "y": 372, "w": 64, "h": 24}},
    ]
    return {"bundle_id": "com.apple.Automator", "app_name": "Automator", "window_title": None,
            "window_frame": SHEET, "ax_tree_json": {"nodes": nodes}}


def name_step_replay(obs):
    step = {"step_id": "s10", "action": "type", "label": "Save quick action as:", "text": "{{name}}"}
    context = {
        "whole_fields": {"s10": NAME_FIELD},
        "dialogs": {"s3": [], "s10": [["AXSheet", None, None]]},
        "dismiss_if_present": {"s4": [["AXSheet", None, "alert"]]},
    }
    run = SimpleNamespace(obs=obs, fresh=True, options={"allow_heal": True, "selector_signals": ["ax"]})
    run.refresh = AsyncMock()
    run.settle_tree = AsyncMock(return_value=False)
    sent = []

    async def execute(move, source, resolver, **kwargs):
        sent.append((move.step["action"], kwargs.get("verify_field")))

    run.execute = execute
    replay = SkillExecutor(run, {"steps": [step]}, context, "automator")
    # The library row was the last field clicked, and "Don't Add" (a dismissal) asked for a refocus.
    replay.last_field = (LIBRARY_ROW, 3)
    replay.needs_refocus = True
    return replay, move_for(step | {"text": "Convert to JPEG"}, Target(), obs, 10), sent


async def test_the_save_sheet_name_is_typed_without_refocusing_the_library_row():
    replay, move, sent = name_step_replay(save_sheet())
    assert await replay.execute_move(move, "compiled", None)
    # Select the preset "Untitled", then type into the sheet's field, checked against that field.
    assert [action for action, _ in sent] == ["hotkey", "type"]
    assert sent[1][1]["ancestor_roles"] == ["AXSheet"]
    assert not replay.needs_refocus


async def test_a_refocus_is_still_needed_when_the_field_lost_focus():
    replay, move, sent = name_step_replay(save_sheet(field_focused=False))
    with pytest.raises(CoreError, match="DIALOG_STILL_PRESENT"):
        await replay.execute_move(move, "compiled", None)  # the last field is behind the sheet
    assert not sent
