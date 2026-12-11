import json

import pytest
from test_service import Daemon, receive, send

from handiwork_core.contracts import SCHEMAS, Envelope
from handiwork_core.mood import FRUSTRATED_OFF, FRUSTRATED_ON, StuckTracker, help_only
from handiwork_core.vlm.mock import MockProvider

SECRET = "private-pressed-field-contents"
EXAMPLE = next(
    e["envelope"]
    for e in json.loads((SCHEMAS / "fixtures/ipc_examples.json").read_text())
    if e["envelope"]["type"] == "cursor_context_tick"
)
PAY = {"role": "AXButton", "title": "", "description": "Pay", "enabled": False, "value": SECRET}


def tick(score, signal=None, **extra):
    payload = EXAMPLE["payload"] | {"frustration_score": score} | extra
    if signal:
        payload["frustration_signals"] = dict.fromkeys(payload["frustration_signals"], 0) | {signal: 1.0}
    else:
        del payload["frustration_signals"]
        payload.pop("pressed_node", None)
    return Envelope.model_validate(EXAMPLE | {"payload": payload}).root["payload"]


def test_hysteresis_and_revisits():
    assert (FRUSTRATED_ON, FRUSTRATED_OFF) == (0.75, 0.60)
    tracker = StuckTracker()
    app = EXAMPLE["payload"]["bundle_id"]
    for t, (score, name) in enumerate(
        [
            (0.74, "Outside"),
            (0.75, "Billing"),
            (0.60, "Billing"),
            (0.73, "Plans"),
            (0.64, "Billing"),
        ]
    ):
        tracker.update(tick(score, "hover", ax_node_under_cursor={"role": "AXTab", "title": name}), t)
        assert tracker.frustrated == (t >= 1)
    episode = tracker.recent(app, 4)
    assert episode.start == 1 and episode.end is None and episode.kind == "lost"
    assert episode.context(4)["most_visited"] == [
        {"role": "AXTab", "name": "Billing", "visits": 2},
        {"role": "AXTab", "name": "Plans", "visits": 1},
    ]
    tracker.update(tick(0.59), 5)
    assert episode.end == 5 and not tracker.frustrated
    assert tracker.recent(app, 35) is episode and tracker.recent(app, 35.01) is None
    assert tracker.recent("another.app", 5) is None


@pytest.mark.parametrize(
    "signal,kind",
    [
        ("undo", "frustrated"),
        ("repeat_press", "frustrated"),
        ("blocked_press", "blocked"),
        ("hover", "lost"),
        ("app_switch", "lost"),
        (None, "unknown"),
    ],
)
def test_signals_and_legacy_ticks(signal, kind):
    tracker = StuckTracker()
    tracker.update(tick(0.9, signal), 0)
    assert tracker.open.kind == kind and tracker.open.dominant == signal


def test_app_switch_does_not_copy_pressed_control():
    tracker = StuckTracker()
    tracker.update(tick(0.9, "blocked_press", pressed_node=PAY), 0)
    first = tracker.open
    assert SECRET not in repr(tracker.__dict__) + repr(first)
    tracker.update(tick(0.8, "app_switch", bundle_id="other", pressed_node=PAY), 1)
    assert first.end == 1 and tracker.open.pressed is None
    assert tracker.recent(first.bundle_id, 2) is first
    assert "Pay" not in str(tracker.open.context(2))
    assert first.context(3)["seconds_ago"] == 2


@pytest.mark.parametrize("prompt", ["", "?", " Help! ", "what now?", "stuck"])
def test_help_only(prompt):
    assert help_only(prompt) and not help_only("Help me export the invoice")


