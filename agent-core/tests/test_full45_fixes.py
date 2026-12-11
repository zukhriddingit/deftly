"""Regression tests for the failures traced in `full-haiku-45` (README section 25)."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from test_full35_replay import node

from handiwork_core.compiler import skill_executor
from handiwork_core.compiler.skill_compiler import (
    Trace,
    in_view,
    screen_state,
    search_field_context,
    selector_for,
)
from handiwork_core.compiler.skill_executor import SkillExecutor, content_repair, reads_label, search_field
from handiwork_core.contracts import CoreError
from handiwork_core.grounding.hybrid_grounder import Target, move_for
from handiwork_core.runner import HYBRID, Run

# --- Finder rename: icons scrolled out of the sidebar flicker in size -----------------------------


def finder(icon_h=11, name="minutes.txt", visible_icon_h=16, menu=None):
    """Finder's window: a sidebar scroll area whose outline runs past the window's bottom edge,
    with an icon below it (y 665) whose size changes from read to read, and the file's name."""
    tree = [
        node(0, "AXWindow", (52, 92, 920, 436), title="finder_task2"),
        node(1, "AXScrollArea", (60, 144, 188, 376), 0),
        node(2, "AXOutline", (59, 143, 173, 748), 1, title="sidebar"),
        node(3, "AXImage", (80, 300, 18, visible_icon_h), 2),
        node(4, "AXImage", (80, 665, 18, icon_h), 2),
        node(5, "AXStaticText", (290, 230, 80, 18), 0, value=name),
    ]
    if menu:
        tree += [
            node(6, "AXPopUpButton", (500, 500, 100, 20), 0, title="Sort"),
            node(7, "AXMenu", (500, 520, 120, 80), 6),
            node(8, "AXMenuItem", (500, 560, 120, 20), 7, title=menu),
        ]
    return {"bundle_id": "com.apple.finder", "window_title": "finder_task2",
            "window_frame": {"x": 52, "y": 92, "w": 920, "h": 436}, "ax_tree_json": {"nodes": tree}}


def test_a_node_scrolled_out_of_view_is_not_part_of_the_screen():
    """full-haiku-45, Finder rename, learning: the sidebar's icons below the window's bottom edge
    were 11, 15 or 17 points high from one read to the next, so no two looks were the same screen."""
    assert screen_state(finder(icon_h=11)) == screen_state(finder(icon_h=15))
    assert [n["idx"] for n in in_view(finder())] == [0, 1, 2, 3, 5]
    # What the screen does show still counts: an icon in view, and the file's name.
    assert screen_state(finder(visible_icon_h=16)) != screen_state(finder(visible_icon_h=20))
    assert screen_state(finder(name="draft.txt")) != screen_state(finder(name="minutes.txt"))


def test_a_document_taller_than_its_scroll_area_still_counts():
    """Fable review: a text area runs past its scroll area (its centre may lie outside it); what it
    shows is on screen, so its value counts. Only a scroll area clips here, and only what it shows
    none of."""
    def editor(text):
        look = finder()
        look["ax_tree_json"]["nodes"].append(node(9, "AXTextArea", (60, 144, 188, 2000), 1, value=text))
        return look

    assert screen_state(editor("type X")) != screen_state(editor("type X\ntype X"))
    assert 9 in [n["idx"] for n in in_view(editor("a"))]


def test_a_menu_below_its_window_still_counts():
    """A pop-up's menu floats over the window's edge: its items are on screen (`out_of_view`)."""
    assert screen_state(finder(menu="Name")) != screen_state(finder(menu="Kind"))


