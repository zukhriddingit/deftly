import itertools

import pytest

from handiwork_core.compiler.skill_compiler import Trace, bind_text, compile_recording, compile_trace
from handiwork_core.compiler.skill_executor import match_ax, resolve
from handiwork_core.contracts import CoreError
from handiwork_core.grounding.hybrid_grounder import (
    Target,
    center,
    decode_image,
    global_point,
    mark_boxes,
    model_target,
    model_view,
    pixels,
    risk_for,
    table,
)


def test_projection_rendering_and_dense_marks(observation, answer):
    obs = observation
    frame = obs["window_frame"]
    target = model_target(answer, obs)
    assert center(target.bbox) == (-415, 81)
    assert pixels(frame, (640, 360), target.x, target.y) == (130, 92)
    assert global_point(frame, 130 / 640, 92 / 360) == (target.x, target.y)
    assert model_target(answer | dict(ax_id=None, x=130 / 640, y=92 / 360), obs).x == -415
    image = decode_image(obs["window_b64"])
    elements = table(obs)
    elements[4] = elements[1]
    tags = mark_boxes(image, elements, frame)
    assert image.getpixel((40, 70)) == (255, 64, 112)
    assert len(tags) == 4
    for (x, y, r, b), (x2, y2, r2, b2) in itertools.combinations(tags, 2):
        assert r <= x2 or r2 <= x or b <= y2 or b2 <= y
    text, images = model_view(obs)
    assert "[1] AXButton Export" in text and "[3] AXButton Save" in text
    assert len(images) == 2 and images[0][1] != obs["window_b64"]
    assert model_view(obs, pure=True) == ("", [("image/png", obs["window_b64"])])


def test_compile_compress_bind_and_dag(observation, answer):
    obs = observation
    target = model_target(answer, obs)
    click = Trace(answer, obs, target, obs)

    def event(action, **fields):
        return Trace({"action": action} | fields, obs, Target())

    entries = [
        event("hover"),
        click,
        click,
        event("type", text="wrong"),
        event("hotkey", key="z", modifiers=["cmd"]),
        event("click", dead_click=True),
        event("type", text="report"),
    ]
    skill, defaults = compile_trace("Export CSV", "export CSV", entries, {"filename": "report"})
    a, b = skill["steps"]
    assert a["ax_selector"]["ancestor_roles"] == ["AXWindow"]
    assert len(a["visual_anchor_phash"]) == 16
    assert a["relative_window_xy"] == [65 / 320, 46 / 180]
    assert b["text"] == "{{filename}}" and b["depends_on"] == ["s1"]
    assert bind_text(b, defaults)["text"] == "report"
    assert bind_text(b, {"filename": "new"})["text"] == "new"
    with pytest.raises(CoreError, match="MISSING_PARAMETER"):
        bind_text(b, {})


def test_recording_and_parameter_defaults(observation):
    n = table(observation)[1]
    record = {
        "seq": 1,
        "bundle_id": observation["bundle_id"],
        "action_type": "click",
        "ax_node": n,
        "anchor_crop_b64": observation["crop_b64"],
        "window_frame": observation["window_frame"],
    }
    skill, defaults = compile_recording(
        "Export CSV", [record | dict(seq=2, action_type="type", text="hello"), record]
    )
    assert skill["source"] == "watch_once" and defaults == {"text": "hello"}
    assert skill["steps"][0]["ax_selector"]["identifier"] == "btn-export"


@pytest.mark.parametrize(
    "signals",
    [
        list(group)
        for size in range(4)
        for group in itertools.combinations(["ax", "phash", "relative_xy"], size)
    ],
)
def test_signal_subsets(observation, answer, signals):
    obs = observation
    target = model_target(answer, obs)
    skill, _ = compile_trace("t", "t", [Trace(answer, obs, target)])
    step = skill["steps"][0]
    resolved = resolve(step, obs, signals)
    if not signals:
        assert resolved is None
        return
    assert resolved.signal == signals[0]
    assert (resolved.x, resolved.y) == (target.x, target.y)
    step["relative_window_xy"] = [0.9, 0.9]
    if signals == ["relative_xy"]:
        assert resolve(step, obs, signals).x == -192


