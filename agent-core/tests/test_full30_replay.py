"""Regressions from the full-haiku-30 VS Code Quick Open replays (events-sub32)."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from handiwork_core.compiler import skill_executor
from handiwork_core.compiler.skill_executor import SkillExecutor
from handiwork_core.contracts import CoreError
from handiwork_core.grounding.hybrid_grounder import Target, center, move_for

WINDOW = {"x": 0, "y": 25, "w": 1200, "h": 800}
SEARCH = "Search files by name (append : to go to line or @ to go to symbol), or paste a link"
GO_TO_FILE = "Go to File (Command+P)"


def vscode(shortcut="Find in Files (Shift+Command+F)", quick_open=False, focus="option", list_name=SEARCH):
    """The empty editor's shortcut list (it rotates one entry between launches) and, once Quick
    Access opened, its search field. AX never marks that field focused: it reports the highlighted
    result row of the list the field controls, as the full-haiku-30 dumps show."""
    nodes = [
        {"idx": 0, "parent": -1, "depth": 0, "role": "AXWindow", "title": "vscode_nav", "frame": WINDOW},
        {"idx": 1, "parent": 0, "depth": 1, "role": "AXGroup", "frame": WINDOW},
        {"idx": 2, "parent": 1, "depth": 2, "role": "AXWebArea", "frame": WINDOW},
        {"idx": 3, "parent": 2, "depth": 3, "role": "AXToolbar", "title": "Agent Status",
         "frame": {"x": 400, "y": 28, "w": 400, "h": 22}},
        {"idx": 4, "parent": 3, "depth": 4, "role": "AXButton", "title": "Open Quick Access",
         "description": "Open Quick Access", "frame": {"x": 450, "y": 28, "w": 300, "h": 22}},
        {"idx": 5, "parent": 2, "depth": 3, "role": "AXToolbar", "title": "Editor Shortcuts",
         "frame": {"x": 520, "y": 560, "w": 300, "h": 120}},
        {"idx": 6, "parent": 5, "depth": 4, "role": "AXButton",
         "title": "Show All Commands (Shift+Command+P)", "frame": {"x": 540, "y": 570, "w": 260, "h": 22}},
        {"idx": 7, "parent": 5, "depth": 4, "role": "AXButton", "title": shortcut, "description": shortcut,
         "frame": {"x": 540, "y": 600, "w": 260, "h": 22}},
    ]
    if quick_open:
        nodes += [
            {"idx": 8, "parent": 2, "depth": 3, "role": "AXGroup",
             "frame": {"x": 350, "y": 30, "w": 500, "h": 300}},
            {"idx": 9, "parent": 8, "depth": 4, "role": "AXTextField", "title": SEARCH, "description": SEARCH,
             "focused": focus == "field", "frame": {"x": 360, "y": 36, "w": 480, "h": 24}},
            {"idx": 10, "parent": 8, "depth": 4, "role": "AXList", "title": list_name,
             "frame": {"x": 360, "y": 64, "w": 480, "h": 200}},
            {"idx": 11, "parent": 10, "depth": 5, "role": "AXStaticText", "value": "Go to File⌘P",
             "focused": focus == "option", "frame": {"x": 360, "y": 66, "w": 480, "h": 22}},
            {"idx": 12, "parent": 2, "depth": 3, "role": "AXStaticText", "value": "8 Results",
             "focused": focus == "status", "frame": {"x": 700, "y": 36, "w": 80, "h": 20}},
        ]
    return {
        "bundle_id": "com.microsoft.VSCode", "app_name": "Code", "window_title": "vscode_nav",
        "window_frame": WINDOW, "ax_tree_json": {"nodes": nodes},
    }


def shortcut_step(title=GO_TO_FILE):
    selector = {"role": "AXButton", "title": title, "description": title,
                "ancestor_roles": ["AXToolbar", "AXWebArea"], "ancestor_titles": ["Editor Shortcuts", None]}
    return {"step_id": "s1", "action": "click", "label": title, "ax_selector": selector,
            "relative_window_xy": [0.558, 0.73], "visual_anchor_phash": "e6e6e619191919e6"}


@pytest.mark.parametrize(
    "stored,live,found",
    [
        (GO_TO_FILE, "Find in Files (Shift+Command+F)", False),  # the rotated shortcut
        (GO_TO_FILE, "Toggle Terminal (Control+`)", False),
        ("Save changes", "Save", True),  # the sandbox rename keeps the stored word
        ("Export", "Export data", True),
        (GO_TO_FILE, "", True),  # an unnamed button gives no name to compare
    ],
)
def test_a_look_alike_button_with_another_name_is_not_clicked(monkeypatch, stored, live, found):
    """full-haiku-30, Quick Open, run 2: the image hash matched the shortcut that replaced Go to
    File, the replay clicked it, and the typing step then had no Quick Open field."""
    point = center(vscode(live)["ax_tree_json"]["nodes"][7]["frame"])
    monkeypatch.setattr(
        skill_executor, "resolve",
        lambda step, obs, signals: Target(*point, signal="phash" if "phash" in signals else "relative_xy"),
    )
    step = shortcut_step(stored)
    run = SimpleNamespace(obs=vscode(live), options={"allow_heal": True})
    target = SkillExecutor(run, {}, {}, "quick_open").target(step, ["ax", "phash", "relative_xy"])
    if found:
        assert target.signal == "phash" and target.node["title"] == live
    else:
        assert target is None  # the step is repaired instead


def typing_replay(obs):
    """Replay the type step right after a click on Open Quick Access."""
    whole = {"role": "AXTextField", "title": SEARCH, "description": SEARCH,
             "ancestor_roles": ["AXGroup", "AXWebArea"], "ancestor_titles": [None, None], "index": 0}
    step = {"step_id": "s2", "action": "type", "label": "Search files by name field", "text": "{{file}}"}
    context = {"whole_fields": {"s2": whole}, "dialogs": {"s2": []}, "defaults": {"file": "target_module.py"}}
    run = SimpleNamespace(obs=obs, fresh=True, options={"allow_heal": True, "selector_signals": ["ax"]})
    run.refresh = AsyncMock()
    run.settle_tree = AsyncMock(return_value=False)
    sent = []

    async def execute(move, source, resolver, **kwargs):
        sent.append((move.step["action"], kwargs.get("verify_field")))

    run.execute = execute
    replay = SkillExecutor(run, {"steps": [step]}, context, "quick_open")
    return replay, move_for(step | {"text": "target_module.py"}, Target(), obs, 1), sent


@pytest.mark.parametrize("focus", ["option", "field"])
async def test_the_field_types_while_ax_reports_its_highlighted_option(focus):
    """full-haiku-30, Quick Open, run 3: the repair clicked Open Quick Access and the replay
    refused to type (FOCUS_CHANGED), because AX reported the focused result row, not the field.
    Arm B's model typed there and the text reached the field."""
    replay, move, sent = typing_replay(vscode(quick_open=True, focus=focus))
    assert await replay.execute_move(move, "compiled", None)
    assert [action for action, _ in sent] == ["type"]
    assert sent[0][1]["title"] == SEARCH  # the typed value is still checked against this field


