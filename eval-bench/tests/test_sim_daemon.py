"""The simulated daemon's protocol behavior and state machine. Every message it sends must validate."""

from __future__ import annotations

import asyncio
import base64
import io
import json
from pathlib import Path

import pytest
from PIL import Image

from drift_sandboxes.model import center, load_spec, resolve_view
from harness.mock_script import build_mock_script
from harness.schemas import ipc_problems
from sim.daemon import HttpReporter, MemoryReporter, SimDaemon, envelope
from sim.render import SimScreen

FIXTURES = Path(__file__).resolve().parents[2] / "shared" / "schemas" / "fixtures" / "ipc_examples.json"


def _el(view: dict, key: str) -> dict:
    return next(e for e in view["elements"] if e["key"] == key)


def _global_center(d: SimDaemon, frame: dict) -> tuple[float, float]:
    x, y = center(frame)
    ox, oy = d.screen.web_origin
    return ox + x, oy + y


async def _daemon(name: str = "exporter", drift: str = "none", **kw) -> tuple[SimDaemon, dict]:
    d = SimDaemon(reporter=MemoryReporter(), **kw)
    view = resolve_view(load_spec(name), drift)
    await d.load(view, "run-test")
    return d, view


async def _approve(d: SimDaemon, plan_id: str = "p1", auto: bool = True, risk: str = "safe") -> dict:
    prev = envelope(
        "flight_path_preview",
        {
            "plan_id": plan_id,
            "source": "hybrid_vlm",
            "auto_confirm": auto,
            "steps": [{"step_id": "s1", "index": 1, "action": "click", "label": "x", "risk_level": risk}],
        },
    )
    (reply,) = await d.handle(prev)
    return reply


async def _step(d: SimDaemon, action: str, plan_id: str = "p1", previewed: bool = True, **payload) -> dict:
    body = {"plan_id": plan_id, "step_id": payload.pop("step_id", "s1"), "action": action, **payload}
    plan = d.plans.get(plan_id)
    if previewed and plan is not None:
        # Shortcut for tests about what a step does: treat it as the plan's next previewed step.
        # The ordering tests pass previewed=False and preview real plans instead.
        planned = {k: v for k, v in body.items() if k not in ("plan_id", "risk_level", "confirmed")}
        plan.remaining = [s for s in plan.remaining if s["step_id"] != body["step_id"]]
        plan.remaining.insert(0, planned)
    msg = envelope("execute_step", body)
    replies = await d.handle(msg)
    assert len(replies) == 1, "exactly one execution_result per execute_step"
    assert replies[0]["type"] == "execution_result" and replies[0]["reply_to"] == msg["id"]
    return replies[0]["payload"]


async def test_hello_is_valid():
    d = SimDaemon()
    hello = d.hello()
    assert ipc_problems(hello) == []
    assert hello["payload"]["ax_trusted"] is True
    assert hello["payload"]["autopilot_allowed"] is True


async def test_fake_core_requests_recording_consent():
    from fake_core import FakeCore

    daemon = SimDaemon()

    class Link:
        async def request(self, message, timeout):
            (reply,) = await daemon.handle(message)
            assert not ipc_problems(reply)
            return reply

    core = FakeCore({}, None)
    core.daemon = Link()
    assert await core.http("POST", "/api/record/start", b'{"name":"Demo"}') == (
        200, {"recording": True, "name": "Demo"}
    )


async def test_observation_replies_to_request_and_honors_include():
    d, _ = await _daemon()
    req = envelope("observe_request", {"include": ["ax_tree"], "max_depth": 12, "max_nodes": 400})
    (obs,) = await d.handle(req)
    assert obs["type"] == "observation" and obs["reply_to"] == req["id"]
    p = obs["payload"]
    assert p["ax_tree_json"] is not None and p["window_b64"] is None and p["crop_b64"] is None
    full = (await d.handle(envelope("observe_request", {})))[0]["payload"]
    assert full["window_b64"] and full["window_image_size"] and full["crop_b64"] and full["crop_frame"]
    img = Image.open(io.BytesIO(base64.b64decode(full["window_b64"])))
    assert (img.width, img.height) == (full["window_image_size"]["w"], full["window_image_size"]["h"])
    assert img.width <= 1280
    crop = Image.open(io.BytesIO(base64.b64decode(full["crop_b64"])))
    assert crop.size == (512, 512)
    assert d.violations == []


