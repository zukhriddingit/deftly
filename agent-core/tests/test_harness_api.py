import asyncio
import json
import time
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import AsyncMock

import httpx
import pytest
from conftest import client_headers
from test_service import EXAMPLE, Daemon, receive, recording_started, send

from handiwork_core import runner
from handiwork_core.contracts import (
    SCHEMAS,
    AbortResponse,
    Conflict,
    Health,
    RecordedSkill,
    RecordRequest,
    RecordStarted,
    RunProgress,
    RunResult,
)
from handiwork_core.ipc import Session
from handiwork_core.main import create_app


def body(response, status, model):
    assert response.status_code == status, response.text
    return model.model_validate(response.json()).root


def approved_recording(client, ws, observation, name=None):
    with ThreadPoolExecutor(1) as pool:
        start = pool.submit(client.post, "/api/record/start", json={"name": name} if name else {})
        request = receive(ws)
        assert request["type"] == "record_control"
        assert request["payload"] == {"command": "start", "ask_consent": True}
        send(ws, "record_consent", {"approved": True, "reason": "space"}, request["id"])
        probe = receive(ws)
        assert probe["type"] == "observe_request"
        send(ws, "observation", observation, probe["id"])
        return body(start.result(timeout=5), 200, RecordStarted)


def health(client, *, run_id=None, recording=False, busy=None):
    data = body(client.get("/health"), 200, Health)
    assert data["active_run_id"] == run_id
    assert data["recording"] is recording
    assert data["busy"] is (busy if busy is not None else recording or run_id is not None)


def conflict(response, detail, *, run_id=None, recording=False):
    assert body(response, 409, Conflict) == dict(detail=detail, active_run_id=run_id, recording=recording)


def start(client, **options):
    progress = body(client.post("/api/runs", json=EXAMPLE | options), 202, RunProgress)
    assert progress["phase"] == "starting"
    assert progress["steps_done"] == 0 and progress["plan"] == []
    assert not progress["needs_space"] and not progress["abort_requested"]
    return progress["run_id"]


def finished(client, rid):
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        response = client.get(f"/api/runs/{rid}")
        if response.status_code != 202:
            return body(response, 200, RunResult)
        body(response, 202, RunProgress)
        time.sleep(0.01)
    pytest.fail(f"Run {rid} did not finish")


def until(daemon, ws, kind):
    while True:
        env = receive(ws)
        if env["type"] == kind:
            return env
        daemon.respond(ws, env)


@pytest.mark.parametrize(
    "model", [RunProgress, Conflict, AbortResponse, RecordRequest, RecordStarted, RecordedSkill]
)
def test_schema_examples(model):
    fixture = json.loads((SCHEMAS / "fixtures/run_examples.json").read_text())[model.reference.split("/")[-1]]
    assert model.model_validate(fixture).model_dump() == fixture


def test_async_replay_and_result_shape(client, observation):
    daemon = Daemon(observation)
    with client.websocket_connect("/ws") as ws:
        cold = start(client)
        daemon.pump(ws)
        learned = finished(client, cold)
        assert learned["ok"] and learned["compiled"] and learned["telemetry"]["vlm_calls"] > 0
        daemon.reset()
        warm = start(client, run_id="caller/replay")
        preview = until(daemon, ws, "flight_path_preview")
        progress = body(client.get(f"/api/runs/{warm}"), 202, RunProgress)
        assert progress["skill_id"] == learned["skill_id"]
        assert progress["phase"] == "awaiting_confirm" and not progress["needs_space"]
        daemon.respond(ws, preview)
        daemon.pump(ws)
        replay = finished(client, warm)
        assert replay["ok"] and replay["telemetry"]["vlm_calls"] == 0
        daemon.reset()
        blocking = daemon.run(client, ws)
        assert replay.keys() == blocking.keys()
        assert replay["telemetry"].keys() == blocking["telemetry"].keys()
        assert replay["steps"][0].keys() == blocking["steps"][0].keys()
        conflict(client.post("/api/runs", json=EXAMPLE | {"run_id": cold}), "RUN_ID_USED")
        conflict(client.post(f"/api/runs/{warm}/abort"), "RUN_FINISHED")
        health(client)