def test_returns_that_only_toggle_editing_are_seen_as_a_cycle():
    """full-haiku-45, Finder rename: ten Returns after the rename took the name in and out of
    editing, which the tree does not show. The cycle rule now sees the same screen each time and
    tells the model, where before the flickering icons hid the cycle."""
    ret = {"action": "hotkey", "key": "return", "label": "hotkey"}
    looks = [finder(icon_h=h) for h in (11, 15, 17, 11, 15)]
    run = Run(dict(arm=HYBRID, task_id="t", max_steps=18), None, None, None)
    run.trace = [Trace(dict(ret), look, Target()) for look in looks[:4]]
    assert run.cycle_length(Trace(dict(ret), looks[4], Target())) == 2
    # The file name changing is progress, not a cycle.
    run.trace = [Trace(dict(ret), finder(name=n), Target()) for n in ("a", "b", "c", "d")]
    assert run.cycle_length(Trace(dict(ret), finder(name="e"), Target())) is None


# --- VS Code quick open: a row clicked by its point, repaired onto the same row -------------------

LABEL = "target_module.py src/app/core"


def palette(rows=1, row_h=22, extra=None, folder="src/app/core"):
    """VS Code's Quick Open, as the repair saw it: a web area, the result list, and each row one
    pressable text whose value runs its parts together, over its two parts."""
    tree = [
        node(0, "AXWindow", (0, 30, 900, 640), title="vscode_nav"),
        node(1, "AXWebArea", (0, 30, 900, 640), 0, title="vscode_nav"),
        node(2, "AXTextField", (179, 44, 544, 23), 1, title="Search files by name", value="target_module.py"),
        node(3, "AXList", (172, 74, 558, 29 + 22 * (rows - 1)), 1, actions=["AXPress"]),
    ]
    for i in range(rows):
        top = 74 + 22 * i
        base = 10 + 3 * i
        tree += [
            node(base, "AXStaticText", (178, top, 546, row_h), 3, actions=["AXPress"],
                 value="target_module.pysrc/app/corefile results"),
            node(base + 1, "AXStaticText", (209, top + 4, 116, 15), base, value="  target_module.py"),
            node(base + 2, "AXStaticText", (331, top + 5, 70, 14), base, value="  " + folder),
        ]
    tree += extra or []
    return {"bundle_id": "com.microsoft.VSCode", "window_title": "vscode_nav",
            "window_frame": {"x": 0, "y": 30, "w": 900, "h": 640}, "ax_tree_json": {"nodes": tree}}


POINT = (270.0, 85.0)  # the model's x=0.3, y=0.086 of the 900 x 640 window
PAGE_STEP = {"role": None, "page": True}


def test_a_repair_may_click_the_row_whose_own_texts_read_the_label():
    """full-haiku-45, VS Code quick open, moved: the learning run clicked the result row by its
    point (it had no number), so the step had no control. The repair answered the same row by its
    point and was refused (no_stored_role). The row's two texts, one space apart, read the label;
    its own text runs them together ("target_module.pysrc/app/corefile results")."""
    look = palette()
    assert reads_label(look, *POINT, LABEL)
    target = Target(*POINT, None, "vlm")
    assert content_repair(PAGE_STEP, target, look, LABEL, LABEL, "click")
    assert not reads_label(look, 270.0, 120.0, LABEL)  # below the row