def test_ancestor_ties_and_mutated_id(observation):
    tree = observation["ax_tree_json"]["nodes"]
    tree.append(tree[1] | {"idx": 4})
    selector = {"role": "AXButton", "identifier": "btn-export", "ancestor_roles": ["AXWindow"], "index": 1}
    assert match_ax(selector, observation)["idx"] == 4
    assert match_ax(selector | {"identifier": "missing"}, observation) is None


@pytest.mark.parametrize(
    "label",
    [
        "Delete row",
        "Send",
        "Make payment",
        "Overwrite file",
        "Empty trash",
        "Format drive",
        "/bin/rm -f example",
        "btnDeleteAll",
    ],
)
def test_risk(label):
    assert risk_for({"action": "click", "label": label}) == "destructive"


def test_phash_relocates_nearby_and_rejects_bad_anchor(observation, answer):
    import base64
    import io

    from PIL import Image

    obs = observation
    target = model_target(answer, obs)
    skill, _ = compile_trace("export", "export", [Trace(answer, obs, target)])
    step = skill["steps"][0]
    image = decode_image(obs["window_b64"])
    shifted = Image.new("RGB", image.size, "black")
    shifted.paste(image, (80, 0))
    buffer = io.BytesIO()
    shifted.save(buffer, format="PNG")
    obs["window_b64"] = base64.b64encode(buffer.getvalue()).decode()
    table(obs)[1]["frame"]["x"] += 40
    recovered = resolve(step, obs, ["phash"])
    assert (recovered.x, recovered.y, recovered.signal) == (target.x + 40, target.y, "phash")
    assert resolve(step | {"visual_anchor_phash": "ffffffffffffffff"}, obs, ["phash"]) is None


def test_indices_across_indistinguishable_ancestors(observation):
    from handiwork_core.compiler.skill_compiler import selector_for

    tree = observation["ax_tree_json"]["nodes"]
    twin = tree[1] | {"idx": 6, "parent": 5}
    tree.extend([tree[0] | {"idx": 5}, twin])
    selector = selector_for(twin, observation)
    assert selector["index"] == 1 and match_ax(selector, observation) == twin


def test_keyboard_execution_risk(observation):
    from handiwork_core.grounding.hybrid_grounder import move_for

    step = {"step_id": "run", "action": "hotkey", "key": "return"}
    assert move_for(step, Target(), observation, 1).preview["risk_level"] == "caution"
    obs = observation | {"app_name": "Terminal"}
    assert move_for(step, Target(), obs, 1).preview["risk_level"] == "destructive"


def test_off_window_menu_item_retains_ax_selector_only(observation, answer):
    node = table(observation)[1]
    node.update(role="AXMenuBarItem", title="File", frame={"x": -410, "y": 0, "w": 30, "h": 20})
    skill, _ = compile_trace(
        "menu", "Open File", [Trace(answer, observation, model_target(answer, observation))]
    )
    step = skill["steps"][0]
    assert step["relative_window_xy"] is step["visual_anchor_phash"] is None
    assert resolve(step, observation, ["ax"]).y == 10


def test_rendered_context_respects_arms(observation):
    from handiwork_core.runner import HYBRID, PURE, render_request

    params = dict(arm=PURE, prompt="export", task_id="sandbox")
    memory = ["Use CSV for exports."]

    def render(arm):
        return render_request(params | {"arm": arm}, observation, memory, [], "next_action", 0)

    pure = render(PURE)
    assert (
        "Goal: export" in pure.prompt
        and "Controls on screen" not in pure.prompt
        and pure.images == [("image/png", observation["window_b64"])]
    )
    assert pure.context["observation"] is observation
    hybrid = render(HYBRID)
    assert '[1] button "Export"' in hybrid.prompt
    assert hybrid.images[1][1] == observation["crop_b64"] and hybrid.prompt.endswith(memory[0])
    assert memory[0] not in hybrid.system


def test_ax_identity_fallback_chain(observation):
    selector = {"role": "AXButton", "identifier": "btn-export", "title": "Export"}
    node = observation["ax_tree_json"]["nodes"][1]
    node["identifier"] = "renamed"
    assert resolve({"action": "click", "ax_selector": selector}, observation, ["ax"]).signal == "ax"
    node.update(identifier="btn-export", title="New title")
    assert match_ax(selector, observation) is node
    node["identifier"] = "renamed"
    assert match_ax(selector, observation) is None
    node["description"] = "Export data"
    assert match_ax(selector | {"description": "Export data"}, observation) is node


