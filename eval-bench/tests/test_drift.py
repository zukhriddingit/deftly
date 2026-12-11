"""Each drift transform defeats the signal it targets, and every target stays reachable."""

from __future__ import annotations

import math

import pytest

from drift_sandboxes.model import (
    BACKDROP,
    DRIFT_TYPES,
    SANDBOX_NAMES,
    SandboxModel,
    center,
    check_spec,
    expected_state,
    load_spec,
    mock_match,
    normalize_drift,
    resolve_view,
    task_steps,
)
from harness.mock_script import task_entry
from sim.render import SimScreen, ax_tree

CASES = [(n, d) for n in SANDBOX_NAMES for d in DRIFT_TYPES]


def _targets(view: dict) -> dict[str, dict]:
    return {e["key"]: e for e in view["elements"] if e["key"] in view["targets"]}


@pytest.mark.parametrize("name", SANDBOX_NAMES)
def test_spec_is_well_formed(name):
    spec = load_spec(name)
    assert check_spec(spec) == []
    assert 3 <= len(spec["steps"]) <= 5
    assert spec["task_id"].startswith("sandbox_")


def test_drift_alias_and_errors():
    assert normalize_drift("1") == "combined"
    assert normalize_drift(None) == "none"
    with pytest.raises(ValueError):
        normalize_drift("upside_down")


@pytest.mark.parametrize("name,drift", CASES)
def test_targets_reachable_after_drift(name, drift):
    """Walk the scripted task through the simulated AX tree: before each click, the mock's matching rule
    must find the target, its frame must be where a click activates it, and the task must end in the
    expected state. Popups are dismissed through the mock script's dismiss target."""
    spec = load_spec(name)
    view = resolve_view(spec, drift)
    model = SandboxModel(view)
    screen = SimScreen()
    entry = task_entry(spec)
    script_steps = entry["steps"]
    for step, scripted in zip(task_steps(spec), script_steps, strict=True):
        for _ in range(2):  # a popup may be showing before this step
            nodes = ax_tree(model, screen, "u")["nodes"]
            blocker = next((n for t in entry.get("dismiss", []) if (n := mock_match(nodes, t))), None)
            if blocker is None:
                break
            vx, vy = screen.to_viewport(*center(blocker["frame"]))
            assert model.click_at(vx, vy) is not None
        if step["action"] == "type":
            assert model.type_text(step["text"])
            continue
        nodes = ax_tree(model, screen, "u")["nodes"]
        node = mock_match(nodes, scripted["target"])
        assert node is not None, f"{name}/{drift}: mock cannot find {step['target']}"
        vx, vy = screen.to_viewport(*center(node["frame"]))
        assert model.click_at(vx, vy) == step["target"]
    for _ in range(2):  # a popup triggered by the last click must not matter for the end state
        if model.popup_shown():
            model.click_key(model.popup["buttons"][0]["key"])
    assert all(model.state.get(k) == v for k, v in expected_state(spec).items()), model.state
    assert model.beacons and model.beacons[-1] == model.public_state()


@pytest.mark.parametrize("name", SANDBOX_NAMES)
def test_moved_changes_every_target_frame_but_not_labels_or_ids(name):
    base, moved = resolve_view(load_spec(name), "none"), resolve_view(load_spec(name), "moved")
    bt, mt = _targets(base), _targets(moved)
    for key in bt:
        assert math.dist(center(bt[key]["frame"]), center(mt[key]["frame"])) >= 40, key
        assert bt[key]["label"] == mt[key]["label"] and bt[key]["dom_id"] == mt[key]["dom_id"]
    # the relative position stored by a skill now points somewhere else for every target
    assert moved["popup"] is None


@pytest.mark.parametrize("name", SANDBOX_NAMES)
def test_renamed_changes_names_keeps_ids_and_positions(name):
    base, ren = resolve_view(load_spec(name), "none"), resolve_view(load_spec(name), "renamed")
    bt, rt = _targets(base), _targets(ren)
    for key in bt:
        assert bt[key]["label"] != rt[key]["label"], key
        assert bt[key]["dom_id"] == rt[key]["dom_id"] == key
        assert bt[key]["frame"] == rt[key]["frame"]


@pytest.mark.parametrize("name", SANDBOX_NAMES)
def test_renamed_id_changes_names_and_ids(name):
    base, rid = resolve_view(load_spec(name), "none"), resolve_view(load_spec(name), "renamed_id")
    bt, rt = _targets(base), _targets(rid)
    nodes = ax_tree(SandboxModel(rid), SimScreen(), "u")["nodes"]
    ids = {n["identifier"] for n in nodes}
    labels = {e["label"] for e in rid["elements"]}
    for key in bt:
        assert rt[key]["dom_id"] != key and key not in ids
        assert rt[key]["label"] != bt[key]["label"]
        assert bt[key]["label"] not in labels  # no element carries the old exact name any more
        assert bt[key]["frame"] == rt[key]["frame"]


@pytest.mark.parametrize("name", SANDBOX_NAMES)
def test_popup_blocks_until_dismissed(name):
    spec = load_spec(name)
    view = resolve_view(spec, "popup")
    model = SandboxModel(view)
    screen = SimScreen()
    first = spec["steps"][0]["target"]
    el = next(e for e in view["elements"] if e["key"] == first)
    if view["popup"]["trigger"] == "after_first_click":
        assert not model.popup_shown()
        assert model.click_at(*center(el["frame"])) == first
    assert model.popup_shown()
    # background is inert: not in the AX tree, and clicks on targets or the backdrop do nothing
    nodes = ax_tree(model, screen, "u")["nodes"]
    assert any(n.get("subrole") == "AXApplicationDialog" for n in nodes)
    assert not any(n.get("identifier") in view["targets"] for n in nodes)
    state_before = model.public_state()
    for e in view["elements"]:
        if model.is_visible(e):
            assert model.click_at(*center(e["frame"])) is None
    assert model.hit_test(2, 2) == BACKDROP and model.click_at(2, 2) is None
    assert model.public_state() == state_before
    assert model.type_text("x") is False and model.press_key("escape") is False
    btn = view["popup"]["buttons"][0]
    assert model.click_at(*center(btn["frame"])) == btn["key"]
    assert not model.popup_shown()


@pytest.mark.parametrize("name", SANDBOX_NAMES)
def test_combined_applies_everything(name):
    spec = load_spec(name)
    base, comb = resolve_view(spec, "none"), resolve_view(spec, "combined")
    bt, ct = _targets(base), _targets(comb)
    assert comb["popup"] is not None
    for key in bt:
        assert ct[key]["dom_id"] != key and ct[key]["label"] != bt[key]["label"]
        assert math.dist(center(bt[key]["frame"]), center(ct[key]["frame"])) >= 40


@pytest.mark.parametrize("name", SANDBOX_NAMES)
def test_targets_reachable_when_names_are_in_description(name):
    """Chrome often reports names in AXDescription; the mock rule (title, else description) still finds
    every target under the hardest drift."""
    spec = load_spec(name)
    view = resolve_view(spec, "renamed_id")
    model = SandboxModel(view)
    nodes = ax_tree(model, SimScreen(name_field="description"), "u")["nodes"]
    for step in task_entry(spec)["steps"]:
        if (
            step["action"] == "click"
            and model.elements[step["target"]["identifier"]]
            and model.is_visible(model.elements[step["target"]["identifier"]])
        ):
            node = mock_match(nodes, {**step["target"], "identifier": None})
            assert node is not None and node["title"] is None and node["description"]
