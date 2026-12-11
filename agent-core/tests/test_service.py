import copy
import itertools
import json
import time
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest

from handiwork_core.contracts import SCHEMAS, RunResult, validator
from handiwork_core.grounding.hybrid_grounder import element_at
from handiwork_core.runner import COMPILED, HYBRID, PURE

EXAMPLE = json.loads((SCHEMAS / "fixtures/run_examples.json").read_text())["run_request"] | {"run_id": None}


def send(ws, kind, payload, reply=None):
    env = dict(id=str(uuid4()), ts=1, type=kind, payload=payload, reply_to=reply)
    validator("ipc.schema.json").validate(env)
    ws.send_json(env)


def receive(ws):
    env = ws.receive_json()
    validator("ipc.schema.json").validate(env)
    return env


def recording_started(ws, observation):
    probe = receive(ws)
    assert probe["type"] == "observe_request" and probe["payload"]["include"] == ["ax_tree"]
    send(ws, "observation", observation, probe["id"])
    assert receive(ws)["payload"] == {"command": "start"}


class Daemon:
    """Only advances the UI when an action hits the expected live element."""

    def __init__(self, obs):
        self.obs = obs
        self.reset()

    def reset(self):
        self.stage = 0
        self.popup = self.drift = self.destructive = self.miss_once = False
        self.focused = False
        self.confirmation = "autopilot"
        self.messages = []
        self.approvals = {}
        self.typed = ""

    def snapshot(self):
        obs = copy.deepcopy(self.obs)
        tree = obs["ax_tree_json"]["nodes"]
        if self.drift:
            tree[1].update(identifier="new-export", title="Export table")
        if self.destructive:
            tree[1]["title"] = "Delete export"
        if self.popup:
            dialog = dict(role="AXSheet", title="Notice", idx=4, parent=0)
            button = tree[1] | dict(title="OK", identifier="btn-popup-ok", parent=4)
            tree[:] = [tree[0], dialog, button]
        elif self.stage == 0:
            tree[:] = tree[:2]
        elif self.stage >= 4:
            tree[:] = [tree[0], dict(role="AXStaticText", title="Exported")]
        return obs

    def act(self, p):
        assert p["plan_id"] in self.approvals
        assert p["confirmed"] == (self.approvals[p["plan_id"]] == "space")
        assert p["confirmed"] or p["risk_level"] != "destructive"
        if self.miss_once:
            self.miss_once = False
            return True
        if p["action"] == "type":
            if self.stage != 2 or not self.focused:
                return False
            self.typed = p["text"]
        else:
            hit = element_at(self.snapshot(), p["x"], p["y"])
            if not hit:
                return False
            if self.popup:
                self.popup = False
                return True
            if self.stage not in (0, 1, 3):
                return False
            if hit["idx"] != {0: 1, 1: 2, 3: 3}[self.stage]:
                return False
            self.focused = self.stage == 1
        self.stage += 1
        return True

    def respond(self, ws, env):
        self.messages.append(env)
        p = env["payload"]
        if env["type"] == "observe_request":
            snap = self.snapshot()
            for name, fields in {
                "ax_tree": ["ax_tree_json"],
                "window": ["window_b64", "window_image_size"],
                "crop": ["crop_b64", "crop_frame"],
            }.items():
                if name not in p["include"]:
                    snap.update(dict.fromkeys(fields))
            send(ws, "observation", snap, env["id"])
        elif env["type"] == "flight_path_preview":
            # The real daemon clears a preview with repeated step ids or step numbers that do not
            # increase (DaemonCore.showPreview); a test that sends one has found a bug.
            indices = [s["index"] for s in p["steps"]]
            assert len({s["step_id"] for s in p["steps"]}) == len(indices), p["steps"]
            assert all(a < b for a, b in itertools.pairwise(indices)), p["steps"]
            self.approvals[p["plan_id"]] = self.confirmation
            confirmation = dict(plan_id=p["plan_id"], approved=self.confirmation != "esc")
            if self.confirmation is not None:
                confirmation["reason"] = self.confirmation
            if getattr(self, "held_for", None):
                confirmation["held_for"] = self.held_for
            send(ws, "user_confirm_plan", confirmation)
        elif env["type"] == "execute_step":
            ok = self.act(p)
            send(
                ws,
                "execution_result",
                dict(
                    plan_id=p["plan_id"],
                    step_id=p["step_id"],
                    ok=ok,
                    elapsed_ms=3,
                    error_code=None if ok else "ACTUATION_FAILED",
                ),
                env["id"],
            )

    def pump(self, ws):
        while True:
            env = receive(ws)
            self.respond(ws, env)
            if env["type"] == "cursor_halo_state" and env["payload"]["state"] == "idle":
                return

    def run(self, client, ws, arm=COMPILED, **options):
        with ThreadPoolExecutor() as pool:
            response = pool.submit(client.post, "/api/run", json=EXAMPLE | dict(arm=arm) | options)
            self.pump(ws)
            result = response.result(timeout=5)
        assert result.status_code == 200, result.text
        return RunResult.model_validate(result.json()).root


def test_all_arms_cold_repeat_and_heal(client, observation):
    daemon = Daemon(observation)
    with client.websocket_connect("/ws") as ws:
        assert client.get("/health").json()["daemon_connected"]
        for arm in (PURE, HYBRID, COMPILED):
            daemon.reset()
            result = daemon.run(client, ws, arm)
            assert result["ok"] and daemon.stage == 4 and daemon.typed == "report"
            assert result["telemetry"]["vlm_calls"] == 5 and result["telemetry"]["input_tokens"] > 0
            assert result["compiled"] == (arm == COMPILED)
            includes = [m["payload"]["include"] for m in daemon.messages if m["type"] == "observe_request"]
            expected = ["ax_tree", "window"] if arm == PURE else ["ax_tree", "window", "crop"]
            assert includes == ([["ax_tree"]] if arm == COMPILED else []) + [expected] * 5
        daemon.reset()
        warm = daemon.run(client, ws, selector_signals=["ax"], parameters={"filename": "updated"})
        assert [m["payload"]["include"] for m in daemon.messages if m["type"] == "observe_request"] == [
            ["ax_tree"]
        ] * 6  # Includes pre-type and end-of-replay dialog checks.
        assert warm["ok"] and warm["telemetry"]["vlm_calls"] == 0 and daemon.typed == "updated"
        daemon.reset()
        daemon.drift = True
        repair = daemon.run(client, ws, selector_signals=["ax"])
        assert repair["ok"] and repair["telemetry"]["heals"] == repair["telemetry"]["vlm_calls"] == 1
        assert repair["steps"][0]["source"] == "healed" and repair["steps"][0]["resolved_by"] == "vlm"
        (patched,) = client.get("/api/skills").json()
        assert patched["version"] == 2 and patched["steps"][0]["ax_selector"]["identifier"] == "new-export"
        daemon.reset()
        daemon.drift = True
        again = daemon.run(client, ws, selector_signals=["ax"])
        assert again["ok"] and again["telemetry"]["vlm_calls"] == 0 and daemon.stage == 4
        html = client.get("/dashboard").text
        assert "Replay savings" in html
        data = client.get("/api/dashboard").json()
        assert "Exported" in str(data["ax_tree"]) and data["skill_count"] == 1
        assert data["savings"]["calls_avoided"] == 14
        assert client.get("/api/memory").json()["user_habits"]
    assert not client.get("/health").json()["daemon_connected"]


def test_popup_repair_and_guarded_replay(client, observation):
    d = Daemon(observation)
    with client.websocket_connect("/ws") as ws:
        assert d.run(client, ws)["ok"]
        for calls in (1, 0):
            d.reset()
            d.popup = True
            result = d.run(client, ws, selector_signals=["ax"])
            assert result["ok"] and result["telemetry"]["vlm_calls"] == calls
            assert len(result["steps"]) == 5 and d.stage == 4
        d.reset()
        result = d.run(client, ws)
        assert len(result["steps"]) == 4 and result["telemetry"]["vlm_calls"] == 0