def vscode_row(folder="src/app/core"):
    """The row as the VM's tree had it (full-haiku-45 dump): the row's own text over nested groups
    with its icon glyph, its two parts, "file results" and an "Open to the Side" button."""
    tree = [
        node(0, "AXWindow", (0, 30, 900, 640), title="vscode_nav"),
        node(1, "AXWebArea", (0, 30, 900, 640), 0, title="vscode_nav"),
        node(288, "AXList", (172, 74, 558, 29), 1, actions=["AXPress"]),
        node(289, "AXGroup", (178, 74, 546, 22), 288),
        node(290, "AXStaticText", (178, 74, 546, 22), 289, actions=["AXPress"],
             value="\ue07btarget_module.pysrc/app/corefile results\ueb56"),
        node(293, "AXGroup", (182, 74, 456, 22), 290, actions=["AXPress"]),
        node(295, "AXGroup", (187, 74, 451, 22), 293),
        node(296, "AXGroup", (187, 74, 22, 22), 295),
        node(297, "AXStaticText", (187, 75, 20, 20), 296, value="\ue07b"),
        node(298, "AXGroup", (209, 74, 429, 22), 295),
        node(299, "AXStaticText", (209, 78, 116, 15), 298, value="target_module.py"),
        node(300, "AXGroup", (331, 79, 70, 14), 298, actions=["AXPress"]),
        node(301, "AXStaticText", (331, 79, 70, 14), 300, value=folder),
        node(302, "AXGroup", (641, 74, 55, 22), 290),
        node(303, "AXStaticText", (641, 79, 55, 13), 302, value="file results"),
        node(304, "AXToolbar", (696, 75, 24, 21), 290),
        node(305, "AXButton", (700, 76, 20, 20), 304, title="Open to the Side"),
        node(307, "AXStaticText", (702, 78, 16, 16), 305, value="\ueb56"),
    ]
    return {"bundle_id": "com.microsoft.VSCode", "window_title": "vscode_nav",
            "window_frame": {"x": 0, "y": 30, "w": 900, "h": 640}, "ax_tree_json": {"nodes": tree}}


def test_the_row_as_the_vm_listed_it():
    """The parts sit in nested groups beside an icon glyph (no words, left out), "file results"
    and a button: the groups that hold exactly the two parts are the row."""
    assert reads_label(vscode_row(), *POINT, LABEL)
    assert content_repair(PAGE_STEP, Target(*POINT, None, "vlm"), vscode_row(), LABEL, LABEL, "click")
    assert not reads_label(vscode_row(), 710, 85, LABEL)  # Open to the Side
    assert not reads_label(vscode_row(), 660, 85, LABEL)  # "file results", outside the parts' groups
    assert not reads_label(vscode_row("src/app/core_legacy"), *POINT, LABEL)


def test_an_icon_glyph_beside_the_parts_is_left_out():
    """An icon glyph (no words) in the same group as the parts does not stop the group reading
    the label."""
    look = vscode_row()
    for n in look["ax_tree_json"]["nodes"]:
        if n["idx"] in (297, 299, 300):
            n["parent"] = 295
    look["ax_tree_json"]["nodes"] = [n for n in look["ax_tree_json"]["nodes"] if n["idx"] not in (296, 298)]
    assert reads_label(look, *POINT, LABEL)


def test_a_hidden_text_in_the_row_leaves_what_it_reads_unknown():
    """Fable review, second round: a third text under a zero-size wrapper is part of the row. It
    is not dropped from what the row reads, and as the screen may not show it, the row does not
    count."""
    look = vscode_row()
    look["ax_tree_json"]["nodes"] += [node(310, "AXGroup", (400, 80, 0, 0), 298),
                                      node(311, "AXStaticText", (400, 80, 60, 14), 310, value="(deleted)")]
    assert not reads_label(look, *POINT, LABEL)
    look["ax_tree_json"]["nodes"][-1]["frame"] = {"x": 400, "y": 80, "w": 0, "h": 0}
    assert not reads_label(look, *POINT, LABEL)
    # A part the screen may not show does not complete the label either.
    look = vscode_row()
    for n in look["ax_tree_json"]["nodes"]:
        if n["idx"] == 301:
            n["frame"] = {"x": 331, "y": 79, "w": 0, "h": 0}
    assert not reads_label(look, *POINT, LABEL)


def test_a_row_for_another_file_is_not_the_row():
    """Fable review: "core" is in "core_legacy" once the separators are gone; the parts are not."""
    assert not reads_label(palette(folder="src/app/core_legacy"), *POINT, LABEL)
    assert not reads_label(palette(folder="old/src/app/core"), *POINT, LABEL)


