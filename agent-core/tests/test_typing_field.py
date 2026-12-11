"""Typing goes only into the exact element the core verified (`execute_step.field`).

Before this, a typing step carried no field: the daemon took any editable field of the window when
its expected focus was not a text field, and the same kind of field at the same place otherwise,
and that expected focus could predate the look the core accepted. Now every typing step whose field
the core verified (`Run.execute` with `verify_field`) names that field as the daemon listed it in
that look, and the daemon types only into the element that matches it (Swift: FieldIdentityTests).
"""

import copy
from types import SimpleNamespace

import pytest
from test_service import Daemon, send

from handiwork_core.compiler.skill_compiler import selector_for
from handiwork_core.contracts import CoreError, validator
from handiwork_core.grounding.hybrid_grounder import Target, move_for
from handiwork_core.observation import normalized
from handiwork_core.runner import COMPILED, FIELD_IDENTITY, HYBRID, Run, verified_field

SEARCH = {"x": 812, "y": 96, "w": 220, "h": 28}
EMAIL = {"x": 812, "y": 300, "w": 220, "h": 28}


def page(focus="search", search_id="searchField", value=None):
    """A browser page: its fields are named by a description, with no title, as Chrome names them."""
    search = {
        "idx": 2,
        "parent": 1,
        "depth": 2,
        "role": "AXTextField",
        "subrole": "AXSearchField",
        "description": "Search",
        "identifier": search_id,
        "frame": SEARCH,
        "focused": focus == "search",
    }
    if value is not None:
        search["value"] = value
    tree = [
        {
            "idx": 0,
            "parent": -1,
            "depth": 0,
            "role": "AXWindow",
            "title": "Settings",
            "frame": {"x": 0, "y": 30, "w": 1200, "h": 800},
        },
        {
            "idx": 1,
            "parent": 0,
            "depth": 1,
            "role": "AXWebArea",
            "title": "Settings",
            "frame": {"x": 0, "y": 80, "w": 1200, "h": 750},
        },
        search,
        {
            "idx": 3,
            "parent": 1,
            "depth": 2,
            "role": "AXTextField",
            "description": "Email",
            "identifier": "email",
            "frame": EMAIL,
            "focused": focus == "email",
        },
    ]
    return {
        "bundle_id": "com.google.Chrome",
        "app_name": "Google Chrome",
        "window_title": "Settings",
        "window_frame": {"x": 0, "y": 30, "w": 1200, "h": 800},
        "ax_tree_json": {"bundle_id": "com.google.Chrome", "nodes": tree, "truncated": False},
    }


SEARCH_IDENTITY = {
    "identifier": "searchField",
    "role": "AXTextField",
    "subrole": "AXSearchField",
    "title": None,
    "description": "Search",
    "frame": SEARCH,
}


def identity(node):
    return {k: node.get(k) for k in FIELD_IDENTITY}


class Screen:
    """A session in front of a page. It approves every plan, checks every message against the
    schema, and types as the daemon does: with `field`, only into the focused field whose identity
    is exactly that, else it refuses the plan as focus_changed (the session then raises
    FOCUS_CHANGED). `after_look` runs once the look is answered (focus that moves next)."""

    timeouts = SimpleNamespace(confirm=5)
    active_plan = None

    def __init__(self, obs):
        self.obs, self.sent, self.aborted, self.typed = obs, [], {}, []
        self.latest_tree = None
        self.after_look = None

    def focused(self):
        return next((n for n in self.obs["ax_tree_json"]["nodes"] if n.get("focused")), None)

    async def observe(self, include=("ax_tree",)):
        look = copy.deepcopy(self.obs)
        if self.after_look:
            self.after_look(self)
            self.after_look = None
        return look

    async def ask(self, kind, payload, reply, timeout=None, message_id=None):
        validator("ipc.schema.json").validate(dict(id="m", ts=1, type=kind, reply_to=None, payload=payload))
        self.sent.append((kind, payload))
        if kind == "flight_path_preview":
            return {"plan_id": payload["plan_id"], "approved": True, "reason": "autopilot"}
        if payload["action"] == "type":
            live = self.focused()
            if "field" in payload and (live is None or identity(live) != payload["field"]):
                self.aborted[payload["plan_id"]] = "focus_changed"
                raise CoreError("FOCUS_CHANGED")
            live["value"] = payload["text"]
            self.typed.append((live.get("identifier"), payload["text"]))
        return {"plan_id": payload["plan_id"], "step_id": payload["step_id"], "ok": True}

    def abort_error(self, plan):
        return CoreError("FOCUS_CHANGED" if self.aborted.get(plan) == "focus_changed" else "USER_ABORT")

    async def halo(self, state):
        return None


