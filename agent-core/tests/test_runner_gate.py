"""The safety gate must judge Return the same way in every arm."""

import json

import pytest

from handiwork_core.contracts import CoreError
from handiwork_core.grounding.hybrid_grounder import Target, move_for
from handiwork_core.runner import PURE, Run

FRAME = {"x": -1400, "y": 40, "w": 1200, "h": 880}


def tree(focused_title):
    return {
        "bundle_id": "com.example.app",
        "nodes": [
            {"idx": 0, "parent": -1, "depth": 0, "role": "AXWindow", "title": "Form", "frame": FRAME},
            {
                "idx": 1,
                "parent": 0,
                "depth": 1,
                "role": "AXTextField",
                "title": focused_title,
                "focused": True,
                "frame": {"x": -1300, "y": 200, "w": 240, "h": 32},
            },
        ],
        "truncated": False,
    }


class Session:
    def __init__(self, ax_tree, bundle="com.example.app"):
        self.ax_tree = ax_tree
        self.bundle = bundle
        self.calls = []
        self.latest_tree = None
        self.aborted = {}  # plan id -> reason, as the real session records Esc and the like

    async def observe(self, include=("ax_tree", "window", "crop")):
        self.calls.append(list(include))
        return {
            "bundle_id": self.bundle,
            "cursor": {"x": 0, "y": 0},
            "screen_scale": 2,
            "ax_tree_json": self.ax_tree,
        }


def pure_run(session):
    options = {"arm": PURE, "task_id": "t", "prompt": "p", "autopilot": True, "max_steps": 5}
    run = Run(options, session, None, None)
    run.bundle = "com.example.app"
    # What the pure-vision arm holds after observing: an image, and no tree.
    run.obs = {
        "bundle_id": "com.example.app",
        "app_name": "Example",
        "window_frame": FRAME,
        "window_b64": "aGk=",
        "ax_tree_json": None,
    }
    return run


def risk(run, answer):
    step = answer | {"step_id": "s1"}
    return move_for(step, Target(), run.obs, 1).preview["risk_level"]


RETURN = {"action": "hotkey", "key": "Return", "modifiers": [], "label": "Submit"}


async def test_return_fetches_the_tree_for_the_gate_only():
    session = Session(tree("File name"))
    run = pure_run(session)
    assert risk(run, RETURN | {"label": "Confirm"}) == "destructive"  # no tree: unknown focus
    await run.focus_for_gate(RETURN | {"label": "Confirm"})
    assert session.calls == [["ax_tree"]]
    assert run.obs["window_b64"] == "aGk="  # the image the model saw is kept
    assert risk(run, RETURN | {"label": "Confirm"}) == "caution"


async def test_return_on_a_risky_field_is_still_destructive():
    session = Session(tree("Delete account"))
    run = pure_run(session)
    await run.focus_for_gate(RETURN | {"label": "Confirm"})
    assert risk(run, RETURN | {"label": "Confirm"}) == "destructive"


async def test_other_actions_do_not_pay_for_a_tree():
    session = Session(tree("File name"))
    run = pure_run(session)
    await run.focus_for_gate({"action": "click", "key": None})
    await run.focus_for_gate({"action": "hotkey", "key": "s", "modifiers": ["cmd"]})
    assert session.calls == []


async def test_no_tree_from_the_daemon_stays_conservative():
    session = Session(None)
    run = pure_run(session)
    await run.focus_for_gate(RETURN | {"label": "Confirm"})
    assert risk(run, RETURN | {"label": "Confirm"}) == "destructive"


async def test_a_different_frontmost_app_stops_the_run(tmp_path, monkeypatch):
    log = tmp_path / "events.jsonl"
    monkeypatch.setenv("HANDIWORK_EVENT_LOG", str(log))
    run = pure_run(Session(tree("File name"), bundle="com.other.app"))
    with pytest.raises(CoreError, match="FRONTMOST_APP_CHANGED"):
        await run.focus_for_gate(RETURN)
    # The log names the app that took the front, so a stopped run can be explained later.
    event = json.loads(log.read_text().splitlines()[-1])
    assert event["event"] == "frontmost_changed" and event["found"] == "com.other.app"
    assert event["expected"] == run.bundle


class WaitingRouter:
    """Answers "not done, no action" a few times, then "done"."""

    mode = "anthropic"

    def __init__(self, waits):
        self.waits = waits
        self.calls = 0

    async def call(self, request, model=None):
        from handiwork_core.vlm.provider import Reply

        self.calls += 1
        if request.context["purpose"] == "verify_goal":
            # After the third wait the goal check decides (shotcut-trim-sonnet-7); here: not yet.
            self.goal_checks = getattr(self, "goal_checks", 0) + 1
            return Reply({"observation": "The Export sheet is still opening.", "goal_achieved": False})
        done = self.calls > self.waits
        answer = dict(
            observation="The Export sheet is still opening.", remaining_steps=[], done=done, dismiss=False,
            action=None, label=None, ax_id=None, x=None, y=None, text=None, key=None, modifiers=[],
            dx=None, dy=None, risk_level="safe",
        )
        return Reply(answer)


class ScreenshotSession(Session):
    async def observe(self, include=("window",)):
        image = {"window_b64": "aGk=", "window_frame": FRAME, "app_name": "Example"}
        return await super().observe(include) | image


@pytest.mark.parametrize("waits", [1, 2])
async def test_a_model_with_nothing_to_do_yet_looks_again(monkeypatch, waits):
    monkeypatch.setattr("asyncio.sleep", _no_sleep)
    session = ScreenshotSession(None)
    run = pure_run(session)
    run.router = WaitingRouter(waits)
    await run.model_loop()
    assert run.router.calls == waits + 1 and len(session.calls) == waits
    assert session.calls[0] == ["window"]  # the pure-vision arm still sees only the screenshot
    # The model is told once that the next screenshot is current, so it stops waiting on a miss.
    from handiwork_core.grounding.prompting import history_lines
    from handiwork_core.runner import LOOKED_AGAIN

    assert run.history.count(LOOKED_AGAIN) == 1 and LOOKED_AGAIN in list(history_lines(run.history))