def test_a_control_in_the_row_is_not_the_row():
    """Fable review: a row may carry its own buttons (open to the side, remove from recent)."""
    side = node(40, "AXButton", (250, 76, 40, 18), 10, title="Open to the Side")
    assert not reads_label(palette(extra=[side]), *POINT, LABEL)
    assert reads_label(palette(extra=[side]), 400, 85, LABEL)  # the row beside the button


def test_rows_whose_texts_both_read_the_label_are_not_told_apart():
    assert not reads_label(palette(rows=2), *POINT, LABEL)


def test_a_text_taller_than_a_row_is_not_a_row():
    assert not reads_label(palette(row_h=60), *POINT, LABEL)


def test_an_exact_text_elsewhere_is_the_one_that_reads_the_label():
    """The row's parts count only when no text reads the label exactly."""
    exact = node(40, "AXStaticText", (600, 300, 200, 18), 1, value=LABEL)
    assert not reads_label(palette(extra=[exact]), *POINT, LABEL)
    assert reads_label(palette(extra=[exact]), 650, 305, LABEL)


def test_a_link_that_starts_with_the_label_is_not_it():
    """Fable review: a learned click on the page text "Sign in", repaired onto the link "Sign in
    with Google": no text reads "Sign in", and no row's texts do."""
    link = [node(40, "AXLink", (600, 300, 200, 20), 1, title="Sign in with Google"),
            node(41, "AXStaticText", (610, 302, 60, 16), 40, value="Sign in"),
            node(42, "AXStaticText", (672, 302, 90, 16), 40, value="with Google")]
    assert not reads_label(palette(extra=link), 640, 310, "Sign in")
    assert not content_repair(PAGE_STEP, Target(640, 310, None, "vlm"), palette(extra=link), "Sign in",
                              "Sign in", "click")


# --- Notes search: a search field with no identifier takes the focus late --------------------------

QUERY = "HANDIWORK_BENCH_7731"
STEP = {"step_id": "s2", "action": "type", "label": "(unnamed)", "text": QUERY}


def notes(search, *, collapsed=True, value=None, other_field_focused=False, title="Notes – No notes",
          identifier=None, field_title=None, in_row=False, toolbar_id="_NS:6", reported=None,
          lists_focused=True, twin=False):
    """Notes with its Search button (a button with the search-field subrole, 38 points wide) and,
    once clicked, the search field that opens beside it. Its folder list and selected row report
    focus too. `twin`: a second search field with the same name and ancestors."""
    tree = [
        node(0, "AXWindow", (0, 30, 1000, 680), title=title, identifier=toolbar_id),
        node(1, "AXToolbar", (0, 30, 1000, 60), 0),
        node(2, "AXGroup", (760, 44, 250, 42), 1),
        node(3, "AXTable", (239, 90, 282, 610), 0, title="My Notes as List", focused=lists_focused),
        node(4, "AXCell", (30, 110, 200, 32), 0, title="Notes, No notes", focused=lists_focused),
        node(5, "AXTextField", (600, 120, 200, 22), 0, title="Title", focused=other_field_focused),
    ]
    holder = 2
    if in_row:
        tree.append(node(9, "AXRow", (760, 44, 250, 42), 2))
        holder = 9
    if search:
        tree.append(node(6, "AXTextField", (764, 47, 240, 36), holder, subrole="AXSearchField",
                         focused=search == "focused", value=value, identifier=identifier, title=field_title))
    if collapsed:
        # As in the VM: a button with the search-field subrole, not a second field.
        tree.append(node(7, "AXButton", (966, 46, 38, 38), 2, subrole="AXSearchField", title="Search",
                         description="Search"))
    if twin:
        tree.append(node(8, "AXTextField", (764, 400, 240, 36), 2, subrole="AXSearchField"))
    return {"bundle_id": "com.apple.Notes", "window_title": reported or title,
            "window_frame": {"x": 0, "y": 30, "w": 1000, "h": 680}, "ax_tree_json": {"nodes": tree}}