@pytest.mark.parametrize(
    "obs",
    [
        vscode(),  # Quick Open never opened
        vscode(quick_open=True, focus="status"),  # focus on text outside the field's list
        vscode(quick_open=True, list_name="Recently opened"),  # a list the field does not name
        vscode(quick_open=True, focus=None),  # nothing reports focus
    ],
)
async def test_no_text_is_sent_without_evidence_the_field_has_focus(obs):
    replay, move, sent = typing_replay(obs)
    with pytest.raises(CoreError, match="FOCUS_CHANGED"):
        await replay.execute_move(move, "compiled", None)
    assert not sent


def finder_items():
    """Finder icon view as the full-haiku-30 dumps show it: file and folder icons offer AXOpen,
    sidebar images offer no action."""
    frame = {"x": 52, "y": 92, "w": 920, "h": 436}
    nodes = [
        {"idx": 0, "parent": -1, "depth": 0, "role": "AXWindow", "title": "finder_transfer", "frame": frame},
        {"idx": 1, "parent": 0, "depth": 1, "role": "AXCell",
         "frame": {"x": 70, "y": 150, "w": 150, "h": 24}},
        {"idx": 2, "parent": 1, "depth": 2, "role": "AXImage", "title": "home", "description": "home",
         "actions": [], "frame": {"x": 76, "y": 155, "w": 26, "h": 11}},
        {"idx": 3, "parent": 0, "depth": 1, "role": "AXGroup",
         "frame": {"x": 270, "y": 150, "w": 220, "h": 100}},
    ]
    for i, (name, x) in enumerate((("Archive", 282), ("draft.txt", 394))):
        nodes.append({"idx": 4 + i, "parent": 3, "depth": 2, "role": "AXImage", "title": name,
                      "description": name, "identifier": name, "actions": ["AXOpen", "AXShowMenu"],
                      "frame": {"x": x, "y": 158, "w": 64, "h": 64}})
    nodes.append({"idx": 6, "parent": 3, "depth": 2, "role": "AXImage", "actions": ["AXOpen"],
                  "frame": {"x": 500, "y": 158, "w": 64, "h": 64}})  # no name to read
    return {"bundle_id": "com.apple.finder", "app_name": "Finder", "window_title": "finder_transfer",
            "window_frame": frame, "ax_tree_json": {"nodes": nodes}}


