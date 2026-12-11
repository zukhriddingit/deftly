"""A recorded click that macOS reported as the text inside a control or the group around one.

Found on a real Chrome page in a VM: the recorded Export step looked for the button's text, the
replay could not find it, and the repair that found the button was refused as another kind of
element (HEAL_ACTION_CHANGED). The daemon now records the control (RecordedTarget, at the click,
from the tree it reads then); these tests cover the core's side: such a step replays by its
selector, and clicked text that stays text still names the step and sets its risk.
"""

import copy

from handiwork_core.compiler.skill_compiler import compile_recording
from handiwork_core.compiler.skill_executor import match_ax
from handiwork_core.grounding.hybrid_grounder import Target, move_for, risk_for
from handiwork_core.observation import normalized

BUNDLE, TITLE = "com.google.Chrome", "Exporter sandbox - Google Chrome"
FRAME = dict(x=0, y=30, w=1024, h=680)


def look(title=TITLE):
    nodes = [
        dict(idx=0, parent=-1, depth=0, role="AXWindow", title=title, frame=FRAME),
        dict(
            idx=1,
            parent=0,
            depth=1,
            role="AXWebArea",
            title="Exporter sandbox",
            frame=dict(x=0, y=110, w=1024, h=600),
        ),
        dict(
            idx=2,
            parent=1,
            depth=2,
            role="AXGroup",
            description="Toolbar",
            frame=dict(x=24, y=175, w=840, h=40),
        ),
        dict(idx=3, parent=2, depth=3, role="AXButton", title="Export", frame=dict(x=192, y=180, w=80, h=27)),
        dict(
            idx=4,
            parent=3,
            depth=4,
            role="AXStaticText",
            value="Export",
            frame=dict(x=210, y=186, w=44, h=14),
        ),
        dict(
            idx=5,
            parent=1,
            depth=2,
            role="AXGroup",
            subrole="AXApplicationGroup",
            description="Export options",
            frame=dict(x=24, y=225, w=840, h=70),
        ),
        dict(
            idx=6,
            parent=5,
            depth=3,
            role="AXRadioButton",
            title="CSV",
            value="0",
            frame=dict(x=162, y=254, w=112, h=27),
        ),
        dict(
            idx=7,
            parent=5,
            depth=3,
            role="AXRadioButton",
            title="JSON",
            value="0",
            frame=dict(x=282, y=254, w=112, h=27),
        ),
    ]
    return dict(bundle_id=BUNDLE, window_title=title, window_frame=FRAME, ax_tree_json=dict(nodes=nodes))


def click(seq, x, y, node, roles, titles, index=None):
    selector = {k: v for k, v in node.items() if k in ("role", "subrole", "title", "description", "value")}
    selector |= dict(ancestor_roles=roles, ancestor_titles=titles, index=index)
    return dict(
        seq=seq,
        action_type="click",
        x=x,
        y=y,
        bundle_id=BUNDLE,
        window_title=TITLE,
        ax_node=node,
        ax_selector=selector,
    )


def step(record):
    skill, _ = compile_recording("Export as JSON", [record])
    return skill["steps"][0]


step_of = step


def test_a_control_the_daemon_found_is_replayed_by_its_selector():
    """What the daemon now sends for those two clicks (RecordedTarget): the button and the radio,
    whose index counts only radios identical to it but for the index. Ancestors named only by a
    description carry that name (the Gemini review's G7), as on the real Chrome page."""
    roles = ["AXGroup", "AXWebArea", "AXWindow"]
    button = dict(role="AXButton", title="Export")
    saved = step(click(0, 232, 193, button, roles, ["Toolbar", "Exporter sandbox", TITLE]))
    assert saved["label"] == "Export" and match_ax(saved["ax_selector"], normalized(look()))["idx"] == 3
    radio = dict(role="AXRadioButton", title="JSON", value="0")
    saved = step(click(1, 336, 267, radio, roles, ["Export options", "Exporter sandbox", TITLE], 0))
    assert saved["label"] == "JSON" and match_ax(saved["ax_selector"], normalized(look()))["idx"] == 7
    # A second JSON radio in another group: the ancestor's name tells the two apart.
    page = look()
    page["ax_tree_json"]["nodes"] += [
        dict(
            idx=8,
            parent=1,
            depth=2,
            role="AXGroup",
            description="Import options",
            frame=dict(x=24, y=305, w=840, h=70),
        ),
        dict(
            idx=9,
            parent=8,
            depth=3,
            role="AXRadioButton",
            title="JSON",
            value="0",
            frame=dict(x=282, y=334, w=112, h=27),
        ),
    ]
    assert match_ax(saved["ax_selector"], normalized(page))["idx"] == 7


