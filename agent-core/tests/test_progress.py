import json
from pathlib import Path

import pytest

from handiwork_core.compiler.skill_compiler import Trace, compile_trace, compress
from handiwork_core.grounding.hybrid_grounder import Target
from handiwork_core.grounding.prompting import render_request
from handiwork_core.runner import HYBRID, PURE
from handiwork_core.vlm.mock import MockProvider


@pytest.mark.parametrize("purpose", ["next_action", "verify_goal"])
def test_saved_exporter_completion_is_visible(observation, purpose):
    saved = json.loads((Path(__file__).parent / "fixtures/exporter_completed_ax.json").read_text())
    obs = observation | {"ax_tree_json": {"nodes": saved["nodes"]}}
    options = dict(arm=HYBRID, task_id="export", prompt="Export as CSV")
    req = render_request(options, obs, [], [], purpose, 5)
    assert "Exported q3_report.csv" in req.prompt.split("Text on the page: ")[1]
    pure = render_request(options | {"arm": PURE}, obs, [], [], purpose, 5)
    assert "Exported q3_report.csv" not in pure.prompt and len(pure.images) == 1


@pytest.mark.parametrize("purpose", ["next_action", "heal"])
async def test_consent_popup_rules_reach_provider(observation, purpose):
    nodes = observation["ax_tree_json"]["nodes"]
    nodes[1].update(title="Accept all", identifier="accept")
    nodes[3].update(title="Only necessary", identifier="necessary")
    mock = MockProvider()
    task = next(iter(mock.script["tasks"]))
    mock.script["tasks"][task]["dismiss"] = [{"identifier": "accept"}, {"identifier": "necessary"}]
    req = render_request(dict(arm=HYBRID, task_id=task, prompt="Export"), observation, [], [], purpose, 0)
    assert "cookies, tracking, data sharing or notifications" in req.system
    assert "choose the option that shares the least" in req.system
    answer = (await mock.call(req)).data
    assert answer["dismiss"] and answer["label"] == "Only necessary"


def test_compiled_export_has_single_save(observation):
    def click(label, before, after):
        node = observation["ax_tree_json"]["nodes"][1] | {"title": label, "identifier": label}
        return Trace(
            dict(action="click", label=label),
            observation,
            Target(10, 20, node),
            before_hash=before,
            post_hash=after,
        )

    entries = [
        click("Export", None, "opened"),
        click("CSV", "opened", "selected"),
        click("File name", "selected", "focused"),
        Trace(dict(action="type", text="q3_report"), observation, Target()),
        click("Save", "typed", "exported"),
        click("Save", "exported", "exported"),
        click("Save", "exported", "exported"),
    ]
    entries[-1].goal_achieved = True
    entries.append(click("Other", "exported", "other"))
    skill, _ = compile_trace("export", "Export", entries)
    assert [s.get("label", s["action"]) for s in skill["steps"]] == [
        "Export",
        "CSV",
        "File name",
        "type",
        "Save",
    ]
    repeated = [click("Toggle", "off", "on"), click("Toggle", "on", "off")]
    assert compress(repeated) == repeated


def test_repeat_identity_uses_resolved_control_and_effective_arguments(observation):
    from dataclasses import replace

    button = observation["ax_tree_json"]["nodes"][1]
    click = Trace({"action": "click"}, observation, Target(12, 25, button))
    # The next AX traversal renumbers the control and the model describes it differently.
    moved = button | {"idx": 82, "focused": True}
    screen = observation | {"ax_tree_json": {"nodes": [moved]}}
    proposal = Trace({"action": "click", "label": "Save it now"}, screen, Target(18, 26, moved))
    assert click.signature() == proposal.signature()
    other = observation["ax_tree_json"]["nodes"][3]
    assert click.signature() != replace(click, target=Target(12, 25, other)).signature()

    first = Trace({"action": "type", "text": "a"}, observation, Target())
    assert first.signature() != replace(first, action={"action": "type", "text": "b"}).signature()
    key = Trace({"action": "hotkey", "key": "a", "modifiers": ["cmd"]}, observation, Target())
    assert key.signature() != replace(key, action={"action": "hotkey", "key": "a"}).signature()


def test_repeat_requires_a_noop_or_missing_hash(observation):
    from dataclasses import replace

    from handiwork_core.runner import Run

    run = Run(dict(arm=HYBRID, task_id="toggle"), None, None, None)
    click = Trace({"action": "click"}, observation, Target(10, 20), before_hash="off", post_hash="on")
    run.trace = [click, replace(click, before_hash="on", post_hash="off")]
    assert run.repeat_reason(click) is None
    run.trace[-1].post_hash = "on"
    assert run.repeat_reason(click) == "unchanged_ax_hash"
    assert run.repeat_reason(replace(click, target=Target(20, 20))) is None


def test_a_click_that_closed_a_menu_may_be_repeated(observation):
    """sheetfix-2, Preview, arm B: with File open, "Tools" only closed File. The window hash leaves
    menus out, so it read as a no-op, and the retry that would have opened Tools was blocked."""
    from dataclasses import replace

    from handiwork_core.runner import Run

    item = {"idx": 99, "parent": -1, "role": "AXMenuItem", "title": "Export…",
            "frame": {"x": 120, "y": 40, "w": 200, "h": 20}}
    with_menu = observation | {"ax_tree_json": observation["ax_tree_json"] | {
        "nodes": observation["ax_tree_json"]["nodes"] + [item]}}
    run = Run(dict(arm=HYBRID, task_id="menus"), None, None, None)
    tools = Trace({"action": "click"}, with_menu, Target(316, 15), before_hash="h", post_hash="h")
    run.trace = [tools]
    assert run.repeat_reason(replace(tools, observation=observation)) is None
    assert run.repeat_reason(tools) == "unchanged_ax_hash"  # the menu stayed open: a real no-op


def test_goal_check_accepts_a_title_without_edited_as_saved(observation):
    """In full-haiku-24 four TextEdit runs saw 'label.txt' without Edited after Cmd+S and still said
    not achieved because no save message appeared (TextEdit shows none). The rule says so plainly."""
    options = dict(arm=HYBRID, task_id="t", prompt="Replace amber with violet and save")
    system = render_request(options, observation, [], [], "verify_goal", 3).system
    assert "a title without Edited means saved" in system
    assert "do not wait for a message" in system
    assert "if completion is uncertain" not in system
