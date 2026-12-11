"""Chrome Settings AX controls and their ancestry, trimmed from chrome-narrow-evidence/dumps.

folded comes from run-20261127-761e18fa42-01. The other trees are from calls 1–4 of
run-20261127-d45d61604a. Only the open drawer is simulated: the failed VM never opened it.
"""

import copy
import json
from pathlib import Path

import pytest
from test_service import Daemon

from handiwork_core.grounding.hybrid_grounder import center, table
from handiwork_core.vlm.mock import MockProvider

TREES = json.loads((Path(__file__).parent / "fixtures/chrome-settings-reveal.json").read_text())
ASK = "Ask where to save each file before downloading"
TASK = "dense_chrome_download_prompt"


class Chrome(Daemon):
    narrow = False
    opens = True
    proposed = "Main menu"
    healed = "Search settings"  # what a step repair answers, as the model did in fix-1
    stuck = False  # the Settings… click is acknowledged but changes nothing
    renumber = False  # the open drawer comes with another window's number
    border = False  # a look with a picture reports the captured frame, a point off the tree's
    include = ()

    def reset(self):
        super().reset()
        self.drawer = False

    def snapshot(self):
        key = ["chrome", "settings", "downloads", "ask", "ask"][self.stage]
        if self.narrow and self.stage == 2:
            key = "folded"
        tree = copy.deepcopy(TREES[key])
        if key == "folded" and self.drawer:
            # Keep the wide item's role, id and title but change its position and ancestors.
            web = next(n for n in tree if n["role"] == "AXWebArea")
            tree.append(TREES["downloads"][-1] | {
                "parent": web["idx"], "depth": web["depth"] + 1,
                "frame": {"x": 20, "y": 280, "w": 180, "h": 40},
            })
        if key == "ask":
            tree[-1]["value"] = str(int(self.stage == 4))
            if self.narrow:
                tree[-1]["frame"]["x"] = 650
        self.tree_now = tree
        width, height = (760, 640) if self.narrow else (1024, 678)
        return self.obs | dict(
            bundle_id="com.google.Chrome", app_name="Google Chrome",
            # One site throughout: these tests are about revealing and repairing (test_release
            # covers sites), and a skill with no site would wait for Space in a browser.
            page_origin="chrome://settings",
            window_title="Settings - Google Chrome" if self.stage >= 2 else "DevTools probe - Google Chrome",
            window_frame={"x": 0, "y": 30, "w": width, "h": height},
            ax_tree_json={"bundle_id": "com.google.Chrome", "truncated": False, "nodes": tree},
        ) | ({"window_number": 8 if self.drawer else 7} if self.renumber else {}) | self.bordered(
            width, height
        )

    def bordered(self, width, height):
        if not self.border:
            return {}
        tree = {"x": 0, "y": 30, "w": width, "h": height}
        frame = {"x": -1, "y": 29, "w": width + 2, "h": height + 2} if "window" in self.include else tree
        return {"window_frame": frame, "ax_tree_json": {"bundle_id": "com.google.Chrome", "truncated": False,
                                                        "nodes": self.tree_now, "window_frame": tree}}

    def respond(self, ws, env):
        if env["type"] == "observe_request":
            self.include = tuple(env["payload"].get("include") or ())
        return super().respond(ws, env)

    def act(self, p):
        expected = ["Chrome", "Settings…", "Downloads", ASK][self.stage]
        folded = self.narrow and self.stage == 2 and not self.drawer
        name = "Main menu" if folded else expected
        if not any(n.get("title") == name and center(n["frame"]) == (p["x"], p["y"])
                   for n in table(self.snapshot()).values()):
            return False
        if folded:
            self.drawer = self.opens
        elif not (self.stuck and expected == "Settings…"):
            self.stage += 1
        return True


@pytest.fixture
def chrome(client, observation, monkeypatch, answer, tmp_path):
    daemon = Chrome(observation)
    daemon.log = tmp_path / "events.jsonl"
    monkeypatch.setenv("HANDIWORK_EVENT_LOG", str(daemon.log))
    monkeypatch.setenv("HANDIWORK_MEMORY", "off")

    async def complete(provider, request, model, usage):
        ctx = request.context
        if ctx["purpose"] == "reveal":
            assert "Settings…" in request.prompt and '"Downloads" is not on screen' in request.prompt
            label = daemon.proposed
        elif ctx["purpose"] == "heal":
            label = daemon.healed
        else:
            assert ctx["purpose"] == "next_action"
            if daemon.stage == 4:
                return json.dumps(answer | {"done": True, "action": None})
            label = ["Chrome", "Settings…", "Downloads", ASK][daemon.stage]
        mark = next(i for i, n in table(ctx["observation"]).items() if n.get("title") == label)
        return json.dumps(answer | {"label": label, "ax_id": mark})

    monkeypatch.setattr(MockProvider, "complete", complete)
    with client.websocket_connect("/ws") as ws:
        def run():
            daemon.reset()
            return daemon.run(client, ws, task_id=TASK, prompt="Open Downloads and enable " + ASK,
                              selector_signals=["ax"])
        daemon.play = run
        yield daemon