def test_a_reported_part_is_saved_as_reported():
    """The core no longer guesses a control the daemon did not report: text whose button has no
    name stays text, named by its words."""
    text = dict(role="AXStaticText", value="Export")
    saved = step(click(0, 232, 193, text, ["AXButton", "AXGroup"], [None, "Toolbar"]))
    assert saved["ax_selector"]["role"] == "AXStaticText" and saved["label"] == "Export"


def test_typing_is_untouched():
    record = dict(seq=0, action_type="type", text="q3", bundle_id=BUNDLE, window_title=TITLE)
    before = copy.deepcopy(record)
    assert step(record)["action"] == "type" and record == before


def test_clicked_text_names_the_step_and_sets_its_risk():
    cell = ["AXCell", "AXRow", "AXOutline"]
    settings = dict(
        role="AXStaticText", value="Appearance", identifier="com.apple.Appearance-Settings.extension"
    )
    saved = step(click(0, 222, 442, settings, cell, [None, None, None]))
    assert saved["label"] == "Appearance" and saved["risk_level"] == "safe"
    account = dict(role="AXStaticText", value="Delete   account")
    saved = step(click(0, 222, 442, account, cell, [None, None, None]))
    assert saved["label"] == "Delete account" and saved["risk_level"] == "destructive"
    field = dict(role="AXTextField", value="my secret note")
    assert step(click(0, 222, 442, field, ["AXGroup"], [None]))["label"] == "click"


def test_all_the_words_set_the_risk_not_the_shortened_label():
    """Gemini review: the label keeps 80 characters, the risk is judged on all of them; a text named
    by a description, and a heading, are judged by their words too."""
    cell = ["AXCell", "AXRow", "AXOutline"]
    long = dict(
        role="AXStaticText",
        value="Newsletter draft from Q3 2026 marketing campaign (click here to permanently delete it)",
    )
    saved = step(click(0, 222, 442, long, cell, [None, None, None]))
    assert (
        len(saved["label"]) == 80 and "delete" not in saved["label"] and saved["risk_level"] == "destructive"
    )
    described = dict(role="AXStaticText", description="Row 1", value="Delete account")
    saved = step(click(0, 222, 442, described, cell, [None, None, None]))
    assert saved["label"] == "Row 1" and saved["risk_level"] == "destructive"
    heading = dict(role="AXHeading", value="Delete account")
    saved = step(click(0, 222, 442, heading, ["AXGroup"], [None]))
    assert saved["label"] == "Delete account" and saved["risk_level"] == "destructive"


def test_only_a_click_is_named_by_the_words_under_it():
    words = dict(role="AXStaticText", value="Delete account")
    scroll = click(0, 222, 442, words, ["AXGroup"], [None]) | dict(action_type="scroll", dy=-40)
    saved = step(scroll)
    assert saved["label"] == "scroll" and saved["risk_level"] != "destructive"


def test_a_part_kept_in_a_named_control_is_judged_by_that_name_too():
    """Second Gemini review: the daemon keeps "Confirm" inside a button named "Delete draft" (the
    name does not cover the text), and an icon inside "Remove item"; both are clicks on those."""
    confirm = dict(role="AXStaticText", value="Confirm")
    saved = step(click(0, 232, 193, confirm, ["AXButton", "AXGroup"], ["Delete draft", "Toolbar"]))
    assert saved["label"] == "Confirm" and saved["risk_level"] == "destructive"
    icon = dict(role="AXImage", description="icon")
    saved = step(
        click(0, 232, 193, icon, ["AXGroup", "AXButton", "AXGroup"], [None, "Remove item", "Toolbar"])
    )
    assert saved["risk_level"] == "destructive"
    named_wrapper = step(click(0, 232, 193, icon, ["AXGroup", "AXButton"], ["Badge", "Remove item"]))
    assert named_wrapper["risk_level"] != "destructive"  # a named wrapper is not part of the control
    export = step(click(0, 232, 193, dict(role="AXStaticText", value="Export"), ["AXButton"], ["Export"]))
    assert export["risk_level"] == "safe"


