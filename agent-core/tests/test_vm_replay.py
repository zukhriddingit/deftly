"""Offline regressions from the full-haiku-10 guest traces."""

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from handiwork_core.compiler.skill_compiler import Trace, compile_trace, compress, selector_for
from handiwork_core.compiler.skill_executor import SkillExecutor, match_anchor
from handiwork_core.contracts import CoreError
from handiwork_core.grounding.hybrid_grounder import Target, center, fractions, move_for, table
from handiwork_core.ipc import Session
from handiwork_core.runner import COMPILED, Run


def executor(obs, context=None):
    return SkillExecutor(SimpleNamespace(obs=obs, options={"allow_heal": True}), {}, context or {}, "test")


def test_word_click_preserves_position_after_window_move(observation, answer):
    field = table(observation)[2]
    field.update(role="AXTextArea", frame=dict(observation["window_frame"]))
    point = field["frame"]["x"] + 18, field["frame"]["y"] + 12
    word = Trace(answer | {"action": "double_click"}, observation, Target(*point, field, "vlm"))
    skill, _ = compile_trace("word", "Replace one word", [word])
    step = skill["steps"][0]
    observation["window_frame"]["x"] += 64
    field["frame"]["x"] += 64
    replay = executor(observation, {"text_area_points": {"s1": True}})
    hit = replay.target(step, ["ax"])
    assert (hit.x, hit.y) == (point[0] + 64, point[1])
    field["frame"]["y"] += 40
    assert replay.target(step, ["ax"]) is None
    replay.context["text_area_points"]["s1"] = False
    hit = replay.target(step, ["ax"])
    assert (hit.x, hit.y) == center(field["frame"])


@pytest.mark.parametrize("action_after_wait", [True, False])
async def test_coordinate_repair_after_loading(observation, answer, monkeypatch, action_after_wait):
    button = table(observation)[1]
    step = {"action": "click", "step_id": "s1", "ax_selector": selector_for(button, observation)}
    x, y = center(button["frame"])
    nx, ny = fractions(observation["window_frame"], x, y)
    child = button | {
        "role": "AXStaticText",
        "idx": 50,
        "parent": button["idx"],
        "frame": {"x": x - 2, "y": y - 2, "w": 4, "h": 4},
    }
    wait = answer | {"done": False, "action": None, "observation": "Still loading"}
    click = answer | {"ax_id": None, "x": nx, "y": ny, "label": "Add new contact"}
    replay = executor(observation)
    run = replay.run
    run.limit = Mock()
    run.settle_tree = AsyncMock()
    run.model_include = Mock(return_value=["ax_tree", "window"])
    run.model = AsyncMock(side_effect=[wait, click if action_after_wait else wait])

    async def refresh(_):
        if run.refresh.await_count == 2:
            button["title"] = "Add new contact"
            observation["ax_tree_json"]["nodes"].append(child)

    run.refresh = AsyncMock(side_effect=refresh)
    run.execute = AsyncMock()
    run.model_move = lambda step, target, obs, i, *_args, **_kwargs: move_for(step, target, obs, i)
    monkeypatch.setattr("asyncio.sleep", AsyncMock())
    if action_after_wait:
        trace, *_ = await replay.model_repair(step, 1, may_dismiss=False)
        assert trace.target.node is button
        run.execute.assert_awaited_once()
    else:
        with pytest.raises(CoreError, match="HEAL_TARGET_MISSING"):
            await replay.model_repair(step, 1, may_dismiss=False)
        run.execute.assert_not_awaited()
    assert run.model.await_count == run.refresh.await_count == 2


def test_compress_missed_export_then_radio(observation, answer):
    button, radio = table(observation)[1], table(observation)[3]
    radio.update(role="AXRadioButton", title="CSV")
    x, y = center(button["frame"])
    miss = Trace(answer, observation, Target(x, button["frame"]["y"] - 12, signal="vlm"))
    retry = Trace(answer, observation, Target(x, y, button, "ax"))
    csv = Trace(answer | {"label": "CSV"}, observation, Target(*center(radio["frame"]), radio, "ax"))
    skill, _ = compile_trace("export", "Export CSV", [miss, retry, csv])
    assert [s["ax_selector"]["role"] for s in skill["steps"]] == ["AXButton", "AXRadioButton"]
    miss.target.y = y
    assert compress([miss, retry]) == [miss, retry]  # A delivered click may be intentional.


