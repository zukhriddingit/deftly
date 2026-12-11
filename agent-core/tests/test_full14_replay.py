"""Settings lineages reconstructed from the fixes-haiku-14 events and DOM layout."""

import asyncio
import copy
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from test_full13_replay import dispatched, script, wizard_frames
from test_service import Daemon

from handiwork_core.compiler.skill_compiler import Trace, inside, learned_pointer, selector_for
from handiwork_core.compiler.skill_executor import compatible_target
from handiwork_core.grounding.hybrid_grounder import Target, center, nodes, table
from handiwork_core.runner import Run

COLD = {"action": "click", "label": "Email notifications checkbox", "x": 0.2344, "y": 0.3}
RENAMED = {"action": "click", "label": "Email notification", "x": 0.2344, "y": 0.2994}
ROW = {"x": 225, "y": 218, "w": 222, "h": 30}


def settings():
    obs = wizard_frames()[0]
    tree = nodes(obs)
    controls = [
        ("AXButton", "Profile"),
        ("AXButton", "Notifications"),
        ("AXButton", "Privacy"),
        ("AXCheckBox", "Email notifications"),
        ("AXCheckBox", "SMS notifications"),
        ("AXCheckBox", "Weekly digest"),
        ("AXTextField", "Display name"),
        ("AXTextField", "Location"),
        ("AXButton", "Cancel"),
        ("AXButton", "Save changes"),
    ]
    page = []
    for i, (role, name) in enumerate(controls):
        # The Chrome capture includes the real toolbar, address bar, web area, and parent chain.
        frame = ROW.copy() if i == 3 else {"x": 260, "y": 285 + i * 30, "w": 180, "h": 20}
        page.append(
            {
                "role": role,
                "title": name,
                "identifier": "chk-email" if i == 3 else name.lower(),
                "idx": 100 + i,
                "parent": 25,
                "frame": frame,
            }
        )
    start = next(i for i, n in enumerate(tree) if n["idx"] == 30)
    tree[start : start + 4] = page
    return obs


class Settings(Daemon):
    hide_checkbox = False
    checked = False
    blank_reads = 0
    blank_on_heal = False
    omit_initial_target = False

    def snapshot(self):
        obs = copy.deepcopy(self.obs)
        checkbox = next(n for n in nodes(obs) if n.get("identifier") == "chk-email")
        checkbox["value"] = str(int(self.checked))
        if self.blank_on_heal and self.messages[-1]["payload"]["include"] != ["ax_tree"]:
            self.blank_on_heal = False
            self.blank_reads = 3
        if self.blank_reads:
            self.blank_reads -= 1
            # Leave page scaffolding and the entire browser toolbar, including mark 1 Reload.
            obs["ax_tree_json"]["nodes"] = [n for n in nodes(obs) if n["idx"] < 100]
        elif self.omit_initial_target or (self.hide_checkbox and not self.checked):
            nodes(obs).remove(checkbox)
            self.omit_initial_target = False
        elif self.hide_checkbox:
            # On the subsequent read the AX name is visible beside the indicator.
            checkbox["frame"] = ROW | {"x": 253, "w": 193}
        return obs

    def act(self, p):
        if p["action"] == "click" and inside(ROW, p["x"], p["y"]):
            self.checked = not self.checked
        return True