async def test_tree_truncation_and_menu_bar_root():
    d, _ = await _daemon()
    p = (await d.handle(envelope("observe_request", {"include": ["ax_tree"], "max_nodes": 5})))[0]["payload"]
    tree = p["ax_tree_json"]
    assert tree["truncated"] is True and len(tree["nodes"]) == 5
    full = (await d.handle(envelope("observe_request", {"include": ["ax_tree"]})))[0]["payload"][
        "ax_tree_json"
    ]
    roots = [n for n in full["nodes"] if n["parent"] == -1]
    assert [r["role"] for r in roots] == ["AXWindow", "AXMenuBar"]
    assert [n["idx"] for n in full["nodes"]] == list(range(len(full["nodes"])))


async def test_retina_and_negative_origin_mapping():
    """Points stay global top-left (negative x allowed); the image is downscaled to <= 1280 px wide."""
    screen = SimScreen(window_frame={"x": -1400, "y": 40, "w": 1200, "h": 880}, screen_scale=2)
    d, view = await _daemon(screen=screen)
    p = (await d.handle(envelope("observe_request", {})))[0]["payload"]
    assert p["window_frame"]["x"] == -1400 and p["screen_scale"] == 2
    assert p["window_image_size"]["w"] == 1280
    node = next(n for n in p["ax_tree_json"]["nodes"] if n["identifier"] == "btn-export")
    el = _el(view, "btn-export")
    assert node["frame"]["x"] == -1400 + el["frame"]["x"] and node["frame"]["y"] == 40 + 80 + el["frame"]["y"]
    assert p["crop_frame"]["w"] == 256  # 512 px at scale 2
    await _approve(d)
    x, y = center(node["frame"])
    res = await _step(d, "click", x=x, y=y)
    assert res["ok"] and d.model.state["panel_open"] is True


async def test_autopilot_preview_is_auto_confirmed():
    d, _ = await _daemon()
    reply = await _approve(d)
    assert reply["type"] == "user_confirm_plan"
    assert reply["payload"] == {"plan_id": "p1", "approved": True, "reason": "autopilot"}
    assert ipc_problems(reply) == []


async def test_destructive_plan_waits_for_space_policy():
    d, _ = await _daemon()
    assert (await _approve(d, risk="destructive"))["payload"]["reason"] == "space"
    d2, _ = await _daemon(confirm_policy="esc")
    assert (await _approve(d2, risk="destructive"))["payload"] == {
        "plan_id": "p1",
        "approved": False,
        "reason": "esc",
    }
    d3, _ = await _daemon(confirm_policy="esc")
    assert (await _approve(d3, auto=False))["payload"]["approved"] is False


async def test_destructive_step_without_confirmation_is_refused_and_not_applied():
    d, view = await _daemon()
    await _approve(d)
    x, y = _global_center(d, _el(view, "btn-export")["frame"])
    res = await _step(d, "click", x=x, y=y, risk_level="destructive", confirmed=False)
    assert res == {**res, "ok": False, "error_code": "DESTRUCTIVE_NOT_CONFIRMED"}
    assert d.model.state["panel_open"] is False
    res = await _step(d, "click", step_id="s2", x=x, y=y, risk_level="destructive", confirmed=True)
    assert res["ok"] and d.model.state["panel_open"] is True


async def test_steps_need_an_approved_plan():
    d, view = await _daemon(confirm_policy="esc")
    x, y = _global_center(d, _el(view, "btn-export")["frame"])
    res = await _step(d, "click", plan_id="never-previewed", x=x, y=y)
    assert res["error_code"] == "BAD_REQUEST" and d.model.state["panel_open"] is False
    await _approve(d, plan_id="rejected", auto=False)
    res = await _step(d, "click", plan_id="rejected", x=x, y=y)
    assert res["error_code"] == "USER_ABORT"
    assert len(d.violations) == 2
    lenient, _ = await _daemon(require_approved_plan=False)
    assert (await _step(lenient, "click", plan_id="whatever", x=x, y=y))["ok"]


