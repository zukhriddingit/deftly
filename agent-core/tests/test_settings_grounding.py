"""System Settings cases from demo-rec-3 and adv-3: a hot corner menu with sixteen copies of each
item and a separator at the same place, sidebar rows of plain text, a switch whose text sits far
to its left, a click missed in a tree read mid-switch, and an open menu that swallows a click."""

import asyncio

from handiwork_core.compiler.skill_compiler import Trace, compress, same_label
from handiwork_core.grounding.hybrid_grounder import Target, menu_alternates, row_labels, table
from handiwork_core.grounding.prompting import caption, control_sections
from handiwork_core.runner import Run, pane_signature, sidebar_at


def node(idx, role, frame, parent=-1, **fields):
    x, y, w, h = frame
    return {"idx": idx, "parent": parent, "role": role, "frame": {"x": x, "y": y, "w": w, "h": h}} | fields


def obs_of(*nodes, title="Desktop & Dock", frame=(150, 57, 723, 625)):
    x, y, w, h = frame
    return {
        "bundle_id": "com.apple.systempreferences",
        "window_title": title,
        "window_frame": {"x": x, "y": y, "w": w, "h": h},
        "ax_tree_json": {"nodes": list(nodes)},
    }


def hot_corner_menu():
    """The daemon's dump of the open Bottom Right Hot Corner menu, cut to two places."""
    sheet = node(0, "AXSheet", (197, 273, 630, 193))
    popup = node(1, "AXPopUpButton", (600, 340, 168, 22), 0, title="Bottom Right Hot Corner")
    menu = node(2, "AXMenu", (558, 37, 228, 340), 1)
    items = [menu]
    idx = 3
    for y, name in ((66, "Application Windows"), (313, "Lock Screen")):
        if name == "Lock Screen":
            items.append(node(idx, "AXMenuItem", (558, y, 228, 24), 2))  # the separator above it
            idx += 1
        # " Lock Screen" has no Command (mask 8); "⌘ Lock Screen" has Command only (mask 0).
        for glyph, mask in (("", 8), ("⌘", 0), ("⌥", 10), ("⌥⌘", 2)):
            items.append(
                node(idx, "AXMenuItem", (558, y, 228, 24), 2, title=f"{glyph} {name}", menu_key="\x00",
                     menu_modifiers=mask)
            )
            idx += 1
    return obs_of(sheet, popup, *items, title=None, frame=(197, 273, 630, 193))


def test_a_separator_at_the_same_place_does_not_hide_the_plain_item():
    obs = hot_corner_menu()
    hidden = {n["title"] for n in menu_alternates(obs) if n.get("title")}
    assert " Lock Screen" not in hidden and " Application Windows" not in hidden
    assert {"⌘ Lock Screen", "⌥ Lock Screen", "⌥⌘ Lock Screen"} <= hidden
    names = [n.get("title") for n in table(obs).values()]
    assert names == ["Bottom Right Hot Corner", " Application Windows", " Lock Screen"]
    text = next(control_sections(obs))
    assert '[3] menu item "Lock Screen"' in text


def keyboard_shortcuts_sheet(selected_row=0):
    sheet = node(0, "AXSheet", (177, 135, 670, 468))
    scroll = node(1, "AXScrollArea", (185, 143, 200, 452), 0)
    outline = node(2, "AXOutline", (185, 143, 200, 452), 1, title="Sidebar")
    rows = [sheet, scroll, outline]
    idx = 3
    for i, name in enumerate(("Dock shortcuts", "Accessibility shortcuts", "Application shortcuts")):
        y = 441 + 32 * i
        rows += [
            node(idx, "AXRow", (185, y, 183, 32), 2, subrole="AXOutlineRow", selected=i == selected_row),
            node(idx + 1, "AXCell", (195, y, 163, 32), idx),
            node(idx + 2, "AXUnknown", (199, y + 4, 110, 24), idx + 1, title=name, description=name),
        ]
        idx += 3
    pane = node(idx, "AXStaticText", (415, 165, 390, 28), 0, value="To change a shortcut, double click")
    done = node(idx + 1, "AXButton", (760, 560, 70, 24), 0, title="Done")
    return obs_of(*rows, pane, done, title=None, frame=(177, 135, 670, 468))


def test_sidebar_rows_of_text_get_numbers_and_read_as_rows():
    obs = keyboard_shortcuts_sheet()
    marks = table(obs)
    assert [n.get("title") for n in marks.values()] == [
        "Dock shortcuts",
        "Accessibility shortcuts",
        "Application shortcuts",
        "Done",
    ]
    assert '[3] row "Application shortcuts"' in next(control_sections(obs))