@pytest.mark.parametrize(
    "mode,prompt",
    [("explain", "What is this?"), ("guide", ""), ("guide", "Find the invoice"), ("act", "Export report")],
)
@pytest.mark.parametrize("state", ["calm", "open", "ended"])
def test_invoke_and_memory(client, observation, answer, monkeypatch, tmp_path, mode, prompt, state):
    path = tmp_path / "events.jsonl"
    monkeypatch.setenv("HANDIWORK_EVENT_LOG", str(path))
    requests = []
    daemon = Daemon(observation)

    async def complete(self, request, model, usage):
        requests.append(request)
        if mode == "explain":
            return json.dumps({"title": "Pay", "body": "Check required fields.", "confidence": 0.9})
        if request.context["steps_completed"]:
            return json.dumps(answer | {"done": True, "action": None})
        return json.dumps(answer)

    monkeypatch.setattr(MockProvider, "complete", complete)
    with client.websocket_connect("/ws") as ws:
        send(
            ws,
            "cursor_context_tick",
            tick(
                0.75 if state != "calm" else 0.74,
                "blocked_press",
                bundle_id=observation["bundle_id"],
                pressed_node=PAY,
            ),
        )
        if state != "calm":
            assert receive(ws)["payload"] == {"state": "frustrated"}
        if state == "ended":
            send(ws, "cursor_context_tick", tick(0.59, bundle_id=observation["bundle_id"]))
            assert receive(ws)["payload"] == {"state": "idle"}
        send(
            ws,
            "user_invoke",
            dict(
                mode=mode,
                prompt=prompt,
                cursor=observation["cursor"],
                observation=observation,
                autopilot=True,
            ),
        )
        daemon.pump(ws)
    assert requests
    first = requests[0]
    assert first.context["intent"] == (
        "Help the user get past where they seem stuck."
        if mode == "guide" and not prompt and state != "calm"
        else prompt
    )
    assert ("Where the user seemed stuck" in first.prompt) == (state != "calm")
    assert ("what the disabled control" in first.system) == (state != "calm" and mode == "explain")
    if state != "calm":
        assert '"name": "Pay"' in first.prompt
    assert SECRET not in str([(r.system, r.prompt, r.context) for r in requests])
    if mode == "act":
        assert len(requests) == 2 and "Where the user seemed stuck" not in requests[1].prompt
        assert [
            m["type"] for m in daemon.messages if m["type"] in ("flight_path_preview", "execute_step")
        ] == ["flight_path_preview", "execute_step"]
        memory = client.get("/api/memory").json()
        assert SECRET not in str(memory)
        (habit,) = memory["user_habits"]
        (episode,) = memory["episodes"]
        if state == "open":
            assert habit["habit_rule"] == episode["mistakes_or_quirks"]
            assert "“Pay” (disabled) and finished with “Export”" in habit["habit_rule"]
        else:
            assert episode["mistakes_or_quirks"] == "" and "finishes in this app" in habit["habit_rule"]
    else:
        assert any(
            m["type"] == ("hud_tooltip" if mode == "explain" else "ghost_guide_step") for m in daemon.messages
        )
    logged = path.read_text() if path.exists() else ""
    assert SECRET not in logged
    used = [
        event for line in logged.splitlines() if (event := json.loads(line))["event"] == "stuck_context_used"
    ]
    assert len(used) == int(state != "calm")
    if used:
        assert used[0]["kind"] == "blocked" and "Pay" in used[0]["element_names"]
        assert used[0].get("run_id") if mode == "act" else used[0]["invoke"] == mode


def test_legacy_ticks_only_emit_halo_crossings(client):
    with client.websocket_connect("/ws") as ws:
        for score in (0.70, 0.75, 0.65, 0.60, 0.59):
            send(ws, "cursor_context_tick", tick(score))
        # The following request is an ordered barrier on the WebSocket receive loop.
        send(ws, "user_invoke", {"mode": "record_stop", "prompt": "", "cursor": {"x": 0, "y": 0}})
        assert receive(ws)["payload"] == {"state": "frustrated"}
        assert receive(ws)["payload"] == {"state": "idle"}
        assert receive(ws)["payload"]["code"] == "NOT_RECORDING"


@pytest.mark.parametrize("mid_run", [True, False])
def test_rest_does_not_use_stuck_prompts_and_remembers_task_overlap(
    client, observation, monkeypatch, mid_run
):
    requests = []
    original_complete = MockProvider.complete

    async def capture(self, request, model, usage):
        requests.append(request.prompt)
        return await original_complete(self, request, model, usage)

    monkeypatch.setattr(MockProvider, "complete", capture)
    high = tick(1, "blocked_press", bundle_id=observation["bundle_id"], pressed_node=PAY)
    low = tick(0.5, bundle_id=observation["bundle_id"])
    d = Daemon(observation)
    respond = d.respond

    def during_execution(ws, env):
        if mid_run and env["type"] == "execute_step" and d.stage == 0:
            send(ws, "cursor_context_tick", high)
            send(ws, "cursor_context_tick", low)
        respond(ws, env)

    d.respond = during_execution
    with client.websocket_connect("/ws") as ws:
        if not mid_run:
            send(ws, "cursor_context_tick", high)
            assert receive(ws)["payload"] == {"state": "frustrated"}
        result = d.run(client, ws)
        assert result["ok"]
    assert requests and all("Where the user seemed stuck" not in prompt for prompt in requests)
    memory = client.get("/api/memory").json()
    line = memory["episodes"][0]["mistakes_or_quirks"]
    assert "“Pay” (disabled)" in line and "finished with" in line
    assert memory["user_habits"][0]["habit_rule"] == line
    assert SECRET not in str(memory)


def test_explain_disabled_hover_and_lost_memory(observation):
    from handiwork_core.grounding.prompting import render_request
    from handiwork_core.runner import HYBRID

    tracker = StuckTracker()
    for now, (name, enabled) in enumerate(
        [("Billing", True), ("Plans", True), ("Billing", True), ("Plans", False)]
    ):
        tracker.update(
            tick(
                0.9,
                "hover",
                ax_node_under_cursor={
                    "role": "AXTab",
                    "description": name,
                    "enabled": enabled,
                    "value": SECRET,
                },
            ),
            now,
        )
    episode = tracker.open
    assert episode.context(5)["duration_seconds"] == 5
    request = render_request(
        {"arm": HYBRID, "prompt": "What now?", "task_id": "billing"},
        observation,
        [],
        [],
        "explain",
        0,
        stuck=episode.context(5),
    )
    assert "what the disabled control" in request.system
    line = episode.memory_line("Choose a plan", [{"action": "type", "label": SECRET, "ok": True}], True)
    assert "returning to “Billing” and “Plans”" in line
    assert SECRET not in request.prompt + line