def test_wizard_combined_blank_field_hash(monkeypatch):
    # Use the same spec, AX rendering and state machine as the benchmark daemon.
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "eval-bench"))
    from drift_sandboxes.model import SandboxModel, load_spec, resolve_view
    from sim.render import SimScreen, ax_tree, window_image

    screen = SimScreen(name_field="description")
    spec = load_spec("wizard")
    base = SandboxModel(resolve_view(spec, "none"))
    drift = SandboxModel(resolve_view(spec, "combined"))
    assert drift.click_key("btn-survey-no")

    def observation_for(model):
        return {
            "bundle_id": screen.bundle_id,
            "window_frame": screen.window_frame,
            "ax_tree_json": ax_tree(model, screen, "wizard"),
            "window_b64": window_image(model, screen, "wizard")[0],
        }

    cold, changed = observation_for(base), observation_for(drift)
    field = next(n for n in table(cold).values() if n["identifier"] == "input-project-name")
    desc = next(n for n in table(changed).values() if n.get("description") == "Description")
    # Both rendered fields have the same blank pixels at this offset.
    x = field["frame"]["x"] + 150
    y = center(field["frame"])[1]
    assert drift.hit_test(*screen.to_viewport(x, y)) == "input-project-desc"
    from handiwork_core.grounding.hybrid_grounder import anchor, decode_image, pixels

    image = decode_image(cold["window_b64"])
    fingerprint = anchor(image, *pixels(screen.window_frame, image.size, x, y))
    step = {
        "step_id": "s1",
        "action": "click",
        "ax_selector": selector_for(field, cold),
        "visual_anchor_phash": fingerprint,
        "relative_window_xy": fractions(screen.window_frame, x, y),
    }
    raw = match_anchor(step, changed, (x, y))
    assert (raw.x, raw.y) == (x, y)
    replay = executor(changed)
    assert replay.target(step, ["ax", "phash", "relative_xy"]) is None
    # With repairs off, the picture match is checked the same way.
    no_heal = SkillExecutor(SimpleNamespace(obs=changed, options={"allow_heal": False}), {}, {}, "test")
    assert no_heal.target(step, ["ax", "phash", "relative_xy"]) is None
    # A flat anchor is never matched (full-haiku-38); its stored position, now the Description
    # field, gets the check a picture match would have had (Codex, review of those fixes).
    flat = step | {"visual_anchor_phash": "8000000000000000"}
    assert match_anchor(flat, changed, (x, y)) is None
    assert no_heal.target(flat, ["ax", "phash", "relative_xy"]) is None
    # The relative-only ablation still clicks the stored position without checking it.
    assert no_heal.target(flat, ["relative_xy"]) is not None
    # A plain position fallback stays unchecked with repairs off (rule 7: relative_xy clicks with
    # no verification; that blind guess is what the ablation measures). Codex's second review asked
    # for a check here; declined, see the results README, section 19.
    assert no_heal.target(flat, ["ax", "relative_xy"]) is not None
    assert replay.target(step | {"ax_selector": None}, ["ax", "phash"]) is None
    desc.update(title=None, description=None, identifier=field["identifier"])
    assert replay.target(step, ["phash"]) is None


@pytest.mark.parametrize("reason", ["timeout", "esc", "mouse_jiggle"])
async def test_unapproved_preview_logs_risk(tmp_path, monkeypatch, reason):
    path = tmp_path / "events.jsonl"
    monkeypatch.setenv("HANDIWORK_EVENT_LOG", str(path))
    session = Session(AsyncMock())
    session.ask = AsyncMock()
    if reason == "timeout":
        session.ask.side_effect = CoreError("TIMEOUT_WAITING_FOR_USER_CONFIRM_PLAN")
    else:
        session.ask.return_value = {"approved": False, "reason": reason}
    run = Run({"arm": COMPILED, "task_id": "preview", "autopilot": True}, session, None, None)
    preview = {
        "step_id": "s2",
        "action": "click",
        "label": "Replace",
        "risk_level": "destructive",
        "x": 8,
        "y": 12,
    }
    with pytest.raises(CoreError, match="TIMEOUT_WAITING" if reason == "timeout" else "USER_ABORT"):
        await run.preview([SimpleNamespace(preview=preview)], "compiled_skill")
    event = json.loads(path.read_text())
    assert event["event"] == "plan" and event["steps"] == [preview]
    assert event["approved"] is (None if reason == "timeout" else False)
    assert event["reason"] == reason and not run.approved