def test_an_autopilot_plan_still_on_screen_needs_space(client, observation, monkeypatch):
    """The daemon holds an autopilot plan for Space when its own check finds something destructive
    under a step, and does not tell the core (Gemini review). A plan on screen past the autopilot
    delay is reported as waiting for Space."""
    daemon = Daemon(observation)
    with client.websocket_connect("/ws") as ws:
        cold = start(client)
        daemon.pump(ws)
        assert finished(client, cold)["ok"]
        daemon.reset()
        warm = start(client, run_id="held-replay")
        preview = until(daemon, ws, "flight_path_preview")
        assert not body(client.get(f"/api/runs/{warm}"), 202, RunProgress)["needs_space"]
        monkeypatch.setattr(runner, "AUTOPILOT_HELD_S", 0.0)
        progress = body(client.get(f"/api/runs/{warm}"), 202, RunProgress)
        assert progress["phase"] == "awaiting_confirm" and progress["needs_space"]
        daemon.respond(ws, preview)
        daemon.pump(ws)
        assert finished(client, warm)["ok"]


@pytest.mark.parametrize("executing", [False, True])
def test_abort_and_admission(client, observation, executing):
    daemon = Daemon(observation)
    daemon.destructive = True
    daemon.confirmation = "space"
    health(client)
    with client.websocket_connect("/ws") as ws, ThreadPoolExecutor() as pool:
        ids = ["harness-one", "harness-two"]
        submissions = [pool.submit(client.post, "/api/runs", json=EXAMPLE | {"run_id": rid}) for rid in ids]
        accepted, rejected = sorted((f.result(timeout=5) for f in submissions), key=lambda r: r.status_code)
        rid = body(accepted, 202, RunProgress)["run_id"]
        conflict(rejected, "BUSY", run_id=rid)
        assert client.get(f"/api/runs/{next(other for other in ids if other != rid)}").status_code == 404
        conflict(client.post("/api/runs", json=EXAMPLE | {"run_id": rid}), "RUN_ID_USED", run_id=rid)
        conflict(client.post("/api/record/start"), "BUSY", run_id=rid)
        health(client, run_id=rid)
        preview = until(daemon, ws, "flight_path_preview")
        progress = body(client.get(f"/api/runs/{rid}"), 202, RunProgress)
        assert progress["phase"] == "awaiting_confirm" and progress["needs_space"]
        assert progress["plan"] == [
            {k: step[k] for k in ("label", "action", "risk_level")} for step in preview["payload"]["steps"]
        ]
        assert progress["plan"][0]["risk_level"] == "destructive"
        assert progress["steps_done"] == 0
        if executing:
            daemon.respond(ws, preview)
            until(daemon, ws, "execute_step")  # withhold the step ACK
            progress = body(client.get(f"/api/runs/{rid}"), 202, RunProgress)
            assert progress["phase"] == "executing" and not progress["needs_space"]
        assert body(client.post(f"/api/runs/{rid}/abort"), 202, AbortResponse) == {
            "run_id": rid,
            "abort_requested": True,
        }
        assert receive(ws)["payload"] == {"what": "flight_path"}
        assert receive(ws)["payload"] == {"state": "idle"}
        result = finished(client, rid)
        assert result["error"] == "CALLER_ABORT" and not result["ok"]
        health(client)


def test_no_daemon_or_unknown_run(client):
    for path, args in (("runs", {"json": EXAMPLE}), ("record/start", {}), ("record/stop", {})):
        response = client.post(f"/api/{path}", **args)
        assert response.status_code == 503 and response.json() == {"detail": "NO_DAEMON"}
    assert client.get("/api/runs/absent").status_code == 404
    assert client.post("/api/runs/absent/abort").status_code == 404
    health(client)