def test_a_scroll_is_not_named_or_rated_by_what_it_passes_over():
    """Second Gemini review: a scroll that began over a Delete button waited for Space."""
    button = dict(role="AXButton", title="Delete")
    scroll = dict(action_type="scroll", dy=-40, window_frame=dict(x=0, y=100, w=1024, h=700))
    saved = step(click(0, 232, 193, button, ["AXGroup"], ["Toolbar"]) | scroll)
    assert saved["label"] == "scroll" and saved["risk_level"] == "safe"
    # Nor bound to it: replayed, it scrolls where it did, not wherever that button has gone (third
    # Gemini review). A selector for the area it scrolls is kept.
    assert saved["ax_selector"] is None and saved["relative_window_xy"]
    area = dict(role="AXWebArea", title="Exporter")
    kept = step(click(0, 232, 193, area, ["AXScrollArea"], [None]) | scroll)
    assert kept["ax_selector"]["role"] == "AXWebArea"


def test_clicked_text_is_rated_by_its_words_at_replay_and_in_model_runs():
    """risk_for reads static text's and a heading's value for a click (second Gemini review); never
    a field's value, and never for a scroll."""
    row = dict(role="AXStaticText", description="Row 1", value="Remove account")
    assert risk_for({"action": "click", "label": "Click row 1"}, row) == "destructive"
    assert (
        risk_for({"action": "click", "label": "Open"}, dict(role="AXHeading", value="Discard draft"))
        == "destructive"
    )
    assert risk_for({"action": "scroll", "label": "scroll"}, row) == "safe"
    field = dict(role="AXTextField", value="please delete this")
    assert risk_for({"action": "click", "label": "Click the note"}, field) == "safe"


def test_a_part_is_judged_by_its_control_at_replay_and_in_model_runs():
    """Third Gemini review: a skill clicked an icon in a "Save" button; on a drifted page the only
    such icon sits in "Remove item". The replayed click is rated by that control too."""
    page = look()
    nodes = page["ax_tree_json"]["nodes"]
    nodes += [
        dict(idx=8, parent=2, depth=3, role="AXGroup", frame=dict(x=600, y=180, w=40, h=27)),
        dict(
            idx=9,
            parent=8,
            depth=4,
            role="AXButton",
            description="Remove item",
            frame=dict(x=600, y=180, w=40, h=27),
        ),
        dict(
            idx=10,
            parent=9,
            depth=5,
            role="AXImage",
            description="icon",
            frame=dict(x=610, y=185, w=16, h=16),
        ),
    ]
    obs = normalized(page)
    icon = next(n for n in obs["ax_tree_json"]["nodes"] if n["idx"] == 10)
    step = dict(step_id="s1", action="click", label="icon", risk_level="safe")
    assert move_for(step, Target(618, 193, icon), obs, 0).preview["risk_level"] == "destructive"
    nodes[9]["description"] = "Save"
    obs = normalized(page)
    icon = next(n for n in obs["ax_tree_json"]["nodes"] if n["idx"] == 10)
    assert move_for(step, Target(618, 193, icon), obs, 0).preview["risk_level"] == "safe"


def drifted(control, name, inner):
    """The exporter page with one more control at (600, 180) holding `inner` (fourth Gemini review)."""
    page = look()
    page["ax_tree_json"]["nodes"] += [
        dict(idx=8, parent=2, depth=3, role=control, description=name, frame=dict(x=600, y=180, w=200, h=60)),
        inner | dict(idx=9, parent=8, depth=4, frame=dict(x=600, y=180, w=200, h=60)),
    ]
    obs = normalized(page)
    return obs, next(n for n in obs["ax_tree_json"]["nodes"] if n["idx"] == 9)


def test_an_unnamed_wrapper_is_judged_by_the_control_it_sits_in():
    """Fourth Gemini review: a click on the padding of a card inside a link named "Delete account"
    hits the card's unnamed group; at replay, in model runs and when recorded it is that link."""
    step = dict(step_id="s1", action="click", label="card", risk_level="safe")
    for name, level in [("Delete account", "destructive"), ("Open account", "safe")]:
        obs, card = drifted("AXLink", name, dict(role="AXGroup"))
        assert move_for(step, Target(700, 210, card), obs, 0).preview["risk_level"] == level
    saved = step_of(
        click(0, 700, 210, dict(role="AXGroup"), ["AXLink", "AXGroup"], ["Delete account", "Toolbar"])
    )
    assert saved["risk_level"] == "destructive"
    named = step_of(
        click(0, 700, 210, dict(role="AXGroup", description="Badge"), ["AXLink"], ["Delete account"])
    )
    assert named["risk_level"] != "destructive"  # a named group says what it is itself