def test_ax_fallback_requires_disambiguation(observation):
    nodes = observation["ax_tree_json"]["nodes"]
    selector = {"role": "AXButton", "identifier": "old-id", "title": "Export"}
    nodes.extend([{"idx": 5, "role": "AXGroup", "parent": 0}, nodes[1] | {"idx": 6, "parent": 5}])
    assert match_ax(selector, observation) is None
    assert match_ax(selector | {"ancestor_roles": ["AXGroup"]}, observation) is nodes[-1]
    assert match_ax(selector | {"index": 1}, observation) is nodes[-1]


def test_five_dialog_roles_and_subroles(observation):
    from handiwork_core.compiler.skill_executor import dialogs

    names = [
        ("AXSheet", None),
        ("AXDialog", None),
        ("AXSystemDialog", None),
        ("AXWindow", "AXApplicationDialog"),
        ("AXWindow", "AXApplicationAlertDialog"),
    ]
    observation["ax_tree_json"]["nodes"] = [
        {"role": role, "subrole": subrole, "title": "Blocker"} for role, subrole in names
    ] + [{"role": "AXWindow", "subrole": "AXStandardWindow"}, {"role": "AXButton", "title": "Close dialog"}]
    assert dialogs(observation) == {(role, subrole, "Blocker") for role, subrole in names}


def test_recorded_description_fills_title_without_losing_description():
    node = {"role": "AXButton", "title": "", "description": "Delete account", "identifier": "account"}
    skill, _ = compile_recording(
        "Delete",
        [
            dict(
                seq=1,
                action_type="click",
                x=50,
                y=50,
                bundle_id="test",
                ax_node=node,
                ax_selector={"role": "AXButton", "identifier": "account", "description": "Delete account"},
            )
        ],
    )
    step = skill["steps"][0]
    assert step["risk_level"] == "destructive"
    assert (
        step["ax_selector"]["title"]
        == step["ax_selector"]["description"]
        == step["label"]
        == "Delete account"
    )
    assert node["title"] == ""


@pytest.mark.parametrize(
    "action,label,text,key,advice,want",
    [
        ("click", "File format", None, None, "destructive", "caution"),
        ("click", "Format", None, None, "safe", "safe"),
        ("click", "File format", None, None, "caution", "caution"),
        ("click", "format the drive", None, None, "safe", "destructive"),
        ("type", "filename", "rm old", None, "caution", "destructive"),
        ("hotkey", "Search", None, "return", "destructive", "destructive"),
        ("click", "Send message", None, None, "destructive", "destructive"),
    ],
)
def test_model_advice_and_log(observation, tmp_path, monkeypatch, action, label, text, key, advice, want):
    import json
    from types import SimpleNamespace

    from handiwork_core.runner import Run

    event_log = tmp_path / "events"
    monkeypatch.setenv("HANDIWORK_EVENT_LOG", str(event_log))
    move = Run.model_move(
        SimpleNamespace(result={"run_id": "r"}),
        dict(action=action, label=label, text=text, key=key, step_id="s", risk_level=advice),
        Target(),
        observation,
        1,
        advice,
    )
    assert move.preview["risk_level"] == move.step["risk_level"] == want
    if event_log.exists():
        assert json.loads(event_log.read_text())["event"] == "risk_disagreement"
    else:
        assert advice == want


def test_bind_parameters_reads_new_values_from_a_request():
    from handiwork_core.compiler.skill_compiler import bind_parameters

    skill = {"intent_triggers": ["Create a new folder named handiwork_reports in this Finder window."]}
    defaults = {"folder": "handiwork_reports"}
    assert bind_parameters(skill, defaults, "Create a new folder named qp_folder in this Finder window") == {
        "folder": "qp_folder"
    }
    assert bind_parameters(
        skill, defaults, "Create a new folder named handiwork_reports in this Finder window."
    ) == {"folder": "handiwork_reports"}
    # Reworded so the value cannot be placed: do not reuse the skill.
    assert bind_parameters(skill, defaults, "In this Finder window create qp_folder as a new folder") is None
    assert bind_parameters(skill, {}, "anything") == {}

    sentence = {"intent_triggers": ["Type The tide chart is ready. and save it as tide.txt"]}
    values = {"body": "The tide chart is ready.", "name": "tide.txt"}
    assert bind_parameters(sentence, values, "Type The moon chart is ready. and save it as moon.txt") == {
        "body": "The moon chart is ready.",
        "name": "moon.txt",
    }