@pytest.mark.parametrize("mode", ["explain", "guide"])
def test_busy_during_daemon_invocation(client, observation, mode):
    with client.websocket_connect("/ws") as ws:
        send(ws, "user_invoke", {"mode": mode, "prompt": "Export", "cursor": observation["cursor"]})
        until(Daemon(observation), ws, "observe_request")
        health(client, busy=True)
        conflict(client.post("/api/runs", json=EXAMPLE), "BUSY")
        conflict(client.post("/api/record/start"), "BUSY")


def test_record_errors_and_private_parameters(client, observation):
    with client.websocket_connect("/ws") as ws:
        conflict(client.post("/api/record/stop"), "NOT_RECORDING")
        assert client.post("/api/record/start", json={"name": "x" * 201}).status_code == 422
        assert approved_recording(client, ws, observation) == {"recording": True, "name": None}
        health(client, recording=True)
        conflict(client.post("/api/record/start"), "BUSY", recording=True)
        conflict(client.post("/api/runs", json=EXAMPLE), "BUSY", recording=True)
        empty = client.post("/api/record/stop")
        assert empty.status_code == 422 and empty.json() == {"detail": "EMPTY_RECORDING"}
        assert receive(ws)["payload"] == {"command": "stop"}
        health(client)
        name = "Fill in the form"
        for version in (1, 2):
            if version == 1:
                approved_recording(client, ws, observation, "Draft")
            else:
                send(ws, "user_invoke", dict(mode="record_start", cursor=observation["cursor"], prompt=name))
                recording_started(ws, observation)
            health(client, recording=True)
            send(
                ws,
                "recorded_action",
                dict(seq=0, action_type="type", text="private-value", bundle_id=observation["bundle_id"]),
            )
            response = client.post("/api/record/stop", json={"name": name} if version == 1 else {})
            saved = body(response, 200, RecordedSkill)
            assert receive(ws)["payload"] == {"command": "stop"}
            assert receive(ws)["payload"] == {"state": "compiled_ready"}
            assert "private-value" not in response.text
            assert saved["name"] == name and saved["bundle_id"] == observation["bundle_id"]
            assert saved["parameters"] == ["text"] and saved["step_count"] == 1
            assert saved["version"] == version and saved["replaced"] is (version > 1)
            health(client)


def test_prompt_matching_is_opt_in(client, observation):
    daemon = Daemon(observation)
    name = "Click Export"
    with client.websocket_connect("/ws") as ws:
        approved_recording(client, ws, observation, name)
        send(
            ws,
            "recorded_action",
            dict(
                seq=1,
                action_type="click",
                bundle_id=observation["bundle_id"],
                ax_node=observation["ax_tree_json"]["nodes"][1],
                window_frame=observation["window_frame"],
                x=-415,
                y=81,
            ),
        )
        saved = body(client.post("/api/record/stop"), 200, RecordedSkill)
        assert receive(ws)["payload"] == {"command": "stop"}
        assert receive(ws)["payload"] == {"state": "compiled_ready"}
        rid = start(client, prompt=name, match_skill=True)
        daemon.pump(ws)
        replay = finished(client, rid)
        assert (
            replay["ok"] and replay["skill_id"] == saved["skill_id"] and replay["telemetry"]["vlm_calls"] == 0
        )
        daemon.reset()
        rid = start(client, prompt=name)  # default match_skill=false
        daemon.pump(ws)
        cold = finished(client, rid)
        assert cold["ok"] and cold["compiled"] and cold["telemetry"]["vlm_calls"] > 0