TYPE = {"step_id": "s1", "action": "type", "text": "downloads", "modifiers": [], "label": "Search settings"}


async def looked(screen, arm=COMPILED):
    run = Run(
        {"arm": arm, "task_id": "t", "prompt": "p", "autopilot": True, "max_steps": 5}, screen, None, None
    )
    run.result = {"run_id": "r", "steps": []}
    await run.refresh(["ax_tree"])
    return run


def search_field(run):
    return next(n for n in run.obs["ax_tree_json"]["nodes"] if n.get("identifier") == "searchField")


def steps(screen):
    return [p for kind, p in screen.sent if kind == "execute_step"]


# --- What the core sends -----------------------------------------------------------------------


def test_the_identity_is_the_node_as_the_daemon_listed_it_not_as_the_core_named_it():
    raw = page()
    seen = normalized(raw)
    field = seen["ax_tree_json"]["nodes"][2]
    assert field["title"] == "Search"  # the core names a browser field by its description
    assert verified_field(field, raw) == SEARCH_IDENTITY  # the daemon reads no title there
    # A raw look from another read, where that index holds another node, names nothing.
    assert verified_field(field, page(search_id="filterField")) is None
    assert verified_field(field, {}) is None
    assert verified_field({k: v for k, v in field.items() if k != "idx"}, raw) is None


async def test_a_verified_typing_step_names_its_field_and_the_message_is_valid():
    screen = Screen(page())
    run = await looked(screen)
    move = move_for(TYPE, Target(), run.obs, 1)
    await run.execute(move, "compiled", "ax", verify_field=selector_for(search_field(run), run.obs))
    (sent,) = steps(screen)
    assert sent["field"] == SEARCH_IDENTITY and sent["field"]["title"] is None
    assert screen.typed == [("searchField", "downloads")]


async def test_only_a_verified_typing_step_names_a_field():
    screen = Screen(page())
    run = await looked(screen, HYBRID)
    # A model's typing step: the core verified no field, so the daemon's own focus rules decide.
    await run.execute(move_for(TYPE, Target(), run.obs, 1), "vlm", "model")
    run.obs = normalized(screen.obs)
    run.raw_obs = screen.obs
    click = {"step_id": "s2", "action": "click", "modifiers": [], "label": "Search"}
    field = search_field(run)
    await run.execute(move_for(click, Target(912, 110, field, "ax"), run.obs, 2), "compiled", "ax")
    assert [("field" in p) for p in steps(screen)] == [False, False]


# --- Where the keys would have gone ------------------------------------------------------------


async def test_focus_that_moves_between_the_look_and_the_keystroke_types_nothing():
    """The look the core accepted showed the search box focused; then the page focused Email.
    The step names the search box, so the daemon refuses instead of typing into Email."""
    screen = Screen(page())

    def to_email(s):
        s.obs = page(focus="email")

    screen.after_look = to_email
    run = await looked(screen)
    move = move_for(TYPE, Target(), run.obs, 1)
    with pytest.raises(CoreError, match="FOCUS_CHANGED"):
        await run.execute(move, "compiled", "ax", verify_field=selector_for(search_field(run), run.obs))
    (sent,) = steps(screen)
    assert sent["field"] == SEARCH_IDENTITY and screen.typed == []
    # The run is set up to recover with a fresh preview, as for any typing the daemon refused.
    assert run.refused_typing_plan == run.plan and run.result["steps"][-1]["error_code"] == "FOCUS_CHANGED"


async def test_a_replacement_field_at_the_same_place_with_another_identifier_types_nothing():
    screen = Screen(page())

    def replace_search(s):
        s.obs = page(search_id="filterField")

    screen.after_look = replace_search
    run = await looked(screen)
    with pytest.raises(CoreError, match="FOCUS_CHANGED"):
        await run.execute(
            move_for(TYPE, Target(), run.obs, 1),
            "compiled",
            "ax",
            verify_field=selector_for(search_field(run), run.obs),
        )
    assert screen.typed == []


async def test_a_look_that_cannot_name_the_verified_node_sends_no_typing():
    screen = Screen(page())
    run = await looked(screen)
    selector = selector_for(search_field(run), run.obs)
    run.raw_obs = page(search_id="filterField")  # not the look the field was verified in
    with pytest.raises(CoreError, match="FOCUS_CHANGED"):
        await run.execute(move_for(TYPE, Target(), run.obs, 1), "compiled", "ax", verify_field=selector)
    assert steps(screen) == []