def context(client):
    return client.portal.call(client.app.state.service.store.lookup, "com.google.Chrome", TASK)[1]


def events(chrome, name):
    return [e for line in chrome.log.read_text().splitlines() if (e := json.loads(line))["event"] == name]


def test_narrow_replay_learns_then_reuses_reveal(chrome, client):
    assert chrome.play()["compiled"]
    chrome.narrow = True
    for calls in (1, 0):
        result = chrome.play()
        assert result["ok"], result
        assert chrome.stage == 4
        assert result["telemetry"]["vlm_calls"] == result["telemetry"]["heals"] == calls
        assert result["telemetry"]["healed_automatically"] is bool(calls)
        assert [(s["step_id"], s["resolved_by"]) for s in result["steps"]] == [
            (k, "ax") for k in ("s1", "s2", "s2_reveal", "s3", "s4")
        ]
        saved = context(client)["reveals"]["s2"]
        assert saved["ax_selector"]["identifier"] == "menuButton" and saved["visual_anchor_phash"]
    assert [e["worked"] for e in events(chrome, "reveal")] == [True, True]


def test_reveal_rejects_search_settings(chrome, client):
    """Not a reveal: the ordinary repair of the step decides, and refuses the other route too."""
    assert chrome.play()["compiled"]
    chrome.narrow = True
    chrome.proposed = "Search settings"
    result = chrome.play()
    assert result["error"] == "HEAL_ACTION_CHANGED" and result["telemetry"]["vlm_calls"] == 2
    assert [s["step_id"] for s in result["steps"]] == ["s1", "s2"]
    assert [e["purpose"] for e in events(chrome, "model")][-2:] == ["reveal", "heal"]
    assert [e["check"] for e in events(chrome, "heal_rejected")][-2] == "reveal_control"
    assert "reveals" not in context(client)


def test_a_click_that_changed_nothing_gets_the_ordinary_repair(chrome, client):
    """Every app's menu bar offers an opener, so only a changed screen may ask for a reveal."""
    assert chrome.play()["compiled"]
    chrome.narrow, chrome.stuck, chrome.healed = True, True, "Settings…"
    result = chrome.play()
    assert not result["ok"]
    purposes = [e["purpose"] for e in events(chrome, "model")][5:]
    assert purposes and "reveal" not in purposes and "heal" in purposes
    assert not events(chrome, "reveal") and "reveals" not in context(client)


def test_ineffective_reveal_fails_after_one_click(chrome, client):
    assert chrome.play()["compiled"]
    chrome.narrow, chrome.opens = True, False
    result = chrome.play()
    assert result["error"] == "POSTCONDITION_FAILED" and result["telemetry"]["vlm_calls"] == 1
    assert result["telemetry"]["heals"] == 0 and "reveals" not in context(client)
    assert [s["step_id"] for s in result["steps"]] == ["s1", "s2", "s2_reveal"]
    assert [e["worked"] for e in events(chrome, "reveal")] == [False]


def test_plain_width_replay_needs_no_reveal(chrome, client):
    assert chrome.play()["compiled"]
    result = chrome.play()
    assert result["ok"] and result["telemetry"]["vlm_calls"] == 0
    assert [s["step_id"] for s in result["steps"]] == ["s1", "s2", "s3", "s4"]
    assert not events(chrome, "reveal") and "reveals" not in context(client)


def test_chrome_learning_uses_only_next_actions(chrome, client):
    result = chrome.play()
    assert result["ok"] and result["compiled"] and result["telemetry"]["vlm_calls"] == 5
    assert [e["purpose"] for e in events(chrome, "model")] == ["next_action"] * 5
    assert "reveals" not in context(client)