def test_model_and_heal_progress(client, observation):
    daemon = Daemon(observation)
    with client.websocket_connect("/ws") as ws:
        rid = start(client)
        first = until(daemon, ws, "observe_request")
        daemon.respond(ws, first)
        # The cold arm has its AX look and is fetching images for planning.
        images = until(daemon, ws, "observe_request")
        progress = body(client.get(f"/api/runs/{rid}"), 202, RunProgress)
        assert progress["phase"] == "planning" and progress["plan"] == []
        daemon.respond(ws, images)
        daemon.pump(ws)
        skill_id = finished(client, rid)["skill_id"]
        daemon.reset()
        daemon.drift = True
        rid = start(client, selector_signals=["ax"])
        while True:
            message = receive(ws)
            if message["type"] == "cursor_halo_state" and message["payload"]["state"] == "healing":
                break
            daemon.respond(ws, message)
        progress = body(client.get(f"/api/runs/{rid}"), 202, RunProgress)
        assert progress["phase"] == "healing" and progress["skill_id"] == skill_id
        assert not progress["needs_space"]
        daemon.pump(ws)
        assert finished(client, rid)["ok"]


async def test_shutdown_joins_an_outstanding_run():
    app = create_app()
    async with app.router.lifespan_context(app):
        service = app.state.service
        service.session = Session(AsyncMock())
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:18420",
            headers=client_headers(),
        ) as client:
            rid = body(await client.post("/api/runs", json=EXAMPLE), 202, RunProgress)["run_id"]
            task = service.run_task
            async with asyncio.timeout(2):
                while not service.session.pending:
                    await asyncio.sleep(0)
    assert task.done() and task.result()["run_id"] == rid
    assert task.result()["error"] == "DAEMON_DISCONNECTED"
    assert not service.busy.locked() and not service.session.pending


def test_rest_stop_waits_for_actions_still_in_transit(client, observation):
    """A REST stop has no completion reply from the daemon, so an action the daemon flushes just
    after receiving the stop must still land in the skill."""
    with client.websocket_connect("/ws") as ws, ThreadPoolExecutor(1) as pool:
        approved_recording(client, ws, observation, "Type and submit")
        send(
            ws,
            "recorded_action",
            dict(seq=0, action_type="type", text="hello", bundle_id=observation["bundle_id"]),
        )
        stopping = pool.submit(client.post, "/api/record/stop", json={})
        assert receive(ws)["payload"] == {"command": "stop"}
        send(
            ws,
            "recorded_action",
            dict(seq=1, action_type="hotkey", key="return", modifiers=[], bundle_id=observation["bundle_id"]),
        )
        saved = body(stopping.result(timeout=5), 200, RecordedSkill)
        assert saved["step_count"] == 2
        health(client)


class StubRun:
    """Just what Service.run needs: a run whose steps have all finished."""

    def __init__(self, session, finish_error=None):
        self.session, self.finish_error = session, finish_error
        self.result = {"run_id": "stub-run"}
        self.abort_requested, self.execution, self.plan, self.visible_plan = False, None, None, []

    async def perform(self, initial, interactive):
        return None

    def request_abort(self):
        self.abort_requested = True
        if self.execution is not None:
            self.execution.cancel()

    def finish(self, error=None):
        if self.finish_error:
            raise self.finish_error
        self.result.update(ok=error is None, error=error)
        return self.result


async def test_an_abort_during_cleanup_keeps_a_completed_run(monkeypatch):
    """The last step has run; abort_run lands while the overlay is being cleared."""
    monkeypatch.setenv("HANDIWORK_MEMORY", "off")
    app = create_app()
    async with app.router.lifespan_context(app):
        service = app.state.service
        session = service.session = Session(AsyncMock())
        run = StubRun(session)
        sent = session.send

        async def send(kind, payload, *args, **kwargs):
            if kind == "clear_overlay":
                run.request_abort()
            return await sent(kind, payload, *args, **kwargs)

        session.send = send
        await service.reserve(run)
        result = await service.run(run)
    assert run.abort_requested and result["ok"] and result["error"] is None
    assert not service.busy.locked()