def test_finder_icons_are_numbered_so_a_click_lands_on_their_center():
    """full-haiku-30, Finder move, arm B runs 1 and 2: icons had no number, so the model clicked
    draft.txt by position at y=222.8, just below its 158-222 frame. Nothing was selected, the
    copy was empty, and the run looped until it stopped."""
    from handiwork_core.grounding.hybrid_grounder import model_target, table
    from handiwork_core.grounding.prompting import describe

    obs = finder_items()
    numbered = table(obs)
    assert [n["title"] for n in numbered.values()] == ["Archive", "draft.txt"]
    ax_id = next(i for i, n in numbered.items() if n["title"] == "draft.txt")
    assert describe(ax_id, numbered[ax_id]) == f'[{ax_id}] icon "draft.txt"'
    answer = {"action": "click", "ax_id": ax_id, "x": None, "y": None}
    target = model_target(answer, obs)
    assert (target.x, target.y, target.signal) == (426, 190, "ax")


def export_sheet(caption_parent=1):
    """Preview's export sheet from the full-haiku-30 dumps. Its pop-ups have no name, only
    generated identifiers; the caption to the left of each says what it is."""
    rows = [
        (2, "AXStaticText", None, "whereLabel", "Where:", (347, 225, 65, 18)),
        (3, "AXPopUpButton", "Where:", "where popup", "preview_task", (417.5, 222, 200, 26)),
        (5, "AXStaticText", None, "nameFieldLabel", "Export As:", (347, 153, 64.5, 18)),
        (6, "AXTextField", None, "saveAsNameTextField", "page_one", (417.5, 149, 232, 26)),
        (9, "AXStaticText", None, "_NS:103", "Format:", (327.5, 289, 81, 18)),
        (10, "AXPopUpButton", None, "_NS:120", "PDF", (412.5, 287, 257, 22)),
        (11, "AXStaticText", None, "_NS:156", "Quartz Filter:", (327.5, 315, 81, 18)),
        (12, "AXPopUpButton", None, "_NS:162", "None", (412.5, 313, 257, 22)),
    ]
    frame = {"x": 308, "y": 130, "w": 381, "h": 445}
    nodes = [
        {"idx": 0, "parent": -1, "depth": 0, "role": "AXWindow", "title": "sample.pdf", "frame": frame},
        {"idx": 1, "parent": 0, "depth": 1, "role": "AXSplitGroup", "frame": frame},
        {"idx": 4, "parent": 0, "depth": 1, "role": "AXGroup", "frame": frame},
    ]
    for idx, role, title, identifier, value, (x, y, w, h) in rows:
        parent = caption_parent if role == "AXStaticText" else 1
        nodes.append({"idx": idx, "parent": parent, "depth": 2, "role": role, "title": title,
                      "identifier": identifier, "value": value, "frame": {"x": x, "y": y, "w": w, "h": h}})
    return {"bundle_id": "com.apple.Preview", "app_name": "Preview", "window_title": "sample.pdf",
            "window_frame": frame, "ax_tree_json": {"nodes": nodes}}