@pytest.mark.parametrize(
    "stored_role,role,title,label,in_page,accepted",
    [
        ("AXTextField", "AXButton", "Reload", "Reload", False, False),
        ("AXButton", "AXButton", "Reload", "Reload", False, False),
        ("AXTextField", "AXTextField", "Address", "Address", False, False),
        ("AXTextField", "AXTextField", "Description", "Project name", True, False),
        ("AXTextField", "AXTextArea", "Project title", "Project title", True, True),
        ("AXButton", "AXButton", "Continue", "Continue", True, True),
        ("AXButton", "AXTextField", "Next", "Next", True, False),
        ("AXRadioButton", "AXRadioButton", "CSV file", "CSV file", True, True),
        ("AXButton", "AXRadioButton", "CSV file", "CSV file", True, False),
    ],
)
async def test_heal_checks_live_control_before_dispatch(
    observation, answer, stored_role, role, title, label, in_page, accepted
):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, Mock

    from handiwork_core.compiler.skill_executor import SkillExecutor
    from handiwork_core.grounding.hybrid_grounder import move_for

    node = table(observation)[1]
    node.update(
        role=role, title=title, description="Control", identifier="new-id", parent=10 if in_page else 0
    )
    observation["ax_tree_json"]["nodes"].append({"role": "AXWebArea", "idx": 10, "parent": 0})
    selector = {
        "role": stored_role,
        "title": {"AXTextField": "Project name", "AXRadioButton": "CSV"}.get(stored_role, "Next"),
        "description": "Control",
        "ancestor_roles": ["AXWebArea"],
        "identifier": "old-id",
    }
    step = dict(step_id="s1", action="click", ax_selector=selector)
    run = SimpleNamespace(
        obs=observation,
        limit=Mock(),
        refresh=AsyncMock(),
        model_include=Mock(),
        settle_tree=AsyncMock(),
        model=AsyncMock(return_value=answer | {"label": label, "ax_id": 1}),
        model_move=lambda s, t, obs, i, *args, **kwargs: move_for(s, t, obs, i),
        execute=AsyncMock(),
    )
    executor = SkillExecutor(run, {}, {}, "test")
    if accepted:
        trace, *_ = await executor.model_repair(step, 1, may_dismiss=True)
        assert trace.target.node is node
        run.execute.assert_awaited_once()
    else:
        with pytest.raises(CoreError, match="HEAL_ACTION_CHANGED"):
            await executor.model_repair(step, 1, may_dismiss=True)
        run.execute.assert_not_awaited()


def test_phash_of_blank_field_cannot_select_its_named_neighbor(observation, monkeypatch):
    from types import SimpleNamespace

    from handiwork_core.compiler import skill_executor

    field = table(observation)[2]
    selector = {"role": "AXTextField", "title": "Project name", "identifier": "old-name"}
    step = {"step_id": "s1", "action": "click", "ax_selector": selector}
    target = Target(*center(field["frame"]), signal="phash")
    monkeypatch.setattr(skill_executor, "resolve", lambda *_: target)
    run = SimpleNamespace(obs=observation, options={"allow_heal": True})
    assert skill_executor.SkillExecutor(run, {}, {}, "test").target(step, ["ax", "phash"]) is None


@pytest.mark.parametrize(
    "role,title,risk,expected",
    [
        ("AXMenuItem", "Find and Replace…", "safe", "safe"),
        ("AXMenuItem", "Find and Replace...", "caution", "caution"),
        ("AXMenuItem", "Delete…", "safe", "destructive"),
        ("AXMenuItem", "Find and Replace…", "destructive", "destructive"),
        ("AXButton", "Replace", "safe", "destructive"),  # includes the Save sheet
        ("AXButton", "Replace All", "safe", "destructive"),
        ("AXButton", "Replace…", "safe", "destructive"),
    ],
)
def test_menu_dialog_risk(role, title, risk, expected):
    assert (
        risk_for({"action": "click", "label": title, "risk_level": risk}, {"role": role, "title": title})
        == expected
    )