async def test_full_task_through_clicks_and_typing_posts_beacon():
    d, view = await _daemon()
    await _approve(d)
    for key in ("btn-export", "radio-csv", "input-filename"):
        x, y = _global_center(d, _el(view, key)["frame"])
        assert (await _step(d, "click", x=x, y=y))["ok"]
    assert d.model.focus == "input-filename"
    assert (await _step(d, "type", text="q3_report"))["ok"]
    x, y = _global_center(d, _el(view, "btn-save")["frame"])
    await _step(d, "click", x=x, y=y)
    beacons = d.reporter.beacons
    assert len(beacons) == 1 and beacons[0]["run"] == "run-test"
    assert beacons[0]["state"] == {
        "panel_open": True,
        "format": "csv",
        "filename": "q3_report",
        "exported": True,
    }
    layouts = d.reporter.layouts
    assert layouts[0]["viewport_origin"] == {"x": 100, "y": 180} and "btn-export" in layouts[0]["elements"]
    assert "btn-save" in {k for lay in layouts for k in lay["elements"]}
    assert all(ipc_problems(m) == [] for m in d.sent) and d.violations == []


async def test_typing_without_focus_and_hotkeys():
    d, view = await _daemon()
    await _approve(d)
    assert (await _step(d, "type", text="lost"))["ok"]  # nothing focused: ok, but no effect
    assert d.model.state["filename"] == ""
    for key in ("btn-export", "input-filename"):
        await _step(d, "click", **dict(zip("xy", _global_center(d, _el(view, key)["frame"]), strict=True)))
    await _step(d, "type", text="abc")
    await _step(d, "hotkey", key="delete")
    assert d.model.state["filename"] == "ab"
    await _step(d, "hotkey", key="a", modifiers=["cmd"])
    await _step(d, "type", text="new")
    assert d.model.state["filename"] == "new"
    assert (await _step(d, "hotkey", key=None))["error_code"] == "BAD_REQUEST"


async def test_click_on_popup_backdrop_does_nothing():
    d, view = await _daemon(drift="popup")  # exporter popup shows on load
    await _approve(d)
    x, y = _global_center(d, _el(view, "btn-export")["frame"])
    res = await _step(d, "click", x=x, y=y)
    assert res["ok"] and d.executed[-1]["hit"] is None and d.model.state["panel_open"] is False
    btn = view["popup"]["buttons"][0]
    await _step(d, "click", **dict(zip("xy", _global_center(d, btn["frame"]), strict=True)))
    assert not d.model.popup_shown()
    await _step(d, "click", x=x, y=y)
    assert d.model.state["panel_open"] is True


async def test_double_click_toggles_twice_and_right_click_is_inert():
    d, view = await _daemon("settings")
    await _approve(d)
    x, y = _global_center(d, _el(view, "chk-sms")["frame"])
    await _step(d, "double_click", x=x, y=y)
    assert d.model.state["sms_notifications"] is False
    await _step(d, "right_click", x=x, y=y)
    assert d.model.state["sms_notifications"] is False
    assert (await _step(d, "click", x=None, y=None))["error_code"] == "BAD_REQUEST"


async def test_invalid_inbound_messages_get_errors():
    d, _ = await _daemon()
    (err,) = await d.handle(
        {"id": "x1", "ts": 1, "type": "observe_request", "payload": {"include": ["everything"]}}
    )
    assert err["type"] == "error" and err["reply_to"] == "x1" and ipc_problems(err) == []
    bad_step = {
        "id": "x2",
        "ts": 1,
        "type": "execute_step",
        "payload": {"plan_id": "p", "step_id": "s", "action": "drag"},
    }
    (res,) = await d.handle(bad_step)
    assert res["type"] == "execution_result" and res["payload"]["error_code"] == "BAD_REQUEST"
    (wrong,) = await d.handle(
        envelope(
            "hello", {"daemon_version": "x", "ax_trusted": True, "screen_capture_ok": True, "screens": []}
        )
    )
    assert wrong["type"] == "error"
    assert await d.handle(envelope("cursor_halo_state", {"state": "healing"})) == []