def test_postcondition_repair(client, observation):
    d = Daemon(observation)
    with client.websocket_connect("/ws") as ws:
        assert d.run(client, ws)["ok"]
        d.reset()
        d.miss_once = True
        result = d.run(client, ws)
        assert result["ok"] and result["steps"][0]["error_code"] == "POSTCONDITION_FAILED"
        assert result["telemetry"]["heals"] == 1 and d.stage == 4


@pytest.mark.parametrize("arm", [PURE, HYBRID, COMPILED])
def test_space_gate_in_every_arm(client, observation, arm):
    d = Daemon(observation)
    with client.websocket_connect("/ws") as ws:
        if arm == COMPILED:
            assert d.run(client, ws)["ok"]
            d.reset()
        d.destructive = True
        blocked = d.run(client, ws, arm)
        assert blocked["error"] == "DESTRUCTIVE_NOT_CONFIRMED"
        assert not any(m["type"] == "execute_step" for m in d.messages)
        d.confirmation = "space"
        ok = d.run(client, ws, arm)
        assert ok["ok"] and d.stage == 4


def test_refusals_limits_and_no_compile(client, observation):
    d = Daemon(observation)
    with client.websocket_connect("/ws") as ws:
        d.confirmation = "esc"
        assert d.run(client, ws)["error"] == "USER_ABORT"
        assert not any(m["type"] == "execute_step" for m in d.messages)
        d.reset()
        assert d.run(client, ws, autopilot=False)["error"] == "CONFIRMATION_REQUIRED"
        d.reset()
        assert d.run(client, ws, max_steps=2)["error"] == "MAX_STEPS" and d.stage == 2
        assert not client.get("/api/skills").json()


def test_popup_script_does_not_consume_step(client, observation):
    d = Daemon(observation)
    d.popup = True
    with client.websocket_connect("/ws") as ws:
        result = d.run(client, ws, PURE)
        assert result["ok"] and result["telemetry"]["vlm_calls"] == 6 and d.stage == 4


def test_no_daemon_bad_json_and_disconnect(client, observation):
    assert client.post("/api/run", json=EXAMPLE).json()["error"] == "NO_DAEMON"
    assert client.post("/api/run", json=EXAMPLE | {"max_steps": 0}).status_code == 422
    with ThreadPoolExecutor() as pool:
        with client.websocket_connect("/ws") as ws:
            ws.send_text("{bad")
            assert receive(ws)["type"] == "error"
            ws.send_json(dict(id="a", ts=1, type="hello", payload={}))
            assert receive(ws)["payload"]["code"] == "BAD_REQUEST"
            request = EXAMPLE | {"run_id": "bench/recover"}
            url = "/api/runs/bench/recover"
            assert client.get(url).status_code == 404
            job = pool.submit(client.post, "/api/run", json=request)
            assert receive(ws)["type"] == "cursor_halo_state"
            query = receive(ws)
            assert query["type"] == "observe_request"
            assert client.get(url).status_code == 202
            assert client.post("/api/run", json=request).status_code == 409
            send(ws, "observation", observation, "wrong-id")
            assert client.post("/api/run", json=EXAMPLE).json()["error"] == "BUSY"
        result = job.result(timeout=1).json()
        assert result["error"] == "DAEMON_DISCONNECTED"
        assert client.get(url).json() == result
        assert client.post("/api/run", json=request).status_code == 409


def test_replacing_daemon_cancels_old_run(client, observation):
    with ThreadPoolExecutor() as pool, client.websocket_connect("/ws") as old:
        job = pool.submit(client.post, "/api/run", json=EXAMPLE)
        receive(old)
        assert receive(old)["type"] == "observe_request"
        with client.websocket_connect("/ws") as new:
            assert job.result(timeout=1).json()["error"] == "DAEMON_DISCONNECTED"
            assert Daemon(observation).run(client, new)["ok"]


@pytest.mark.parametrize(
    ("request_text", "typed"),
    [
        ("Create a new folder named qp_folder", "qp_folder"),
        ("Create a new folder named handiwork_reports", "handiwork_reports"),
    ],
)
def test_prompt_bar_request_fills_a_matched_skills_parameter(client, observation, request_text, typed):
    from handiwork_core.compiler.skill_compiler import compile_recording

    async def store():
        records = [
            dict(action_type="type", seq=0, bundle_id=observation["bundle_id"], text="handiwork_reports")
        ]
        skill, defaults = compile_recording("Create a new folder named handiwork_reports", records)
        client.app.state.service.store.save(skill, "make_folder", {"defaults": defaults})

    client.portal.call(store)
    d = Daemon(observation)
    d.act = lambda step: True
    base = {"prompt": request_text, "cursor": observation["cursor"]}
    with client.websocket_connect("/ws") as ws:
        send(ws, "user_invoke", base | dict(mode="act", observation=observation, autopilot=True))
        d.pump(ws)
    steps = [m["payload"] for m in d.messages if m["type"] == "execute_step"]
    assert [s["text"] for s in steps if s["action"] == "type"] == [typed]
    assert all(
        m["payload"]["source"] == "compiled_skill" for m in d.messages if m["type"] == "flight_path_preview"
    )


def test_record_watch_once_and_invoke(client, observation):
    observation["page_origin"] = "https://recorded.example"
    base = {"prompt": "Click Export", "cursor": observation["cursor"]}
    d = Daemon(observation)
    with client.websocket_connect("/ws") as ws:
        send(ws, "user_invoke", base | dict(mode="record_start"))
        recording_started(ws, observation)
        node = observation["ax_tree_json"]["nodes"][1]
        action = dict(
            seq=2,
            action_type="click",
            bundle_id=observation["bundle_id"],
            ax_node=node,
            window_frame=observation["window_frame"],
            x=-415,
            y=81,
        )
        send(ws, "recorded_action", action)
        send(ws, "recorded_action", action)
        send(ws, "user_invoke", base | dict(mode="record_stop"))
        assert receive(ws)["payload"] == {"command": "stop"}
        assert receive(ws)["payload"] == {"state": "compiled_ready"}
        (skill,) = client.get("/api/skills").json()
        assert skill["page_origin"] == observation["page_origin"]
        assert skill["source"] == "watch_once" and len(skill["steps"]) == 1
        send(ws, "user_invoke", base | dict(mode="act", observation=observation, autopilot=True))
        d.pump(ws)
        assert d.stage == 1
        previews = [m for m in d.messages if m["type"] == "flight_path_preview"]
        assert previews[0]["payload"]["source"] == "compiled_skill"
        assert d.messages[1]["type"] == "observe_request"
        for mode, expected in (("explain", "hud_tooltip"), ("guide", "ghost_guide_step")):
            send(ws, "user_invoke", base | dict(mode=mode, observation=observation))
            assert receive(ws)["payload"] == {"state": "thinking"}
            message = receive(ws)
            assert message["type"] == expected
            if mode == "explain":
                assert message["payload"]["memory_hint"]
            assert receive(ws)["payload"] == {"state": "idle"}


def test_dashboard_escapes_ui_text(client, observation):
    d = Daemon(observation)
    d.obs["ax_tree_json"]["nodes"][0]["title"] = "<script>alert(1)</script>"
    with client.websocket_connect("/ws") as ws:
        d.confirmation = "esc"
        d.run(client, ws)
        html = client.get("/dashboard").text
        assert "<script>alert" not in html and "innerHTML" not in html and "textContent" in html
        assert (
            client.get("/api/dashboard").json()["ax_tree"]["nodes"][0]["title"] == "<script>alert(1)</script>"
        )


def test_stale_replies_time_out(client, observation, monkeypatch):
    from handiwork_core.ipc import Session

    ask = Session.ask

    async def short(self, kind, payload, response, timeout=None):
        return await ask(self, kind, payload, response, 0.1)

    monkeypatch.setattr(Session, "ask", short)
    with client.websocket_connect("/ws") as ws, ThreadPoolExecutor() as pool:
        job = pool.submit(client.post, "/api/run", json=EXAMPLE)
        receive(ws)
        receive(ws)
        send(ws, "observation", observation, "wrong-id")
        start = time.monotonic()
        assert job.result(timeout=2).json()["error"] == "TIMEOUT_WAITING_FOR_OBSERVATION"
        assert time.monotonic() - start < 1