async def test_a_detached_run_whose_result_cannot_be_stored_ends_in_an_error(monkeypatch):
    monkeypatch.setenv("HANDIWORK_MEMORY", "off")
    app = create_app()
    async with app.router.lifespan_context(app):
        service = app.state.service
        service.session = Session(AsyncMock())
        run = StubRun(service.session, finish_error=RuntimeError("disk full"))
        await service.reserve(run)
        service.run_task = asyncio.current_task()  # as POST /api/runs would have set it
        assert await service.run(run) is None
        assert not service.busy.locked() and service.active_run is None
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:18420",
            headers=client_headers(),
        ) as client:
            response = await client.get("/api/runs/stub-run")
    assert response.status_code == 500 and response.json() == {"detail": "INTERNAL_ERROR"}


def test_a_hotkey_stop_does_not_stall_an_observation(client, observation):
    """A daemon-initiated stop is handled inside the WebSocket loop. It must not wait for the lock
    that /api/observe holds while it waits for the observation that same loop delivers."""
    daemon = Daemon(observation)
    with client.websocket_connect("/ws") as ws, ThreadPoolExecutor(1) as pool:
        approved_recording(client, ws, observation, "Hotkey stop")
        send(
            ws,
            "recorded_action",
            dict(seq=0, action_type="type", text="hi", bundle_id=observation["bundle_id"]),
        )
        started = time.monotonic()
        observing = pool.submit(client.post, "/api/observe")
        request = receive(ws)
        assert request["type"] == "observe_request"
        send(ws, "user_invoke", dict(mode="record_stop", cursor=observation["cursor"], prompt=""))
        assert receive(ws)["payload"] == {"command": "stop"}
        assert receive(ws)["payload"] == {"state": "compiled_ready"}
        daemon.respond(ws, request)
        assert observing.result(timeout=10).status_code == 200
        assert time.monotonic() - started < 2
        health(client)


def test_a_second_stop_during_a_rest_stop_is_refused_without_losing_actions(client, observation):
    with client.websocket_connect("/ws") as ws, ThreadPoolExecutor(1) as pool:
        approved_recording(client, ws, observation, "Two stops")
        send(
            ws,
            "recorded_action",
            dict(seq=0, action_type="type", text="a", bundle_id=observation["bundle_id"]),
        )
        stopping = pool.submit(client.post, "/api/record/stop", json={})
        assert receive(ws)["payload"] == {"command": "stop"}
        send(ws, "user_invoke", dict(mode="record_stop", cursor=observation["cursor"], prompt=""))
        refused = receive(ws)
        assert refused["type"] == "error" and refused["payload"]["code"] == "NOT_RECORDING"
        send(
            ws,
            "recorded_action",
            dict(seq=1, action_type="hotkey", key="return", modifiers=[], bundle_id=observation["bundle_id"]),
        )
        saved = body(stopping.result(timeout=5), 200, RecordedSkill)
        assert saved["step_count"] == 2 and saved["version"] == 1
        assert receive(ws)["payload"] == {"state": "compiled_ready"}
        health(client)


def test_a_disconnect_during_a_rest_stop_saves_nothing(client, observation):
    with ThreadPoolExecutor(1) as pool:
        with client.websocket_connect("/ws") as ws:
            approved_recording(client, ws, observation, "Cut short")
            send(
                ws,
                "recorded_action",
                dict(seq=0, action_type="type", text="a", bundle_id=observation["bundle_id"]),
            )
            stopping = pool.submit(client.post, "/api/record/stop", json={})
            assert receive(ws)["payload"] == {"command": "stop"}
        response = stopping.result(timeout=5)
    assert response.status_code == 503 and response.json() == {"detail": "NO_DAEMON"}
    skills = client.get("/api/skills")
    assert skills.status_code == 200 and "Cut short" not in skills.text
    health(client)


def test_explain_still_works_during_a_recording(client, observation):
    with client.websocket_connect("/ws") as ws:
        approved_recording(client, ws, observation)
        send(
            ws, "user_invoke", {"mode": "explain", "prompt": "What is this?", "cursor": observation["cursor"]}
        )
        assert receive(ws)["payload"] == {"state": "thinking"}
        assert receive(ws)["type"] == "observe_request"


# --- the visible text /api/observe reads back ------------------------------------------------------