def test_selectorless_page_click_rejects_chrome_and_other_roles(client, answer, monkeypatch):
    d = Settings(settings())
    d.hide_checkbox = True
    repair = {"action": "click", "ax_id": 1, "label": "Reload"}
    # L0009's first click and the three following actions, with the box missing in AX.
    actions = [
        COLD,
        {"action": "click", "label": "Display name", "ax_id": 13},
        {"action": "type", "text": "Ada Lovelace", "ax_id": 13},
        {"action": "click", "label": "Save changes", "ax_id": 16},
    ]
    script(monkeypatch, answer, actions, repair)
    with client.websocket_connect("/ws") as ws:
        assert d.run(client, ws)["compiled"] and d.checked
        skill = client.get("/api/skills").json()[0]
        assert skill["steps"][0]["ax_selector"] is None
        assert skill["steps"][0]["relative_window_xy"] == pytest.approx([0.2344, 0.3])
        d.hide_checkbox = False
        chrome_box = table(d.obs)[10] | {
            "idx": 150,
            "parent": 6,
            "frame": {"x": 20, "y": 80, "w": 20, "h": 20},
        }
        nodes(d.obs).append(chrome_box)
        for node in nodes(d.obs):
            if node.get("title") in {"Back", "Forward"}:
                node["enabled"] = True
        for name in [
            "Reload",
            "Back",
            "Forward",
            "Address and search bar",
            "Email notifications",
            "SMS notifications",
            "Profile",
        ]:
            mark = next(
                i
                for i, n in table(d.obs).items()
                if n.get("title") == name and (name != "Email notifications" or n["idx"] == 150)
            )
            repair.update(ax_id=mark, label=name)
            d.reset()
            result = d.run(client, ws, selector_signals=["ax"])
            assert result["error"] == "HEAL_ACTION_CHANGED", name
            assert not dispatched(d)
            assert not any(m["type"] == "flight_path_preview" for m in d.messages)
        assert client.get("/api/skills").json()[0] == skill
        d.checked = False
        d.reset()
        repair.update(
            ax_id=next(i for i, n in table(d.obs).items() if n["idx"] == 103), label="Email notifications"
        )
        recovered = d.run(client, ws, selector_signals=["ax"])
        assert recovered["ok"] and d.checked
        assert recovered["steps"][0]["source"] == "healed"
        assert len(dispatched(d)) == 4


def test_renamed_checkbox_indicator_uses_scoped_named_control(client, answer, monkeypatch):
    d = Settings(settings())
    # The renamed cell's own setup (L0010) clicked mark 10, not the L0009 coordinate.
    script(monkeypatch, answer, [COLD | {"ax_id": 10, "x": None, "y": None}], RENAMED)
    with client.websocket_connect("/ws") as ws:
        assert d.run(client, ws)["compiled"]
        d.reset()
        d.checked = False
        checkbox = table(d.obs)[10]
        checkbox.update(title="Email notification", frame=ROW | {"x": 253, "w": 193})
        # The recorded repair point hits the leading indicator, outside the AX name's box.
        result = d.run(client, ws, selector_signals=["phash"], persist_heal=False)
        assert result["ok"] and d.checked and result["telemetry"]["heals"] == 1
        assert [(p["x"], p["y"]) for p in dispatched(d)] == [center(checkbox["frame"])]
        d.reset()
        d.checked = False
        nodes(d.obs).append(checkbox | {"idx": 151, "identifier": "second-email"})
        result = d.run(client, ws, selector_signals=["phash"])
        assert result["error"] == "HEAL_ACTION_CHANGED" and not dispatched(d)


@pytest.mark.parametrize("phase", ["startup", "heal"])
def test_blank_web_area_waits_for_page_controls(client, answer, monkeypatch, phase):
    d = Settings(settings())
    script(monkeypatch, answer, [COLD], {"action": "click", "ax_id": 1, "label": "Reload"})
    with client.websocket_connect("/ws") as ws:
        assert d.run(client, ws)["compiled"]
        d.reset()
        d.checked = False
        if phase == "startup":
            d.blank_reads = 4
        else:
            d.omit_initial_target = d.blank_on_heal = True
        result = d.run(client, ws, selector_signals=["ax"])
        assert result["ok"] and d.checked
        assert result["telemetry"]["vlm_calls"] == result["telemetry"]["heals"] == 0
        assert [(p["x"], p["y"]) for p in dispatched(d)] == [center(ROW)]


