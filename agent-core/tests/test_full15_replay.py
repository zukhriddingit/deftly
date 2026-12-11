"""Repair answers from fixes-haiku-15 on the spec-rendered sandbox page in the VM window."""

import copy
from pathlib import Path

import pytest
from test_full13_replay import dispatched, script, wizard_frames
from test_service import Daemon

from handiwork_core.compiler.skill_executor import SkillExecutor, repair_identity
from handiwork_core.grounding.hybrid_grounder import Target, center, nodes, table
from handiwork_core.grounding.prompting import control_sections


class SandboxPage(Daemon):
    def __init__(self, chrome, spec, model, screen, render):
        super().__init__(chrome)
        self.spec, self.model, self.screen, self.render = spec, model, screen, render
        self.delivered = []
        self.hidden_cold_id = None
        self.omit_next_model_name = None
        self.omitted_name = None

    def respond(self, ws, env):
        # Only the observation attached to the repair call lacks this button.
        self.omitted_name = None
        if env["type"] == "observe_request" and "crop" in env["payload"]["include"]:
            self.omitted_name, self.omit_next_model_name = self.omit_next_model_name, None
        return super().respond(ws, env)

    def snapshot(self):
        obs = copy.deepcopy(self.obs)
        web = next(n for n in nodes(obs) if n["role"] == "AXWebArea")
        obs["window_title"] = self.spec["page_title"]
        web["title"] = obs["window_title"]
        # Replace the captured wizard subtree with the sim daemon's subtree, keeping
        # Chrome's six preceding controls so the recorded AX mark numbers are meaningful.
        tree = nodes(obs)
        start = tree.index(web) + 1
        end = next(i for i in range(start, len(tree)) if tree[i]["depth"] <= web["depth"])
        sim = self.render(self.model, self.screen, "sandbox")["nodes"]
        root = next(n for n in sim if n["role"] == "AXWebArea")
        children = []
        for n in sim[sim.index(root) + 1 :]:
            if n["depth"] <= root["depth"]:
                break
            if self.omitted_name and n.get("description") == self.omitted_name:
                continue
            if not self.delivered and self.hidden_cold_id:
                if n.get("identifier") == self.hidden_cold_id:
                    continue
                if self.hidden_cold_id == "input-doc-title" and n.get("value") == "Document title":
                    continue  # The sparse snapshot also lacks the field's separate label.
            children.append(
                n
                | {
                    "idx": 1000 + n["idx"],
                    "parent": web["idx"] if n["parent"] == root["idx"] else 1000 + n["parent"],
                    "depth": web["depth"] + n["depth"] - root["depth"],
                }
            )
        tree[start:end] = children
        return obs

    def act(self, payload):
        x, y = self.screen.to_viewport(payload["x"], payload["y"])
        self.delivered.append(self.model.click_at(x / self.zoom, y / self.zoom))
        return True  # A delivered click can miss every control, as in the cold traces.


def point(label, x, y):
    return {"action": "click", "label": label, "ax_id": None, "x": x, "y": y}


def mark(label, number):
    return {"action": "click", "label": label, "ax_id": number}


