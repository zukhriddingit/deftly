"""Offline replay regressions from full-haiku-13."""

import copy
import json
from pathlib import Path

import pytest
from test_service import Daemon

from handiwork_core.compiler.skill_compiler import coordinate_control, toggle_state
from handiwork_core.compiler.skill_executor import repair_hit
from handiwork_core.grounding.hybrid_grounder import Target, center, fractions, nodes, table
from handiwork_core.vlm.mock import MockProvider


def script(monkeypatch, answer, actions, repair):
    monkeypatch.setenv("HANDIWORK_MEMORY", "off")

    async def complete(self, request, model, usage):
        ctx = request.context
        if ctx["purpose"] == "heal":
            response = repair
        elif ctx["steps_completed"] == len(actions):
            response = {"action": None, "done": True}
        else:
            response = actions[ctx["steps_completed"]]
        return json.dumps(answer | {"ax_id": None} | response)

    monkeypatch.setattr(MockProvider, "complete", complete)


def dispatched(daemon):
    return [m["payload"] for m in daemon.messages if m["type"] == "execute_step"]


class Wizard(Daemon):
    hide_for = 0

    def snapshot(self):
        obs = copy.deepcopy(self.obs)
        if self.hide_for:
            self.hide_for -= 1
            obs["ax_tree_json"]["nodes"] = [
                n for n in nodes(obs) if n.get("identifier") != "input-project-name"
            ]
        return obs

    def act(self, p):
        return True


VM_SANDBOX = "http://192.168.64.1:18431"


def wizard_frames():
    data = (Path(__file__).parent / "fixtures/wizard-observations-chrome-vm.jsonl").read_text()
    frames = []
    while data.strip():
        data = data.lstrip()
        env, end = json.JSONDecoder().raw_decode(data)
        # Captured before the daemon reported sites; today it sends the VM sandbox's.
        frames.append(env["payload"] | {"page_origin": env["payload"].get("page_origin") or VM_SANDBOX})
        data = data[end:]
    return frames


@pytest.mark.parametrize("partial_cold", [False, True])
def test_wizard_coordinate_learning_replay_and_repair(client, answer, monkeypatch, partial_cold):
    cold, warm, repair = wizard_frames()
    click = {"action": "click", "label": "Project name field", "x": 0.432, "y": 0.39}
    script(monkeypatch, answer, [click, {"action": "type", "text": "Lagoon"}], click)
    d = Wizard(cold)
    # The second cold observation supplies the input to the model. A partial first tree
    # leaves Description visible and the next full fixture still reports focused=false.
    d.hide_for = 2 if partial_cold else 0
    with client.websocket_connect("/ws") as ws:
        learned = d.run(client, ws)
        assert learned["compiled"]
        step = client.get("/api/skills").json()[0]["steps"][0]
        assert step["ax_selector"]["identifier"] == table(cold)[7]["identifier"] == "input-project-name"
        assert (dispatched(d)[0]["x"], dispatched(d)[0]["y"]) == pytest.approx((442.368, 294.42))

        d.reset()
        d.obs = warm
        d.hide_for = int(partial_cold)
        replay = d.run(client, ws, selector_signals=["ax"])
        assert replay["ok"] and replay["telemetry"]["vlm_calls"] == 0
        assert replay["steps"][0]["resolved_by"] == "ax"
        assert (dispatched(d)[0]["x"], dispatched(d)[0]["y"]) == center(table(warm)[7]["frame"])

        d.reset()
        d.obs = repair
        d.hide_for = 2 if partial_cold else 0
        # The real fixture has no pixels, so the phash-only resolver must enter model repair.
        result = d.run(client, ws, selector_signals=["phash"], persist_heal=False)
        assert result["ok"] and result["telemetry"]["vlm_calls"] == 1
        assert result["steps"][0]["source"] == "healed"
        assert (dispatched(d)[0]["x"], dispatched(d)[0]["y"]) == pytest.approx((442.368, 294.42))
        for name in ("Description", "Address and search bar"):
            wrong = next(n for n in nodes(repair) if n.get("title") == name)
            click["x"], click["y"] = fractions(repair["window_frame"], *center(wrong["frame"]))
            d.reset()
            assert d.run(client, ws, selector_signals=["phash"])["error"] == "HEAL_ACTION_CHANGED"
            assert not dispatched(d)