def test_unnamed_controls_are_listed_by_the_caption_beside_them():
    """full-haiku-30, Preview export, arm B run 2: both pop-ups were listed as "_NS:120" and
    "_NS:162", so the model clicked Format by position, opened Quartz Filter each time and ran
    out of steps."""
    from handiwork_core.grounding.prompting import control_sections

    assert next(control_sections(export_sheet())).splitlines()[1:] == [
        '[1] pop-up menu "Where:" value="preview_task"',
        '[2] text field "Export As:" value="page_one"',
        '[3] pop-up menu "Format:" value="PDF"',
        '[4] pop-up menu "Quartz Filter:" value="None"',
    ]
    # A caption in another group does not name a control: it falls back to its identifier.
    assert '[3] pop-up menu "_NS:120" value="PDF"' in next(control_sections(export_sheet(caption_parent=4)))


SETTINGS = {"x": 150, "y": 57, "w": 723, "h": 625}
AUTO_HIDE = "Automatically hide and show the Dock"


def settings_pane(pane):
    """System Settings' right pane. "general" is the stale tree the learning run read after
    opening Desktop & Dock; "dock" is the tree after the click, where each switch is unnamed and
    its row caption says what it does."""
    nodes = [
        {"idx": 0, "parent": -1, "depth": 0, "role": "AXWindow", "identifier": "main", "frame": SETTINGS},
        {"idx": 1, "parent": 0, "depth": 1, "role": "AXScrollArea",
         "frame": {"x": 373, "y": 109, "w": 500, "h": 573}},
        {"idx": 2, "parent": 1, "depth": 2, "role": "AXGroup",
         "frame": {"x": 393, "y": 283, "w": 460, "h": 245}},
    ]
    if pane == "general":
        buttons = (("Software Update", 327), ("Storage", 369), ("AppleCare & Warranty", 411))
        for i, (name, y) in enumerate(buttons):
            nodes.append({"idx": 3 + i, "parent": 2, "depth": 3, "role": "AXButton", "title": name,
                          "description": name, "frame": {"x": 393, "y": y, "w": 460, "h": 42}})
    else:
        rows = ((AUTO_HIDE, "auto-hide-dock", 389.5, "0" if pane == "dock" else "1"),
                ("Animate opening applications", "animate-app-opening", 427, "1"))
        for i, (caption, identifier, y, value) in enumerate(rows):
            nodes += [
                {"idx": 10 + 2 * i, "parent": 2, "depth": 3, "role": "AXStaticText", "value": caption,
                 "frame": {"x": 403, "y": y, "w": 231, "h": 16}},
                {"idx": 11 + 2 * i, "parent": 2, "depth": 3, "role": "AXCheckBox", "subrole": "AXSwitch",
                 "identifier": identifier, "value": value, "actions": ["AXPress"],
                 "frame": {"x": 807, "y": y, "w": 36, "h": 16}},
            ]
    return {"bundle_id": "com.apple.systempreferences", "app_name": "System Settings", "window_title": "",
            "window_frame": SETTINGS, "ax_tree_json": {"nodes": nodes}}


def stale_click(label):
    from handiwork_core.compiler.skill_compiler import Trace
    from handiwork_core.grounding.hybrid_grounder import element_at

    before = settings_pane("general")
    x, y = 815.16, 396.375  # the model's point, on the switch in the screenshot
    return Trace({"action": "click", "label": label}, before, Target(x, y, element_at(before, x, y), "vlm"),
                 after=settings_pane("dock_on"))


def test_a_position_click_read_from_a_stale_tree_compiles_to_the_switch_it_turned_on():
    """full-haiku-30, Dock autohide, arm C run 1: the screenshot showed Desktop & Dock but the
    tree was still General, so the click compiled to the Storage button under the point. The
    replay then refused the repair onto the switch (kind_or_side) and failed with
    HEAL_ACTION_CHANGED. The same stale binding is in the full-haiku-24 and -25 dumps."""
    from handiwork_core.compiler.skill_compiler import compile_trace

    skill, _ = compile_trace("dock", "Turn on Dock hiding", [stale_click(AUTO_HIDE)])
    selector = skill["steps"][0]["ax_selector"]
    assert selector["role"] == "AXCheckBox" and selector["identifier"] == "auto-hide-dock"