def test_same_role_on_opposite_side_of_deep_page():
    obs = settings()
    button = table(obs)[7]  # A button in the page.
    reload = table(obs)[1]
    for idx in range(200, 207):
        nodes(obs).append({"idx": idx, "role": "AXGroup", "parent": button["parent"]})
        button["parent"] = idx
    for learned, wrong in [(button, reload), (reload, button)]:
        selector = selector_for(learned, obs)
        assert "AXWebArea" not in selector["ancestor_roles"]
        entry = Trace({"action": "click"}, obs, Target(*center(learned["frame"]), learned, "vlm"))
        guard = learned_pointer(entry, selector)
        assert compatible_target(guard, learned, obs)
        assert not compatible_target(guard, wrong, obs)


async def test_persistently_blank_page_has_a_bounded_read_budget(monkeypatch):
    obs = settings()
    obs["ax_tree_json"]["nodes"] = [n for n in nodes(obs) if n["idx"] < 100]
    nodes(obs).append({"idx": 200, "parent": 25, "role": "AXButton", "frame": ROW, "hidden": True})
    sleep = AsyncMock()
    monkeypatch.setattr("asyncio.sleep", sleep)
    run = SimpleNamespace(obs=obs, tree_checked=False, refresh=AsyncMock())
    assert await Run.settle_tree(run, ["ax_tree"], wait_for_page=True)
    assert run.refresh.await_count == sleep.await_count == 8
    assert all(call.args == (0.25,) for call in sleep.await_args_list)


async def test_a_browser_window_without_its_page_waits_for_it(monkeypatch):
    """Right after the benchmark relaunches Chrome, the window can hold its toolbar and tabs and no
    web area at all; the first replayed step then failed and every repair saw no page controls."""
    page = settings()
    chrome_only = settings()
    chrome_only["ax_tree_json"]["nodes"] = [
        n for n in nodes(page) if n["role"] != "AXWebArea" and n["idx"] < 20
    ]
    chrome_only["bundle_id"] = page["bundle_id"] = "com.google.Chrome"
    sleep = AsyncMock()
    monkeypatch.setattr("asyncio.sleep", sleep)
    reads = iter([chrome_only, chrome_only, page])
    run = SimpleNamespace(obs=chrome_only, tree_checked=False)

    async def refresh(include):
        run.obs = next(reads)

    run.refresh = refresh
    assert await Run.settle_tree(run, ["ax_tree"], wait_for_page=True)
    assert any(n["role"] == "AXWebArea" for n in nodes(run.obs)) and sleep.await_count == 3

    finder = dict(chrome_only, bundle_id="com.apple.finder")
    native = SimpleNamespace(obs=finder, tree_checked=False, refresh=AsyncMock())
    await Run.settle_tree(native, ["ax_tree"], wait_for_page=True)
    assert native.refresh.await_count <= 2  # a native window has no page to wait for


@pytest.mark.parametrize("arm", ["arm_b_hybrid_ax_vlm", "arm_c_compiled_self_heal"])
async def test_the_first_model_call_in_a_browser_waits_for_the_page(monkeypatch, arm):
    """fixes-haiku-20: 24 of 27 first model calls in Chrome saw no page, so the learning run's
    first click went by coordinates and its compiled step had no selector."""
    from handiwork_core.runner import Run as RealRun

    waits = []

    async def settle(self, include, *, wait_for_page=False):
        waits.append(wait_for_page)
        return False

    async def loop(self):
        return None

    monkeypatch.setattr(RealRun, "settle_tree", settle)
    monkeypatch.setattr(RealRun, "model_loop", loop)
    page = settings()
    page["bundle_id"] = "com.google.Chrome"
    page["window_b64"] = page["crop_b64"] = "aGk="

    class Session:
        lost = asyncio.Event()
        stuck = None

        async def halo(self, state):
            return None

        async def observe(self, include):
            return page

    store = SimpleNamespace(lookup=lambda *a, **k: None, recall=lambda *a: [])
    options = {"arm": arm, "task_id": "t", "prompt": "p", "autopilot": True, "max_steps": 5}
    run = RealRun(options, Session(), store, SimpleNamespace(mode="anthropic"))
    await run.perform()
    assert waits == [True]