def text_tree(*specs):
    """Nodes from (idx, parent, role, fields) tuples."""
    return {
        "bundle_id": "com.google.Chrome",
        "ax_tree_json": {"nodes": [{"idx": i, "parent": p, "role": r} | f for i, p, r, f in specs]},
    }


def test_observe_reads_back_visible_text_but_nothing_typed_and_no_controls():
    from handiwork_core.contracts import validator
    from handiwork_core.observation import summary

    obs = text_tree(
        (0, -1, "AXWindow", {"frame": {"x": 0, "y": 0, "w": 1000, "h": 800}}),
        (1, 0, "AXToolbar", {}),
        (2, 1, "AXStaticText", {"value": "Chrome's own chrome"}),
        (3, 0, "AXWebArea", {}),
        (4, 3, "AXHeading", {"title": "Q3 sales"}),
        (5, 3, "AXGroup", {"subrole": "AXApplicationStatus"}),
        (6, 5, "AXStaticText", {"value": "Exported\u200b q3.json\n"}),
        (7, 3, "AXTextField", {"value": "typed secret"}),
        (8, 7, "AXStaticText", {"value": "typed secret"}),
        (9, 3, "AXButton", {"title": "Export"}),
        (10, 9, "AXStaticText", {"value": "Export"}),
        (11, 3, "AXTable", {}),
        (12, 11, "AXRow", {}),
        (13, 12, "AXCell", {}),
        (14, 13, "AXStaticText", {"value": "alice@example.com"}),
        (15, 3, "AXScrollArea", {"frame": {"x": 0, "y": 100, "w": 1000, "h": 200}}),
        (
            16,
            15,
            "AXStaticText",
            {"value": "Below the fold", "frame": {"x": 10, "y": 600, "w": 100, "h": 20}},
        ),
        (17, 15, "AXStaticText", {"value": "In view", "frame": {"x": 10, "y": 150, "w": 100, "h": 20}}),
        (18, 3, "AXStaticText", {"value": "Q3 sales"}),
        (19, 3, "AXStaticText", {"value": "x" * 150}),
        (20, 3, "AXStaticText", {"value": "\u202eevil\u202c"}),
        (21, 0, "AXMenuBar", {}),
        (22, 21, "AXStaticText", {"value": "File"}),
        (23, 0, "AXSheet", {}),
        (24, 23, "AXStaticText", {"value": "Replace the file?"}),
        (25, 3, "AXStaticText", {"value": "   "}),
    )
    data = summary(obs)
    # Dialog and status text first, then headings, then the rest in tree order, each once, one line each.
    assert data["text_sample"] == [
        "Exported q3.json",
        "Replace the file?",
        "Q3 sales",
        "In view",
        "x" * 99 + "…",
        "evil",
    ]
    assert next(validator("run.schema.json#/$defs/observe_summary").iter_errors(data), None) is None


def test_observe_text_follows_the_tree_by_depth_when_nodes_carry_no_parent():
    from handiwork_core.observation import summary

    nodes = [
        {"role": "AXWindow", "depth": 0},
        {"role": "AXTextArea", "depth": 1, "value": "my draft"},
        {"role": "AXStaticText", "depth": 2, "value": "my draft"},
        {"role": "AXStaticText", "depth": 1, "value": "Saved"},
    ]
    obs = {"bundle_id": "com.apple.TextEdit", "ax_tree_json": {"nodes": nodes}}
    assert summary(obs)["text_sample"] == ["Saved"]


def test_observe_text_is_capped_in_count_and_in_characters():
    from handiwork_core.observation import summary

    def native(texts):
        nodes = [{"idx": 0, "parent": -1, "role": "AXWindow"}]
        nodes += [
            {"idx": i + 1, "parent": 0, "role": "AXStaticText", "value": t} for i, t in enumerate(texts)
        ]
        return summary({"bundle_id": "com.apple.TextEdit", "ax_tree_json": {"nodes": nodes}})["text_sample"]

    assert native([f"line {i}" for i in range(30)]) == [f"line {i}" for i in range(20)]
    long = [f"{i:02d}" + "y" * 98 for i in range(20)]
    assert native(long) == long[:16]  # 16 x 100 = 1,600 characters