@pytest.mark.parametrize(
    "label,role",
    [
        ("Storage", "AXButton"),  # the label names the button: it stays bound
        ("Animate opening applications", None),  # names another row: no binding at all
    ],
)
def test_a_position_click_binds_only_what_its_label_names(label, role):
    from handiwork_core.compiler.skill_compiler import compile_trace

    skill, _ = compile_trace("dock", "Turn on Dock hiding", [stale_click(label)])
    selector = skill["steps"][0]["ax_selector"]
    assert (selector or {}).get("role") == role


@pytest.mark.parametrize("focus,shown", [("option", True), ("field", True), ("status", False)])
def test_the_prompt_shows_the_quick_open_field_focused(focus, shown):
    """full-haiku-30, Quick Open, arm B moved run: the field never read as focused, so the model
    clicked it twice, the repeat was blocked, and the run ended NO_PROGRESS."""
    from handiwork_core.grounding.prompting import control_sections

    lines = next(control_sections(vscode(quick_open=True, focus=focus))).splitlines()
    field = next(line for line in lines if "text field" in line)
    assert field.endswith("(focused)") is shown


def exporter_form(value="q3_report"):
    """The exporter sandbox's form as fixes-haiku-31 listed it: [14] File name, [15] Save."""
    frame = {"x": 0, "y": 30, "w": 1200, "h": 800}
    nodes = [
        {"idx": 0, "parent": -1, "depth": 0, "role": "AXWindow", "title": "Exporter sandbox", "frame": frame},
        {"idx": 1, "parent": 0, "depth": 1, "role": "AXWebArea", "frame": frame},
        {"idx": 2, "parent": 1, "depth": 2, "role": "AXTextField", "title": "File name",
         "identifier": "input-filename", "value": value, "focused": True,
         "frame": {"x": 400, "y": 400, "w": 300, "h": 28}},
        {"idx": 3, "parent": 1, "depth": 2, "role": "AXButton", "title": "Save", "identifier": "btn-save",
         "frame": {"x": 720, "y": 400, "w": 80, "h": 28}},
    ]
    return {"bundle_id": "com.google.Chrome", "app_name": "Chrome", "window_title": "Exporter sandbox",
            "window_frame": frame, "ax_tree_json": {"nodes": nodes}}


@pytest.mark.parametrize(
    "changed,kept", [(False, ["File name", "Save"]), (True, ["File name", "File name", "Save"])]
)
def test_a_wrong_number_that_changed_nothing_is_dropped(changed, kept):
    """fixes-haiku-31, exporter, combined setup run: "Save" was answered with the File name
    field's number, then retried with the button's. Both clicks were compiled, and under drift
    the replay's repair of the first one onto "Save file" was refused (wrong kind)."""
    from handiwork_core.compiler.skill_compiler import Trace, compile_trace

    obs = exporter_form()
    field, button = obs["ax_tree_json"]["nodes"][2:]
    after = exporter_form("q3_report2") if changed else obs
    entries = [
        Trace({"action": "type", "label": "File name", "text": "q3_report"}, exporter_form(""), Target(),
              after=obs),
        Trace({"action": "click", "label": "Save"}, obs, Target(*center(field["frame"]), field, "ax"),
              after=after),
        Trace({"action": "click", "label": "Save"}, after, Target(*center(button["frame"]), button, "ax")),
    ]
    skill, _ = compile_trace("export", "Export the table as CSV", entries)
    names = [(s.get("ax_selector") or {}).get("title") or s.get("label") for s in skill["steps"]]
    assert names == kept


def json_editor():
    """VS Code with survey.json open, from the full-haiku-32 dumps: the breadcrumb bar sits just
    above the editor's text area."""
    frame = {"x": 0, "y": 30, "w": 1024, "h": 680}
    nodes = [
        {"idx": 0, "parent": -1, "depth": 0, "role": "AXWindow", "title": "survey.json", "frame": frame},
        {"idx": 1, "parent": 0, "depth": 1, "role": "AXWebArea", "frame": frame},
        {"idx": 2, "parent": 1, "depth": 2, "role": "AXGroup", "title": "~/handiwork",
         "frame": {"x": 173, "y": 98, "w": 54, "h": 22}},
        {"idx": 3, "parent": 1, "depth": 2, "role": "AXTextArea", "title": "survey.json",
         "value": '{"station":"west","depth":12}', "focused": True,
         "frame": {"x": 100, "y": 120, "w": 667, "h": 500}},
    ]
    return {"bundle_id": "com.microsoft.VSCode", "app_name": "Code", "window_title": "survey.json",
            "window_frame": frame, "ax_tree_json": {"nodes": nodes}}