def test_mutated_stored_selector_and_disabled_healing(client, observation):
    d = Daemon(observation)
    with client.websocket_connect("/ws") as ws:
        assert d.run(client, ws)["ok"]

        async def mutate():
            store = client.app.state.service.store
            skill, context, task = store.lookup(observation["bundle_id"], EXAMPLE["task_id"])
            skill["steps"][0]["ax_selector"].update(identifier="obsolete-id", title="Obsolete")
            store.save(skill, task, context)

        client.portal.call(mutate)
        d.reset()
        blocked = d.run(client, ws, selector_signals=["ax"], allow_heal=False)
        assert blocked["error"] == "HEAL_DISABLED" and blocked["telemetry"]["vlm_calls"] == 0
        for calls in (1, 0):
            d.reset()
            result = d.run(client, ws, selector_signals=["ax"])
            assert result["ok"] and result["telemetry"]["vlm_calls"] == calls


def test_guide_advances_on_next_guide_invoke(client, observation):
    base = dict(
        mode="guide", prompt="Export then Save", cursor=observation["cursor"], observation=observation
    )
    with client.websocket_connect("/ws") as ws:
        for expected in ("Click Export", "Click Save", None):
            send(ws, "user_invoke", base)
            assert receive(ws)["payload"]["state"] == "thinking"
            msg = receive(ws)
            if expected:
                assert msg["type"] == "ghost_guide_step" and msg["payload"]["instruction"] == expected
            else:
                assert msg["payload"] == {"what": "ghost_guide"}
            assert receive(ws)["payload"]["state"] == "idle"


@pytest.mark.parametrize("reason", ["esc", "mouse_jiggle", "timeout"])
async def test_session_requires_matching_ack_and_aborts(reason):
    import asyncio
    from unittest.mock import AsyncMock

    from handiwork_core.contracts import CoreError
    from handiwork_core.ipc import Session

    session = Session(AsyncMock())
    session.active_plan = "plan"
    payload = dict(plan_id="plan", step_id="s1", action="click", x=-4, y=36)
    pending = asyncio.create_task(session.ask("execute_step", payload, "execution_result"))
    await asyncio.sleep(0)
    sent = session.socket.send_json.await_args.args[0]
    for plan, step, reply in (
        ("other", "s1", sent["id"]),
        ("plan", "s2", sent["id"]),
        ("plan", "s1", "stale"),
    ):
        session.deliver(
            {
                "type": "execution_result",
                "payload": {"plan_id": plan, "step_id": step, "ok": True},
                "reply_to": reply,
            }
        )
        assert not pending.done()
    session.deliver(
        {"type": "user_confirm_plan", "payload": {"plan_id": "plan", "approved": False, "reason": reason}}
    )
    with pytest.raises(CoreError, match="USER_ABORT"):
        await pending
    with pytest.raises(CoreError, match="USER_ABORT"):
        await session.ask("execute_step", payload, "execution_result")


def test_default_signals_heal_before_clicking_through_new_sheet(client, observation):
    d = Daemon(observation)
    with client.websocket_connect("/ws") as ws:
        assert d.run(client, ws)["ok"]
        d.reset()
        d.popup = True
        result = d.run(client, ws, selector_signals=["ax", "phash", "relative_xy"])
        assert result["ok"] and result["steps"][0]["source"] == "healed"
        assert result["steps"][0]["label"] == "OK" and result["telemetry"]["heals"] == 1


def test_cold_popup_is_optional_when_compiled(client, observation):
    d = Daemon(observation)
    d.popup = True
    with client.websocket_connect("/ws") as ws:
        assert d.run(client, ws)["compiled"]
        for popup in (False, True):
            d.reset()
            d.popup = popup
            result = d.run(client, ws, selector_signals=["ax"])
            assert result["ok"] and result["telemetry"]["vlm_calls"] == 0
            assert len(result["steps"]) == 4 + int(popup)


def test_confirmation_with_optional_reason_omitted(client, observation):
    d = Daemon(observation)
    with client.websocket_connect("/ws") as ws:
        d.confirmation = None
        assert d.run(client, ws, autopilot=False)["ok"]
        assert all(not m["payload"]["confirmed"] for m in d.messages if m["type"] == "execute_step")
        d.reset()
        d.confirmation = None
        d.destructive = True
        assert d.run(client, ws, autopilot=False)["error"] == "DESTRUCTIVE_NOT_CONFIRMED"


def test_permissions_and_empty_recording(client, observation):
    base = {"prompt": "Example", "cursor": observation["cursor"]}
    assert client.get("/api/dashboard").json()["ax_trusted"] is None
    with client.websocket_connect("/ws") as ws:
        send(ws, "hello", dict(daemon_version="1", ax_trusted=True, screen_capture_ok=False, screens=[]))
        send(ws, "user_invoke", base | {"mode": "record_start"})
        recording_started(ws, observation)
        data = client.get("/api/dashboard").json()
        assert data["connected"] and data["ax_trusted"] and data["screen_capture_ok"] is False
        send(ws, "user_invoke", base | {"mode": "record_start"})
        send(ws, "user_invoke", base | {"mode": "record_stop"})
        assert receive(ws)["payload"] == {"command": "stop"}
        assert receive(ws)["payload"]["code"] == "EMPTY_RECORDING"
        assert client.get("/api/skills").json() == []


def test_lazy_phash_and_historical_estimate(client, observation):
    daemon = Daemon(observation)
    with client.websocket_connect("/ws") as ws:
        assert daemon.run(client, ws)["compiled"]
        daemon.reset()
        first = daemon.run(client, ws, selector_signals=["ax", "phash"])
        assert first["ok"] and first["telemetry"]["price_unknown"] is False
        assert all(
            m["payload"]["include"] == ["ax_tree"] for m in daemon.messages if m["type"] == "observe_request"
        )
        avg = client.get("/api/skills").json()[0]["stats"]["avg_ms"]
        daemon.reset()
        replay = daemon.run(client, ws, selector_signals=["phash"])
        assert replay["ok"] and replay["telemetry"]["vlm_calls"] == 0
        assert [s["resolved_by"] for s in replay["steps"]] == ["phash", "phash", None, "phash"]
        includes = [m["payload"]["include"] for m in daemon.messages if m["type"] == "observe_request"]
        assert includes == [
            ["ax_tree"],
            ["window"],
            ["ax_tree"],
            ["window"],
            ["ax_tree"],  # pre-type dialog check
            ["ax_tree", "window"],
            ["ax_tree"],
            ["ax_tree"],  # final dialog check
        ]
        assert all(
            m["payload"]["estimated_ms"] == avg for m in daemon.messages if m["type"] == "flight_path_preview"
        )


def test_final_ax_only_capture_without_postcondition(client, observation):
    daemon = Daemon(observation)
    with client.websocket_connect("/ws") as ws:
        assert daemon.run(client, ws)["compiled"]

        async def remove_condition():
            store = client.app.state.service.store
            skill, context, task = store.lookup(observation["bundle_id"], EXAMPLE["task_id"])
            skill["steps"][-1].pop("postcondition_ax_contains")
            store.save(skill, task, context)

        client.portal.call(remove_condition)
        daemon.reset()
        assert daemon.run(client, ws, selector_signals=["ax"])["ok"]
        assert [m["payload"]["include"] for m in daemon.messages if m["type"] == "observe_request"] == [
            ["ax_tree"],
            ["ax_tree"],  # pre-type dialog check
            ["ax_tree"],
            ["ax_tree"],
            ["ax_tree"],  # final dialog check
        ]