TYPED_IN = notes("focused")
TYPED = notes("focused", collapsed=False, value=QUERY)
FIELD = selector_for(next(n for n in TYPED["ax_tree_json"]["nodes"] if n["idx"] == 6), TYPED)
PLACE = ["_NS:6"]


def test_a_search_field_that_took_the_keys_is_recorded():
    """full-haiku-45, Notes search, learning: the search field that opened has no identifier. It
    is recorded with its stable ancestor identifiers, as a named field is."""
    assert FIELD["subrole"] == "AXSearchField" and FIELD["index"] == 0
    assert search_field_context(FIELD, TYPED_IN, TYPED) == PLACE
    cut = {**TYPED_IN, "ax_tree_json": {**TYPED_IN["ax_tree_json"], "truncated": True}}
    assert search_field_context(FIELD, cut, TYPED) is None
    assert search_field_context(FIELD, TYPED_IN, cut) is None
    assert search_field_context(FIELD, None, TYPED) is None
    assert search_field_context(FIELD, TYPED_IN, None) is None
    assert search_field_context(FIELD, notes("shown"), TYPED) is None  # it did not have the focus
    assert search_field_context(FIELD, notes(None), TYPED) is None  # not there before the typing
    other = notes("focused", collapsed=False, value=QUERY, title="Notes – 1 note")
    assert search_field_context(FIELD, TYPED_IN, other) is None  # another window afterwards
    moved = notes("focused", collapsed=False, value=QUERY, toolbar_id="_NS:9")
    assert search_field_context(FIELD, TYPED_IN, moved) is None  # other ancestors afterwards
    # Only a search field, and only one with no stable identifier (`named_by_identifier` has those).
    assert search_field_context(FIELD | {"subrole": None}, TYPED_IN, TYPED) is None
    assert search_field_context(FIELD | {"identifier": "search"}, TYPED_IN, TYPED) is None
    # A field with a stable identifier is never a search field here, even when the identifier did
    # not name it alone (`named_by_identifier`).
    assert search_field_context(NAMED, notes("focused", identifier="search"), NAMED_LOOK) is None
    twins = notes("focused", twin=True)
    assert search_field_context(FIELD, twins, TYPED) is None  # a twin before the typing
    after_twin = notes("focused", collapsed=False, value=QUERY, twin=True)
    assert search_field_context(FIELD, TYPED_IN, after_twin) is None  # a twin after it
    row = notes("focused", in_row=True)
    in_row = selector_for(next(n for n in row["ax_tree_json"]["nodes"] if n["idx"] == 6), row)
    assert search_field_context(in_row, row, row) is None  # rows repeat their fields


def test_the_live_search_field_is_the_learned_one_exactly():
    assert search_field(FIELD, PLACE, TYPED_IN)["idx"] == 6
    assert search_field(FIELD, PLACE, notes(None)) is None  # the Search button is not the field
    # Fable review: a twin with no name of its own is told apart only by its index.
    assert search_field(FIELD, PLACE, notes("focused", twin=True)) is None
    assert search_field(FIELD, PLACE, notes("focused", identifier="search")) is None
    assert search_field(FIELD, PLACE, notes("focused", field_title="Search all accounts")) is None
    assert search_field(FIELD, PLACE, notes("focused", toolbar_id="_NS:9")) is None
    assert search_field(FIELD, PLACE, notes("focused", title="Recently Deleted")) is None
    cut = {**TYPED_IN, "ax_tree_json": {**TYPED_IN["ax_tree_json"], "truncated": True}}
    assert search_field(FIELD, PLACE, cut) is None


def wait_clock(monkeypatch):
    monkeypatch.setattr(skill_executor, "FOCUS_WAIT_S", 3.0)
    monkeypatch.setattr("asyncio.sleep", AsyncMock())
    clock = iter(range(1000))
    monkeypatch.setattr(skill_executor.time, "monotonic", lambda: next(clock) * 0.25)