@pytest.mark.parametrize(
    "retry_label,steps",
    [
        ("west in survey.json text area", ["click", "double_click", "type"]),  # the miss is dropped
        ("Explorer", ["double_click", "click", "double_click", "type"]),  # another target: kept
    ],
)
def test_a_miss_the_next_click_retargets_is_dropped(retry_label, steps):
    """full-haiku-32, VS Code edit JSON, arm C learning run: the first double-click on "west" hit
    the breadcrumb bar above the editor. The next click went into the text area. The miss was
    compiled with no selector, so the moved replay's repair of it was refused (no_stored_role)."""
    from handiwork_core.compiler.skill_compiler import Trace, compile_trace

    obs = json_editor()
    area = obs["ax_tree_json"]["nodes"][3]
    entries = [
        Trace({"action": "double_click", "label": "west"}, obs, Target(204.8, 98.0, None, "vlm"), after=obs),
        Trace({"action": "click", "label": retry_label}, obs, Target(199.7, 128.6, area, "vlm"), after=obs),
        Trace({"action": "double_click", "label": "west"}, obs, Target(229.4, 128.6, area, "vlm"), after=obs),
        Trace({"action": "type", "label": "type", "text": "east"}, obs, Target(), after=obs),
    ]
    skill, _ = compile_trace("edit", "Change west to east in survey.json", entries)
    assert [s["action"] for s in skill["steps"]] == steps
    if len(steps) == 3:
        assert all(s["ax_selector"]["role"] == "AXTextArea" for s in skill["steps"][:2])


async def test_a_replay_waits_for_the_pane_a_click_opened(monkeypatch):
    """full-haiku-32, Dock, arm C run 2: right after the Desktop & Dock click the tree still
    showed General, so the switch was missing and the step went to a repair, which the stale
    tree then refused (it read Storage under the model's point). The tree arrives a moment later."""
    from handiwork_core.compiler import skill_executor

    monkeypatch.setattr(skill_executor, "SELECTOR_WAIT_S", 1.0)
    monkeypatch.setattr("asyncio.sleep", AsyncMock())
    trees = [settings_pane("general"), settings_pane("general"), settings_pane("dock")]
    switch = {"role": "AXCheckBox", "subrole": "AXSwitch", "identifier": "auto-hide-dock", "index": 0}
    step = {"step_id": "s2", "action": "click", "label": AUTO_HIDE, "ax_selector": switch}
    run = SimpleNamespace(obs=trees[0], fresh=True, options={"allow_heal": True})

    async def refresh(include):
        run.obs = trees.pop(0) if trees else run.obs

    run.refresh, run.settle_tree = refresh, AsyncMock(return_value=False)
    target = await SkillExecutor(run, {}, {}, "dock").live_target(step, ["ax", "phash", "relative_xy"])
    assert target.signal == "ax" and target.node["identifier"] == "auto-hide-dock"


@pytest.mark.parametrize("late,found", [(1, True), (99, False)])
async def test_a_postcondition_is_read_again_before_it_fails(monkeypatch, late, found):
    """full-haiku-32, Settings Dark, arm C run 2 and the moved verify run: the click opened
    Appearance, but the one read after it still lacked "Dark" (POSTCONDITION_FAILED). The repair
    call's observation a moment later showed it."""
    from handiwork_core import runner

    monkeypatch.setattr(runner, "POSTCONDITION_WAIT_S", 1.0)
    monkeypatch.setattr("asyncio.sleep", AsyncMock())
    clock = iter(range(1000))
    monkeypatch.setattr(runner.time, "monotonic", lambda: next(clock) * 0.25)
    reads = []

    async def refresh(include):
        reads.append(include)
        dark = len(reads) >= late
        title = "Dark" if dark else "Pane"
        run.obs = {"ax_tree_json": {"nodes": [{"idx": 0, "role": "AXButton", "title": title}]}}

    run = SimpleNamespace(obs={}, refresh=refresh)
    assert await runner.Run.wait_for_text(run, "Dark") is found
    assert reads and all(include == ["ax_tree"] for include in reads)