class SlidingChrome(Chrome):
    """fix39-check-1, Chrome download prompt, arm C, moved: the drawer slides in over a few reads
    (its Downloads item already in the tree), and a click lands where the item is once it stops."""

    SLIDE = (-160, -100, -40, 20, 20)
    drawer_miss = False  # the first click on the settled item is acknowledged and does nothing
    vanish = False  # the revealed item leaves the tree right after the reveal
    leftover = False  # ... and text that mentions it stays
    offscreen = False  # the revealed item settles outside the window

    def reset(self):
        super().reset()
        self.reads = 0
        self.missed = False

    def respond(self, ws, env):
        if env["type"] == "observe_request" and self.drawer:
            self.reads += 1
        super().respond(ws, env)

    def snapshot(self):
        obs = super().snapshot()
        if self.narrow and self.stage == 2 and self.drawer:
            tree = obs["ax_tree_json"]["nodes"]
            item = tree.pop()
            if self.vanish and self.reads > 1:
                if self.leftover:
                    tree.append({"idx": item["idx"], "parent": item["parent"], "depth": item["depth"],
                                 "role": "AXStaticText", "value": "Downloads folder",
                                 "frame": {"x": 20, "y": 330, "w": 180, "h": 20}})
                return obs  # the item went away after the first look
            x = 900 if self.offscreen else self.SLIDE[min(self.reads, len(self.SLIDE) - 1)]
            item["frame"] = dict(item["frame"], x=x)
            # Chrome's drawer is a <dialog> holding the menu (fix39-check-1's tree).
            drawer = {"idx": max(n["idx"] for n in tree) + 1, "parent": item["parent"],
                      "depth": item["depth"], "role": "AXGroup", "subrole": "AXApplicationDialog",
                      "title": None, "identifier": "dialog", "frame": {"x": 0, "y": 117, "w": 256, "h": 553}}
            tree += [drawer, item | {"parent": drawer["idx"], "depth": drawer["depth"] + 1}]
        return obs

    def act(self, p):
        if self.narrow and self.stage == 2 and self.drawer:
            settled = (20 + 180 / 2, 280 + 40 / 2)  # where the item is once the drawer has stopped
            if (p["x"], p["y"]) != settled:
                return False
            if self.drawer_miss and not self.missed:
                self.missed = True
                return True
            self.stage += 1
            return True
        return super().act(p)


@pytest.fixture
def sliding(chrome):
    chrome.__class__ = SlidingChrome
    return chrome


def test_a_revealed_item_is_clicked_once_it_stops_moving(sliding, client):
    assert sliding.play()["compiled"]
    sliding.narrow = True
    result = sliding.play()
    assert result["ok"], result
    clicked = next(s for s in result["steps"] if s["step_id"] == "s3")
    assert (clicked["x"], clicked["ok"]) == (110, True)


def test_a_repair_after_a_reveal_leaves_the_drawer_it_opened(sliding, client):
    # fix39-check-1: a repair after the reveal took the drawer for a blocking dialog and the run
    # ended DIALOG_REQUIRES_DISMISSAL. The drawer is the replay's own doing.
    assert sliding.play()["compiled"]
    sliding.narrow, sliding.drawer_miss, sliding.healed = True, True, "Downloads"
    result = sliding.play()
    assert result["ok"], result
    assert result["telemetry"]["heals"] >= 1


@pytest.mark.parametrize("how", ["vanish", "leftover", "offscreen"])
def test_a_revealed_item_that_is_not_there_to_click_is_not_revealed(sliding, client, how):
    # Codex, eighth review: two empty reads compared equal and the reveal counted as settled.
    # Ninth review: text that only mentions the item, or an item outside the window, did too.
    assert sliding.play()["compiled"]
    sliding.narrow = True
    sliding.vanish = how in ("vanish", "leftover")
    sliding.leftover, sliding.offscreen = how == "leftover", how == "offscreen"
    sliding.messages = []
    result = sliding.play()
    assert not result["ok"] and result["error"] == "POSTCONDITION_FAILED", result
    assert "s3" not in [m["payload"]["step_id"] for m in sliding.messages if m["type"] == "execute_step"]
    assert events(sliding, "reveal")[-1]["worked"] is False  # the log says it failed


def test_a_reveal_that_ends_in_another_window_is_not_kept(chrome, client):
    """Codex (high, round 30): another window with the same app, title and frame is told by its
    number; a reveal whose click brought it forward is no reveal of this window."""
    assert chrome.play()["compiled"]
    chrome.narrow, chrome.renumber = True, True
    result = chrome.play()
    assert not result["ok"]
    assert "reveals" not in context(client)


def test_a_reveal_across_a_capture_border_is_kept(chrome, client):
    """Codex (medium, round 31): the reveal compared a look without a picture with one with it, whose
    captured frame is a point off the tree's; the same window passed for another."""
    chrome.border = True
    assert chrome.play()["compiled"]
    chrome.narrow = True
    result = chrome.play()
    assert result["ok"], result
    assert [e["worked"] for e in events(chrome, "reveal")] == [True]
    assert "s2" in context(client)["reveals"]