def notes_replay(monkeypatch, looks, *, recorded=True, named=None, field=None,
                 signals=("ax", "phash", "relative_xy")):
    """A replay at the typing step, right after the click on Search. `looks(reads)` is the tree on
    each read."""
    wait_clock(monkeypatch)
    state = {"reads": 0}
    run = SimpleNamespace(obs=looks(0), fresh=True,
                          options={"allow_heal": True, "selector_signals": list(signals)})

    async def refresh(include):
        state["reads"] += 1
        run.obs = looks(state["reads"])

    sent = []

    async def execute(move, source, resolver, **kwargs):
        sent.append((move.step, kwargs.get("verify_field")))
        run.obs = looks(state["reads"])

    run.refresh, run.settle_tree, run.execute = refresh, AsyncMock(return_value=False), execute
    run.approved = {"s2": "approved with the plan, before the wait"}
    run.model = AsyncMock(side_effect=AssertionError("no model call"))
    context = {"whole_fields": {"s2": field or FIELD}, "dialogs": {"s2": []},
               "search_fields": {"s2": PLACE} if recorded else {}}
    if named is not None:
        context["named_fields"] = named
    replay = SkillExecutor(run, {"steps": [STEP]}, context, "notes")
    return replay, move_for(STEP, Target(), run.obs, 2), sent, state


def opening(after=4, **kwargs):
    """The Search button alone, then the field shown, then (from read `after`) with the focus."""
    def look(reads):
        if reads < 2:
            return notes(None)
        return notes("focused" if reads >= after else "shown", **kwargs)
    return look


async def test_a_replay_waits_for_a_search_field_that_takes_the_focus_late(monkeypatch):
    """full-haiku-45, Notes search, arm C: the replay looked right after the click on Search, before
    the search field had the focus, and stopped with FOCUS_CHANGED within a second. It now waits,
    and types once the field reports the focus, into that field only."""
    replay, move, sent, state = notes_replay(monkeypatch, opening())
    assert await replay.execute_move(move, "compiled", None)
    assert [step["action"] for step, _ in sent] == ["type"]
    assert sent[0][1]["subrole"] == "AXSearchField"  # the daemon types into this field only
    assert "s2" not in replay.run.approved  # a fresh approval for the field that has the focus
    assert state["reads"] >= 4


async def test_a_search_field_that_never_takes_the_focus_is_not_typed_into(monkeypatch):
    replay, move, sent, state = notes_replay(monkeypatch, opening(after=10_000))
    with pytest.raises(CoreError, match="FOCUS_CHANGED"):
        await replay.execute_move(move, "compiled", None)
    assert not sent
    assert state["reads"] >= 12  # the whole 3 s, and no reveal (no model call)


async def test_no_wait_for_a_field_that_was_not_recorded(monkeypatch):
    replay, move, sent, state = notes_replay(monkeypatch, opening(), recorded=False)
    with pytest.raises(CoreError, match="FOCUS_CHANGED"):
        await replay.execute_move(move, "compiled", None)
    assert not sent and state["reads"] == 0


async def test_no_wait_without_the_tree(monkeypatch):
    replay, move, sent, state = notes_replay(monkeypatch, opening(), signals=("phash", "relative_xy"))
    with pytest.raises(CoreError, match="FOCUS_CHANGED"):
        await replay.execute_move(move, "compiled", None)
    assert not sent


async def test_another_text_field_with_the_focus_stops_the_text(monkeypatch):
    """Lists and rows may report focus beside a search field (Notes' folder list does); another
    text field may not."""
    replay, move, sent, _ = notes_replay(monkeypatch, opening(other_field_focused=True))
    with pytest.raises(CoreError, match="FOCUS_CHANGED"):
        await replay.execute_move(move, "compiled", None)
    assert not sent