# --- End to end: learn, then replay over the WebSocket ------------------------------------------


class Exporter(Daemon):
    """test_service's exporter with its file name field named as a browser names one (a description,
    no title), reporting focus once clicked and showing what was typed. It types as the real daemon
    does with `field`, and refuses a typing step whose field is not the focused one as focus_changed.
    With `steal`, the moment a typing step arrives, a search box has taken the focus (once)."""

    def reset(self):
        super().reset()
        self.fields, self.into, self.steal, self.stolen, self.refocused = [], [], False, False, 0

    def snapshot(self):
        obs = super().snapshot()
        tree = obs["ax_tree_json"]["nodes"]
        for n in tree:
            if n.get("identifier") == "input-filename":
                n.pop("title", None)
                n["description"] = "File name"
                n["focused"] = self.focused and not self.stolen
                if self.typed:
                    n["value"] = self.typed
        if self.stolen:
            tree.append(
                dict(
                    idx=9,
                    parent=0,
                    depth=1,
                    role="AXTextField",
                    description="Search",
                    identifier="search",
                    frame={"x": -300, "y": 40, "w": 120, "h": 22},
                    focused=True,
                )
            )
        return obs

    def focused_node(self):
        return next((n for n in self.snapshot()["ax_tree_json"]["nodes"] if n.get("focused")), None)

    def act(self, p):
        if p["action"] == "click" and self.stage == 2:
            # A refocus: the replay clicks the file name field again.
            hit = next(
                n for n in self.snapshot()["ax_tree_json"]["nodes"] if n.get("identifier") == "input-filename"
            )
            f = hit["frame"]
            if f["x"] <= p["x"] <= f["x"] + f["w"] and f["y"] <= p["y"] <= f["y"] + f["h"]:
                self.stolen, self.focused = False, True
                self.refocused += 1
                return True
        return super().act(p)

    def respond(self, ws, env):
        p = env["payload"]
        if env["type"] == "execute_step" and p["action"] == "type":
            self.fields.append(p.get("field"))
            if self.steal and not self.refocused:
                self.stolen = True
            live = self.focused_node()
            if "field" in p and (live is None or identity(live) != p["field"]):
                self.messages.append(env)
                self.into.append(None)
                send(
                    ws,
                    "user_confirm_plan",
                    dict(plan_id=p["plan_id"], approved=False, reason="focus_changed"),
                )
                send(
                    ws,
                    "execution_result",
                    dict(
                        plan_id=p["plan_id"],
                        step_id=p["step_id"],
                        ok=False,
                        error_code="USER_ABORT",
                        elapsed_ms=3,
                    ),
                    env["id"],
                )
                return
            self.into.append((live or {}).get("identifier"))
        super().respond(ws, env)


FILE_NAME = {
    "identifier": "input-filename",
    "role": "AXTextField",
    "subrole": None,
    "title": None,
    "description": "File name",
    "frame": {"x": -460, "y": 105, "w": 200, "h": 30},
}


def test_a_replay_names_the_field_it_verified_and_types_only_there(client, observation):
    d = Exporter(observation)
    with client.websocket_connect("/ws") as ws:
        learned = d.run(client, ws)
        assert learned["ok"] and learned["compiled"]
        assert d.fields == [None]  # the model's typing step: no verified field
        d.reset()
        replay = d.run(client, ws, selector_signals=["ax"], parameters={"filename": "updated"})
        assert replay["ok"] and replay["telemetry"]["vlm_calls"] == 0 and d.typed == "updated"
        assert d.fields == [FILE_NAME] and d.into == ["input-filename"]


def test_a_replay_whose_field_lost_focus_after_its_look_types_nowhere_else(client, observation):
    d = Exporter(observation)
    with client.websocket_connect("/ws") as ws:
        assert d.run(client, ws)["ok"]
        d.reset()
        d.steal = True
        result = d.run(client, ws, selector_signals=["ax"], parameters={"filename": "updated"})
        # The first typing step named the file name field; the search box had the focus, so the
        # daemon refused it. Nothing was typed into the search box.
        assert d.fields[0] == FILE_NAME and d.into[0] is None
        assert "search" not in d.into
        # The replay then put the caret back in the file name field and typed there.
        assert result["ok"] and d.refocused == 1 and d.into[-1] == "input-filename" and d.typed == "updated"