@pytest.mark.parametrize(
    "key,value", [("LOCAL", "0"), ("CLOUD", "NaN"), ("STEP_ACK", "-1"), ("CONFIRM", "bad")]
)
def test_invalid_startup_timeout(monkeypatch, key, value):
    from handiwork_core.main import Service

    monkeypatch.setenv(f"HANDIWORK_{key}_TIMEOUT_S", value)
    with pytest.raises(ValueError, match=f"HANDIWORK_{key}_TIMEOUT_S"):
        Service()


def test_configured_timeouts(monkeypatch):
    from handiwork_core.ipc import Session
    from handiwork_core.main import Service

    for key, value in (("LOCAL", "1.5"), ("CLOUD", "2.5"), ("STEP_ACK", "0.25"), ("CONFIRM", "3.5")):
        monkeypatch.setenv(f"HANDIWORK_{key}_TIMEOUT_S", value)
    service = Service()
    try:
        assert service.router.provider("local").timeout == 1.5
        assert (
            service.router.provider("openai").timeout == service.router.provider("anthropic").timeout == 2.5
        )
        session = Session(None, service.timeouts)
        assert session.timeouts.step_ack == 0.25 and session.timeouts.confirm == 3.5
    finally:
        service.store.db.close()


def test_pure_cloud_transport_requests_only_window(client, observation):
    from unittest.mock import AsyncMock

    from handiwork_core.vlm.provider import Reply

    router = client.app.state.service.router
    router.mode = "openai"

    async def done(request, model):
        assert request.context["observation"]["ax_tree_json"] is None
        assert len(request.images) == 1 and request.images[0][1] == observation["window_b64"]
        return Reply({"done": True})

    router.providers["openai"] = AsyncMock()
    router.providers["openai"].call.side_effect = done
    d = Daemon(observation)
    with client.websocket_connect("/ws") as ws:
        assert d.run(client, ws, arm=PURE)["ok"]
    assert [m["payload"]["include"] for m in d.messages if m["type"] == "observe_request"] == [["window"]]


def test_type_after_tab_rechecks_for_dialogs(client, observation):
    from handiwork_core.compiler.skill_compiler import compile_recording

    task = EXAMPLE["task_id"]

    async def store_keys():
        records = [
            dict(action_type=action, seq=i, bundle_id=observation["bundle_id"], **args)
            for i, (action, args) in enumerate(
                [("type", {"text": "hello"}), ("hotkey", {"key": "tab"}), ("type", {"text": "world"})]
            )
        ]
        skill, defaults = compile_recording(task, records)
        client.app.state.service.store.save(skill, task, {"defaults": defaults})

    client.portal.call(store_keys)
    d = Daemon(observation)
    d.act = lambda step: True
    with client.websocket_connect("/ws") as ws:
        result = d.run(client, ws)
    assert result["ok"] and len(result["steps"]) == 3
    assert [m["payload"]["include"] for m in d.messages if m["type"] == "observe_request"] == [
        ["ax_tree"]
    ] * 2


def test_replayed_return_is_judged_on_a_fresh_tree(client, observation):
    """A saved Return after typing must not be marked destructive just because the core's view
    was cleared after the previous step; it looks again first."""
    from handiwork_core.compiler.skill_compiler import compile_recording

    task = EXAMPLE["task_id"]

    async def store_keys():
        records = [
            dict(action_type=action, seq=i, bundle_id=observation["bundle_id"], **args)
            for i, (action, args) in enumerate(
                [("type", {"text": "q3_report"}), ("hotkey", {"key": "return"})]
            )
        ]
        skill, defaults = compile_recording(task, records)
        client.app.state.service.store.save(skill, task, {"defaults": defaults})

    client.portal.call(store_keys)
    d = Daemon(observation)
    d.act = lambda step: True
    with client.websocket_connect("/ws") as ws:
        result = d.run(client, ws, autopilot=True)
    assert result["ok"] and [s["action"] for s in result["steps"]] == ["type", "hotkey"]
    risks = [
        st["risk_level"]
        for m in d.messages
        if m["type"] == "flight_path_preview"
        for st in m["payload"]["steps"]
        if st["action"] == "hotkey"
    ]
    assert risks and "destructive" not in risks
    assert [m["payload"]["include"] for m in d.messages if m["type"] == "observe_request"] == [
        ["ax_tree"],
        ["ax_tree"],
    ]


@pytest.mark.parametrize("phase", ["confirm", "step_ack"])
def test_startup_deadlines_stop_unanswered_requests(phase, monkeypatch, observation):
    from conftest import local_client

    monkeypatch.setenv(f"HANDIWORK_{phase.upper()}_TIMEOUT_S", "0.12")
    daemon = Daemon(observation)
    stop = "flight_path_preview" if phase == "confirm" else "execute_step"
    expected = "USER_CONFIRM_PLAN" if phase == "confirm" else "EXECUTION_RESULT"
    with (
        local_client() as client,
        client.websocket_connect("/ws") as ws,
        ThreadPoolExecutor() as pool,
    ):
        job = pool.submit(client.post, "/api/run", json=EXAMPLE | {"arm": HYBRID})
        while (message := receive(ws))["type"] != stop:
            daemon.respond(ws, message)
        assert job.result(timeout=2).json()["error"] == f"TIMEOUT_WAITING_FOR_{expected}"


def test_unknown_price_reaches_run_telemetry(client, observation):
    from handiwork_core.vlm.provider import Reply, Usage

    router = client.app.state.service.router

    async def simulate(request, model):
        request.account(Usage("unpriced", price_unknown=True))
        return Reply({"done": True})

    router.call = simulate
    with client.websocket_connect("/ws") as ws:
        result = Daemon(observation).run(client, ws, arm=HYBRID)
    assert result["ok"] and result["telemetry"]["price_unknown"] is True


class CombinedDaemon(Daemon):
    """Old export position has no effect but still receives a successful click ACK."""

    def snapshot(self):
        obs = super().snapshot()
        if self.drift:
            # Change the visual anchor as well as both AX names and the global position.
            obs["window_b64"] = self.obs["crop_b64"]
            if not self.popup and self.stage == 0:
                target = obs["ax_tree_json"]["nodes"][1]
                target["frame"]["x"] += 155
        return obs

    def act(self, p):
        if self.drift and not self.popup and self.stage == 0 and p["x"] == -415:
            return True
        return super().act(p)


ALL_SIGNALS = ["ax", "phash", "relative_xy"]


def test_combined_two_repairs_and_isolated_ablation(client, observation):
    d = CombinedDaemon(observation)
    with client.websocket_connect("/ws") as ws:
        cold = d.run(client, ws, run_id="bench/cold")
        assert cold["compiled"] and cold["run_id"] == "bench/cold"

        async def stored():
            row = client.app.state.service.store.db.execute("SELECT document,context FROM skills").fetchone()
            return tuple(row)

        baseline = client.portal.call(stored)
        for persist in (False, True):
            d.reset()
            d.drift = d.popup = True
            result = d.run(
                client, ws, selector_signals=ALL_SIGNALS, persist_heal=persist, run_id=f"combined-{persist}"
            )
            assert (
                result["ok"]
                and result["run_id"] == f"combined-{persist}"
                and d.stage == 4
                and d.typed == "report"
            )
            assert result["telemetry"]["heals"] == 1 and result["telemetry"]["vlm_calls"] == 2
            assert [(s["step_id"], s["resolved_by"]) for s in result["steps"][:2]] == [
                ("s1_dismiss", "vlm"),
                ("s1", "vlm"),
            ]
            if not persist:
                assert client.portal.call(stored) == baseline
        document, context = map(json.loads, client.portal.call(stored))
        assert document["version"] == 2 and document["stats"]["heals"] == 1
        assert document["steps"][0]["ax_selector"]["identifier"] == "new-export"
        assert context["recoveries"]["s1"]["step"]["ax_selector"]["identifier"] == "btn-popup-ok"
        d.reset()
        d.drift = d.popup = True
        again = d.run(client, ws, selector_signals=ALL_SIGNALS)
        assert again["ok"] and again["telemetry"]["vlm_calls"] == 0 and d.stage == 4


