"""Regression tests for the failure traced in `full-haiku-42` (README section 24): a typing step
learned in a field that took focus by itself, so no click came before it."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from test_full35_replay import node

from handiwork_core.compiler import skill_executor
from handiwork_core.compiler.skill_compiler import ancestor_ids, named_by_identifier, selector_for
from handiwork_core.compiler.skill_executor import SkillExecutor
from handiwork_core.contracts import CoreError
from handiwork_core.grounding.hybrid_grounder import Target, move_for

FRAME = {"x": 0, "y": 25, "w": 1280, "h": 775}
SHEET = ["AXSheet", None, None]
QUERY = "Ask where to save each file before downloading"
ALL_SIGNALS = ("ax", "phash", "relative_xy")


def settings(search_focused, *, search=True, sheet=False, role="AXTextField", elsewhere=False,
             sheet_field=False):
    """Chrome's Settings tab. Until the page has loaded, the address bar holds the focus; then
    Chrome moves it to the search box itself."""
    tree = [
        node(0, "AXWindow", (0, 25, 1280, 775), title="Settings"),
        node(1, "AXTextField", (212, 81, 683, 24), 0, title="Address and search bar",
             identifier="view_1012", value="chrome://settings", focused=not search_focused),
        node(2, "AXWebArea", (0, 120, 1280, 680), 0, title="Settings"),
        node(5, "AXGroup", (0, 120, 300, 680), 2, title="Side panel"),
        node(7, "AXGroup", (300, 120, 700, 60), 2, identifier="toolbar"),
    ]
    if search:
        tree.append(node(3, role, (321, 134, 652, 23), 5 if elsewhere else 7, subrole="AXSearchField",
                         title="Search settings", identifier="searchInput", focused=search_focused))
    if sheet and sheet_field:
        # The page's own modal dialog, with a focused search field of its own carrying the same
        # identifier. It hides the page behind it: only the dialog's field is in the tree.
        tree.append(node(4, "AXGroup", (300, 200, 600, 300), 2, subrole="AXApplicationDialog",
                         title="New contact"))
        tree.append(node(6, "AXTextField", (320, 240, 300, 24), 4, subrole="AXSearchField",
                         title="Search settings", identifier="searchInput", focused=True))
        tree = [n for n in tree if n["idx"] != 3]
        for n in tree:
            n["focused"] = n["idx"] == 6
    elif sheet:
        tree.append(node(4, "AXSheet", (300, 200, 600, 300), 0))
    return {"bundle_id": "com.google.Chrome", "app_name": "Google Chrome", "window_title": "Settings",
            "window_frame": FRAME, "ax_tree_json": {"nodes": tree}}


LEARNED = settings(search_focused=True)
SEARCH_NODE = next(n for n in LEARNED["ax_tree_json"]["nodes"] if n["idx"] == 3)
SEARCH = selector_for(SEARCH_NODE, LEARNED)
TOOLBAR = ancestor_ids(SEARCH_NODE, LEARNED)  # ["toolbar"]
STEP = {"step_id": "s3", "action": "type", "label": "Search settings", "text": QUERY}


def wait_clock(monkeypatch):
    """Up to 3 s of focus wait, read every 0.25 s on a controlled clock."""
    monkeypatch.setattr(skill_executor, "FOCUS_WAIT_S", 3.0)
    monkeypatch.setattr("asyncio.sleep", AsyncMock())
    clock = iter(range(1000))
    monkeypatch.setattr(skill_executor.time, "monotonic", lambda: next(clock) * 0.25)


def chrome_replay(monkeypatch, *, focus_after=None, search=True, sheet=False, field=SEARCH,
                  daemon_refuses=False, refuse_once=False, role="AXTextField", sheet_at_read=None,
                  elsewhere=False, sheet_field=False, named=True, signals=ALL_SIGNALS):
    """A replay at the typing step, right after the click that opened Settings. The search box
    takes focus by itself after `focus_after` reads (never when None)."""
    wait_clock(monkeypatch)
    state = {"reads": 0, "sheet": sheet, "refused": False}

    def look():
        focused = focus_after is not None and state["reads"] >= focus_after and not state["refused"]
        if sheet_at_read is not None and state["reads"] >= sheet_at_read:
            state["sheet"] = True
        return settings(focused, search=search, sheet=state["sheet"], role=role, elsewhere=elsewhere,
                        sheet_field=sheet_field)

    run = SimpleNamespace(obs=look(), fresh=True,
                          options={"allow_heal": True, "selector_signals": list(signals)})

    async def refresh(include):
        state["reads"] += 1
        run.obs = look()

    sent = []

    async def execute(move, source, resolver, **kwargs):
        sent.append((move.step, move.preview, kwargs.get("verify_field")))
        if move.step["action"] == "type" and (daemon_refuses or (refuse_once and not state["refused"])):
            state["refused"] = True  # the daemon's own check, before any key
            raise CoreError("FOCUS_CHANGED")
        run.obs = look()

    run.refresh, run.settle_tree, run.execute = refresh, AsyncMock(return_value=False), execute
    run.approved = {"s3": "approved with the plan, before the wait"}
    context = {"whole_fields": {"s3": field}, "dialogs": {"s3": []},
               "named_fields": {"s3": TOOLBAR} if named else {}}
    replay = SkillExecutor(run, {"steps": [STEP]}, context, "chrome")
    return replay, move_for(STEP, Target(), run.obs, 3), sent, state


def actions(sent):
    return [step["action"] for step, _, _ in sent]


async def test_a_replay_waits_for_a_field_that_takes_focus_by_itself(monkeypatch):
    """full-haiku-42, Chrome download prompt, arm C: the learning run typed into Settings' search
    box, which Chrome had focused by itself, so no click came before the typing step. Both replays
    looked right after the click that opened Settings, before that focus, and stopped with
    FOCUS_CHANGED. The replay now waits, and types once the box reports the focus."""
    replay, move, sent, state = chrome_replay(monkeypatch, focus_after=6)  # 1.5 s later
    assert await replay.execute_move(move, "compiled", None)
    assert actions(sent) == ["type"]
    # Codex, eighth round: a fresh approval, so the daemon expects the field that now has focus.
    assert "s3" not in replay.run.approved
    assert sent[0][2]["identifier"] == "searchInput"  # checked against the search box
    assert state["reads"] >= 6


async def test_nothing_is_clicked_for_a_field_that_never_takes_focus(monkeypatch):
    """Versions that clicked the field when it never took focus were withdrawn: Codex found clicks
    that could land on another control (a field scrolled out of view, an overlay the tree does not
    number, a larger control in front). The replay stops as before."""
    replay, move, sent, state = chrome_replay(monkeypatch)
    with pytest.raises(CoreError, match="FOCUS_CHANGED"):
        await replay.execute_move(move, "compiled", None)
    assert not sent
    assert state["reads"] >= 12  # the whole 3 s


@pytest.mark.parametrize(
    "case",
    ["field missing", "not named when learned", "other context", "another role", "no learned field",
     "ablation without ax"],
)
async def test_late_focus_counts_only_on_the_named_field(monkeypatch, case):
    """Only a field that a stable identifier named alone when the step was learned, in its learned
    place and role, may take the text when its focus comes late. Not in a selector ablation
    without the tree."""
    # A skill without a learned field types directly, and the daemon refuses it.
    replay, move, sent, _ = chrome_replay(
        monkeypatch,
        focus_after=2,
        search=case != "field missing",
        field=None if case == "no learned field" else SEARCH,
        daemon_refuses=case == "no learned field",
        role="AXGroup" if case == "another role" else "AXTextField",
        elsewhere=case == "other context",  # the only search box is in another group
        named=case != "not named when learned",
        signals=("phash", "relative_xy") if case == "ablation without ax" else ALL_SIGNALS,
    )
    with pytest.raises(CoreError, match="FOCUS_CHANGED"):
        await replay.execute_move(move, "compiled", None)
    assert actions(sent) == (["type"] if case == "no learned field" else [])  # the refused one


async def test_a_dialog_the_step_was_not_learned_with_stops_the_wait(monkeypatch):
    replay, move, sent, _ = chrome_replay(monkeypatch, focus_after=2, sheet=True)
    with pytest.raises(CoreError, match="DIALOG_STILL_PRESENT"):
        await replay.execute_move(move, "compiled", None)
    assert not sent


async def test_a_dialog_that_comes_up_during_the_wait_takes_no_text(monkeypatch):
    """Codex: a dialog that came up meanwhile held a focused field that passed for the learned
    one. Every look of the wait is checked for a dialog the step was not learned with."""
    replay, move, sent, _ = chrome_replay(monkeypatch, sheet_at_read=2, sheet_field=True)
    with pytest.raises(CoreError, match="DIALOG_STILL_PRESENT"):
        await replay.execute_move(move, "compiled", None)
    assert not sent


async def test_focus_on_the_right_field_with_a_new_dialog_up_still_sends_no_text(monkeypatch):
    """The focus reached the learned search box, but a sheet the step was not learned with came up
    at the same look: the keys could reach the sheet."""
    replay, move, sent, _ = chrome_replay(monkeypatch, focus_after=2, sheet_at_read=2)
    with pytest.raises(CoreError, match="DIALOG_STILL_PRESENT"):
        await replay.execute_move(move, "compiled", None)
    assert not sent


async def test_a_field_clicked_earlier_in_the_replay_is_clicked_again_as_before(monkeypatch):
    """Codex, fourth round: an earlier version waited before every refocus, and a saved field click
    could then land on another field that had replaced it meanwhile. With a field clicked earlier,
    the replay refocuses exactly as before this change."""
    replay, move, sent, _ = chrome_replay(monkeypatch)
    replay.last_field = {"step_id": "s2", "action": "click", "label": "Search settings",
                         "ax_selector": SEARCH}, 2

    async def execute(move, source, resolver, **kwargs):
        sent.append((move.step, move.preview, kwargs.get("verify_field")))
        replay.run.obs = settings(True)  # the click gives the focus

    replay.run.execute = execute
    assert await replay.execute_move(move, "compiled", None)
    assert [step["step_id"] for step, _, _ in sent] == ["s2", "s3"]


async def test_after_the_daemon_refuses_the_typing_the_wait_reads_afresh(monkeypatch):
    """Codex, seventh round: after the daemon refused the typing, the recovery and the next
    dispatch both accepted the look from before the refusal. The wait starts with a fresh one."""
    replay, move, sent, _ = chrome_replay(monkeypatch, focus_after=0, refuse_once=True)
    with pytest.raises(CoreError, match="FOCUS_CHANGED"):
        await replay.execute_move(move, "compiled", None)
    assert actions(sent) == ["type"]  # the refused one only


ROW = "row-name"  # one identifier for every row's field, as table cells often share one


def contacts(names, focus=None, ids=None, option_list=False):
    """Rows that each hold a "Name" field, with the identifiers in `ids` (by row). `focus` is the
    row whose field has focus, None for the Next button, "option" for a suggestion in a list
    titled "Name"."""
    tree = [
        node(0, "AXWindow", (0, 25, 1024, 700), title="Contacts"),
        node(1, "AXTable", (20, 100, 600, 400), 0, title="contacts"),
        node(2, "AXButton", (700, 600, 80, 24), 0, title="Next", focused=focus is None),
    ]
    for i, name in enumerate(names):
        tree += [node(10 + 2 * i, "AXRow", (20, 100 + 30 * i, 600, 30), 1),
                 node(11 + 2 * i, "AXTextField", (40, 103 + 30 * i, 300, 24), 10 + 2 * i,
                      title="Name", value=name or None, focused=focus == i,
                      identifier=(ids or {}).get(i))]
    if option_list:
        tree += [node(30, "AXList", (40, 200, 300, 100), 0, title="Name"),
                 node(31, "AXStaticText", (40, 200, 300, 22), 30, value="Bob Builder",
                      focused=focus == "option")]
    return {"bundle_id": "com.example.contacts", "app_name": "Contacts", "window_title": "Contacts",
            "window_frame": FRAME, "ax_tree_json": {"nodes": tree}}


def learned(names, ids=None, row=0):
    obs = contacts(names, ids=ids)
    return selector_for(next(n for n in obs["ax_tree_json"]["nodes"] if n["idx"] == 11 + 2 * row), obs)


def late_focus_replay(monkeypatch, looks, whole, ancestry=()):
    """A replay at a typing step into a learned field marked as named when learned. `looks(state)`
    is the tree at each read; `state["selected"]` says select-all was sent."""
    wait_clock(monkeypatch)
    state = {"reads": 0, "selected": False}
    run = SimpleNamespace(obs=looks(state), fresh=True,
                          options={"allow_heal": True, "selector_signals": list(ALL_SIGNALS)})

    async def refresh(include):
        state["reads"] += 1
        run.obs = looks(state)

    sent = []

    async def execute(move, source, resolver, **kwargs):
        sent.append((move.step, move.target.node, kwargs.get("verify_field")))
        if move.step["action"] == "hotkey":
            state["selected"] = True
        run.obs = looks(state)

    run.refresh, run.settle_tree, run.execute = refresh, AsyncMock(return_value=False), execute
    run.approved = {}
    step = {"step_id": "s4", "action": "type", "label": "Name", "text": "Alice"}
    context = {"whole_fields": {"s4": whole}, "dialogs": {"s4": []},
               "named_fields": {"s4": list(ancestry)}}
    replay = SkillExecutor(run, {"steps": [step]}, context, "contacts")
    return replay, move_for(step, Target(), run.obs, 4), sent, state


async def refused(replay, move, sent):
    with pytest.raises(CoreError, match="FOCUS_CHANGED"):
        await replay.execute_move(move, "compiled", None)
    return actions(sent)


@pytest.mark.parametrize(
    "case",
    ["another identifier", "shared identifier", "suggestion list", "no identifier", "no focus at all"],
)
async def test_late_focus_on_a_lookalike_is_not_taken(monkeypatch, case):
    """Codex, second to fourth rounds: focus that arrived during the wait passed for the learned
    field on a lookalike: Bob's "bob-name" for Alice's "alice-name"; one of two fields sharing the
    learned identifier; an option in a suggestion list titled "Name"; a field known only by name.
    And no element reporting focus is no focus on the named field."""
    late = lambda st: st["reads"] >= 2  # noqa: E731
    looks, whole = {
        "another identifier": (lambda st: contacts(["Bob"], ids={0: "bob-name"},
                                                   focus=0 if late(st) else None),
                               learned([""], ids={0: "alice-name"})),
        "shared identifier": (lambda st: contacts(["Bob", ""], ids={0: ROW, 1: ROW},
                                                  focus=0 if late(st) else None),
                              learned([""], ids={0: ROW})),
        "suggestion list": (lambda st: contacts([""], ids={0: "alice-name"}, option_list=True,
                                                focus="option" if late(st) else None),
                            learned([""], ids={0: "alice-name"})),
        "no identifier": (lambda st: contacts(["Bob"], focus=0 if late(st) else None), learned([""])),
        "no focus at all": (lambda st: contacts([""], ids={0: "alice-name"}, focus="nobody"),
                            learned([""], ids={0: "alice-name"})),
    }[case]
    replay, move, sent, _ = late_focus_replay(monkeypatch, looks, whole)
    assert await refused(replay, move, sent) == []


def lone(focused=True):
    """A form where every element but the "Name" field carries an identifier."""
    return {"bundle_id": "com.example.form", "app_name": "Form", "window_title": "Form",
            "window_frame": FRAME, "ax_tree_json": {"nodes": [
                node(0, "AXWindow", (0, 25, 1024, 700), title="Form", identifier="form"),
                node(1, "AXTextField", (40, 200, 300, 24), 0, title="Name", focused=focused),
                node(2, "AXButton", (700, 600, 80, 24), 0, title="Next", identifier="next",
                     focused=not focused)]}}


LONE_NAME = selector_for(lone()["ax_tree_json"]["nodes"][1], lone())


async def test_a_field_without_an_identifier_is_not_named_by_its_absence(monkeypatch):
    """With every other element identified, "no identifier" picks out one field, but it is no
    identity: its late focus is not taken."""
    replay, move, sent, _ = late_focus_replay(
        monkeypatch, lambda st: lone(focused=st["reads"] >= 2), LONE_NAME, ancestry=["form"])
    assert await refused(replay, move, sent) == []


def form(focused=False, *, title="Name", subrole=None, description=None, truncated=False,
         also_focused=False, section="shipping", heading="Shipping"):
    """A form with a "Name" field in an identified section, and a Filter field."""
    tree = [
        node(0, "AXWindow", (0, 25, 1024, 700), title="Form"),
        node(1, "AXScrollArea", (0, 100, 1024, 300), 0),
        node(6, "AXGroup", (20, 150, 600, 200), 1, identifier=section, title=heading),
        node(2, "AXTextField", (40, 200, 300, 24), 6, title=title, subrole=subrole,
             description=description, identifier="alice-name", focused=focused),
        node(3, "AXTextField", (40, 40, 300, 24), 0, title="Filter", identifier="filter",
             focused=also_focused),
        node(4, "AXButton", (700, 600, 80, 24), 0, title="Next", focused=not focused),
    ]
    return {"bundle_id": "com.example.form", "app_name": "Form", "window_title": "Form",
            "window_frame": FRAME, "ax_tree_json": {"nodes": tree, "truncated": truncated}}


@pytest.mark.parametrize(
    "change", ["another name", "another subrole", "another description", "cut tree",
               "two report focus", "another section", "another section title"])
async def test_the_named_field_must_be_the_same_field_in_a_whole_tree(monkeypatch, change):
    """Codex, sixth and eighth rounds: a Billing address field reused the Shipping address field's
    identifier, or the same editor showed up in the Billing section; a cut tree can leave out the
    field's twin; and the field reporting focus counts only when no other element does."""
    def looks(st):
        return form(focused=st["reads"] >= 2,
                    title="Billing name" if change == "another name" else "Name",
                    subrole="AXSecureTextField" if change == "another subrole" else None,
                    description="Billing" if change == "another description" else None,
                    truncated=change == "cut tree", also_focused=change == "two report focus",
                    section="billing" if change == "another section" else "shipping",
                    heading="Billing" if change == "another section title" else "Shipping")

    shown = form()
    field = next(n for n in shown["ax_tree_json"]["nodes"] if n["idx"] == 2)
    replay, move, sent, _ = late_focus_replay(
        monkeypatch, looks, selector_for(field, shown), ancestor_ids(field, shown))
    assert await refused(replay, move, sent) == []


