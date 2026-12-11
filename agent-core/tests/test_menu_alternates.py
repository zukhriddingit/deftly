"""Hidden menu alternates (Finder's Edit menu on macOS 26) never get a clickable number."""

from handiwork_core.grounding.hybrid_grounder import menu_alternates, table
from handiwork_core.grounding.prompting import control_sections


def item(idx, title, y, enabled=True, parent=10):
    return {
        "idx": idx,
        "parent": parent,
        "role": "AXMenuItem",
        "title": title,
        "enabled": enabled,
        "frame": {"x": 144, "y": y, "w": 215, "h": 24},
    }


def edit_menu():
    # The order and shared frames the daemon dumped from Finder's open Edit menu.
    nodes = [
        {"idx": 10, "parent": None, "role": "AXMenu", "frame": {"x": 144, "y": 36, "w": 215, "h": 300}},
        item(11, "Copy", 119, enabled=False),
        item(12, "Copy “Archive” as Pathname", 119),
        item(13, "Copy as Link", 119, enabled=False),
        item(14, "Paste Item", 143),
        item(15, "Move Item Here", 143),
        item(16, "Paste Exactly", 143),
        item(17, "Select All", 167),
        item(18, "Deselect All", 167),
        item(19, "Show Clipboard", 202),
    ]
    return {"ax_tree_json": {"nodes": nodes}}


def test_alternates_have_no_number_and_are_named_separately():
    obs = edit_menu()
    hidden = [n["title"] for n in menu_alternates(obs)]
    assert hidden == [
        "Copy “Archive” as Pathname",
        "Copy as Link",
        "Move Item Here",
        "Paste Exactly",
        "Deselect All",
    ]
    titles = [n["title"] for n in table(obs).values()]
    assert titles == ["Paste Item", "Select All", "Show Clipboard"]  # Copy itself is disabled
    sections = list(control_sections(obs))
    note = next(s for s in sections if s.startswith("Menu items that appear only"))
    assert "Move Item Here" in note and "shortcut" in note
    # full-haiku-35, Finder moved: the model closed the menu with escape to press the shortcut, and
    # the closed menu no longer listed it; it reopened Edit five times. In the VM, Option-Command-V
    # with Finder's Edit menu open moved the file.
    assert "press that shortcut as a hotkey now, with this menu still open" in note
    # The live dump carried each item's key; this fixture does not. With it, the chord is shown.
    move = next(n for n in obs["ax_tree_json"]["nodes"] if n.get("title") == "Move Item Here")
    move.update(menu_key="V", menu_modifiers=2)  # Option (bit 1), with Command (bit 8 clear)
    note = next(s for s in control_sections(obs) if s.startswith("Menu items that appear only"))
    assert "Move Item Here (Option+Cmd+V)" in note
    assert "Move Item Here" not in sections[0]


def test_items_in_different_menus_or_places_are_not_alternates():
    obs = edit_menu()
    obs["ax_tree_json"]["nodes"].append(item(20, "Paste Item", 143, parent=30))  # another menu
    assert all(n["idx"] != 20 for n in menu_alternates(obs))
    assert not menu_alternates({"ax_tree_json": {"nodes": [item(1, "A", 10), item(2, "B", 34)]}})


def file_menu(shortcuts=True):
    """TextEdit's File menu as the full-haiku-25 learning run saw it: Save As… is listed first."""
    def entry(idx, title, y, key=None, mask=None):
        node = item(idx, title, y, parent=40)
        if shortcuts and key:
            node |= {"menu_key": key, "menu_modifiers": mask}
        return node

    nodes = [
        {"idx": 40, "parent": None, "role": "AXMenu", "frame": {"x": 112, "y": 31, "w": 271, "h": 414}},
        entry(41, "Close", 119, "W", 0),
        entry(42, "Close All", 119, "W", 2),
        entry(43, "Save…", 143, "S", 0),
        entry(44, "Save As…", 167, "S", 3),
        entry(45, "Duplicate", 167, "S", 1),
        entry(46, "Rename…", 191),
    ]
    return {"ax_tree_json": {"nodes": nodes}}


def test_the_item_with_fewer_shortcut_modifiers_is_the_visible_one():
    """The learning run clicked "Save As…" by number six times; each click ran Duplicate."""
    obs = file_menu()
    assert [n["title"] for n in menu_alternates(obs)] == ["Close All", "Save As…"]
    assert [n["title"] for n in table(obs).values()] == ["Close", "Save…", "Duplicate", "Rename…"]
    note = next(s for s in control_sections(obs) if s.startswith("Menu items that appear only"))
    assert note.endswith("Close All (Option+Cmd+W), Save As… (Option+Shift+Cmd+S)")


def test_without_shortcuts_the_first_listed_item_stays_visible():
    obs = file_menu(shortcuts=False)
    assert [n["title"] for n in menu_alternates(obs)] == ["Close All", "Duplicate"]