@pytest.mark.parametrize(
    "signals,allow", [(ALL_SIGNALS, False), (["relative_xy"], True), (["relative_xy"], False)]
)
def test_blind_ablation_reports_actual_guess(client, observation, signals, allow):
    d = CombinedDaemon(observation)
    with client.websocket_connect("/ws") as ws:
        assert d.run(client, ws)["compiled"]
        d.reset()
        d.drift = True  # layout after the blocker is dismissed
        result = d.run(client, ws, selector_signals=signals, allow_heal=allow, max_steps=1)
        assert result["steps"][0]["resolved_by"] == "relative_xy" and result["steps"][0]["x"] == -415
        assert d.stage == 0 and result["telemetry"]["vlm_calls"] == 0


def test_combined_respects_step_budget_and_blocker_guard(client, observation):
    d = CombinedDaemon(observation)
    with client.websocket_connect("/ws") as ws:
        assert d.run(client, ws)["compiled"]
        d.reset()
        d.drift = d.popup = True
        blocked = d.run(client, ws, selector_signals=ALL_SIGNALS, allow_heal=False)
        assert blocked["error"] == "HEAL_DISABLED" and not blocked["steps"]
        blind = d.run(client, ws, selector_signals=["relative_xy"], max_steps=1)
        assert blind["steps"][0]["resolved_by"] == "relative_xy" and not d.popup
        assert blind["telemetry"]["vlm_calls"] == 0 and d.stage == 0
        d.reset()
        d.drift = d.popup = True
        limited = d.run(client, ws, selector_signals=ALL_SIGNALS, max_steps=1)
        assert limited["error"] == "MAX_STEPS" and len(limited["steps"]) == 1
        assert limited["telemetry"]["heals"] == 0 and limited["telemetry"]["vlm_calls"] == 1
        assert client.get("/api/skills").json()[0]["version"] == 1


def test_reset_endpoints_and_health_keep_connection(bench_client, observation):
    client = bench_client
    health = client.get("/health").json()
    validator("run.schema.json#/$defs/health").validate(health)
    assert not health["daemon_connected"] and health["ax_trusted"] is health["daemon_version"] is None
    d = Daemon(observation)
    with client.websocket_connect("/ws") as ws:
        send(
            ws, "hello", dict(daemon_version="fixture", ax_trusted=True, screen_capture_ok=False, screens=[])
        )
        first = d.run(client, ws, run_id=None)
        assert first["run_id"] and first["compiled"]
        h = client.get("/health").json()
        assert h["daemon_connected"] and h["daemon_version"] == "fixture" and h["ax_trusted"] is True
        assert h["screen_capture_ok"] is False
        assert client.delete("/api/skills/missing").status_code == 404
        assert client.delete("/api/skills/" + first["skill_id"]).status_code == 204
        assert not client.get("/api/skills").json()
        assert client.get("/api/memory").json()["episodes"]
        assert client.delete("/api/memory").status_code == 204
        assert not any(client.get("/api/memory").json().values())
        d.reset()
        assert d.run(client, ws)["compiled"]
        assert client.delete("/api/skills").status_code == 204
        d.reset()
        assert d.run(client, ws)["compiled"]
        assert client.post("/api/reset").status_code == 204
        data = client.get("/api/dashboard").json()
        assert (
            data["connected"] and not data["runs"] and not data["skills"] and not any(data["memory"].values())
        )

        async def fts_counts():
            db = client.app.state.service.store.db
            return [
                db.execute(f"SELECT count(*) FROM {name}").fetchone()[0]
                for name in ("skill_search", "episode_search", "habit_search")
            ]

        assert client.portal.call(fts_counts) == [0, 0, 0]
        d.reset()
        assert d.run(client, ws)["compiled"]


def test_single_delete_handles_skills_from_multiple_apps(bench_client, observation):
    client = bench_client
    with client.websocket_connect("/ws") as ws:
        first = Daemon(observation).run(client, ws)
        second_obs = observation | {"bundle_id": "com.example.Other"}
        second = Daemon(second_obs).run(client, ws)
    assert first["compiled"] and second["compiled"] and first["skill_id"] != second["skill_id"]
    assert client.delete("/api/skills/" + second["skill_id"]).status_code == 204

    async def load_legacy_duplicate():
        store = client.app.state.service.store
        skill, context, task = store.lookup(observation["bundle_id"], first["skill_id"], explicit=True)
        store.save(skill | {"bundle_id": second_obs["bundle_id"]}, task, context)

    client.portal.call(load_legacy_duplicate)
    path = "/api/skills/" + first["skill_id"]
    assert client.delete(path).status_code == 409
    assert client.delete(path, params={"bundle_id": second_obs["bundle_id"]}).status_code == 204
    assert [s["bundle_id"] for s in client.get("/api/skills").json()] == [observation["bundle_id"]]


def test_observe_diagnostic(client, observation):
    import base64

    assert client.post("/api/observe").status_code == 503
    assert client.post("/api/observe", json={"include": ["not_an_image"]}).status_code == 422
    node = observation["ax_tree_json"]["nodes"][1]
    observation["ax_tree_json"]["nodes"] += [node | {"title": "x" * 90, "depth": 23} for _ in range(66)]
    observation["ax_tree_json"]["truncated"] = True
    with client.websocket_connect("/ws") as ws, ThreadPoolExecutor() as pool:
        job = pool.submit(client.post, "/api/observe", json={"max_depth": 55, "max_nodes": 950})
        req = receive(ws)
        assert req["payload"] == {"include": ["ax_tree", "window", "crop"], "max_depth": 55, "max_nodes": 950}
        send(ws, "observation", observation, req["id"])
        result = job.result(timeout=2)
        assert result.status_code == 200
        data = result.json()
        assert data["window_bytes"] == len(base64.b64decode(observation["window_b64"]))
        assert data["crop_bytes"] == len(base64.b64decode(observation["crop_b64"]))
        assert (
            data["crop_image_size"] == {"w": 512, "h": 512}
            and data["window_frame"] == observation["window_frame"]
        )
        assert data["role_histogram"]["AXButton"] == 68 and data["deepest_depth"] == 23
        assert (data["node_count"], data["interactive_count"], data["truncated"]) == (70, 69, True)
        assert len(data["interactive_sample"]) == len(data["interactive_sample"][-1]["title"]) == 60
        assert observation["window_b64"] not in result.text and observation["crop_b64"] not in result.text
        job = pool.submit(client.post, "/api/run", json=EXAMPLE)
        assert receive(ws)["type"] == "cursor_halo_state"
        req = receive(ws)
        assert req["payload"]["max_depth"] == 40 and req["payload"]["max_nodes"] == 600
        assert client.post("/api/observe").status_code == 409
        send(ws, "error", {"code": "test", "message": "stop"}, req["id"])
        assert not job.result(timeout=2).json()["ok"]


@pytest.mark.parametrize("name,value", [("DEPTH", "0"), ("NODES", "-8"), ("NODES", "1.5")])
def test_invalid_ax_limits(monkeypatch, name, value):
    from handiwork_core.main import Service

    monkeypatch.setenv("HANDIWORK_AX_MAX_" + name, value)
    with pytest.raises(ValueError, match="positive integer"):
        Service()


def test_configured_ax_limits(monkeypatch):
    from conftest import local_client

    monkeypatch.setenv("HANDIWORK_AX_MAX_DEPTH", "62")
    monkeypatch.setenv("HANDIWORK_AX_MAX_NODES", "2500")
    with local_client() as c, c.websocket_connect("/ws") as ws, ThreadPoolExecutor() as pool:
        job = pool.submit(c.post, "/api/observe")
        req = receive(ws)
        assert req["payload"]["max_depth"] == 62 and req["payload"]["max_nodes"] == 2500
        send(ws, "error", dict(code="fixture", message="stop"), req["id"])
        assert job.result(timeout=2).status_code == 503