def test_a_part_of_toggle_replace_keeps_its_exemption():
    """Fourth Gemini review: the chevron inside VS Code's "Toggle Replace" was judged by the name
    alone, so the exemption that needs the control's role was lost and the click waited for Space."""
    step = dict(step_id="s1", action="click", label="chevron", risk_level="safe")
    obs, chevron = drifted("AXButton", "Toggle Replace", dict(role="AXImage", description="chevron"))
    assert move_for(step, Target(700, 210, chevron), obs, 0).preview["risk_level"] == "safe"
    obs, chevron = drifted("AXButton", "Replace All", dict(role="AXImage", description="chevron"))
    assert move_for(step, Target(700, 210, chevron), obs, 0).preview["risk_level"] == "destructive"
    glyph = dict(role="AXStaticText", value="▸")
    saved = step_of(click(0, 700, 210, glyph, ["AXButton", "AXGroup"], ["Toggle Replace", "Find"]))
    assert saved["risk_level"] != "destructive"


def test_text_inside_a_control_is_judged_as_that_control_with_its_role():
    """Fifth Gemini review: in a model run or a drifted replay, the text "Toggle Replace" inside the
    button "Toggle Replace" was judged as text, losing that button's exemption, and waited for Space."""
    step = dict(step_id="s1", action="click", label="the control", risk_level="safe")
    cases = [
        ("AXButton", "Toggle Replace", dict(role="AXStaticText", value="Toggle Replace"), "safe"),
        ("AXMenuItem", "Find and Replace…", dict(role="AXStaticText", value="Find and Replace…"), "safe"),
        ("AXButton", "Replace All", dict(role="AXStaticText", value="Replace All"), "destructive"),
        (
            "AXButton",
            "Row 1",
            dict(role="AXStaticText", value="Delete account"),
            "destructive",
        ),  # not covered
        ("AXButton", "Delete draft", dict(role="AXStaticText", value="Delete"), "destructive"),
        ("AXButton", "Delete draft", dict(role="AXImage", description="close"), "destructive"),
        ("AXLink", "Open account", dict(role="AXGroup"), "safe"),
    ]
    for control, name, inner, level in cases:
        obs, hit = drifted(control, name, inner)
        assert move_for(step, Target(700, 210, hit), obs, 0).preview["risk_level"] == level, (
            control,
            name,
            inner,
        )


def test_text_in_a_text_editor_is_what_was_typed():
    """A click on a paragraph of a rich text editor places the caret: its words are what was typed,
    not what the click does (fifth Gemini review)."""
    step = dict(step_id="s1", action="click", label="the message", risk_level="safe")
    obs, text = drifted(
        "AXTextArea", "Message body", dict(role="AXStaticText", value="Please send the report")
    )
    assert move_for(step, Target(700, 210, text), obs, 0).preview["risk_level"] == "safe"
    obs, text = drifted("AXGroup", "Note", dict(role="AXStaticText", value="Please send the report"))
    assert move_for(step, Target(700, 210, text), obs, 0).preview["risk_level"] == "destructive"


def nested(levels, inner):
    """The exporter page with `levels` (outermost first) stacked at (600, 180), holding `inner`."""
    page = look()
    frame = dict(x=600, y=180, w=200, h=60)
    added, parent = [], 2
    for i, level in enumerate(levels + [inner]):
        added.append(level | dict(idx=8 + i, parent=parent, depth=3 + i, frame=frame))
        parent = 8 + i
    page["ax_tree_json"]["nodes"] += added
    obs = normalized(page)
    return obs, next(n for n in obs["ax_tree_json"]["nodes"] if n["idx"] == parent)


def test_a_control_inside_a_text_editor_is_that_control():
    """Sixth Gemini review: text inside a "Delete attachment" button in a message body was judged as
    the message body, and the click went ahead without Space."""
    step = dict(step_id="s1", action="click", label="the chip", risk_level="safe")
    editor = dict(role="AXTextArea", description="Message body")
    chip = dict(role="AXButton", description="Delete attachment")
    for inner in [
        dict(role="AXStaticText", value="Delete"),
        dict(role="AXImage", description="x"),
        dict(role="AXGroup"),
    ]:
        obs, hit = nested([editor, chip], inner)
        assert move_for(step, Target(700, 210, hit), obs, 0).preview["risk_level"] == "destructive", inner
    obs, hit = nested(
        [editor, dict(role="AXGroup")], dict(role="AXStaticText", value="Please send the report")
    )
    assert move_for(step, Target(700, 210, hit), obs, 0).preview["risk_level"] == "safe"