@pytest.mark.parametrize(
    "task,drift,learning,repair,control",
    [
        (
            "exporter",
            "renamed",
            [point("Export", 0.25, 0.23)],
            point("Export data", 0.225, 0.24),
            "btn-export",
        ),
        (
            "exporter",
            "renamed_id",
            [point("Export", 0.225, 0.239)],
            point("Export data", 0.225, 0.239),
            "btn-export",
        ),
        ("toolbar_editor", "renamed_id", [mark("Bold", 7)], mark("Bold text", 7), "btn-bold"),
        (
            "toolbar_editor",
            "renamed",
            [point("Document title", 0.3, 0.2), mark("Document title", 12)],
            mark("Title", 12),
            "input-doc-title",
        ),
        (
            "modal_form",
            "renamed",
            [point("New contact", 0.13, 0.2), mark("New contact", 7)],
            point("Add new contact", 0.09, 0.24),
            "btn-new-contact",
        ),
    ],
)
def test_paired_vm_repair(client, answer, monkeypatch, task, drift, learning, repair, control):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "eval-bench"))
    from drift_sandboxes.model import SandboxModel, load_spec, resolve_view
    from sim.render import SimScreen, ax_tree

    chrome = wizard_frames()[0]
    title_retry = control == "input-doc-title"
    screen = SimScreen(
        window_frame=chrome["window_frame"],
        toolbar_h=87,
        name_field="title" if title_retry else "description",
    )
    zoom = 0.738  # VM viewport 1024 x 591, CSS stage 1200 x 800, zoom floored to .001.
    to_global = screen.to_global
    monkeypatch.setattr(screen, "to_global", lambda frame: to_global({k: v * zoom for k, v in frame.items()}))
    spec = load_spec(task)
    d = SandboxPage(chrome, spec, SandboxModel(resolve_view(spec, "none")), screen, ax_tree)
    d.zoom = zoom
    if learning[0].get("ax_id") is None:
        # The logs omit the initial AX snapshot. Exercise incomplete learning evidence,
        # then let the confirmed next observation or same-label AX retry supply the identity.
        d.hidden_cold_id = control
    script(monkeypatch, answer, learning, repair)
    with client.websocket_connect("/ws") as ws:
        result = d.run(client, ws, task_id=spec["task_id"], prompt=spec["prompt"])
        assert result["compiled"], result
        assert d.delivered[-1] == control
        d.reset()
        d.delivered.clear()
        d.hidden_cold_id = None
        d.model = SandboxModel(resolve_view(spec, drift))
        if task == "exporter":
            obs = d.snapshot()
            n = table(obs)[9]
            assert n["role"] == "AXButton" and n["description"] == "Export data"
            assert center(n["frame"]) == pytest.approx((230.74, 192.77), abs=1)
            assert '[9] button "Export data"' in next(control_sections(obs))
            if drift == "renamed_id":
                d.omit_next_model_name = "Export data"
        # Force the same repair even when the unmodified DOM ID would resolve by AX.
        signals = ["ax"] if len(learning) > 1 else ["phash"]
        if title_retry:
            # Supply the archived visual resolution once. The screenshot used by the
            # VM matcher was not saved. Dispatch and postcondition checks run normally.
            live_target = SkillExecutor.live_target

            async def recorded_visual(executor, step, allowed):
                if step["step_id"] == "s1" and not d.delivered:
                    assert step["postcondition_ax_contains"] == "Document title"
                    return Target(307.2, 165.91981132075472, signal="phash")
                return await live_target(executor, step, allowed)

            monkeypatch.setattr(SkillExecutor, "live_target", recorded_visual)
        warm = d.run(client, ws, task_id=spec["task_id"], prompt=spec["prompt"], selector_signals=signals)
        assert warm["ok"], (warm["error"], warm["steps"])
        first = int(title_retry)
        if title_retry:
            failed = warm["steps"][0]
            assert (failed["resolved_by"], failed["error_code"]) == ("phash", "POSTCONDITION_FAILED")
            assert d.delivered[0] is None
        repaired = warm["steps"][first]
        # The New contact miss left no control at its point, so the compiler drops it and the
        # same-label retry is s1: the renamed page keeps its DOM id and AX finds it, no repair.
        expected = "compiled" if control == "btn-new-contact" else "healed"
        assert repaired["step_id"] == "s1" and repaired["ok"] and repaired["source"] == expected
        assert d.delivered[first:] and all(k == control for k in d.delivered[first:])
        assert len(d.delivered) == len(dispatched(d))
        if task == "exporter":
            assert d.model.state["panel_open"]
            assert d.omit_next_model_name is None
        elif control == "btn-bold":
            assert d.model.state["bold"]
        elif control == "input-doc-title":
            assert d.model.focus == control
        else:
            assert d.model.state["form_open"]


def test_model_label_can_identify_a_renamed_field_until_original_is_visible():
    original = {"role": "AXTextField", "title": "Project name", "page": True}
    page = {"idx": 1, "role": "AXWebArea"}
    hit = {
        "idx": 2,
        "parent": 1,
        "role": "AXTextField",
        "description": "Description",
        "frame": {"x": 10, "y": 50, "w": 100, "h": 30},
    }
    obs = {"ax_tree_json": {"nodes": [page, hit]}}
    assert repair_identity(original, hit, obs, "Description field")
    assert not repair_identity(original, hit, obs, "Project date")
    nodes(obs).append(hit | {"idx": 3, "description": "Project name (required)"})
    assert not repair_identity(original, hit, obs, "Description field")