def test_coordinate_hit_on_static_child_keeps_button_identity(observation):
    from handiwork_core.compiler.skill_executor import repair_hit

    button = table(observation)[1]
    selector = selector_for(button, observation)
    x, y = center(button["frame"])
    child = {
        "role": "AXStaticText",
        "idx": 22,
        "parent": button["idx"],
        "frame": {"x": x - 2, "y": y - 2, "w": 4, "h": 4},
    }
    observation["ax_tree_json"]["nodes"].append(child)
    assert repair_hit(Target(x, y, child, "vlm"), observation, selector) is button


def test_sparse_coordinate_click_compiles_the_field_that_gained_focus(observation, answer):
    field = table(observation)[2]
    field["focused"] = True
    x, y = center(field["frame"])
    sparse = observation | {"ax_tree_json": {"nodes": []}}
    click = Trace(answer, sparse, Target(x, y, signal="vlm"), after=observation)
    typing = Trace({"action": "type", "text": "hello"}, observation, Target())
    skill, _ = compile_trace("form", "Fill name", [click, typing])
    assert skill["steps"][0]["ax_selector"] == selector_for(field, observation)


@pytest.mark.parametrize("drift", ["renamed", "renamed_id", "combined"])
async def test_wizard_coordinate_heal_uses_whole_field_name(monkeypatch, answer, drift):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "eval-bench"))
    from drift_sandboxes.model import SandboxModel, load_spec, resolve_view
    from sim.render import SimScreen, ax_tree

    screen = SimScreen(name_field="description")
    spec = load_spec("wizard")
    cold = SandboxModel(resolve_view(spec, "none"))
    page = SandboxModel(resolve_view(spec, drift))
    if page.popup_shown():
        assert page.click_key("btn-survey-no")

    def snapshot(model):
        return {"ax_tree_json": ax_tree(model, screen, "wizard"), "window_frame": screen.window_frame}

    initial, live = snapshot(cold), snapshot(page)
    stored = next(n for n in table(initial).values() if n.get("description") == "Project name")
    step = {"step_id": "s1", "action": "click", "ax_selector": selector_for(stored, initial)}
    replay = executor(live)
    run = replay.run
    run.refresh, run.settle_tree, run.execute = AsyncMock(), AsyncMock(), AsyncMock()
    run.model_include, run.limit = Mock(), Mock()
    run.model_move = lambda step, target, obs, i, *_args, **_kwargs: move_for(step, target, obs, i)
    for name in ("Project name (required)", "Description"):
        node = next(n for n in table(live).values() if n.get("description") == name)
        nx, ny = fractions(screen.window_frame, *center(node["frame"]))
        run.model = AsyncMock(
            return_value=answer
            | {
                "label": "Project name field" if drift == "renamed_id" else "Project name",
                "ax_id": None,
                "x": nx,
                "y": ny,
            }
        )
        if name == "Description":
            with pytest.raises(CoreError, match="HEAL_ACTION_CHANGED"):
                await replay.model_repair(step, 1, may_dismiss=False)
        else:
            trace, *_ = await replay.model_repair(step, 1, may_dismiss=False)
            assert trace.target.node is node
    run.execute.assert_awaited_once()


@pytest.mark.parametrize(
    "stored,live,accepted",
    [
        ("Project name (required)", "PROJECT NAME", True),
        ("File", "Profile", False),
        ("ID", "ID number", False),
        ("Project name", "", False),
        ("Project name", "Project date", False),
    ],
)
def test_field_name_boundaries(stored, live, accepted):
    from handiwork_core.compiler.skill_executor import field_identity

    assert field_identity({"role": "AXTextField", "title": stored}, {"title": live}) == accepted


@pytest.mark.parametrize("role", ["AXTextField", "AXComboBox", "AXSearchField", "AXTextArea"])
def test_full_field_outcome_from_visible_value_change_without_focus(observation, role):
    import copy

    from handiwork_core.compiler.skill_compiler import whole_field_selector

    before = table(observation)[2]
    before.update(role=role, value="Untitled", focused=False)
    after = copy.deepcopy(observation)
    field = after["ax_tree_json"]["nodes"][2]
    field["value"] = "tide.txt"
    entry = Trace({"action": "type", "text": "tide.txt"}, observation, Target(), after)
    assert bool(whole_field_selector(entry)) == (role != "AXTextArea")
    before["value"] = "tide.txt"  # An unrelated unchanged value proves nothing.
    assert whole_field_selector(entry) is None