def test_description_names_drive_script_replay_and_destructive_gate(client, observation):
    d = Daemon(observation)
    with client.websocket_connect("/ws") as ws:
        assert d.run(client, ws)["compiled"]
        for n in observation["ax_tree_json"]["nodes"]:
            n.update(description=n["title"], title="")
            n.pop("identifier", None)  # Only the accessible name connects these controls to the script.
        for arm in (HYBRID, COMPILED):
            d.reset()
            result = d.run(client, ws, arm=arm, selector_signals=["ax"])
            assert result["ok"] and d.stage == 4
            if arm == COMPILED:
                assert result["telemetry"]["vlm_calls"] == 0 and result["steps"][0]["resolved_by"] == "ax"
        d.reset()
        observation["ax_tree_json"]["nodes"][1].update(identifier="btn-export", description="Delete account")
        assert d.run(client, ws, arm=HYBRID)["error"] == "DESTRUCTIVE_NOT_CONFIRMED"


class SparseDaemon(Daemon):
    def __init__(self, obs, sparse_at_stage, looks, web):
        super().__init__(obs)
        self.sparse_at_stage = sparse_at_stage
        self.remaining = looks
        self.web = web

    def respond(self, ws, env):
        if (
            env["type"] == "observe_request"
            and self.stage == self.sparse_at_stage
            and self.remaining
            and "ax_tree" in env["payload"]["include"]
        ):
            self.remaining -= 1
            self.messages.append(env)
            snap = self.snapshot()
            snap["ax_tree_json"]["nodes"] = (
                [
                    {"idx": 0, "depth": 0, "parent": -1, "role": "AXWindow"},
                    {"idx": 1, "depth": 1, "parent": 0, "role": "AXWebArea"},
                    {"idx": 2, "depth": 1, "parent": 0, "role": "AXButton", "title": "Chrome toolbar"},
                ]
                if self.web
                else []
            )
            if "window" not in env["payload"]["include"]:
                snap["window_b64"] = snap["window_image_size"] = None
            if "crop" not in env["payload"]["include"]:
                snap["crop_b64"] = snap["crop_frame"] = None
            send(ws, "observation", snap, env["id"])
        else:
            super().respond(ws, env)


@pytest.mark.parametrize("web", [True, False])
def test_sparse_first_look_retries_to_full_tree(client, observation, web):
    d = SparseDaemon(observation, 0, 2, web)
    with client.websocket_connect("/ws") as ws:
        result = d.run(client, ws, arm=HYBRID)
    assert result["ok"] and result["telemetry"]["vlm_calls"] == 5
    kinds = [m["type"] for m in d.messages]
    assert kinds[:5] == ["cursor_halo_state"] + ["observe_request"] * 3 + ["flight_path_preview"]


@pytest.mark.parametrize("arm", [HYBRID, COMPILED])
def test_three_sparse_looks_proceed_to_model(client, observation, arm):
    d = SparseDaemon(observation, 0, 100, True)
    with client.websocket_connect("/ws") as ws:
        result = d.run(client, ws, arm=arm)
    assert result["error"] == "MOCK_TARGET_MISSING" and result["telemetry"]["vlm_calls"] == 1
    # A browser window whose page has no controls yet is read again before the first model call,
    # at most eight more times (Chrome fills its page's tree a few seconds after opening it).
    assert d.remaining == 91


def test_sparse_before_next_replay_target(client, observation):
    with client.websocket_connect("/ws") as ws:
        assert Daemon(observation).run(client, ws)["compiled"]
        d = SparseDaemon(observation, 3, 2, True)
        result = d.run(client, ws, selector_signals=["ax"])
    assert result["ok"] and d.stage == 4 and d.remaining == 0 and result["telemetry"]["vlm_calls"] == 0


def test_guide_advances_only_once_on_matching_inside_click(client, observation):
    with client.websocket_connect("/ws") as ws:
        send(
            ws,
            "user_invoke",
            dict(
                mode="guide", prompt="Export then Save", cursor=observation["cursor"], observation=observation
            ),
        )
        assert receive(ws)["payload"]["state"] == "thinking"
        step = receive(ws)["payload"]
        assert step["instruction"] == "Click Export"
        assert receive(ws)["payload"]["state"] == "idle"
        send(ws, "ghost_guide_advanced", dict(step_id=step["step_id"], clicked_inside=False))
        send(ws, "ghost_guide_advanced", dict(step_id="stale", clicked_inside=True))
        # A synchronous response marks receipt of the two ignored clicks.
        ws.send_text("{}")
        assert receive(ws)["type"] == "error"
        for _ in range(2):
            send(ws, "ghost_guide_advanced", dict(step_id=step["step_id"], clicked_inside=True))
        for expected in ("Click Save", None):
            assert receive(ws)["payload"]["state"] == "thinking"
            req = receive(ws)
            assert req["type"] == "observe_request"
            send(ws, "observation", observation, req["id"])
            message = receive(ws)
            assert receive(ws)["payload"]["state"] == "idle"
            if expected:
                assert message["payload"]["instruction"] == expected
                send(
                    ws,
                    "ghost_guide_advanced",
                    dict(step_id=message["payload"]["step_id"], clicked_inside=True),
                )
            else:
                assert message["payload"] == {"what": "ghost_guide"}


def test_blank_visual_anchor_cannot_override_conflicting_ax_context(client, observation):
    d = CombinedDaemon(observation)
    with client.websocket_connect("/ws") as ws:
        assert d.run(client, ws)["compiled"]
        # Keep the pixels identical at the old center while the AX control moves.
        snapshot = d.snapshot

        def reused_pixels():
            obs = snapshot()
            obs["window_b64"] = observation["window_b64"]
            return obs

        d.snapshot = reused_pixels
        d.reset()
        d.drift = True
        result = d.run(client, ws, selector_signals=ALL_SIGNALS)
    assert result["ok"] and d.stage == 4 and result["steps"][0]["resolved_by"] == "vlm"


@pytest.mark.parametrize(
    "hash_available,goal_achieved", [(True, True), (True, False), (False, True), (False, False)]
)
def test_repeat_verified_without_dispatch(
    client, observation, monkeypatch, tmp_path, hash_available, goal_achieved
):
    from handiwork_core.vlm.mock import MockProvider

    class FixedPage(Daemon):
        def respond(self, ws, env):
            if env["type"] != "execute_step":
                return super().respond(ws, env)
            self.messages.append(env)
            p = env["payload"]
            # Every click succeeds at the actuator. The Save button stays visible.
            send(
                ws,
                "execution_result",
                dict(
                    plan_id=p["plan_id"],
                    step_id=p["step_id"],
                    ok=True,
                    elapsed_ms=1,
                    post_ax_hash="unchanged" if hash_available else None,
                ),
                env["id"],
            )

        def snapshot(self):
            return self.obs

    d = FixedPage(observation)
    mock = client.app.state.service.router.provider("mock")
    steps = mock.script["tasks"][EXAMPLE["task_id"]]["steps"]
    steps[:] = [steps[0], steps[-1], steps[-1], steps[-1]]
    calls = []
    complete = MockProvider.complete

    async def scripted(self, request, model, usage):
        raw = await complete(self, request, model, usage)
        calls.append(request)
        if request.context["purpose"] == "verify_goal":
            return json.dumps({"observation": "Fixture screen verdict", "goal_achieved": goal_achieved})
        return raw

    monkeypatch.setattr(MockProvider, "complete", scripted)
    event_log = tmp_path / "progress.jsonl"
    monkeypatch.setenv("HANDIWORK_EVENT_LOG", str(event_log))
    expected = 2 if hash_available else 3
    with client.websocket_connect("/ws") as ws:
        result = d.run(client, ws, max_steps=expected)
    assert len(result["steps"]) == len(d.approvals) == expected
    assert len([m for m in d.messages if m["type"] == "execute_step"]) == expected
    # A goal not yet met gets one warning (the repeat is not sent, the model is told why); the next
    # identical proposal gets a second goal check and, still not met, ends the run.
    retry = [] if goal_achieved else ["next_action", "verify_goal"]
    assert [c.context["purpose"] for c in calls] == ["next_action"] * (expected + 1) + ["verify_goal"] + retry
    verify = calls[expected + 1]
    assert verify.images == calls[expected].images and verify.context["intent"] == EXAMPLE["prompt"]
    assert list(verify.schema["properties"]) == ["observation", "goal_achieved"]
    if not goal_achieved:
        assert "again was not sent" in calls[-2].prompt
    assert result["telemetry"]["vlm_calls"] == len(calls)
    assert result["telemetry"]["output_tokens"] == 24 * len(calls)
    assert result["compiled"] is result["ok"] is goal_achieved
    assert result["error"] == (None if goal_achieved else "NO_PROGRESS")
    events = [json.loads(line) for line in event_log.read_text().splitlines()]
    assert [e["reason"] for e in events if e["event"] == "repeat_blocked"] == [
        "unchanged_ax_hash" if hash_available else "three_identical_proposals"
    ] * (1 if goal_achieved else 2)
    assert [e["goal_achieved"] for e in events if e["event"] == "goal_verification"] == [goal_achieved] * (
        1 if goal_achieved else 2
    )