@pytest.mark.parametrize("then", ["Bob's field focused", "no focus", "another role"])
async def test_after_select_all_only_the_named_field_takes_the_text(monkeypatch, then):
    """Codex, third round: select-all went to Alice's filled field, then only Bob's field, focused,
    was shown, and the check after select-all took it by its name. The named field must still
    report the focus itself."""
    def looks(st):
        if st["selected"] and then == "no focus":
            return contacts(["Old"], ids={0: "alice-name"}, focus="nobody")
        if st["selected"] and then == "another role":  # the page rebuilt it around the old id
            obs = contacts(["Old"], ids={0: "alice-name"}, focus=0)
            obs["ax_tree_json"]["nodes"][4]["role"] = "AXGroup"
            return obs
        if st["selected"]:
            return contacts(["Bob"], ids={0: "bob-name"}, focus=0)
        return contacts(["Old"], ids={0: "alice-name"}, focus=0 if st["reads"] >= 2 else None)

    replay, move, sent, _ = late_focus_replay(monkeypatch, looks, learned([""], ids={0: "alice-name"}))
    assert await refused(replay, move, sent) == ["hotkey"]


def with_copy(obs, idx):
    """The same look with a second element carrying the search box's identifier."""
    return {**obs, "ax_tree_json": {"nodes": [*obs["ax_tree_json"]["nodes"],
                                              node(idx, "AXStaticText", (321, 300, 200, 20), 2,
                                                   identifier="searchInput")]}}