def test_a_row_with_its_own_control_keeps_only_that_number():
    outline = node(0, "AXOutline", (0, 0, 400, 300), title="Files")
    row = node(1, "AXRow", (0, 0, 400, 24), 0)
    cell = node(2, "AXCell", (0, 0, 400, 24), 1)
    field = node(3, "AXTextField", (30, 2, 200, 20), 2, value="report.txt")
    text = node(4, "AXStaticText", (250, 2, 100, 20), 2, value="12 KB")
    obs = obs_of(outline, row, cell, field, text, frame=(0, 0, 400, 300))
    assert not row_labels(obs)
    assert [n["role"] for n in table(obs).values()] == ["AXTextField"]


def test_a_settings_switch_is_named_by_the_text_at_the_far_left_of_its_row():
    group = node(0, "AXGroup", (277, 109, 470, 533))
    label = node(1, "AXStaticText", (307, 407, 181, 16), 0, value="Display the time with seconds")
    switch = node(2, "AXCheckBox", (681, 408, 36, 16), 0, subrole="AXSwitch", identifier="show-seconds",
                  value="0")
    other = node(3, "AXStaticText", (307, 440, 120, 16), 0, value="Announce the time")
    obs = obs_of(group, label, switch, other)
    assert caption(switch, obs) == "Display the time with seconds"
    assert 'checkbox "Display the time with seconds" (not selected)' in next(control_sections(obs))
    # A control between the text and the switch belongs to the text instead.
    nodes = obs["ax_tree_json"]["nodes"]
    nodes.append(node(4, "AXPopUpButton", (520, 404, 100, 22), 0, identifier="interval"))
    assert caption(switch, obs) is None


def test_ellipses_and_spaces_do_not_make_two_labels():
    assert same_label("Clock Options...", "Clock Options…")
    assert same_label(" Lock  Screen", "lock screen")
    assert not same_label("Clock Options", "Clock")
    assert not same_label(None, "")


def menu_bar_pane(title):
    window = node(0, "AXWindow", (150, 57, 723, 625), title=title or None)
    pane = node(1, "AXScrollArea", (373, 109, 500, 573), 0)
    button = node(
        2, "AXButton", (723, 376, 120, 24), 1, title="Clock Options…", identifier="controlcenter-clock-id"
    )
    return obs_of(window, pane, button, title=title)


def test_a_miss_read_in_a_pane_still_switching_is_dropped_for_its_retry():
    """demo-rec-3: the read after clicking Menu Bar still held General (no title, no button)."""
    stale = obs_of(node(0, "AXWindow", (150, 57, 723, 625)), title="")
    live = menu_bar_pane("Menu Bar")
    button = live["ax_tree_json"]["nodes"][2]
    miss = Trace({"action": "click", "label": "Clock Options..."}, stale, Target(728.4, 363.25, None, "vlm"))
    miss.after = live
    retry = Trace({"action": "click", "label": "Clock Options…"}, live, Target(783, 388, button, "ax"))
    assert compress([miss, retry]) == [retry]
    # A miss that landed on another control is a click of its own.
    other = node(3, "AXCheckBox", (700, 355, 40, 16), 1, identifier="show-date")
    live["ax_tree_json"]["nodes"].append(other)
    assert compress([miss, retry]) == [miss, retry]


def test_the_prompt_says_an_open_menu_swallows_a_click_elsewhere():
    obs = hot_corner_menu()
    text = "\n".join(control_sections(obs))
    assert "A menu is open" in text
    assert "A menu is open" not in "\n".join(control_sections(keyboard_shortcuts_sheet()))


def test_sidebar_click_waits_until_the_pane_beside_it_changes():
    before = keyboard_shortcuts_sheet(selected_row=0)
    sidebar = sidebar_at(before, 250, 520)
    assert sidebar and sidebar["title"] == "Sidebar"
    assert sidebar_at(before, 700, 300) is None
    # The selection moving inside the sidebar alone is not the pane switching.
    same_pane = keyboard_shortcuts_sheet(selected_row=2)
    assert pane_signature(same_pane, sidebar) == pane_signature(before, sidebar)
    switched = keyboard_shortcuts_sheet(selected_row=2)
    switched["ax_tree_json"]["nodes"][-2]["value"] = "Application shortcuts for Preview"
    assert pane_signature(switched, sidebar) != pane_signature(before, sidebar)

    class FakeRun:
        settle_pane = Run.settle_pane

        def __init__(self, reads):
            self.reads, self.obs, self.refreshes = reads, reads.pop(0), 0

        def model_include(self):
            return ["ax_tree", "window", "crop"]

        async def refresh(self, include):
            self.refreshes += 1
            self.obs = self.reads.pop(0) if self.reads else self.obs

    run = FakeRun([same_pane, same_pane, switched])
    asyncio.run(run.settle_pane(before, 250, 520))
    assert run.refreshes == 2 and run.obs is switched
    run = FakeRun([same_pane])
    asyncio.run(run.settle_pane(before, 700, 300))  # not a sidebar click: no wait
    assert run.refreshes == 0