async def test_core_examples_from_shared_fixtures_are_handled():
    """Every python_to_swift example in shared/schemas/fixtures is accepted, and every reply validates."""
    d, _ = await _daemon()
    examples = [
        e["envelope"] for e in json.loads(FIXTURES.read_text()) if e["direction"] == "python_to_swift"
    ]
    for env in examples:
        for reply in await d.handle(env):
            assert ipc_problems(reply) == [], reply["type"]
    assert all("invalid" not in v for v in d.violations)


@pytest.mark.parametrize("drift", ["none", "combined"])
async def test_over_the_wire_with_fake_core(sandbox_server, tmp_path, drift, loopback_allowed, monkeypatch):
    """The sim connects over a real localhost WebSocket, says hello, and a run completes through it;
    the beacon reaches the real sandbox server's /state."""
    if not loopback_allowed:
        pytest.skip("A real TCP WebSocket reconnect requires a loopback listener")
    from fake_core import FakeCore

    script = build_mock_script()
    monkeypatch.setenv("HANDIWORK_API_TOKEN", "sim-fixture")
    core = FakeCore(script, tmp_path / "skills.json")
    port = await core.start()
    d = SimDaemon(f"ws://127.0.0.1:{port}/ws", HttpReporter(sandbox_server.base_url), token=core.token)
    await d.start()
    try:
        await d.wait_connected(5)
        for _ in range(50):
            if core.hello:
                break
            await asyncio.sleep(0.02)
        assert core.hello["type"] == "hello" and ipc_problems(core.hello) == []
        view = resolve_view(load_spec("exporter"), drift)
        await d.load(view, f"wire-{drift}")
        res = await core.run(
            {
                "arm": "arm_b_hybrid_ax_vlm",
                "task_id": "sandbox_exporter_export_csv",
                "prompt": "p",
                "max_steps": 12,
            }
        )
        assert res["ok"], res
        import httpx

        st = httpx.get(f"{sandbox_server.base_url}/state", params={"run": f"wire-{drift}"}).json()
        assert st["state"]["format"] == "csv" and st["state"]["filename"] == "q3_report"
        assert d.violations == [] and all(ipc_problems(m) == [] for m in d.sent)
        # disconnect: the sim reconnects and says hello again
        before = d.connections
        await d.disconnect()
        await d.wait_connected(5, min_connections=before + 1)
    finally:
        await d.stop()
        await core.close()


async def test_names_can_be_put_in_description_like_chrome():
    d, view = await _daemon(screen=SimScreen(name_field="description"))
    tree = (await d.handle(envelope("observe_request", {"include": ["ax_tree"]})))[0]["payload"][
        "ax_tree_json"
    ]
    node = next(n for n in tree["nodes"] if n["identifier"] == "btn-export")
    assert node["title"] is None and node["description"] == "Export"
    browser_button = next(n for n in tree["nodes"] if n["role"] == "AXButton" and n["identifier"] is None)
    assert browser_button["title"] == "Back"  # browser chrome keeps its titles
    from drift_sandboxes.model import mock_match

    assert mock_match(tree["nodes"], {"title": "Export", "role": "AXButton"}) is node


async def test_clear_overlay_ends_the_plan():
    d, view = await _daemon()
    await _approve(d)
    x, y = _global_center(d, _el(view, "btn-export")["frame"])
    assert await d.handle(envelope("clear_overlay", {"what": "flight_path"})) == []
    res = await _step(d, "click", x=x, y=y)
    assert res == {**res, "ok": False, "error_code": "USER_ABORT"}  # refused, like the daemon
    assert d.model.state["panel_open"] is False
    assert any("after the plan ended" in v for v in d.violations)