def test_guide_instructions_are_words_not_action_names():
    from handiwork_core.main import guide_instruction

    assert guide_instruction({"action": "click", "label": "File"}) == "Click File"
    assert guide_instruction({"action": "type", "label": None, "text": "qp_folder"}) == "Type “qp_folder”"
    assert guide_instruction({"action": "hotkey", "key": "n", "modifiers": ["cmd", "shift"]}) == "Press ⇧⌘N"
    assert guide_instruction({"action": "hotkey", "key": "return", "modifiers": []}) == "Press Return"
    assert guide_instruction({"action": "right_click", "label": None}) == "Right-click"


class PopupAfterClickDaemon(Daemon):
    def act(self, step):
        assert not (self.popup and step["action"] == "type"), "text must never be sent into the popup"
        previous_stage = self.stage
        if self.stage == 2 and not self.popup and step["action"] == "click":
            node = element_at(self.snapshot(), step["x"], step["y"])
            self.focused = bool(node and node["role"] == "AXTextField")
            return self.focused
        if self.stage == 1 and not self.popup and step["step_id"] == "s1":
            return True  # The delivered retry still cannot create an impossible postcondition.
        dismissing = self.popup
        ok = super().act(step)
        if dismissing:
            self.focused = False
        if ok and self.stage != previous_stage and self.stage == self.popup_at_stage:
            self.popup = True
        return ok


@pytest.mark.parametrize("popup_at_stage,drift", [(1, False), (1, True), (2, False)])
def test_popup_after_effect_or_before_type(client, observation, popup_at_stage, drift):
    d = PopupAfterClickDaemon(observation)
    d.popup_at_stage = None
    with client.websocket_connect("/ws") as ws:
        assert d.run(client, ws)["compiled"]
        for replay in range(2):
            d.reset()
            d.popup_at_stage, d.drift = popup_at_stage, drift
            result = d.run(client, ws, selector_signals=["ax"])
            assert result["ok"], result["error"]
            assert d.stage == 4 and d.typed == "report"
            actions = [m["payload"]["step_id"] for m in d.messages if m["type"] == "execute_step"]
            assert actions == (
                ["s1", "s1_dismiss", "s2", "s3", "s4"]
                if popup_at_stage == 1
                else ["s1", "s2", "s3_dismiss", "s2", "s3", "s4"]
            )
            if replay:
                assert result["telemetry"]["vlm_calls"] == 0


def test_persistent_failed_postcondition_without_popup(client, observation):
    daemon = Daemon(observation)
    with client.websocket_connect("/ws") as ws:
        assert daemon.run(client, ws)["compiled"]
        daemon.reset()
        daemon.act = lambda step: True  # The effect never happens, even after one ordinary target repair.
        result = daemon.run(client, ws, selector_signals=["ax"])
    assert result["error"] == "POSTCONDITION_FAILED"
    assert all(s["step_id"] == "s1" for s in result["steps"])


def test_dismissal_does_not_hide_an_unsatisfied_postcondition(client, observation):
    daemon = PopupAfterClickDaemon(observation)
    daemon.popup_at_stage = None
    with client.websocket_connect("/ws") as ws:
        assert daemon.run(client, ws)["compiled"]

        async def require_missing_label():
            store = client.app.state.service.store
            skill, context, task = store.lookup(observation["bundle_id"], EXAMPLE["task_id"])
            skill["steps"][0]["postcondition_ax_contains"] = "Never appeared"
            store.save(skill, task, context)

        client.portal.call(require_missing_label)
        daemon.reset()
        daemon.popup_at_stage = 1
        result = daemon.run(client, ws)
        assert result["error"] == "POSTCONDITION_FAILED"
        assert [s["step_id"] for s in result["steps"]] == ["s1", "s1_dismiss", "s1"]
        assert not daemon.popup and result["telemetry"]["heals"] == 0


def test_popup_before_type_without_healing_stops_before_text(client, observation):
    d = PopupAfterClickDaemon(observation)
    d.popup_at_stage = None
    with client.websocket_connect("/ws") as ws:
        assert d.run(client, ws)["compiled"]
        d.reset()
        d.popup_at_stage = 2
        result = d.run(client, ws, allow_heal=False)
        assert result["error"] == "HEAL_DISABLED" and not d.typed
        assert all(s["action"] != "type" for s in result["steps"])


class RefusingTypingDaemon(PopupAfterClickDaemon):
    popup_at_stage = None
    refusals = 0

    def respond(self, ws, env):
        p = env["payload"]
        if env["type"] == "execute_step" and p["action"] == "type" and self.refusals:
            self.refusals -= 1
            self.focused = False
            self.messages.append(env)
            send(ws, "user_confirm_plan", dict(plan_id=p["plan_id"], approved=False, reason="focus_changed"))
            send(ws, "execution_result", dict(plan_id=p["plan_id"], step_id=p["step_id"], ok=False,
                                              elapsed_ms=1, error_code="USER_ABORT"), env["id"])
            return
        super().respond(ws, env)


@pytest.mark.parametrize("refusals", [1, 2])
def test_replay_refocuses_on_refusal_once(client, observation, refusals):
    d = RefusingTypingDaemon(observation)
    with client.websocket_connect("/ws") as ws:
        assert d.run(client, ws)["compiled"]
        d.reset()
        d.refusals = refusals
        result = d.run(client, ws)
    dispatched = [m["payload"] for m in d.messages if m["type"] == "execute_step"]
    assert [s["action"] for s in dispatched[2:5]] == ["type", "click", "type"]
    assert dispatched[2]["plan_id"] != dispatched[3]["plan_id"]
    assert result["steps"][2]["error_code"] == "FOCUS_CHANGED"
    assert result["error"] == (None if refusals == 1 else "FOCUS_CHANGED")
    assert d.typed == ("report" if refusals == 1 else "")


@pytest.mark.parametrize("arm", [PURE, HYBRID, COMPILED])
@pytest.mark.parametrize("refusals", [1, 2])
def test_model_refocus_history_and_bound(client, observation, monkeypatch, arm, refusals):
    from handiwork_core.vlm.mock import MockProvider

    d = RefusingTypingDaemon(observation)
    d.refusals = refusals
    provider = client.app.state.service.router.provider("mock")
    script = provider.script["tasks"][EXAMPLE["task_id"]]["steps"]
    original = MockProvider.complete
    notes = []

    async def answer(self, request, model, usage):
        if "Typing was refused" in request.prompt and not notes:
            notes.append(request.prompt)
            script.insert(2, script[1])  # The model corrects its aim, then tries typing again.
        return await original(self, request, model, usage)

    monkeypatch.setattr(MockProvider, "complete", answer)
    with client.websocket_connect("/ws") as ws:
        result = d.run(client, ws, arm)
    assert len(notes) == 1 and "Nothing was typed" in notes[0]
    assert [s["action"] for s in result["steps"]][2:5] == ["type", "click", "type"]
    assert result["error"] == (None if refusals == 1 else "FOCUS_CHANGED")
    assert result["compiled"] == (arm == COMPILED and refusals == 1)