def test_a_control_is_named_by_its_title_and_its_description():
    """Sixth Gemini review: a button titled "OK" and described "Delete account" was named "OK" when
    its text or padding was clicked."""
    step = dict(step_id="s1", action="click", label="OK", risk_level="safe")
    button = dict(role="AXButton", title="OK", description="Delete account")
    for inner in [dict(role="AXStaticText", value="OK"), dict(role="AXGroup")]:
        obs, hit = nested([button], inner)
        assert move_for(step, Target(700, 210, hit), obs, 0).preview["risk_level"] == "destructive", inner
    obs, hit = nested(
        [dict(role="AXButton", title="OK", description="Confirm")], dict(role="AXStaticText", value="OK")
    )
    assert move_for(step, Target(700, 210, hit), obs, 0).preview["risk_level"] == "safe"


def test_a_description_ending_in_dots_does_not_exempt_a_replace_title():
    """Seventh Gemini review: a menu item titled "Replace All" and described "Applies to all
    files..." was named by both, and the "..." of the description took the Replace exemption for a
    click on its text, an icon or its padding."""
    step = dict(step_id="s1", action="click", label="the item", risk_level="safe")
    item = dict(role="AXMenuItem", title="Replace All", description="Applies to all files...")
    parts = [
        dict(role="AXStaticText", value="Replace All"),
        dict(role="AXGroup"),
        dict(role="AXImage", description="arrows"),
    ]
    for inner in parts:
        obs, hit = nested([item], inner)
        assert move_for(step, Target(700, 210, hit), obs, 0).preview["risk_level"] == "destructive", inner
    opener = dict(role="AXMenuItem", title="Find and Replace…", description="Find and Replace…")
    obs, hit = nested([opener], dict(role="AXStaticText", value="Find and Replace…"))
    assert move_for(step, Target(700, 210, hit), obs, 0).preview["risk_level"] == "safe"


def test_a_blank_name_is_no_name():
    """Seventh Gemini review: a wrapper named only by spaces was taken as named, so it was not
    judged by the control it sits in."""
    step = dict(step_id="s1", action="click", label="OK", risk_level="safe")
    button = dict(role="AXButton", title="OK", description="Delete account")
    obs, hit = nested([button], dict(role="AXGroup", title="", description=" "))
    assert move_for(step, Target(700, 210, hit), obs, 0).preview["risk_level"] == "destructive"


def test_a_replace_exemption_covers_only_the_attribute_that_earns_it():
    """Eighth Gemini review: an exempt title ("Find and Replace…", "Toggle Replace") cleared "Replace"
    from the description, the identifier and the step's label too, on the control and inside it."""
    step = dict(step_id="s1", action="click", label="the item", risk_level="safe")
    controls = [
        dict(role="AXMenuItem", title="Find and Replace…", description="Replace All"),
        dict(role="AXMenuItem", title="Find and Replace…", identifier="replaceAll"),
        dict(role="AXButton", title="Toggle Replace", description="Toggle Replace All"),
    ]
    for control in controls:
        assert risk_for(step, control) == "destructive", control
        for inner in [dict(role="AXStaticText", value=control["title"]), dict(role="AXGroup")]:
            obs, hit = nested([control], inner)
            assert move_for(step, Target(700, 210, hit), obs, 0).preview["risk_level"] == "destructive", (
                control
            )
    for title in ["Find and Replace…", "Toggle Replace"]:
        role = "AXMenuItem" if title.endswith("…") else "AXButton"
        assert risk_for(step | {"label": title}, dict(role=role, title=title)) == "safe"
        assert risk_for(step | {"label": "Replace All"}, dict(role=role, title=title)) == "destructive"


def test_a_control_keeps_its_identifier_when_a_part_of_it_is_clicked():
    """Eighth Gemini review: a button "OK" with the id delete_account was destructive when clicked,
    safe when its text, padding or icon was."""
    step = dict(step_id="s1", action="click", label="OK", risk_level="safe")
    button = dict(role="AXButton", title="OK", identifier="delete_account")
    assert risk_for(step, button) == "destructive"
    for inner in [
        dict(role="AXStaticText", value="OK"),
        dict(role="AXGroup"),
        dict(role="AXImage", description="icon"),
    ]:
        obs, hit = nested([button], inner)
        assert move_for(step, Target(700, 210, hit), obs, 0).preview["risk_level"] == "destructive", inner