async def test_the_focus_must_arrive_in_the_window_the_wait_began_in(monkeypatch):
    def look(reads):
        if reads < 2:
            return notes(None)
        return notes("focused", title="Notes – 1 note")  # another window, same field

    replay, move, sent, _ = notes_replay(monkeypatch, look)
    with pytest.raises(CoreError, match="FOCUS_CHANGED"):
        await replay.execute_move(move, "compiled", None)
    assert not sent


async def test_the_window_the_daemon_reports_must_stay_the_same(monkeypatch):
    """The wait holds the app and window it began in as the daemon reports them, not only as the
    tree names them (a sheet is reported as the window)."""
    def look(reads):
        if reads < 2:
            return notes(None)
        return notes("focused", reported="Export")

    replay, move, sent, _ = notes_replay(monkeypatch, look)
    with pytest.raises(CoreError, match="FOCUS_CHANGED"):
        await replay.execute_move(move, "compiled", None)
    assert not sent


async def test_the_check_after_select_all_keeps_the_window(monkeypatch):
    """A field that already holds text is selected first; before the typing, the field must still
    have the focus in the window the wait began in."""
    def look(reads):
        if reads < 2:
            return notes(None)
        if reads < 4:
            return notes("focused", value="old query")
        return notes("focused", value="old query", reported="Export")  # after the select-all

    replay, move, sent, state = notes_replay(monkeypatch, look)

    async def execute(move, source, resolver, **kwargs):
        sent.append((move.step, kwargs.get("verify_field")))
        state["reads"] += 1
        replay.run.obs = look(state["reads"] + 1)

    replay.run.execute = execute
    with pytest.raises(CoreError, match="FOCUS_CHANGED"):
        await replay.execute_move(move, "compiled", None)
    assert [step["action"] for step, _ in sent] == ["hotkey"]  # the select-all, and no text


async def test_a_field_that_gained_a_name_of_its_own_is_another_field(monkeypatch):
    replay, move, sent, _ = notes_replay(monkeypatch, opening(field_title="Search all accounts"))
    with pytest.raises(CoreError, match="FOCUS_CHANGED"):
        await replay.execute_move(move, "compiled", None)
    assert not sent


NAMED_LOOK = notes("focused", collapsed=False, value=QUERY, identifier="search")
NAMED = selector_for(next(n for n in NAMED_LOOK["ax_tree_json"]["nodes"] if n["idx"] == 6), NAMED_LOOK)


async def test_a_named_field_keeps_its_own_rule(monkeypatch):
    """A step recorded as named keeps the stricter rule: no other element may report focus, not
    even a list. Without the lists' focus, the same field is typed into."""
    replay, move, sent, _ = notes_replay(monkeypatch, opening(identifier="search"), named={"s2": PLACE},
                                         field=NAMED, recorded=False)
    with pytest.raises(CoreError, match="FOCUS_CHANGED"):
        await replay.execute_move(move, "compiled", None)
    assert not sent
    replay, move, sent, _ = notes_replay(monkeypatch, opening(identifier="search", lists_focused=False),
                                         named={"s2": PLACE}, field=NAMED, recorded=False)
    assert await replay.execute_move(move, "compiled", None)
    assert [step["action"] for step, _ in sent] == ["type"]


def test_the_learning_run_records_a_search_field_with_no_identifier(client, observation):
    """The export sandbox's file name field, made a search field with no identifier, is recorded
    as a search field and not as named."""
    from test_review35 import EXAMPLE, Field, learn_field

    class SearchField(Field):
        def snapshot(self):
            snap = super().snapshot()
            for n in snap["ax_tree_json"]["nodes"]:
                if n.get("identifier") == "input-filename":
                    n["subrole"] = "AXSearchField"
                    del n["identifier"]
            return snap

    d = SearchField(observation)
    with client.websocket_connect("/ws") as ws:
        learn_field(client, ws, d)
    (skill,) = client.get("/api/skills").json()

    async def context():
        return client.app.state.service.store.lookup(skill["bundle_id"], EXAMPLE["task_id"])[1]

    learned = client.portal.call(context)
    assert list(learned["search_fields"]) == ["s3"] and "s3" not in learned.get("named_fields", {})
    assert isinstance(learned["search_fields"]["s3"], list)