def test_backdrop_click_retried_once_after_dismissal(client, observation):
    class Backdrop(Daemon):
        intercept = False

        def act(self, p):
            if self.intercept and self.stage == 0 and not self.popup:
                self.intercept = False
                self.popup = True
                return True  # Click never reached Export.
            return super().act(p)

    d = Backdrop(observation)
    with client.websocket_connect("/ws") as ws:
        assert d.run(client, ws)["compiled"]
        d.reset()
        d.intercept = True
        result = d.run(client, ws)
    assert result["ok"], result["error"]
    assert [s["step_id"] for s in result["steps"]][:3] == ["s1", "s1_dismiss", "s1"]
    assert d.stage == 4


def test_legacy_export_miss_then_duplicate_click(client, observation):
    daemon = Daemon(observation)
    with client.websocket_connect("/ws") as ws:
        assert daemon.run(client, ws)["compiled"]

        async def restore_old_document():
            store = client.app.state.service.store
            skill, ctx, task = store.lookup(observation["bundle_id"], EXAMPLE["task_id"])
            retry = skill["steps"][0]
            assert retry["postcondition_ax_contains"] == "File name"
            miss = retry | {"step_id": "old_miss", "ax_selector": None, "postcondition_ax_contains": None}
            retry["depends_on"] = ["old_miss"]
            skill["steps"].insert(0, miss)
            store.save(skill, task, ctx)

        client.portal.call(restore_old_document)
        for expected_calls in (1, 0):
            daemon.reset()
            daemon.drift = True
            result = daemon.run(client, ws, selector_signals=["ax"])
            assert result["ok"], result["error"]
            assert [s["step_id"] for s in result["steps"]] == ["old_miss", "s2", "s3", "s4"]
            assert result["telemetry"]["vlm_calls"] == expected_calls


@pytest.mark.parametrize("confirmation", ["space", "esc", "timeout", "autopilot", "second_refusal"])
def test_runtime_return_refusal_requests_space_once(client, observation, confirmation, monkeypatch):
    from dataclasses import replace

    from handiwork_core.compiler.skill_compiler import compile_recording

    task = EXAMPLE["task_id"]

    async def store_keys():
        skill, defaults = compile_recording(
            task,
            [
                dict(seq=i, bundle_id=observation["bundle_id"], action_type="hotkey", key=key)
                for i, key in enumerate(["tab", "Enter"])
            ],
        )
        client.app.state.service.store.save(skill, task, {"defaults": defaults})

    service = client.app.state.service
    monkeypatch.setattr(service, "timeouts", replace(service.timeouts, confirm=0.3))

    class Console(Daemon):
        def snapshot(self):
            snap = super().snapshot()
            # Plan starts on a risky control. Tab moves focus to the console.
            snap["ax_tree_json"]["nodes"][1].update(
                title="Delete" if self.stage == 0 else "Console prompt", focused=True
            )
            return snap

        def respond(self, ws, env):
            p = env["payload"]
            if env["type"] == "flight_path_preview" and len(p["steps"]) == 1:
                if confirmation == "timeout":
                    self.messages.append(env)
                    return
                self.confirmation = "space" if confirmation == "second_refusal" else confirmation
            if env["type"] == "execute_step" and p.get("key") == "Enter":
                if not p["confirmed"] or confirmation == "second_refusal":
                    self.messages.append(env)
                    send(
                        ws,
                        "execution_result",
                        dict(
                            plan_id=p["plan_id"],
                            step_id=p["step_id"],
                            ok=False,
                            elapsed_ms=0,
                            error_code="DESTRUCTIVE_NOT_CONFIRMED",
                        ),
                        env["id"],
                    )
                    return
            return super().respond(ws, env)

        def act(self, p):
            self.stage += 1
            return True

    d = Console(observation)
    client.portal.call(store_keys)
    with client.websocket_connect("/ws") as ws:
        result = d.run(client, ws)
    plans = [m for m in d.messages if m["type"] == "flight_path_preview"]
    assert [[s["risk_level"] for s in m["payload"]["steps"]] for m in plans] == [
        ["caution", "caution"],
        ["destructive"],
    ]
    assert plans[0]["payload"]["plan_id"] != plans[1]["payload"]["plan_id"]
    attempts = [
        m["payload"] for m in d.messages if m["type"] == "execute_step" and m["payload"]["key"] == "Enter"
    ]
    space = confirmation in {"space", "second_refusal"}
    assert [p["confirmed"] for p in attempts] == ([False, True] if space else [False])
    assert all(p["preview_id"] == m["id"] for p, m in zip(attempts, plans, strict=False))
    assert result["error"] == {
        "esc": "USER_ABORT",
        "space": None,
        "timeout": "TIMEOUT_WAITING_FOR_USER_CONFIRM_PLAN",
    }.get(confirmation, "DESTRUCTIVE_NOT_CONFIRMED")


@pytest.mark.parametrize(
    "initial,role,ignore_select,selects,expected_error",
    [
        ("Untitled.txt", "AXTextField", False, 1, None),
        ("Untitled.txt", "AXTextField", True, 1, "POSTCONDITION_FAILED"),
        ("", "AXTextField", False, 0, None),
        ("some selected text", "AXTextArea", False, 0, None),
    ],
)
def test_learned_field_replaces_exact_value(
    client, observation, initial, role, ignore_select, selects, expected_error
):
    class SaveSheet(Daemon):
        value = "Untitled"
        selected = True

        def snapshot(self):
            snap = super().snapshot()
            for n in snap["ax_tree_json"]["nodes"]:
                if n.get("identifier") == "input-filename":
                    n.update(role=role, focused=self.stage in (2, 3), value=self.value)
            return snap

        def act(self, p):
            if p.get("key") == "a":
                assert p["modifiers"] == ["cmd"] and self.stage == 2
                self.selected = not ignore_select
                return True
            if p["action"] == "type":
                self.value = p["text"] + (".txt" if self.value.endswith(".txt") and not self.selected else "")
            return super().act(p)

    d = SaveSheet(observation)
    provider = client.app.state.service.router.provider("mock")
    provider.script["tasks"][EXAMPLE["task_id"]]["steps"][2]["text"] = "tide.txt"
    with client.websocket_connect("/ws") as ws:
        assert d.run(client, ws)["compiled"] and d.value == "tide.txt"
        d.reset()
        d.selected, d.value = False, initial
        result = d.run(client, ws)
    assert result["error"] == expected_error
    assert d.value == ("tide.txt.txt" if expected_error else "tide.txt")
    actions = [m["payload"] for m in d.messages if m["type"] == "execute_step"]
    selection = [a for a in actions if a.get("key") == "a"]
    assert len(selection) == selects
    if selection:
        p = selection[0]
        assert p["step_id"] == "s3_select_all" and actions[actions.index(p) + 1]["step_id"] == "s3"
        preview = next(m for m in d.messages if m["id"] == p["preview_id"])
        assert [s["step_id"] for s in preview["payload"]["steps"]] == ["s3_select_all"]
    if expected_error:
        assert result["steps"][-1]["error_code"] == expected_error and d.stage == 3


@pytest.mark.parametrize("misses", [1, 2])
def test_same_popup_dismissal_has_one_extra_attempt(client, observation, misses):
    class Survey(Daemon):
        misses = 0

        def act(self, p):
            if self.popup and self.misses:
                self.misses -= 1
                return True
            return super().act(p)

    d = Survey(observation)
    with client.websocket_connect("/ws") as ws:
        assert d.run(client, ws)["compiled"]
        d.reset()
        d.popup, d.misses = True, misses
        result = d.run(client, ws, selector_signals=["ax"])
    assert result["error"] == (None if misses == 1 else "DIALOG_STILL_PRESENT")
    assert result["telemetry"]["vlm_calls"] == 2
    assert [s["step_id"] for s in result["steps"]].count("s1_dismiss") == 2