def test_only_a_focused_field_that_an_identifier_names_alone_is_recorded():
    """Codex, third to sixth rounds. Recorded: one element with the identifier before the typing
    and after it, focused before it, in whole trees, and in no repeated container. Not recorded: a
    copy that only showed the typed value afterwards, a shared row identifier (even with one row
    shown, and even above the five ancestors a selector keeps), a field with no identifier or a
    generated one."""
    typed_in, after = LEARNED, settings(search_focused=True)
    cut = {**LEARNED, "ax_tree_json": {**LEARNED["ax_tree_json"], "truncated": True}}
    assert named_by_identifier(SEARCH, typed_in, after) == ["toolbar"]
    assert named_by_identifier(SEARCH, None, after) is None
    assert named_by_identifier(SEARCH, typed_in, None) is None
    assert named_by_identifier(SEARCH, cut, after) is None
    assert named_by_identifier(SEARCH, typed_in, cut) is None
    assert named_by_identifier(SEARCH, settings(search_focused=False), after) is None  # took no keys
    assert named_by_identifier(SEARCH, settings(True, search=False), after) is None  # shown only after
    assert named_by_identifier(SEARCH, with_copy(typed_in, 40), after) is None
    assert named_by_identifier(SEARCH, typed_in, with_copy(after, 40)) is None
    moved = settings(True, elsewhere=True)  # after the typing, under another identified group
    for n in moved["ax_tree_json"]["nodes"]:
        if n["idx"] == 5:
            n["identifier"] = "panel"
    assert named_by_identifier(SEARCH, typed_in, moved) is None
    unnamed = {k: v for k, v in SEARCH.items() if k != "identifier"}
    assert named_by_identifier(unnamed, typed_in, after) is None
    assert named_by_identifier(SEARCH | {"identifier": "TextField_QMLTYPE_50"}, typed_in, after) is None
    row = contacts([""], ids={0: "alice-name"}, focus=0)
    assert named_by_identifier(learned([""], ids={0: "alice-name"}), row, row) is None  # in a row
    assert named_by_identifier(LONE_NAME, lone(), lone()) is None
    deep = [node(0, "AXWindow", (0, 0, 900, 900)), node(1, "AXRow", (0, 0, 900, 30), 0)]
    deep += [node(i, "AXGroup", (0, 0, 900, 30), i - 1) for i in range(2, 8)]
    deep.append(node(8, "AXTextField", (0, 0, 90, 20), 7, title="Name", identifier="alice-name",
                     focused=True))
    tree = {"ax_tree_json": {"nodes": deep}}
    far = selector_for(deep[-1], tree)
    assert "AXRow" not in far["ancestor_roles"]
    assert named_by_identifier(far, tree, tree) is None


def test_the_learning_run_records_a_field_its_identifier_names(client, observation):
    """The export sandbox's file name field ("input-filename") is the only element with that
    identifier, so its typing step is recorded as named."""
    from test_review35 import EXAMPLE, Field, learn_field

    d = Field(observation)
    with client.websocket_connect("/ws") as ws:
        learn_field(client, ws, d)
    (skill,) = client.get("/api/skills").json()

    async def context():
        return client.app.state.service.store.lookup(skill["bundle_id"], EXAMPLE["task_id"])[1]

    assert list(client.portal.call(context)["named_fields"]) == ["s3"]