def test_observe_text_leaves_out_dates_steppers_lists_and_hidden_editors():
    """Gemini's fifteenth look: typed dates and numbers, chat or mail lists, and an editor marked only by
    its subrole reached the sample; so did a value of invisible characters hiding the node's title."""
    from handiwork_core.observation import summary

    obs = text_tree(
        (0, -1, "AXWindow", {}),
        (1, 0, "AXDateField", {}),
        (2, 1, "AXStaticText", {"value": "1990"}),
        (3, 0, "AXIncrementor", {}),
        (4, 3, "AXStaticText", {"value": "42"}),
        (5, 0, "AXList", {}),
        (6, 5, "AXGroup", {}),
        (7, 6, "AXStaticText", {"value": "see you at 6, love"}),
        (8, 0, "AXGroup", {"subrole": "AXSecureTextField"}),
        (9, 8, "AXStaticText", {"value": "hunter2"}),
        (10, 0, "AXOutline", {}),
        (11, 10, "AXStaticText", {"value": "Inbox (3)"}),
        (12, 0, "AXStaticText", {"value": "\u200b\u202e", "title": "Exported q3.json"}),
        (13, 0, "AXMenuButton", {}),
        (14, 13, "AXStaticText", {"value": "Work account"}),
        (15, 0, "AXSegmentedControl", {}),
        (16, 15, "AXStaticText", {"value": "Unread"}),
        (17, 0, "AXSlider", {}),
        (18, 17, "AXStaticText", {"value": "70%"}),
        (19, 0, "AXGroup", {"subrole": "AXSearchField"}),
        (20, 19, "AXStaticText", {"value": "from:boss"}),
    )
    obs["bundle_id"] = "com.apple.mail"
    assert summary(obs)["text_sample"] == ["Exported q3.json"]


def test_observe_text_treats_a_browser_as_one_before_its_page_is_in_the_tree():
    from handiwork_core.observation import summary

    obs = text_tree(
        (0, -1, "AXWindow", {}),
        (1, 0, "AXToolbar", {}),
        (2, 1, "AXStaticText", {"value": "Signed in as alice"}),
        (3, 0, "AXSheet", {}),
        (4, 3, "AXStaticText", {"value": "Leave site?"}),
    )
    assert summary(obs)["text_sample"] == ["Leave site?"]  # com.google.Chrome, no AXWebArea yet


def test_observe_text_keeps_a_list_in_a_page_alert_but_not_in_a_native_sheet():
    """Gemini's sixteenth look: the errors of a form, listed in an alert, were dropped with all lists."""
    from handiwork_core.observation import summary

    obs = text_tree(
        (0, -1, "AXWindow", {}),
        (1, 0, "AXWebArea", {}),
        (2, 1, "AXGroup", {"subrole": "AXApplicationAlert"}),
        (3, 2, "AXHeading", {"title": "Cannot export"}),
        (4, 2, "AXList", {}),
        (5, 4, "AXGroup", {}),
        (6, 5, "AXStaticText", {"value": "File name is required"}),
        (7, 1, "AXList", {}),
        (8, 7, "AXStaticText", {"value": "a message in a chat list"}),
        (9, 0, "AXSheet", {}),
        (10, 9, "AXStaticText", {"value": "Open"}),
        (11, 9, "AXList", {}),
        (12, 11, "AXStaticText", {"value": "tax-return-2026.pdf"}),
        (13, 1, "AXGroup", {"subrole": "AXApplicationAlertDialog"}),
        (14, 13, "AXList", {}),
        (15, 14, "AXStaticText", {"value": "Meeting note"}),
    )
    assert summary(obs)["text_sample"] == ["Cannot export", "File name is required", "Open", "Meeting note"]