def textedit():
    """TextEdit's document from the full-haiku-32 dumps: one tall text area, its line at the top."""
    frame = {"x": 79, "y": 60, "w": 656, "h": 411}
    nodes = [
        {"idx": 0, "parent": -1, "depth": 0, "role": "AXWindow", "title": "label.txt", "frame": frame},
        {"idx": 1, "parent": 0, "depth": 1, "role": "AXScrollArea", "frame": frame},
        {"idx": 2, "parent": 1, "depth": 2, "role": "AXTextArea", "identifier": "First Text View",
         "value": "The amber buoy marks the inlet.", "focused": True,
         "frame": {"x": 79, "y": 87, "w": 656, "h": 384}},
    ]
    return {"bundle_id": "com.apple.TextEdit", "app_name": "TextEdit", "window_title": "label.txt",
            "window_frame": frame, "ax_tree_json": {"nodes": nodes}}


@pytest.mark.parametrize(
    "x,y,expected",
    [
        (0.13, 0.09, (164.28, 96.99)),  # on the word: the model's point
        (0.13, 0.02, (407, 279)),  # above the text area: its center, as before
        (None, None, (407, 279)),  # no point given: its center
    ],
)
def test_a_numbered_text_area_click_keeps_the_point_on_the_word(x, y, expected):
    """full-haiku-32, TextEdit replace word, arm B run 1: "double-click amber" came with the text
    area's number and a point on the word. The center of the 384-point-tall area lies below the
    line, so nothing was selected and "violet" was typed at the end."""
    from handiwork_core.grounding.hybrid_grounder import model_target

    target = model_target({"action": "double_click", "ax_id": 1, "x": x, "y": y}, textedit())
    assert (round(target.x, 2), round(target.y, 2), target.signal) == (*expected, "ax")
    assert target.node["role"] == "AXTextArea"


@pytest.mark.parametrize("crop,said", [(True, True), (False, False)])
def test_the_prompt_says_what_the_close_up_shows(crop, said):
    """full-haiku-32, editor sandbox, moved, arm C: the close-up around the pointer showed the
    Dock below the window, and the repair answered "Chrome in Dock" with the editor in view."""
    import base64
    import io

    from PIL import Image

    from handiwork_core.grounding.prompting import CLOSE_UP, render_request

    def png(size):
        buf = io.BytesIO()
        Image.new("RGB", size, "white").save(buf, format="PNG")
        return base64.b64encode(buf.getvalue()).decode()

    obs = textedit() | {"window_b64": png((656, 411)), "image_media_type": "image/png"}
    if crop:
        obs["crop_b64"] = png((256, 256))
    options = {"arm": "arm_b_hybrid_ax_vlm", "prompt": "Replace amber with violet", "task_id": "t"}
    request = render_request(options, obs, [], [], "heal", [], failing={"step_id": "s1", "action": "click"})
    assert len(request.images) == (2 if crop else 1)
    assert (CLOSE_UP in request.system) is said


def appearance(names=("Auto", "Light", "Dark")):
    """System Settings' Appearance pane, as the fixes-haiku-33 repair observed it."""
    frame = {"x": 301, "y": 30, "w": 723, "h": 681}
    nodes = [
        {"idx": 0, "parent": -1, "depth": 0, "role": "AXWindow", "identifier": "main", "frame": frame},
        {"idx": 1, "parent": 0, "depth": 1, "role": "AXGroup", "frame": frame},
    ]
    for i, name in enumerate(names):
        nodes.append({"idx": 2 + i, "parent": 1, "depth": 2, "role": "AXButton", "title": name,
                      "description": name, "frame": {"x": 735 + 60 * i, "y": 430, "w": 38, "h": 52}})
    return {"bundle_id": "com.apple.systempreferences", "app_name": "System Settings", "window_title": "",
            "window_frame": frame, "ax_tree_json": {"nodes": nodes}}