def test_an_unnamed_control_counts_by_its_identifier():
    """Ninth Gemini review: an icon-only button with the id delete_account was destructive when
    clicked and safe through its icon, padding or text."""
    step = dict(step_id="s1", action="click", label="the item", risk_level="safe")
    button = dict(role="AXButton", title="", description="", identifier="delete_account")
    assert risk_for(step, button) == "destructive"
    for inner in [
        dict(role="AXImage", description="icon"),
        dict(role="AXGroup"),
        dict(role="AXStaticText", value="OK"),
    ]:
        obs, hit = nested([button], inner)
        assert move_for(step, Target(700, 210, hit), obs, 0).preview["risk_level"] == "destructive", inner
    plain = dict(role="AXButton", title="", description="", identifier="archive_account")
    for inner in [dict(role="AXImage", description="icon"), dict(role="AXGroup")]:
        obs, hit = nested([plain], inner)
        assert move_for(step, Target(700, 210, hit), obs, 0).preview["risk_level"] == "safe", inner


def test_an_exempt_control_keeps_its_exemption_through_a_part_of_it():
    """Ninth Gemini review: an exempt control with a description of its own, or a part with an
    identifier of its own, lost the exemption when the part was clicked."""
    step = dict(step_id="s1", action="click", label="the item", risk_level="safe")
    controls = [
        dict(role="AXButton", title="Toggle Replace", description="Show find"),
        dict(role="AXMenuItem", title="Find and Replace…", description="Opens dialog"),
    ]
    for control in controls:
        assert risk_for(step, control) == "safe"
        for inner in [dict(role="AXImage", description="icon"), dict(role="AXGroup")]:
            obs, hit = nested([control], inner)
            assert move_for(step, Target(700, 210, hit), obs, 0).preview["risk_level"] == "safe", control
    toggle = dict(role="AXButton", title="Toggle Replace", identifier="toggleReplace")
    obs, hit = nested([toggle], dict(role="AXStaticText", value="Toggle Replace", identifier="glyph"))
    assert move_for(step, Target(700, 210, hit), obs, 0).preview["risk_level"] == "safe"
    obs, hit = nested([toggle], dict(role="AXStaticText", value="Toggle Replace", identifier="replaceAll"))
    assert move_for(step, Target(700, 210, hit), obs, 0).preview["risk_level"] == "destructive"


def test_a_step_naming_an_exempt_control_keeps_the_exemption_on_its_icon():
    """Tenth Gemini review: a step labelled "Toggle Replace" (or "Find and Replace…") that lands on
    the control's icon was judged with the icon's role and waited for Space; a click on the control
    did not. The label is judged with the control; the icon by its own words."""
    controls = [
        dict(role="AXButton", title="Toggle Replace", description="Show find"),
        dict(role="AXButton", title="Toggle Replace"),
        dict(role="AXMenuItem", title="Find and Replace…", description="Opens dialog"),
    ]
    for control in controls:
        step = dict(step_id="s1", action="click", label=control["title"], risk_level="safe")
        assert risk_for(step, control) == "safe"
        obs, hit = nested([control], dict(role="AXImage", description="icon"))
        assert move_for(step, Target(700, 210, hit), obs, 0).preview["risk_level"] == "safe", control
        # Another Replace in the label, or in the icon's own words, still waits.
        obs, hit = nested([control], dict(role="AXImage", description="icon"))
        replace_all = step | {"label": "Replace All"}
        assert move_for(replace_all, Target(700, 210, hit), obs, 0).preview["risk_level"] == "destructive", (
            control
        )
        obs, hit = nested([control], dict(role="AXImage", description="Delete icon"))
        assert move_for(step, Target(700, 210, hit), obs, 0).preview["risk_level"] == "destructive", control
    # With no control above, the label is judged with the part, as before.
    step = dict(step_id="s1", action="click", label="Toggle Replace", risk_level="safe")
    obs, hit = nested([dict(role="AXGroup", title="Panel")], dict(role="AXImage", description="icon"))
    assert move_for(step, Target(700, 210, hit), obs, 0).preview["risk_level"] == "destructive"
