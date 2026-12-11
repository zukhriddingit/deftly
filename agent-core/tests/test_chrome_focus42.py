"""chrome-focus-42c and -42d: the VM check of full-haiku-42's Chrome replay fix.

A scripted learning run typed into Chrome's settings search box, as Haiku had in full-haiku-42.
Both replays then stopped on two things the change had not reached: the box's value lagged the
keystrokes, and in the moved (narrower) window Chrome folded the box into a button.
"""

import pytest
from test_review35 import Field, learn_field
from test_service import EXAMPLE

from handiwork_core.runner import still_arriving


class LaggingField(Field):
    """The export flow's file name field, reporting only the first half of the typed text for the
    first `lag` reads after the keys went in (Chrome's search box in chrome-focus-42d)."""

    lag = 0
    shown = None  # what a lagging read shows instead; by default the first half of the text

    def reset(self):
        super().reset()
        self.reads = 0

    replaced = False  # after the first read, another same-titled field shows the whole text

    def snapshot(self):
        snap = super().snapshot()
        if self.typed:
            for n in snap["ax_tree_json"]["nodes"]:
                if n.get("identifier") != "input-filename":
                    continue
                if self.replaced and self.reads >= 1:
                    n.update(identifier="other-input", value=self.typed)
                elif self.reads < self.lag:
                    n["value"] = self.typed[: len(self.typed) // 2] if self.shown is None else self.shown
            self.reads += 1
        return snap


def lagging(client, ws, observation, **options):
    d = LaggingField(observation)
    learn_field(client, ws, d)
    d.reset()
    for key, value in options.items():
        setattr(d, key, value)
    return d


def test_a_field_value_that_catches_up_with_the_keys_verifies(client, observation, monkeypatch):
    monkeypatch.setattr("handiwork_core.runner.POSTCONDITION_WAIT_S", 2.0)
    with client.websocket_connect("/ws") as ws:
        d = lagging(client, ws, observation, lag=3)
        result = d.run(client, ws, selector_signals=["ax"])
    assert result["ok"], result
    assert d.reads > 3  # it read on until the whole text showed


def test_a_value_that_catches_up_after_one_more_read_verifies(client, observation):
    # One read later than the two the check took before (POSTCONDITION_WAIT_S is 0.05 in tests).
    with client.websocket_connect("/ws") as ws:
        d = lagging(client, ws, observation, lag=1)
        result = d.run(client, ws, selector_signals=["ax"])
    assert result["ok"], result


def test_a_value_that_never_completes_fails_after_the_wait(client, observation, monkeypatch):
    monkeypatch.setattr("handiwork_core.runner.POSTCONDITION_WAIT_S", 0.5)
    with client.websocket_connect("/ws") as ws:
        d = lagging(client, ws, observation, lag=10**6)
        result = d.run(client, ws, selector_signals=["ax"])
    assert result["error"] == "POSTCONDITION_FAILED"
    assert result["steps"][-1]["action"] == "type"
    assert [s["action"] for s in result["steps"]].count("type") == 1  # the text went once
    assert d.reads > 2


@pytest.mark.parametrize("shown", ["xx", "the start of something else", ""])
def test_a_value_that_is_not_the_start_of_the_text_fails_without_reading_on(
    client, observation, monkeypatch, shown
):
    monkeypatch.setattr("handiwork_core.runner.POSTCONDITION_WAIT_S", 0.5)
    reads = {}
    with client.websocket_connect("/ws") as ws:
        d = lagging(client, ws, observation)
        for case, value in (("wrong", shown), ("short", None)):
            d.reset()
            d.lag, d.shown = 10**6, value
            result = d.run(client, ws, selector_signals=["ax"])
            assert result["error"] == "POSTCONDITION_FAILED"
            reads[case] = d.reads
    if shown:
        assert reads["wrong"] < reads["short"]  # a wrong value fails at once; a short one is read on
    else:
        assert reads["wrong"] >= reads["short"] - 1  # nothing showed yet: the keys may still come


def test_a_field_that_replaced_the_typed_one_does_not_confirm_the_write(client, observation, monkeypatch):
    """Codex, tenth round: the typed field showed the start of the text, then a same-titled field
    with another identifier took its place showing all of it. The write is read back from the
    element the keys went to."""
    monkeypatch.setattr("handiwork_core.runner.POSTCONDITION_WAIT_S", 0.5)
    with client.websocket_connect("/ws") as ws:
        d = lagging(client, ws, observation, lag=1, replaced=True)
        result = d.run(client, ws, selector_signals=["ax"])
    assert result["error"] == "POSTCONDITION_FAILED"


def test_a_value_the_daemon_cut_short_is_not_waited_on(client, observation, monkeypatch):
    """Codex, tenth round: the daemon sends at most 200 characters of a value, so a longer text
    always reads as a start of itself. It verifies as before, without reading on."""
    monkeypatch.setattr("handiwork_core.runner.POSTCONDITION_WAIT_S", 2.0)
    reads = []
    with client.websocket_connect("/ws") as ws:
        d = lagging(client, ws, observation)
        for text in ("quarterly", "quarterly-" * 30):
            d.reset()
            d.cap = 200
            result = d.run(client, ws, selector_signals=["ax"], parameters={"filename": text})
            assert result["ok"], result
            reads.append(d.reads)
    assert reads[1] == reads[0]  # as many reads as a short text that shows whole


def test_still_arriving_is_a_strict_start_of_the_text():
    assert still_arriving("Ask where", "Ask where to save")
    assert still_arriving("", "abc") and still_arriving("ab", "abc\n")
    assert not still_arriving("abc", "abc") and not still_arriving("abc", "abc\n")
    assert not still_arriving("abd", "abc") and not still_arriving("abcd", "abc")
    assert not still_arriving(None, "abc") and not still_arriving("a", None)
    assert not still_arriving("x" * 200, "x" * 220)  # all of the value the daemon sends


# chrome-focus-42c and -42d, the moved run: at 760 pt wide, Chrome folds the settings search box
# into a "Search settings" button in the same toolbar. The replay waited 3 s for a box that was
# not there and stopped with FOCUS_CHANGED.

from types import SimpleNamespace  # noqa: E402
from unittest.mock import AsyncMock  # noqa: E402

from test_full35_replay import node  # noqa: E402
from test_full42_fixes import wait_clock  # noqa: E402

from handiwork_core.compiler import skill_executor  # noqa: E402
from handiwork_core.compiler.skill_compiler import ancestor_ids, selector_for  # noqa: E402
from handiwork_core.compiler.skill_executor import SkillExecutor, folded_field_openers  # noqa: E402
from handiwork_core.contracts import CoreError  # noqa: E402
from handiwork_core.grounding.hybrid_grounder import Target, move_for, table  # noqa: E402
from handiwork_core.grounding.prompting import render_request  # noqa: E402

NAME = "Search settings"
QUERY = "Ask where to save each file before downloading"
STEP = {"step_id": "s3", "action": "type", "label": "type", "text": QUERY}


def page(*, folded=False, focused=False, name=NAME, parent=9, role="AXButton", twin=False, sheet=False,
         truncated=False, field_id="searchInput", hidden=False, x=704, button_id="icon", window="Settings",
         window_x=0, number=None):
    """Chrome's Settings page as the VM showed it, the search box under searchTerm, content, search
    and toolbar. `folded`: the narrower layout, where a button in `content` stands for the box."""
    tree = [
        node(0, "AXWindow", (0, 30, 1024, 678), title="Settings"),
        node(1, "AXTextField", (212, 81, 419, 24), 0, title="Address and search bar",
             identifier="view_1012", value="chrome://settings"),
        node(2, "AXWebArea", (0, 117, 1024, 591), 0, title="Settings", focused=not focused),
        node(7, "AXGroup", (0, 117, 1024, 56), 2, identifier="toolbar"),
        node(8, "AXGroup", (300, 125, 600, 40), 7, subrole="AXApplicationGroup", identifier="search"),
        node(9, "AXGroup", (300, 125, 600, 40), 8, identifier="content"),
        node(12, "AXButton", (10, 125, 28, 28), 7, title="Main menu", description="Main menu"),
        node(13, "AXGroup", (0, 180, 260, 400), 2, identifier="sidebar"),
    ]
    if folded:
        tree.append(node(11, role, (x, 131, 28, 28), parent, title=name, description=name,
                         identifier=button_id, hidden=hidden))
        if twin:
            tree.append(node(14, "AXButton", (600, 131, 28, 28), 9, title=NAME, description=NAME))
    else:
        tree.append(node(10, "AXGroup", (330, 131, 560, 28), 9, identifier="searchTerm"))
        tree.append(node(3, "AXTextField", (340, 131, 540, 28), 10, subrole="AXSearchField", title=NAME,
                         identifier=field_id, focused=focused))
    if sheet:
        tree.append(node(15, "AXSheet", (200, 200, 600, 300), 0))
    look = {"bundle_id": "com.google.Chrome", "window_title": window,
            "window_frame": {"x": window_x, "y": 30, "w": 1024, "h": 678},
            "ax_tree_json": {"nodes": tree, "truncated": truncated}}
    if number is not None:
        look["window_number"] = number
    return look


WIDE = page(focused=True)
FIELD_NODE = next(n for n in WIDE["ax_tree_json"]["nodes"] if n.get("identifier") == "searchInput")
FIELD = selector_for(FIELD_NODE, WIDE)
ANCESTRY = ancestor_ids(FIELD_NODE, WIDE)


def choose(name, **extra):
    """A model answer that clicks the numbered control named `name` on the screen it was shown."""
    def answer(obs):
        ax_id = next((i for i, n in table(obs, reveal=True).items() if n.get("title") == name), None)
        return {"action": "click", "ax_id": ax_id, "label": name, "done": False, "dismiss": False,
                "risk_level": "safe"} | extra
    return answer


def moved_replay(monkeypatch, *, before=None, after=None, allow_heal=True, saved=None, answer=None,
                 during_model=None, limit=None):
    """A replay at the typing step in the moved window. `before(state)` is the page until a click
    lands; `after(state)` the page after it (by default the search box open, with the focus)."""
    wait_clock(monkeypatch)
    state = {"reads": 0, "clicked": False, "includes": [], "after_click": 0}
    before = before or (lambda s: page(folded=True))
    after = after or (lambda s: page(focused=True))

    def look():
        return after(state) if state["clicked"] else before(state)

    run = SimpleNamespace(obs=look(), fresh=True, result={"run_id": "run-test"}, usage={"heals": 0},
                          options={"allow_heal": allow_heal, "persist_heal": False,
                                   "selector_signals": ["ax", "phash", "relative_xy"]})

    async def refresh(include):
        state["reads"] += 1
        state["after_click"] += state["clicked"]
        state["includes"].append(list(include))
        run.obs = look()

    sent, calls = [], []

    async def execute(move, source, resolver, **kwargs):
        sent.append((move.step["action"], move.step["step_id"], source))
        state["points"] = state.get("points", []) + [move.preview.get("x")]
        if move.step["action"] == "click":
            state["clicked"] = True  # a click with no learned text after it: the tree is not reread
        else:
            run.obs = look()

    async def model(purpose, failing=None, **kwargs):
        calls.append((purpose, failing, state["includes"][-1]))
        reply = (answer or choose(NAME))(run.obs)
        if during_model:
            during_model(state)
        return reply

    run.refresh, run.execute, run.model = refresh, execute, model
    run.settle_tree = AsyncMock(return_value=False)
    run.model_include = lambda: ["ax_tree", "window"]
    async def observe(include):
        state["reads"] += 1
        seen = state.get("fresh_look", look)()
        return seen if "ax_tree" in include else seen | {"ax_tree_json": None}  # as the daemon does

    run.session = SimpleNamespace(halo=AsyncMock(), observe=observe)
    run.limit = limit or (lambda steps=1: None)
    run.check_plan = lambda: state.get("abort") and (_ for _ in ()).throw(CoreError("USER_ABORT"))
    run.approved = {"s3": "approved with the plan"}
    context = {"whole_fields": {"s3": FIELD}, "dialogs": {"s3": []}, "named_fields": {"s3": ANCESTRY}}
    if saved:
        context["field_reveals"] = {"s3": saved}
    replay = SkillExecutor(run, {"steps": [STEP, TOGGLE]}, context, "chrome")
    return replay, move_for(STEP, Target(), run.obs, 3), sent, calls, state


def test_the_learned_box_is_named_inside_chromes_toolbar_containers():
    assert ANCESTRY == ["searchTerm", "content", "search", "toolbar"]
    (button,) = folded_field_openers(FIELD, ANCESTRY, page(folded=True))
    assert button["identifier"] == "icon"
    assert folded_field_openers(FIELD, ANCESTRY, WIDE) == []  # the box is there: nothing to open


async def test_a_folded_search_box_is_opened_from_its_button_then_typed_into(monkeypatch):
    replay, move, sent, calls, _ = moved_replay(monkeypatch)
    assert await replay.execute_move(move, "compiled", None)
    assert sent == [("click", "s3_reveal", "healed"), ("type", "s3", "compiled")]
    ((purpose, failing, include),) = calls
    assert purpose == "reveal" and failing["reveal_field"] == NAME
    assert "window" in include  # the model saw the window and its numbered controls
    replay.run.session.halo.assert_awaited_with("healing")
    saved = replay.context["field_reveals"]["s3"]
    assert saved["ax_selector"]["title"] == NAME and saved["ax_selector"]["role"] == "AXButton"
    assert replay.run.usage["heals"] == 1
    assert "s3" not in replay.run.approved  # a fresh approval for the box that now has the focus


async def test_a_later_replay_clicks_the_saved_button_without_the_model(monkeypatch):
    first, move, _, _, _ = moved_replay(monkeypatch)
    await first.execute_move(move, "compiled", None)
    saved = first.context["field_reveals"]["s3"]
    replay, move, sent, calls, _ = moved_replay(monkeypatch, saved=saved, allow_heal=False)
    assert await replay.execute_move(move, "compiled", None)
    assert sent == [("click", "s3_reveal", "compiled"), ("type", "s3", "compiled")]
    assert calls == [] and replay.run.usage["heals"] == 0


async def test_without_a_repair_and_nothing_saved_the_replay_stops_as_before(monkeypatch):
    replay, move, sent, calls, _ = moved_replay(monkeypatch, allow_heal=False)
    with pytest.raises(CoreError, match="FOCUS_CHANGED"):
        await replay.execute_move(move, "compiled", None)
    assert sent == [] and calls == []


@pytest.mark.parametrize(
    "case",
    ["box there without focus", "another name", "outside the box's containers", "in no container",
     "two such buttons", "cut tree", "not a button", "box's identifier elsewhere", "hidden",
     "outside the window", "in the toolbar itself", "in the search group"],
)
async def test_only_the_one_button_the_box_was_folded_into_is_clicked(monkeypatch, case):
    """No click without that evidence: the box itself gone, a button named exactly as the box,
    inside the box's own learned containers, and only one such button."""
    looks = {
        "box there without focus": lambda s: page(),
        "another name": lambda s: page(folded=True, name="Search"),
        "outside the box's containers": lambda s: page(folded=True, parent=13),
        "in no container": lambda s: page(folded=True, parent=2),
        "two such buttons": lambda s: page(folded=True, twin=True),
        "cut tree": lambda s: page(folded=True, truncated=True),
        "not a button": lambda s: page(folded=True, role="AXPopUpButton"),
        "hidden": lambda s: page(folded=True, hidden=True),
        "outside the window": lambda s: page(folded=True, x=1500),
        "in the toolbar itself": lambda s: page(folded=True, parent=7),
        "in the search group": lambda s: page(folded=True, parent=8),
        "box's identifier elsewhere": lambda s: page(folded=True)
        | {"ax_tree_json": {"nodes": page(folded=True)["ax_tree_json"]["nodes"]
                            + [node(16, "AXStaticText", (0, 600, 50, 20), 13, identifier="searchInput")]}},
    }
    replay, move, sent, calls, _ = moved_replay(monkeypatch, before=looks[case])
    with pytest.raises(CoreError, match="FOCUS_CHANGED"):
        await replay.execute_move(move, "compiled", None)
    assert sent == [] and calls == []


@pytest.mark.parametrize(
    "answer",
    [choose("Main menu"), choose(NAME, done=True), choose(NAME, dismiss=True), choose(NAME, action="type"),
     choose(NAME, action="double_click"),
     lambda obs: {"action": "click", "ax_id": None, "label": NAME, "done": False, "dismiss": False},
     choose(NAME, label="Delete search settings")],
)
async def test_a_model_answer_other_than_that_button_clicks_nothing(monkeypatch, answer):
    replay, move, sent, calls, _ = moved_replay(monkeypatch, answer=answer)
    with pytest.raises(CoreError, match="FOCUS_CHANGED"):
        await replay.execute_move(move, "compiled", None)
    assert sent == [] and len(calls) == 1
    assert "field_reveals" not in replay.context


async def test_a_box_that_does_not_take_the_focus_after_the_click_gets_no_text(monkeypatch):
    replay, move, sent, _, _ = moved_replay(monkeypatch, after=lambda s: page(focused=False))
    with pytest.raises(CoreError, match="FOCUS_CHANGED"):
        await replay.execute_move(move, "compiled", None)
    assert sent == [("click", "s3_reveal", "healed")]
    assert "field_reveals" not in replay.context  # not kept for later replays


@pytest.mark.parametrize("change", ["sheet", "twin"])
async def test_a_screen_that_changed_while_the_model_answered_is_not_clicked(monkeypatch, change):
    def before(state):
        return page(folded=True, **{change: state.get("changed", False)})

    replay, move, sent, _, _ = moved_replay(
        monkeypatch, before=before, during_model=lambda state: state.update(changed=True)
    )
    with pytest.raises(CoreError, match="FOCUS_CHANGED"):
        await replay.execute_move(move, "compiled", None)
    assert sent == []


async def test_a_dialog_the_step_was_not_learned_with_stops_the_reveal(monkeypatch):
    replay, move, sent, calls, _ = moved_replay(monkeypatch, before=lambda s: page(folded=True, sheet=True))
    with pytest.raises(CoreError, match="DIALOG_STILL_PRESENT"):
        await replay.execute_move(move, "compiled", None)
    assert sent == [] and calls == []


async def test_a_saved_button_that_no_longer_fits_is_not_clicked(monkeypatch):
    first, move, _, _, _ = moved_replay(monkeypatch)
    await first.execute_move(move, "compiled", None)
    saved = first.context["field_reveals"]["s3"]
    replay, move, sent, calls, _ = moved_replay(
        monkeypatch, saved=saved, allow_heal=False, before=lambda s: page(folded=True, parent=13)
    )
    with pytest.raises(CoreError, match="FOCUS_CHANGED"):
        await replay.execute_move(move, "compiled", None)
    assert sent == [] and calls == []


def test_the_reveal_prompt_names_the_field_and_forbids_typing():
    options = {"arm": "arm_c_compiled_self_heal", "task_id": "t", "prompt": "p"}
    request = render_request(options, page(folded=True), [], [], "reveal", 2,
                             {"step_id": "s3", "action": "type", "label": "type", "reveal_field": NAME})
    assert 'types into the text field "Search settings"' in request.prompt
    assert "Do not type" in request.prompt


async def test_focus_that_comes_a_moment_after_the_click_is_waited_for(monkeypatch):
    replay, move, sent, _, _ = moved_replay(monkeypatch, after=lambda s: page(focused=s["after_click"] >= 3))
    assert await replay.execute_move(move, "compiled", None)
    assert [a for a, _, _ in sent] == ["click", "type"]


async def test_a_saved_button_whose_selector_no_longer_matches_is_not_clicked(monkeypatch):
    first, move, _, _, _ = moved_replay(monkeypatch)
    await first.execute_move(move, "compiled", None)
    saved = first.context["field_reveals"]["s3"]
    saved = saved | {"ax_selector": saved["ax_selector"] | {"role": "AXLink"}}  # another control
    replay, move, sent, calls, _ = moved_replay(monkeypatch, saved=saved, allow_heal=False)
    with pytest.raises(CoreError, match="FOCUS_CHANGED"):
        await replay.execute_move(move, "compiled", None)
    assert sent == [] and calls == []


@pytest.mark.parametrize("change", ["sheet", "twin"])
async def test_a_screen_that_changed_by_the_models_look_is_not_shown_to_it(monkeypatch, change):
    """The look taken for the model (with the window image) is checked again: a dialog the step was
    not learned with, or a second such button, and nothing is asked or clicked."""
    def before(state):
        model_look = any("window" in include for include in state["includes"])
        return page(folded=True, **{change: model_look})

    replay, move, sent, calls, _ = moved_replay(monkeypatch, before=before)
    with pytest.raises(CoreError, match="DIALOG_STILL_PRESENT" if change == "sheet" else "FOCUS_CHANGED"):
        await replay.execute_move(move, "compiled", None)
    assert sent == [] and calls == []


async def test_the_step_limit_stops_the_reveal_before_the_model(monkeypatch):
    def limit(steps=1):
        raise CoreError("MAX_STEPS")

    replay, move, sent, calls, _ = moved_replay(monkeypatch, limit=limit)
    with pytest.raises(CoreError, match="MAX_STEPS"):
        await replay.execute_move(move, "compiled", None)
    assert sent == [] and calls == []


async def test_a_dialog_that_ended_the_wait_is_not_taken_for_a_folded_box(monkeypatch):
    """The wait stopped on a dialog the step was not learned with; that dialog's going away at the
    next look does not turn the stop into a reveal."""
    replay, move, sent, calls, _ = moved_replay(
        monkeypatch, before=lambda s: page(folded=True, sheet=s["reads"] <= 1)
    )
    with pytest.raises(CoreError, match="DIALOG_STILL_PRESENT"):
        await replay.execute_move(move, "compiled", None)
    assert sent == [] and calls == []


async def test_a_saved_button_is_not_clicked_while_a_second_such_button_is_there(monkeypatch):
    first, move, _, _, _ = moved_replay(monkeypatch)
    await first.execute_move(move, "compiled", None)
    saved = first.context["field_reveals"]["s3"]
    replay, move, sent, calls, _ = moved_replay(
        monkeypatch, saved=saved, before=lambda s: page(folded=True, twin=True)
    )
    with pytest.raises(CoreError, match="FOCUS_CHANGED"):
        await replay.execute_move(move, "compiled", None)
    assert sent == [] and calls == []


def test_a_button_in_the_boxs_own_wrapper_also_opens_it():
    obs = page(folded=True, parent=9)
    nodes_ = obs["ax_tree_json"]["nodes"]
    nodes_.append(node(10, "AXGroup", (330, 131, 560, 28), 9, identifier="searchTerm"))
    next(n for n in nodes_ if n["idx"] == 11)["parent"] = 10
    (button,) = folded_field_openers(FIELD, ANCESTRY, obs)
    assert button["idx"] == 11


def test_a_box_learned_without_a_name_or_identifier_is_not_opened():
    unnamed = page(folded=True, name="")
    assert folded_field_openers(FIELD | {"title": None, "description": None}, ANCESTRY, unnamed) == []
    obs = page(folded=True)
    for i, n in enumerate(obs["ax_tree_json"]["nodes"]):
        n.setdefault("identifier", f"Item_QMLTYPE_{i}")  # generated, so not a stable identifier
    assert folded_field_openers(FIELD, ANCESTRY, obs)  # the button, with the box's identifier
    assert folded_field_openers(FIELD | {"identifier": None}, ANCESTRY, obs) == []


def test_a_box_learned_under_no_named_container_is_not_opened():
    assert folded_field_openers(FIELD, [], page(folded=True, parent=2)) == []


async def test_the_click_goes_where_the_button_is_after_the_models_answer(monkeypatch):
    def before(state):
        return page(folded=True, x=600 if state.get("moved") else 704)

    replay, move, sent, _, state = moved_replay(
        monkeypatch, before=before, during_model=lambda s: s.update(moved=True)
    )
    assert await replay.execute_move(move, "compiled", None)
    assert state["points"][0] == 614  # the centre of the button where it is now, not 718


@pytest.mark.parametrize("saved", [False, True])
async def test_no_reveal_when_only_one_step_is_left(monkeypatch, saved):
    """Codex, tenth round: the reveal took the last step and the typing then stopped on MAX_STEPS.
    The reveal needs room for itself and the typing."""
    reveal = None
    if saved:
        first, move, _, _, _ = moved_replay(monkeypatch)
        await first.execute_move(move, "compiled", None)
        reveal = first.context["field_reveals"]["s3"]

    def limit(steps=1):
        if steps > 1:
            raise CoreError("MAX_STEPS")

    replay, move, sent, calls, _ = moved_replay(monkeypatch, limit=limit, saved=reveal, allow_heal=not saved)
    with pytest.raises(CoreError, match="MAX_STEPS"):
        await replay.execute_move(move, "compiled", None)
    assert sent == [] and calls == []


@pytest.mark.parametrize(
    "change", [{"button_id": "icon2"}, {"window": "Settings - Profile 2"}, {"parent": 10}, {"window_x": 300}]
)
async def test_a_button_replaced_while_the_model_answered_is_not_clicked(monkeypatch, change):
    """Codex, tenth round: during the model call another button took the chosen one's place (another
    identifier, or another window). Only the very button the model chose may be clicked."""
    def before(state):
        folded = page(folded=True, **(change if state.get("changed") else {}))
        if state.get("changed") and change.get("parent") == 10:  # inside the box's own wrapper now
            folded["ax_tree_json"]["nodes"].append(node(10, "AXGroup", (330, 131, 560, 28), 9,
                                                         identifier="searchTerm"))
        return folded

    replay, move, sent, _, _ = moved_replay(
        monkeypatch, before=before, during_model=lambda state: state.update(changed=True)
    )
    with pytest.raises(CoreError, match="FOCUS_CHANGED"):
        await replay.execute_move(move, "compiled", None)
    assert sent == []


@pytest.mark.parametrize("change", [{"button_id": "icon2"}, {"window": "Settings - Profile 2"}])
async def test_a_saved_reveal_is_kept_to_its_own_button_and_window(monkeypatch, change):
    first, move, _, _, _ = moved_replay(monkeypatch)
    await first.execute_move(move, "compiled", None)
    saved = first.context["field_reveals"]["s3"]
    replay, move, sent, calls, _ = moved_replay(
        monkeypatch, saved=saved, allow_heal=False, before=lambda s: page(folded=True, **change)
    )
    with pytest.raises(CoreError, match="FOCUS_CHANGED"):
        await replay.execute_move(move, "compiled", None)
    assert sent == [] and calls == []


def test_the_step_budget_counts_the_steps_still_needed():
    from handiwork_core.runner import Run

    run = SimpleNamespace(taken=lambda: 4, options={"max_steps": 5})
    Run.limit(run)  # one more fits
    with pytest.raises(CoreError, match="MAX_STEPS"):
        Run.limit(run, 2)  # a reveal click and the typing do not


async def test_a_saved_reveal_is_not_used_for_its_button_in_other_containers(monkeypatch):
    first, move, _, _, _ = moved_replay(monkeypatch)
    await first.execute_move(move, "compiled", None)
    saved = first.context["field_reveals"]["s3"]

    def inside_the_wrapper(state):
        obs = page(folded=True, parent=10)
        wrapper = node(10, "AXGroup", (330, 131, 560, 28), 9, identifier="searchTerm")
        obs["ax_tree_json"]["nodes"].append(wrapper)
        return obs

    replay, move, sent, calls, _ = moved_replay(monkeypatch, saved=saved, allow_heal=False,
                                                before=inside_the_wrapper)
    with pytest.raises(CoreError, match="FOCUS_CHANGED"):
        await replay.execute_move(move, "compiled", None)
    assert sent == [] and calls == []


# chrome-focus-42e and -42f: what a learning run reads after typing, and what a replayed typing
# step counts as its result.

from test_typing_field import TYPE, Screen, looked, search_field  # noqa: E402
from test_typing_field import page as search_page  # noqa: E402

from handiwork_core.runner import HYBRID  # noqa: E402


class SlowSearch(Screen):
    """A search box whose value reaches AX `lag` looks after the keys, and whose result, a
    "Downloads" heading, shows `result_after` looks after them (never when None)."""

    lag, result_after = 0, None

    def __init__(self, obs):
        super().__init__(obs)
        self.looks_after = None

    async def observe(self, include=("ax_tree",)):
        look = await super().observe(include)
        if self.looks_after is None:
            return look
        self.looks_after += 1
        nodes_ = look["ax_tree_json"]["nodes"]
        field = next(n for n in nodes_ if n.get("identifier") == "searchField")
        if self.looks_after <= self.lag:
            field["value"] = field["value"][: len(field["value"]) // 2]
        if self.result_after is not None and self.looks_after >= self.result_after:
            nodes_.append({"idx": 9, "parent": 1, "depth": 2, "role": "AXStaticText", "title": "Downloads",
                           "frame": {"x": 300, "y": 400, "w": 200, "h": 20}})
        return look

    async def ask(self, kind, payload, reply, timeout=None, message_id=None):
        answer = await super().ask(kind, payload, reply, timeout, message_id)
        if kind == "execute_step" and payload["action"] == "type":
            self.looks_after = 0
        return answer


async def test_a_learning_run_reads_the_typed_value_once_it_has_all_arrived(monkeypatch):
    """Two of eight learning runs read the box with 32 of 46 characters, and their skills learned no
    whole-field edit: the replays could neither wait for the box nor reopen it."""
    monkeypatch.setattr("handiwork_core.runner.POSTCONDITION_WAIT_S", 2.0)
    screen = SlowSearch(search_page())
    screen.lag = 2
    run = await looked(screen, HYBRID)
    await run.execute(move_for(TYPE, Target(), run.obs, 1), "vlm", "model")
    assert search_field(run)["value"] == "downloads"
    assert screen.looks_after > 2


async def test_a_learning_run_does_not_wait_on_a_value_that_is_not_the_typed_text(monkeypatch):
    monkeypatch.setattr("handiwork_core.runner.POSTCONDITION_WAIT_S", 2.0)
    screen = SlowSearch(search_page(value="old "))
    run = await looked(screen, HYBRID)
    step = TYPE | {"text": "downloads"}
    await run.execute(move_for(step, Target(), run.obs, 1), "vlm", "model")
    assert screen.looks_after <= 3  # the reads after any step, and no more


async def test_a_learning_run_reads_on_only_for_the_field_that_took_the_keys(monkeypatch):
    """Email took the keys and shows them all; the search box above it shows the start of them
    from before. Nothing is waited for."""
    monkeypatch.setattr("handiwork_core.runner.POSTCONDITION_WAIT_S", 2.0)
    screen = SlowSearch(search_page(focus="email", value="down"))
    run = await looked(screen, HYBRID)
    await run.execute(move_for(TYPE, Target(), run.obs, 1), "vlm", "model")
    assert screen.typed == [("email", "downloads")]
    assert screen.looks_after <= 3



class AdvancingForm(SlowSearch):
    """The search box takes the keys and shows them all; the page then moves the focus to Email,
    which is empty (Codex, eleventh round: the loop read the empty field for its whole deadline)."""

    async def ask(self, kind, payload, reply, timeout=None, message_id=None):
        answer = await super().ask(kind, payload, reply, timeout, message_id)
        if kind == "execute_step" and payload["action"] == "type":
            for n in self.obs["ax_tree_json"]["nodes"]:
                n["focused"] = n.get("identifier") == "email"
        return answer


async def test_a_learning_run_reads_the_field_that_took_the_keys_not_where_the_focus_went(monkeypatch):
    monkeypatch.setattr("handiwork_core.runner.POSTCONDITION_WAIT_S", 2.0)
    screen = AdvancingForm(search_page())
    run = await looked(screen, HYBRID)
    await run.execute(move_for(TYPE, Target(), run.obs, 1), "vlm", "model")
    assert screen.looks_after <= 3


async def test_a_learning_run_reads_on_for_the_field_that_took_the_keys_after_the_focus_left(monkeypatch):
    monkeypatch.setattr("handiwork_core.runner.POSTCONDITION_WAIT_S", 2.0)
    screen = AdvancingForm(search_page())
    screen.lag = 2
    run = await looked(screen, HYBRID)
    await run.execute(move_for(TYPE, Target(), run.obs, 1), "vlm", "model")
    assert search_field(run)["value"] == "downloads" and screen.looks_after > 2


def sections(screen_value=None, *, shipping=True, window="Settings"):
    """A form with two address editors that share an identifier and name, under two named sections.
    The search box is Shipping's; Billing may already hold `screen_value`."""
    obs = search_page()
    obs["window_title"] = window
    tree = obs["ax_tree_json"]["nodes"]
    tree[:] = [n for n in tree if n["idx"] != 2]
    tree += [
        {"idx": 4, "parent": 1, "depth": 2, "role": "AXGroup", "identifier": "shipping",
         "frame": {"x": 800, "y": 90, "w": 300, "h": 60}},
        {"idx": 5, "parent": 1, "depth": 2, "role": "AXGroup", "identifier": "billing",
         "frame": {"x": 800, "y": 400, "w": 300, "h": 60}},
        {"idx": 6, "parent": 5, "depth": 3, "role": "AXTextField", "description": "Search",
         "identifier": "searchField", "frame": {"x": 812, "y": 410, "w": 220, "h": 28},
         "value": screen_value},
    ]
    if shipping:
        tree.append({"idx": 2, "parent": 4, "depth": 3, "role": "AXTextField", "subrole": None,
                     "description": "Search", "identifier": "searchField", "frame": SEARCH_FRAME,
                     "focused": True})
    return obs


SEARCH_FRAME = {"x": 812, "y": 96, "w": 220, "h": 28}


class SwitchingForm(Screen):
    """After the keys, the page shows `after` instead (`after(typed)`)."""

    def __init__(self, obs, after):
        super().__init__(obs)
        self.after = after

    async def ask(self, kind, payload, reply, timeout=None, message_id=None):
        answer = await super().ask(kind, payload, reply, timeout, message_id)
        if kind == "execute_step" and payload["action"] == "type":
            self.obs = self.after(payload["text"])
        return answer


def shipping_holds(text, window="Settings"):
    obs = sections(window=window)
    next(n for n in obs["ax_tree_json"]["nodes"] if n["idx"] == 2)["value"] = text
    return obs


@pytest.mark.parametrize(
    "after",
    [lambda text: sections(text, shipping=False), lambda text: shipping_holds(text, "Settings - Billing")],
)
async def test_the_write_is_read_back_only_from_the_field_typed_into(monkeypatch, after):
    """Codex, eleventh round: Shipping's editor went away and Billing's, with the same identifier
    and name in another section, already held the text; or the window changed."""
    monkeypatch.setattr("handiwork_core.runner.POSTCONDITION_WAIT_S", 0.3)
    screen = SwitchingForm(sections(), after)
    run = await looked(screen)
    field = next(n for n in run.obs["ax_tree_json"]["nodes"] if n["idx"] == 2)
    with pytest.raises(CoreError, match="POSTCONDITION_FAILED"):
        await run.execute(move_for(TYPE, Target(), run.obs, 1), "compiled", "ax",
                          verify_field=selector_for(field, run.obs))


async def test_the_write_reads_back_from_the_same_field_in_its_section(monkeypatch):
    screen = SwitchingForm(sections(), shipping_holds)
    run = await looked(screen)
    field = next(n for n in run.obs["ax_tree_json"]["nodes"] if n["idx"] == 2)
    await run.execute(move_for(TYPE, Target(), run.obs, 1), "compiled", "ax",
                      verify_field=selector_for(field, run.obs))


# The step after a typing step: its target can be what the typing brought up.

TOGGLE = {"step_id": "s4", "action": "click", "label": "Ask where to save each file before downloading",
          "ax_selector": {"role": "AXCheckBox", "title": "Ask where to save each file before downloading",
                          "ancestor_roles": [], "ancestor_titles": [], "index": 0}}


def listed_after(reads):
    def look(state):
        obs = page(focused=True)
        if state["reads"] >= reads:
            obs["ax_tree_json"]["nodes"].append(
                node(20, "AXCheckBox", (600, 300, 40, 20), 2, title=TOGGLE["label"], subrole="AXSwitch"))
        return obs
    return look


@pytest.mark.parametrize("after_typing, found", [(True, True), (False, False)])
async def test_the_step_after_typing_waits_longer_for_its_target(monkeypatch, after_typing, found):
    """chrome-focus-42e: the toggle step looked 1 s for its target after the search box was given
    its name; Chrome listed the setting 1.7 to 2.0 s after the keys (chrome-focus-42f)."""
    monkeypatch.setattr(skill_executor, "SELECTOR_WAIT_S", 1.0)
    monkeypatch.setattr(skill_executor, "TYPED_RESULT_WAIT_S", 4.0)
    replay, _, _, _, state = moved_replay(monkeypatch, before=listed_after(10))  # 2.5 s of reads
    replay.run.fresh = False
    replay.after_typing = after_typing
    target = await replay.live_target(TOGGLE, ["ax"])
    assert (target is not None) == found


async def test_only_the_step_right_after_a_typing_step_waits_longer(monkeypatch):
    replay, move, _, _, _ = moved_replay(monkeypatch, before=lambda s: page(focused=True))
    await replay.execute_move(move, "compiled", None)
    assert replay.after_typing
    click = move_for(TOGGLE, Target(600, 300, None, "ax"), replay.run.obs, 4)
    await replay.execute_move(click, "compiled", "ax")
    assert not replay.after_typing


@pytest.mark.parametrize("allow_heal", [False, True])
async def test_a_reveal_saved_before_the_tenth_round_is_learned_again(monkeypatch, allow_heal):
    """Codex, eleventh round: a reveal saved without the button's element, ancestors and window
    raised KeyError. It is not used: learned again with the model, or the replay stops."""
    first, move, _, _, _ = moved_replay(monkeypatch)
    await first.execute_move(move, "compiled", None)
    old = {k: v for k, v in first.context["field_reveals"]["s3"].items()
           if k not in ("element", "ancestor_ids", "window_title")}
    replay, move, sent, calls, _ = moved_replay(monkeypatch, saved=old, allow_heal=allow_heal)
    if allow_heal:
        assert await replay.execute_move(move, "compiled", None)
        assert len(calls) == 1 and sent[0][2] == "healed"
    else:
        with pytest.raises(CoreError, match="FOCUS_CHANGED"):
            await replay.execute_move(move, "compiled", None)
        assert sent == [] and calls == []


@pytest.mark.parametrize("other", [{"window": "Other"}, {"window_x": 300}, {"number": 8}])
async def test_after_the_reveal_the_field_must_take_the_focus_in_the_same_window(monkeypatch, other):
    """Codex, eleventh and twelfth rounds: after the click, another window supplied the named field,
    by another title or by the same title at another place; round 29: by the same title at the
    same place, another window by its number."""
    replay, move, sent, _, _ = moved_replay(monkeypatch, before=lambda s: page(folded=True, number=7),
                                            after=lambda s: page(focused=True, **{"number": 7, **other}))
    with pytest.raises(CoreError, match="FOCUS_CHANGED"):
        await replay.execute_move(move, "compiled", None)
    assert sent == [("click", "s3_reveal", "healed")]
    assert "field_reveals" not in replay.context


def test_the_element_is_the_one_at_its_place_under_its_ancestors():
    from handiwork_core.runner import element_key, the_element

    obs = shipping_holds("x")
    field = next(n for n in obs["ax_tree_json"]["nodes"] if n["idx"] == 2)
    key = element_key(obs, field)
    assert key == {"ancestry": ["shipping"], "origin": (812, 96), "width": 220, "height": 28}
    assert the_element(obs, field, key) is field
    # Codex, thirteenth round: Billing's editor appears next to it after the keys.
    alone = sections()
    alone["ax_tree_json"]["nodes"] = [n for n in alone["ax_tree_json"]["nodes"] if n["idx"] != 6]
    first = next(n for n in alone["ax_tree_json"]["nodes"] if n["idx"] == 2)
    assert the_element(shipping_holds("x"), first, element_key(alone, first))["idx"] == 2
    # Billing's editor, holding the text, after Shipping's went away.
    assert the_element(sections("x", shipping=False), field, key) is None
    # Codex, fourteenth round: a replacement under the same ancestors at a new place, or under
    # other ancestors at the same place, cannot be told from the field moving. Neither counts.
    moved = shipping_holds("x")
    box = next(n for n in moved["ax_tree_json"]["nodes"] if n["idx"] == 2)
    box["frame"] = {"x": 812, "y": 120, "w": 220, "h": 28}
    assert the_element(moved, field, key) is None
    swapped = sections("x", shipping=False)
    next(n for n in swapped["ax_tree_json"]["nodes"] if n["idx"] == 6)["frame"] = SEARCH_FRAME
    assert the_element(swapped, field, key) is None
    # A twin row in the same section: only the one at the same place.
    twin = dict(field, idx=7, frame={"x": 812, "y": 130, "w": 220, "h": 28})
    obs["ax_tree_json"]["nodes"].append(twin)
    assert the_element(obs, field, key) is field
    obs["ax_tree_json"]["nodes"].remove(field)
    assert the_element(obs, field, key) is None
    # Two copies stacked at its place, under its ancestors: neither can be told to be it.
    stacked = shipping_holds("x")
    stacked["ax_tree_json"]["nodes"].append(dict(field, idx=8))
    assert the_element(stacked, field, key) is None


class LaggingSection(SwitchingForm):
    """Shipping's editor took the keys; its value reaches AX `lag` looks later. Billing's editor,
    same identifier and name, already holds the whole text."""

    lag = 2

    def __init__(self):
        super().__init__(sections(), lambda text: shipping_holds(text))
        self.looks_after = None

    async def observe(self, include=("ax_tree",)):
        look = await super().observe(include)
        if self.looks_after is not None:
            self.looks_after += 1
            for n in look["ax_tree_json"]["nodes"]:
                if n["idx"] == 6:
                    n["value"] = "downloads"
                if n["idx"] == 2 and self.looks_after <= self.lag:
                    n["value"] = "down"
        return look

    async def ask(self, kind, payload, reply, timeout=None, message_id=None):
        answer = await super().ask(kind, payload, reply, timeout, message_id)
        if kind == "execute_step" and payload["action"] == "type":
            self.looks_after = 0
        return answer


async def test_a_learning_run_reads_on_for_the_field_in_its_own_section(monkeypatch):
    monkeypatch.setattr("handiwork_core.runner.POSTCONDITION_WAIT_S", 2.0)
    screen = LaggingSection()
    run = await looked(screen, HYBRID)
    await run.execute(move_for(TYPE, Target(), run.obs, 1), "vlm", "model")
    shipping = next(n for n in run.obs["ax_tree_json"]["nodes"] if n["idx"] == 2)
    assert shipping["value"] == "downloads" and screen.looks_after > 2



async def test_a_rerender_that_renames_a_wrapper_fails_the_check_instead_of_guessing(monkeypatch):
    """Codex, twelfth and fourteenth rounds: a wrapper renamed while the keys arrived cannot be told
    from another editor taking the field's place. The write is not counted as verified."""
    monkeypatch.setattr("handiwork_core.runner.POSTCONDITION_WAIT_S", 0.3)
    def after(text):
        obs = search_page(value=text)
        obs["ax_tree_json"]["nodes"].append({"idx": 8, "parent": 1, "depth": 2, "role": "AXGroup",
                                            "identifier": "form-2", "frame": SEARCH_FRAME})
        obs["ax_tree_json"]["nodes"][2]["parent"] = 8
        return obs

    screen = SwitchingForm(search_page(), after)
    run = await looked(screen)
    with pytest.raises(CoreError, match="POSTCONDITION_FAILED"):
        await run.execute(move_for(TYPE, Target(), run.obs, 1), "compiled", "ax",
                          verify_field=selector_for(search_field(run), run.obs))


async def test_a_twin_row_at_another_place_does_not_confirm_the_write(monkeypatch):
    """Codex, twelfth round: two rows with identical editors under unnamed wrappers; the typed row
    went away and the other, holding the text, passed."""
    monkeypatch.setattr("handiwork_core.runner.POSTCONDITION_WAIT_S", 0.3)

    def rows(text=None, typed_row=True):
        obs = search_page()
        tree = obs["ax_tree_json"]["nodes"]
        other = dict(tree[2], idx=7, focused=False, value=text,
                     frame={"x": 812, "y": 500, "w": 220, "h": 28})
        tree.append(other)
        if not typed_row:
            tree[:] = [n for n in tree if n["idx"] != 2]
        return obs

    screen = SwitchingForm(rows(), lambda text: rows(text, typed_row=False))
    run = await looked(screen)
    with pytest.raises(CoreError, match="POSTCONDITION_FAILED"):
        await run.execute(move_for(TYPE, Target(), run.obs, 1), "compiled", "ax",
                          verify_field=selector_for(search_field(run), run.obs))


class WindowSwitch(SlowSearch):
    """After the keys, another window of the app is in front, with a search box like this one,
    still showing the start of the text."""

    async def observe(self, include=("ax_tree",)):
        look = await super().observe(include)
        if self.looks_after is not None:
            look["window_title"] = "Settings - Profile 2"
        return look


async def test_a_learning_run_does_not_read_on_in_another_window(monkeypatch):
    monkeypatch.setattr("handiwork_core.runner.POSTCONDITION_WAIT_S", 2.0)
    screen = WindowSwitch(search_page())
    screen.lag = 100
    run = await looked(screen, HYBRID)
    await run.execute(move_for(TYPE, Target(), run.obs, 1), "vlm", "model")
    assert screen.looks_after <= 3


async def test_the_longer_wait_takes_no_target_from_a_dialog_the_step_was_not_learned_with(monkeypatch):
    """Codex, twelfth round: during the longer wait after typing, a sheet came up holding a button
    named as the step's target."""
    monkeypatch.setattr(skill_executor, "TYPED_RESULT_WAIT_S", 4.0)

    def look(state):
        obs = page(focused=True, sheet=state["reads"] >= 3)
        if state["reads"] >= 3:
            obs["ax_tree_json"]["nodes"].append(
                node(20, "AXCheckBox", (300, 250, 40, 20), 15, title=TOGGLE["label"]))
        return obs

    replay, _, _, _, _ = moved_replay(monkeypatch, before=look)
    replay.run.fresh = False
    replay.after_typing = True
    assert await replay.live_target(TOGGLE, ["ax"]) is None


async def test_an_esc_during_the_longer_wait_stops_it(monkeypatch):
    monkeypatch.setattr(skill_executor, "TYPED_RESULT_WAIT_S", 4.0)

    def look(state):
        state["abort"] = state["reads"] >= 2
        return page(focused=True)

    replay, _, _, _, state = moved_replay(monkeypatch, before=look)
    replay.run.fresh = False
    replay.after_typing = True
    with pytest.raises(CoreError, match="USER_ABORT"):
        await replay.live_target(TOGGLE, ["ax"])
    assert state["reads"] < 6


async def test_the_reveals_window_holds_through_the_select_all_before_the_typing(monkeypatch):
    """Codex, twelfth round: the reopened box held text, so the replay selected it all first, and
    then another window presented the same box; the second focus check did not ask for the window."""
    def after(state):
        obs = page(focused=True, window="Other" if state.get("selected") else "Settings")
        box = next(n for n in obs["ax_tree_json"]["nodes"] if n.get("identifier") == "searchInput")
        box["value"] = "old"
        return obs

    replay, move, sent, _, state = moved_replay(monkeypatch, after=after)
    original = replay.run.execute

    async def execute(move, source, resolver, **kwargs):
        if move.step["action"] == "hotkey":
            state["selected"] = True
        await original(move, source, resolver, **kwargs)

    replay.run.execute = execute
    with pytest.raises(CoreError, match="FOCUS_CHANGED"):
        await replay.execute_move(move, "compiled", None)
    assert [a for a, _, _ in sent] == ["click", "hotkey"]  # the reveal, the select-all, no text


async def test_with_repairs_off_an_unusable_saved_reveal_stops_on_focus_not_the_budget(monkeypatch):
    first, move, _, _, _ = moved_replay(monkeypatch)
    await first.execute_move(move, "compiled", None)
    old = {k: v for k, v in first.context["field_reveals"]["s3"].items() if k != "element"}

    def limit(steps=1):
        if steps > 1:
            raise CoreError("MAX_STEPS")

    replay, move, sent, calls, _ = moved_replay(monkeypatch, saved=old, allow_heal=False, limit=limit)
    with pytest.raises(CoreError, match="FOCUS_CHANGED"):
        await replay.execute_move(move, "compiled", None)
    assert sent == [] and calls == []



async def test_a_late_twin_next_to_the_field_does_not_fail_a_correct_write(monkeypatch):
    """Codex, thirteenth round: the search box was the only one of its kind; after the keys
    another, in another section, appeared beside it."""
    def after(text):
        obs = shipping_holds(text)
        return obs

    first = sections()
    first["ax_tree_json"]["nodes"] = [n for n in first["ax_tree_json"]["nodes"] if n["idx"] != 6]
    screen = SwitchingForm(first, after)
    run = await looked(screen)
    field = next(n for n in run.obs["ax_tree_json"]["nodes"] if n["idx"] == 2)
    await run.execute(move_for(TYPE, Target(), run.obs, 1), "compiled", "ax",
                      verify_field=selector_for(field, run.obs))


async def test_the_write_is_not_read_back_from_a_same_titled_window_elsewhere(monkeypatch):
    """Codex, thirteenth round: another window with the same title came forward after the keys."""
    monkeypatch.setattr("handiwork_core.runner.POSTCONDITION_WAIT_S", 0.3)

    def after(text):
        obs = search_page(value=text)
        obs["window_frame"] = {"x": 300, "y": 30, "w": 1200, "h": 800}
        return obs

    screen = SwitchingForm(search_page(), after)
    run = await looked(screen)
    with pytest.raises(CoreError, match="POSTCONDITION_FAILED"):
        await run.execute(move_for(TYPE, Target(), run.obs, 1), "compiled", "ax",
                          verify_field=selector_for(search_field(run), run.obs))


class MovedWindow(SlowSearch):
    async def observe(self, include=("ax_tree",)):
        look = await super().observe(include)
        if self.looks_after is not None:
            look["window_frame"] = {"x": 300, "y": 30, "w": 1200, "h": 800}
        return look


async def test_a_learning_run_does_not_read_on_in_a_same_titled_window_elsewhere(monkeypatch):
    monkeypatch.setattr("handiwork_core.runner.POSTCONDITION_WAIT_S", 2.0)
    screen = MovedWindow(search_page())
    screen.lag = 100
    run = await looked(screen, HYBRID)
    await run.execute(move_for(TYPE, Target(), run.obs, 1), "vlm", "model")
    assert screen.looks_after <= 3


def in_sheet():
    return node(20, "AXCheckBox", (300, 250, 40, 20), 15, title=TOGGLE["label"])


def in_window():
    return node(20, "AXCheckBox", (600, 300, 40, 20), 2, title=TOGGLE["label"])


async def test_after_typing_an_immediate_match_in_a_new_sheet_is_not_taken(monkeypatch):
    """Codex, thirteenth round: the guard ran only after a first miss; a sheet already up at the
    first read held a same-named control."""
    def look(state):
        obs = page(focused=True, sheet=True)
        obs["ax_tree_json"]["nodes"].append(in_sheet())
        return obs

    replay, _, _, _, _ = moved_replay(monkeypatch, before=look)
    replay.run.fresh = False
    replay.after_typing = True
    assert await replay.live_target(TOGGLE, ["ax"]) is None
    replay.after_typing = False  # not after typing: as on HEAD
    assert await replay.live_target(TOGGLE, ["ax"]) is not None


async def test_a_saved_dismissal_after_typing_is_resolved_in_its_own_sheet(monkeypatch):
    monkeypatch.setattr(skill_executor, "SELECTOR_WAIT_S", 2.0)  # HEAD's 1 s, with room
    """Codex, thirteenth round: a saved dismissal right after a typing step is no step of the
    skill; its own sheet is not a dialog in its way, as on HEAD."""
    dismiss = TOGGLE | {"step_id": "s3_dismiss"}

    def look(state):
        obs = page(focused=True, sheet=True)
        if state["reads"] >= 2:
            obs["ax_tree_json"]["nodes"].append(in_sheet())
        return obs

    replay, _, _, _, _ = moved_replay(monkeypatch, before=look)
    replay.run.fresh = False
    replay.after_typing = True
    assert await replay.live_target(dismiss, ["ax"]) is not None


def sheet_flow(sheet_after, control_after=None):
    """The step was learned in a sheet; the window has a control of the target's name all along,
    the sheet comes `sheet_after` reads in, with its own control `control_after` reads in."""
    def look(state):
        obs = page(focused=True, sheet=sheet_after is not None and state["reads"] >= sheet_after)
        obs["ax_tree_json"]["nodes"].append(in_window())
        if control_after is not None and state["reads"] >= control_after:
            obs["ax_tree_json"]["nodes"].append(dict(in_sheet(), idx=21))
        return obs
    return look


async def test_a_match_while_the_learned_sheet_is_missing_waits_for_the_sheet(monkeypatch):
    """Codex, fourteenth round: the window's own control matched at once, before the step's sheet
    came, and was taken. The replay now waits for the sheet and its control."""
    monkeypatch.setattr(skill_executor, "DIALOG_WAIT_S", 3.0)
    replay, _, _, _, state = moved_replay(monkeypatch, before=sheet_flow(4, 4))
    replay.context["dialogs"]["s4"] = [["AXSheet", None, None]]
    replay.run.fresh = False
    target = await replay.live_target(TOGGLE | {"ax_selector": TOGGLE["ax_selector"] | {
        "ancestor_roles": ["AXSheet"], "ancestor_titles": [None]}}, ["ax"])
    assert state["reads"] >= 4  # not taken at the first read, while the sheet was missing
    assert target is not None


async def test_a_learned_sheet_that_never_comes_is_waited_for_then_left_to_the_selector(monkeypatch):
    """As in round 41: after the whole wait, the selector decides (Codex, fourteenth round: an
    incidental dialog seen when learning must not fail a correct window control)."""
    monkeypatch.setattr(skill_executor, "DIALOG_WAIT_S", 3.0)
    replay, _, _, _, state = moved_replay(monkeypatch, before=sheet_flow(None))
    replay.context["dialogs"]["s4"] = [["AXSheet", None, None]]
    replay.run.fresh = False
    target = await replay.live_target(TOGGLE, ["ax"])
    assert state["reads"] >= 10 and target is not None and target.node["idx"] == 20


@pytest.mark.parametrize("sheet", [True, False])
async def test_after_typing_no_target_is_returned_while_a_new_dialog_is_up_on_any_path(monkeypatch, sheet):
    """Codex, fourteenth round: an image-grounded target, resolved on the early path, came back
    over a sheet that had come up after the typing."""
    replay, _, _, _, _ = moved_replay(monkeypatch, before=lambda s: page(focused=True, sheet=sheet))
    replay.after_typing = True
    replay.resolve_live = AsyncMock(return_value=Target(600, 300, None, "phash"))
    target = await replay.live_target(TOGGLE, ["phash"])
    assert (target is None) == sheet


def test_a_named_field_is_learned_only_from_looks_of_one_window():
    """Codex, fourteenth round: the look after the keys was of another window of the app, whose
    search box already held the text."""
    from handiwork_core.compiler.skill_compiler import named_by_identifier

    before = page(focused=True)
    after = page(focused=True, window_x=300)
    box = next(n for n in before["ax_tree_json"]["nodes"] if n.get("identifier") == "searchInput")
    assert named_by_identifier(selector_for(box, before), before, page(focused=True)) == ANCESTRY
    assert named_by_identifier(selector_for(box, before), before, after) is None


async def test_a_window_changed_by_the_models_look_is_not_shown_to_the_model(monkeypatch):
    def before(state):
        model_look = any("window" in include for include in state["includes"])
        return page(folded=True, window_x=300 if model_look else 0)

    replay, move, sent, calls, _ = moved_replay(monkeypatch, before=before)
    with pytest.raises(CoreError, match="FOCUS_CHANGED"):
        await replay.execute_move(move, "compiled", None)
    assert sent == [] and calls == []



@pytest.mark.parametrize("action", ["hotkey", "scroll"])
async def test_after_typing_a_key_or_scroll_step_waits_for_no_new_dialog(monkeypatch, action):
    """Codex, fifteenth round: a Tab right after the typing went out with a dialog up."""
    replay, _, _, _, _ = moved_replay(monkeypatch, before=lambda s: page(focused=True, sheet=True))
    replay.after_typing = True
    replay.resolve_live = AsyncMock(return_value=Target())
    tab = {"step_id": "s4", "action": action, "key": "tab", "label": "Tab"}
    assert await replay.live_target(tab, ["ax"]) is None


IMAGE_STEP = {"step_id": "s4", "action": "click", "label": "Ask", "relative_window_xy": [0.5, 0.5],
              "visual_anchor_phash": "f0f0f0f0f0f0f0f0"}


@pytest.mark.parametrize("after_typing", [True, False])
async def test_after_typing_the_picture_path_judges_the_target_on_the_pictures_own_tree(
    monkeypatch, after_typing
):
    """Codex, fifteenth round: the picture path paired a new picture with an earlier tree, in which
    a dialog that came up after the typing was not up yet."""
    replay, _, _, _, state = moved_replay(monkeypatch, before=lambda s: page(focused=True))
    state["fresh_look"] = lambda: page(focused=True, sheet=True) | {"window_b64": "picture"}
    run = replay.run
    run.observe = lambda obs: setattr(run, "obs", obs)
    replay.after_typing = after_typing
    replay.target = lambda step, allowed: Target(600, 300, None, "phash")
    target = await replay.live_target(IMAGE_STEP, ["phash"])
    assert (target is None) == after_typing  # otherwise as on HEAD: the earlier tree is kept


class WindowAfterTyping(Field):
    """The export flow, where the look after the file name was typed is of another window of the
    app: another document came forward."""

    def snapshot(self):
        snap = super().snapshot()
        if self.typed and self.stage == 3:
            snap["window_frame"] = dict(snap["window_frame"], x=snap["window_frame"]["x"] + 300)
        return snap


def test_a_typing_step_learned_across_two_windows_records_no_whole_field(client, observation):
    """Codex, fifteenth round: the look after the keys was of another window whose field held the
    text, and the step was learned as a whole-field edit, which replays select all to overwrite."""
    d = WindowAfterTyping(observation)
    with client.websocket_connect("/ws") as ws:
        result = d.run(client, ws)
    assert result["compiled"]
    (skill,) = client.get("/api/skills").json()

    async def context():
        return client.app.state.service.store.lookup(skill["bundle_id"], EXAMPLE["task_id"])[1]

    learned = client.portal.call(context)
    assert "s3" not in learned.get("whole_fields", {}) and "s3" not in learned.get("named_fields", {})


async def test_after_typing_a_target_resolved_while_a_new_dialog_was_up_is_not_used(monkeypatch):
    """The target came from a look with a dialog the step was not learned with, which closed by
    the fresh look: it may have been that dialog's control."""
    replay, _, _, _, state = moved_replay(monkeypatch, before=lambda s: page(focused=True, sheet=True))
    state["fresh_look"] = lambda: page(focused=True)
    replay.after_typing = True
    replay.resolve_live = AsyncMock(return_value=Target(300, 260, in_sheet(), "ax"))
    assert await replay.live_target(TOGGLE, ["ax"]) is None



def test_the_element_keeps_its_place_when_it_only_changes_size():
    """chrome-focus-42g: Chrome's search box narrowed from 652 to 624 points once it held text (its
    clear button came up), and the check refused the very field that took the keys."""
    from handiwork_core.runner import element_key, the_element

    before = page(focused=True)
    box = next(n for n in before["ax_tree_json"]["nodes"] if n.get("identifier") == "searchInput")
    after = page(focused=True)
    typed = next(n for n in after["ax_tree_json"]["nodes"] if n.get("identifier") == "searchInput")
    typed["frame"] = dict(box["frame"], w=box["frame"]["w"] - 28)
    assert the_element(after, box, element_key(before, box)) is typed
    typed["frame"] = dict(box["frame"], y=box["frame"]["y"] + 40)  # another place
    assert the_element(after, box, element_key(before, box)) is None