@pytest.mark.parametrize(
    "names,label,accepted",
    [
        (("Auto", "Light", "Dark"), "Dark", True),
        (("Auto", "Light", "Dark", "Dark"), "Dark", False),  # two controls read the label
        (("Auto", "Light", "Dark"), "Dark mode", False),  # the label is not the control's name
    ],
)
async def test_an_unbound_step_is_repaired_onto_the_one_control_named_its_label(
    monkeypatch, names, label, accepted
):
    """fixes-haiku-33, Settings Dark, moved, arm C: the learning run clicked "Dark" while the
    tree still showed the previous pane, so the step had no selector, and the repair onto the
    Dark button was refused (no_stored_role)."""
    from test_full25_replay import repair

    from handiwork_core.compiler.skill_compiler import Trace

    monkeypatch.setattr("asyncio.sleep", AsyncMock())
    stale = appearance(())  # nothing under the learned point yet
    entry = Trace({"action": "click", "label": label}, stale, Target(957, 125, None, "vlm"))
    obs = appearance(names)
    replay, step = repair((874, 456), label, entry, obs)
    assert not step["ax_selector"]
    if accepted:
        trace, *_ = await replay.model_repair(step, 1, may_dismiss=False)
        assert trace.target.node["title"] == "Dark"
    else:
        with pytest.raises(CoreError, match="HEAL_ACTION_CHANGED"):
            await replay.model_repair(step, 1, may_dismiss=False)


def screen_reader_editor(button=False):
    """VS Code with screen-reader mode on, from the fixes-haiku-34 dumps: the text area and the
    groups around it all accept AXPress."""
    frame = {"x": 0, "y": 30, "w": 750, "h": 560}
    press = ["AXPress", "AXShowMenu", "AXScrollToVisible"]
    nodes = [
        {"idx": 0, "parent": -1, "depth": 0, "role": "AXWindow", "title": "survey.json", "frame": frame},
        {"idx": 1, "parent": 0, "depth": 1, "role": "AXWebArea", "title": "survey.json", "frame": frame},
        {"idx": 2, "parent": 1, "depth": 2, "role": "AXGroup", "actions": press, "frame": frame},
        {"idx": 3, "parent": 2, "depth": 3, "role": "AXGroup", "actions": press,
         "frame": {"x": 53, "y": 120, "w": 440, "h": 437}},
        {"idx": 4, "parent": 3, "depth": 4, "role": "AXTextArea", "title": "survey.json", "actions": press,
         "value": '{"station":"west","depth":12}', "frame": {"x": 119, "y": 120, "w": 210, "h": 18}},
    ]
    if button:  # something pressable inside the editor that is not the text area
        nodes.append({"idx": 5, "parent": 3, "depth": 4, "role": "AXButton", "title": "Fix",
                      "frame": {"x": 140, "y": 122, "w": 20, "h": 14}})
    return {"bundle_id": "com.microsoft.VSCode", "app_name": "Code", "window_title": "survey.json",
            "window_frame": frame, "ax_tree_json": {"nodes": nodes}}


@pytest.mark.parametrize("button,accepted", [(False, True), (True, False)])
async def test_a_word_repair_in_a_pressable_text_area_is_still_content(monkeypatch, button, accepted):
    """fixes-haiku-34, VS Code edit JSON, moved, arm C: the stored double-click on "west" had no
    selector, and the repair onto the word was refused, because the text area and its wrapping
    groups accept AXPress in screen-reader mode."""
    from test_full21_replay import at, content_executor, heal_answer

    monkeypatch.setattr("asyncio.sleep", AsyncMock())
    obs = screen_reader_editor(button)
    nx, ny = at(obs, 150, 131)
    answer = heal_answer(action="double_click", label="west", x=nx, y=ny)
    replay, step = content_executor(obs, "west", "double_click", answer)
    if accepted:
        trace, *_ = await replay.model_repair(step, 1, may_dismiss=False)
        assert (round(trace.target.x), round(trace.target.y)) == (150, 131)
    else:
        with pytest.raises(CoreError, match="HEAL_ACTION_CHANGED"):
            await replay.model_repair(step, 1, may_dismiss=False)