class Toggle(Daemon):
    misses = 0
    delayed = False
    reads_to_change = 0
    checked = False

    def snapshot(self):
        obs = copy.deepcopy(self.obs)
        if self.reads_to_change:
            self.reads_to_change -= 1
            if self.reads_to_change == 0:
                self.checked = True
        nodes(obs)[1]["value"] = str(int(self.checked))
        return obs

    def act(self, p):
        if (p["x"], p["y"]) != center(nodes(self.obs)[1]["frame"]):
            return False
        if self.misses:
            self.misses -= 1
        elif self.delayed:
            self.reads_to_change = 2
        else:
            self.checked = not self.checked
        return True


def toggle_ui(obs):
    root, button, *_ = nodes(obs)
    control = button | {
        "role": "AXCheckBox",
        "title": "Email notifications",
        "value": "0",
        "frame": {"x": -450, "y": 68, "w": 18, "h": 20},
    }
    label = {
        "idx": 14,
        "parent": 0,
        "role": "AXStaticText",
        "value": "Email notifications",
        "frame": {"x": -428, "y": 68, "w": 120, "h": 20},
    }
    obs["ax_tree_json"]["nodes"] = [root, control, label]
    return control, label


@pytest.mark.parametrize("kind", ["AXStaticText", "AXGroup"])
def test_toggle_label_requires_one_adjacent_named_control(observation, kind):
    control, label = toggle_ui(observation)
    label["role"] = kind
    target = Target(*center(label["frame"]), signal="vlm")
    assert coordinate_control(target, observation) is control
    target.node = label
    assert coordinate_control(target, observation) is control
    control["frame"]["y"] += 50
    assert coordinate_control(target, observation) is None
    control["frame"]["y"] -= 50
    nodes(observation).append(control | {"idx": 42})
    assert coordinate_control(target, observation) is None
    nodes(observation).pop()
    control["title"] = "SMS notifications"
    assert coordinate_control(target, observation) is None


def test_label_repair_respects_expected_role(observation):
    control, label = toggle_ui(observation)
    control["role"] = "AXTextField"
    target = Target(*center(label["frame"]), signal="vlm")
    assert repair_hit(target, observation, {"role": "AXTextField"}, allow_label=True) is control
    assert repair_hit(target, observation, {"role": "AXCheckBox"}, allow_label=True) is None


@pytest.mark.parametrize("role", ["AXSwitch", "AXRadioButton", "AXCheckBox", "AXButton", "AXTab"])
def test_reads_toggle_value_and_selection(role):
    assert toggle_state({"role": role, "value": "0"}) is False
    assert toggle_state({"role": role, "value": "true"}) is True
    assert toggle_state({"role": role, "selected": False}) is False
    assert toggle_state({"role": "AXTextField", "value": "1", "selected": True}) is None