def test_observe_text_knows_browsers_by_name_and_apples_apps_that_show_pages():
    from handiwork_core.observation import summary

    def tree(bundle_id, page):
        specs = [
            (0, -1, "AXWindow", {}),
            (1, 0, "AXToolbar", {}),
            (2, 1, "AXStaticText", {"value": "Signed in as alice"}),
            (3, 0, "AXStaticText", {"value": "Message sent"}),
        ]
        if page:
            specs += [(4, 0, "AXWebArea", {}), (5, 4, "AXStaticText", {"value": "Page text"})]
        return text_tree(*specs) | {"bundle_id": bundle_id}

    # Firefox and Slack before their page is in the tree: only chrome, so nothing.
    assert summary(tree("org.mozilla.firefox", page=False))["text_sample"] == []
    assert summary(tree("com.tinyspeck.slackmacgap", page=False))["text_sample"] == []
    # A Safari web app (Add to Dock) is Safari's.
    assert summary(tree("com.apple.Safari.WebApp.1A2B", page=False))["text_sample"] == []
    # Another app's window with a page in it counts as a browser.
    assert summary(tree("com.example.Unknown", page=True))["text_sample"] == ["Page text"]
    # Apple's Mail shows a message as a page in a native window: its own status line stays.
    assert summary(tree("com.apple.mail", page=True))["text_sample"] == [
        "Signed in as alice",
        "Message sent",
        "Page text",
    ]


@pytest.mark.parametrize("then", ["stopped", "replaced"])
def test_a_recording_stopped_while_it_starts_is_not_reported_as_running(client, then, monkeypatch):
    service = client.app.state.service
    original = type(service).probe_recording_site
    other = ("Other", {})

    async def probe_then_stop(self, session, initial=None):
        await original(self, session, initial)
        # The user's stop (or, defensively, another recording) lands while the probe goes out.
        session.recording = other if then == "replaced" else None

    monkeypatch.setattr(type(service), "probe_recording_site", probe_then_stop)
    with ThreadPoolExecutor(1) as pool:
        with client.websocket_connect("/ws") as ws:
            start = pool.submit(client.post, "/api/record/start", json={"name": "Raced"})
            control = receive(ws)
            send(ws, "record_consent", {"approved": True, "reason": "space"}, control["id"])
            declined = start.result(timeout=3)
            assert declined.status_code == 409 and declined.json() == {"detail": "RECORDING_DECLINED"}
            session = service.session
            assert session.recording is (other if then == "replaced" else None)
            session.recording = None


@pytest.mark.parametrize("reason", ["esc", "timeout", "headless", "busy", "disconnect", "no_reply"])
def test_recording_consent_refusal_clears_state(client, reason, monkeypatch):
    if reason == "no_reply":
        monkeypatch.setattr("handiwork_core.main.RECORD_CONSENT_S", 0.2)
    with ThreadPoolExecutor(1) as pool:
        with client.websocket_connect("/ws") as ws:
            start = pool.submit(client.post, "/api/record/start", json={"name": "Pending"})
            control = receive(ws)
            session = client.app.state.service.session
            assert control["payload"] == {"command": "start", "ask_consent": True}
            if reason != "no_reply":
                send(ws, "record_consent", {"approved": True, "reason": "space"})
                send(ws, "record_consent", {"approved": True, "reason": "space"}, "wrong-request")
                conflict(client.post("/api/runs", json=EXAMPLE), "BUSY")
                health(client, busy=True)
                if reason != "disconnect":
                    send(ws, "record_consent", {"approved": False, "reason": reason}, control["id"])
            if reason != "disconnect":
                assert start.result(timeout=3).status_code == 409
                if reason == "no_reply":
                    assert receive(ws)["payload"] == {"command": "stop"}
                health(client)
        declined = start.result(timeout=3)
        assert declined.status_code == 409 and declined.json() == {"detail": "RECORDING_DECLINED"}
        assert session.recording is session.requested_recording is session.recording_probe is None
        assert session.recording_site is None and not session.recording_stopping and not session.pending
        health(client)