# --- The goal check: a title without Edited is the save's evidence --------------------------------


def test_a_title_without_edited_is_enough_evidence_of_a_save(observation):
    """full-haiku-45, TextEdit replace word, arm B: the goal check saw "label.txt" with no Edited
    and still said not achieved twice, because "the save is not evidenced on screen beyond the
    absence of an edited mark" (NO_PROGRESS; the end state passed). A learning run would have lost
    its skill."""
    from handiwork_core.grounding.prompting import render_request

    options = dict(arm=HYBRID, task_id="t", prompt="Replace amber with violet and save")
    system = render_request(options, observation, [], [], "verify_goal", 3).system
    assert "A save under the document's own name, with no save sheet still open" in system
    assert "shows only in the app's own unsaved-changes mark, and that is enough evidence" in system
    assert "once the content shows the asked change" in system
    assert "In an app that puts Edited in the window title while changes are unsaved" in system
    assert "a title without Edited means saved and Edited means not saved" in system
    assert "do not call such a save unconfirmed for lack of one" in system
    # Fable review: a clean title is no evidence of a save under a new name or an export.
    assert "This does not cover a save under a new name or an export, which need the message" in system
    assert "no longer says Edited" not in system


# --- The control list shows a focused text input's selection ---------------------------------------


def test_the_model_sees_which_word_a_double_click_selected(observation):
    """fix45-check-1, TextEdit replace word, arm B: a double-click by point selected "marks", not
    "amber", and the model typed "violet" over it, unable to tell from the screenshot. The daemon
    now reports a focused text input's selection (`selected_text`), and the list shows it."""
    from handiwork_core.grounding.prompting import describe, render_request

    area = node(2, "AXTextArea", (79, 87, 656, 384), 1, identifier="First Text View",
                value="The amber buoy marks the inlet.", focused=True, selected_text="marks")
    assert describe(1, area) == '[1] text area "First Text View" value="The amber buoy marks the inlet." ' \
                                'selected="marks" (focused)'
    plain = {k: v for k, v in area.items() if k != "selected_text"}
    assert "selected=" not in describe(1, plain)
    # A cut selection says so (Codex, round 24).
    cut = describe(1, area | {"selected_text": "x" * 80})
    assert f'selected="{"x" * 60}..." (selection cut: 80 characters)' in cut
    system = render_request(dict(arm=HYBRID, task_id="t", prompt="Replace amber with violet"),
                            observation, [], [], "next_action", 1).system
    assert 'what is selected in it as selected="...", or says (nothing selected): before' in system
    pure = render_request(dict(arm="arm_a_pure_vlm", task_id="t", prompt="Replace amber with violet"),
                          observation, [], [], "next_action", 1).system
    assert "selected=" not in pure  # arm A has no list


def test_a_node_with_a_selection_is_a_valid_observation(observation):
    """The schema accepts `selected_text` on a node, an empty one (a caret, full-haiku-47) too."""
    import json
    from pathlib import Path

    import jsonschema

    root = Path(__file__).resolve().parents[2] / "shared" / "schemas" / "ipc.schema.json"
    schema = json.loads(root.read_text())
    validator = jsonschema.Draft202012Validator({"$defs": schema["$defs"], "$ref": "#/$defs/ax_node"})
    good = {"role": "AXTextArea", "focused": True, "selected_text": "marks"}
    assert not list(validator.iter_errors(good))
    assert not list(validator.iter_errors(good | {"selected_text": ""}))
    assert list(validator.iter_errors(good | {"selected_text": 5}))