async def test_waiting_is_bounded(monkeypatch):
    monkeypatch.setattr("asyncio.sleep", _no_sleep)
    run = pure_run(ScreenshotSession(None))
    run.router = WaitingRouter(10)
    with pytest.raises(CoreError, match="INVALID_MODEL_ACTION"):
        await run.model_loop()
    assert run.router.calls == 4 and run.router.goal_checks == 1  # three waits, then the goal check


async def _no_sleep(_):
    return None


class MixedUnitsRouter:
    """Answers a click with x as a fraction and y in pixels `bad` times, then "done"."""

    mode = "anthropic"

    def __init__(self, bad):
        self.bad = bad
        self.calls = 0

    async def call(self, request, model=None):
        from handiwork_core.vlm.provider import Reply

        self.calls += 1
        done = self.calls > self.bad
        answer = dict(
            observation="A Save button.", remaining_steps=[], done=done, dismiss=False,
            action=None if done else "click", label="Save", ax_id=None, x=None if done else 0.475,
            y=None if done else 283.0, text=None, key=None, modifiers=[], dx=None, dy=None,
            risk_level="safe",
        )
        return Reply(answer)


async def test_a_point_in_mixed_units_is_asked_again_once(monkeypatch):
    monkeypatch.setattr("asyncio.sleep", _no_sleep)
    session = ScreenshotSession(None)
    run = pure_run(session)
    run.router = MixedUnitsRouter(1)
    await run.model_loop()
    assert run.router.calls == 2 and run.result["steps"] == []  # nothing was clicked

    run = pure_run(ScreenshotSession(None))
    run.router = MixedUnitsRouter(2)
    with pytest.raises(CoreError, match="INVALID_MODEL_POINT"):
        await run.model_loop()
    assert run.router.calls == 2 and run.result["steps"] == []


class EmptyScrollRouter(MixedUnitsRouter):
    """Answers a scroll with no distance `bad` times, then "done" (Dock autohide, full-haiku-25)."""

    async def call(self, request, model=None):
        from handiwork_core.vlm.provider import Reply

        self.calls += 1
        done = self.calls > self.bad
        answer = dict(
            observation="The sidebar.", remaining_steps=[], done=done, dismiss=False,
            action=None if done else "scroll", label="Sidebar", ax_id=None, x=None if done else 0.15,
            y=None if done else 0.4, text=None, key=None, modifiers=[], dx=None, dy=None if done else 0,
            risk_level="safe",
        )
        return Reply(answer)


async def test_a_scroll_with_no_distance_is_asked_again_once(monkeypatch):
    from handiwork_core.grounding.prompting import history_lines
    from handiwork_core.runner import SCROLL_WITHOUT_DISTANCE

    monkeypatch.setattr("asyncio.sleep", _no_sleep)
    run = pure_run(ScreenshotSession(None))
    run.router = EmptyScrollRouter(1)
    await run.model_loop()
    assert run.router.calls == 2 and run.result["steps"] == []  # nothing was sent to the daemon
    assert SCROLL_WITHOUT_DISTANCE in list(history_lines(run.history))

    run = pure_run(ScreenshotSession(None))
    run.router = EmptyScrollRouter(2)
    with pytest.raises(CoreError, match="INVALID_MODEL_SCROLL"):
        await run.model_loop()
    assert run.result["steps"] == []


class SlowOnceRouter(WaitingRouter):
    """Times out on the listed call numbers, otherwise answers "done"."""

    def __init__(self, slow):
        super().__init__(0)
        self.slow = set(slow)

    async def call(self, request, model=None):
        from handiwork_core.vlm.provider import Reply

        reply = await super().call(request, model)
        return Reply(None, error="MODEL_TIMEOUT") if self.calls in self.slow else reply


async def test_one_timed_out_model_call_is_asked_again(monkeypatch):
    monkeypatch.setattr("asyncio.sleep", _no_sleep)
    run = pure_run(ScreenshotSession(None))
    run.router = SlowOnceRouter({1})
    await run.model_loop()
    assert run.router.calls == 2 and run.timeout_retries == 1


async def test_timeout_retries_are_bounded(monkeypatch):
    monkeypatch.setattr("asyncio.sleep", _no_sleep)
    run = pure_run(ScreenshotSession(None))
    run.router = SlowOnceRouter({1, 2})  # the retry times out as well
    with pytest.raises(CoreError, match="MODEL_TIMEOUT"):
        await run.model_loop()
    assert run.router.calls == 2
    run.router = SlowOnceRouter({1, 3})
    run.timeout_retries = 2  # this run already used its two retries
    with pytest.raises(CoreError, match="MODEL_TIMEOUT"):
        await run.model_loop()
    assert run.router.calls == 1


def test_model_turn_after_a_step_says_thinking_again():
    """After a step ran (halo "executing"), the next model turn sets the halo back to "thinking"."""
    import asyncio

    sent = []

    class Session:
        async def halo(self, state):
            sent.append(state)

    runner = Run.__new__(Run)
    runner.session = Session()
    runner.halo_state = "executing"

    async def fake_model_body():
        # Only the halo part of Runner.model runs; stop before it renders a request.
        try:
            await Run.model(runner)
        except AttributeError:
            pass

    asyncio.run(fake_model_body())
    assert sent == ["thinking"]
    assert runner.halo_state == "thinking"