def application_menu():
    """Keyboard Shortcuts' Add sheet with its Application menu open; Preview lies past the screen."""
    sheet = node(0, "AXSheet", (262, 233, 500, 272))
    popup = node(1, "AXPopUpButton", (420, 260, 200, 22), 0, title="Application", value="All Applications")
    menu = node(2, "AXMenu", (579, 254, 177, 450), 1, depth=3)
    items = [node(3 + i, "AXMenuItem", (579, 258 + 24 * i, 177, 24), 2, title=f"App {i}") for i in range(5)]
    preview = node(9, "AXMenuItem", (579, 1099, 177, 24), 2, title="Preview")
    return obs_of(sheet, popup, menu, *items, preview, title=None, frame=(262, 233, 500, 272))


def test_a_scroll_beside_or_without_a_point_goes_to_the_open_menu():
    from handiwork_core.grounding.hybrid_grounder import menu_scroll_target

    obs = application_menu()
    scroll = {"action": "scroll", "ax_id": None, "dx": 0, "dy": 300}
    for x, y in ((None, None), (0.5, 0.5)):  # no point; the middle of the sheet, left of the menu
        target = menu_scroll_target(scroll | {"x": x, "y": y}, obs)
        assert (target.x, target.y) == (667.5, 479.0) and target.signal == "vlm"
    assert menu_scroll_target(scroll | {"x": 0.85, "y": 0.5}, obs) is None  # already on the menu
    assert menu_scroll_target({"action": "click", "x": None, "y": None}, obs) is None
    assert menu_scroll_target(scroll | {"x": None, "y": None}, keyboard_shortcuts_sheet()) is None


def test_a_learned_menu_scroll_replays_onto_the_menu():
    from handiwork_core.compiler.skill_compiler import compile_trace
    from handiwork_core.compiler.skill_executor import resolve

    obs = application_menu()
    scroll = Trace({"action": "scroll", "dy": 300, "label": "Application menu"}, obs, Target(667.5, 479.0))
    skill, _ = compile_trace("t", "t", [scroll])
    step = skill["steps"][0]
    assert step["ax_selector"]["role"] == "AXMenu"
    target = resolve(step, obs, ["ax"])
    assert target.signal == "ax" and (target.x, target.y) == (667.5, 479.0)


def test_a_click_read_before_its_sheet_appeared_takes_the_control_found_after():
    """fix-1: the read after Hot Corners… still held the pane; the next read had the sheet."""
    from handiwork_core.compiler.skill_compiler import compile_trace

    stale = obs_of(node(0, "AXWindow", (150, 57, 723, 625), title="Desktop & Dock"))
    sheet = node(0, "AXSheet", (197, 273, 630, 193))
    popup = node(1, "AXPopUpButton", (600, 349, 168, 22), 0, title="Bottom Right Hot Corner", value="-")
    menu = node(2, "AXMenu", (558, 37, 228, 340), 1)
    current = node(3, "AXMenuItem", (600, 349, 168, 22), 2, title="-")
    after = obs_of(sheet, popup, menu, current, title=None, frame=(197, 273, 630, 193))
    point = Target(683.6, 360.1, None, "vlm")
    click = Trace({"action": "click", "label": "Bottom-right hot corner dropdown"}, stale, point)
    click.after = after
    skill, _ = compile_trace("t", "t", [click])
    selector = skill["steps"][0]["ax_selector"]
    assert (selector["role"], selector["title"]) == ("AXPopUpButton", "Bottom Right Hot Corner")
    # A label that names neither control there keeps the step without one.
    other = Trace({"action": "click", "label": "Top left corner"}, stale, point)
    other.after = after
    skill, _ = compile_trace("t", "t", [other])
    assert not skill["steps"][0]["ax_selector"]


def test_a_disclosure_triangle_is_numbered_and_named_by_its_row():
    outline = node(0, "AXOutline", (405, 204, 430, 48))
    obs_nodes = [outline]
    for i, name in enumerate(("All Applications", "Preview")):
        y = 204 + 24 * i
        base = 1 + 4 * i
        obs_nodes += [
            node(base, "AXRow", (405, y, 430, 24), 0, subrole="AXOutlineRow"),
            node(base + 1, "AXCell", (405, y, 430, 24), base),
            node(base + 2, "AXHeading", (464, y + 4, 90, 16), base + 1, title=name, description=name),
            node(base + 3, "AXDisclosureTriangle", (406, y - 1, 15, 26), base + 1,
                 identifier="NSOutlineViewDisclosureButtonKey", value="1" if i == 0 else "0"),
        ]
    obs = obs_of(*obs_nodes, title=None, frame=(177, 135, 670, 468))
    text = next(control_sections(obs))
    assert '[1] disclosure triangle "All Applications" (expanded)' in text
    assert '[2] disclosure triangle "Preview" (collapsed)' in text
    assert "row " not in text  # the row's own arrow carries its number