@pytest.mark.parametrize(
    "outcome", ["lagged", "retry", "failed", "healed", "heal_failed", "retry_then_heal", "already_set"]
)
def test_toggle_state_checked_on_replay_and_heal(client, observation, monkeypatch, answer, outcome):
    control, label = toggle_ui(observation)
    x, y = fractions(observation["window_frame"], *center(label["frame"]))
    click = {"action": "click", "label": "Email notifications", "x": x, "y": y}
    script(monkeypatch, answer, [click], click)
    d = Toggle(observation)
    d.delayed = outcome == "lagged"
    with client.websocket_connect("/ws") as ws:
        assert d.run(client, ws)["compiled"] and d.checked
        d.reset()
        d.checked = outcome == "already_set"
        d.misses = {"retry": 1, "failed": 10, "healed": 1, "heal_failed": 10, "retry_then_heal": 2}.get(
            outcome, 0
        )
        d.delayed = outcome == "lagged"
        if outcome in ("healed", "heal_failed"):
            control.update(title="Email notification", identifier="new-email")
            label["value"] = click["label"] = "Email notification"
        healing = outcome in ("healed", "heal_failed", "retry_then_heal")
        result = d.run(client, ws, selector_signals=["ax"], allow_heal=healing)
    ok = outcome not in ("failed", "heal_failed")
    assert result["ok"] == d.checked == ok
    if not ok:
        assert result["error"] == "POSTCONDITION_FAILED"
    assert result["telemetry"]["vlm_calls"] == int(healing)
    clicks = dispatched(d)
    assert len(clicks) == {"lagged": 1, "already_set": 0, "retry_then_heal": 3}.get(outcome, 2)
    assert len({p["plan_id"] for p in clicks}) == len(clicks)
    assert all((p["x"], p["y"]) == center(control["frame"]) for p in clicks)
    errors = [row["error_code"] for row in result["steps"]]
    if clicks:
        assert errors[:-1] == ["POSTCONDITION_FAILED"] * (len(clicks) - 1)
        assert errors[-1] == (None if ok else "POSTCONDITION_FAILED")
    else:
        assert not errors


class Save(Daemon):
    show_replace = False
    stubborn = False

    def snapshot(self):
        obs = copy.deepcopy(self.obs)
        root, button, *_ = nodes(obs)
        tree = [root, button | {"title": "Save"}]
        if self.popup:
            tree = [
                root,
                {"idx": 10, "parent": 0, "role": "AXSheet", "title": "File already exists"},
                button | {"parent": 10, "title": "Replace"},
            ]
        obs["ax_tree_json"]["nodes"] = tree
        return obs

    def act(self, p):
        if self.popup:
            self.popup = self.stubborn
        else:
            self.popup = self.show_replace
        return True


def test_final_dialog_also_present_when_learning_is_preserved(client, observation, answer, monkeypatch):
    click = {"action": "click", "label": "Save", "ax_id": 1}
    script(monkeypatch, answer, [click], click)
    d = Save(observation)
    d.show_replace = True
    with client.websocket_connect("/ws") as ws:
        assert d.run(client, ws)["compiled"] and d.popup
        d.reset()
        result = d.run(client, ws)
    assert result["ok"] and result["telemetry"]["vlm_calls"] == 0
    assert d.popup and len(dispatched(d)) == 1


@pytest.mark.parametrize("use_return", [False, True])
def test_final_replace_uses_space_rechecks_and_never_reissues_save(
    client, observation, answer, monkeypatch, use_return
):
    save = {"action": "click", "label": "Save", "ax_id": 1}
    replace = save | {"label": "Replace", "dismiss": True}
    if use_return:
        replace = {"action": "hotkey", "key": "return", "label": "Confirm dialog", "dismiss": True}
    script(monkeypatch, answer, [save], replace)
    d = Save(observation)
    with client.websocket_connect("/ws") as ws:
        assert d.run(client, ws)["compiled"]
        for approval, heal, stuck, error, calls in [
            ("autopilot", False, False, "POSTCONDITION_FAILED", 0),
            ("autopilot", True, False, "DESTRUCTIVE_NOT_CONFIRMED", 1),
            ("space", True, False, None, 1),
            ("space", True, False, None, 0),
            ("space", True, True, "POSTCONDITION_FAILED", 0 if use_return else 1),
        ]:
            d.reset()
            d.show_replace, d.stubborn, d.confirmation = True, stuck, approval
            result = d.run(client, ws, allow_heal=heal)
            assert result["error"] == error and result["telemetry"]["vlm_calls"] == calls
            actions = dispatched(d)
            assert [p["step_id"] for p in actions].count("s1") == 1
            assert all(p["risk_level"] == "destructive" and p["confirmed"] for p in actions[1:])
            assert d.popup == bool(error)
