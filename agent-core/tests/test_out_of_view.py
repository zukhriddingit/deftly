"""Controls scrolled out of a pane or a menu get no number; the prompt names them with a direction."""

from handiwork_core.grounding.hybrid_grounder import scrolled_away, table
from handiwork_core.grounding.prompting import control_sections


def node(idx, role, frame, parent=-1, title=None):
    x, y, w, h = frame
    return {
        "idx": idx,
        "parent": parent,
        "role": role,
        "title": title,
        "frame": {"x": x, "y": y, "w": w, "h": h},
    }


def settings_pane():
    # A Settings window whose scrolled pane shows y 60..700; Hot Corners… sits far below it.
    return {
        "window_frame": {"x": 0, "y": 30, "w": 1024, "h": 700},
        "ax_tree_json": {
            "nodes": [
                node(0, "AXWindow", (0, 30, 1024, 700), title="Desktop & Dock"),
                node(1, "AXScrollArea", (260, 60, 760, 640), parent=0),
                node(
                    2,
                    "AXCheckBox",
                    (300, 120, 200, 22),
                    parent=1,
                    title="Automatically hide and show the Dock",
                ),
                node(3, "AXButton", (700, 1680, 120, 26), parent=1, title="Hot Corners…"),
                node(4, "AXButton", (20, 400, 200, 26), parent=0, title="Desktop & Dock"),
            ]
        },
    }


def test_controls_below_a_scrolled_pane_get_no_number():
    obs = settings_pane()
    titles = [n["title"] for n in table(obs).values()]
    assert titles == ["Automatically hide and show the Dock", "Desktop & Dock"]
    assert [(n["title"], side) for n, side in scrolled_away(obs)] == [("Hot Corners…", "below")]


def test_the_prompt_names_scrolled_away_controls_with_a_direction():
    text = "\n".join(control_sections(settings_pane()))
    assert "Out of view" in text
    assert "Hot Corners… (below)" in text
    assert "[1]" in text and "[3]" not in text
    # full-haiku-35, App Shortcuts: told only "below", the model scrolled the long Application menu
    # with dy -10 and -300, which moves nothing at its top. dy > 0 shows what is further down.
    assert "dy > 0 for below and dy < 0 for above" in text


def test_the_rules_give_the_sign_of_a_scroll():
    from handiwork_core.grounding.prompting import RULES

    assert "dy > 0 shows what is further down, dy < 0 what is further up" in RULES
    # full-haiku-35, Preview resize: every run typed 800 after the width it found ("1600800").
    assert "Typing adds to the text already in the field" in RULES
    # fix35-check-2, App Shortcuts arm C: the shortcut was listed, the model closed the sheet "to
    # finish", could no longer see it, added it again and ran out of steps.
    assert "do not close the window, sheet or dialog afterwards" in RULES


def test_a_menu_item_past_the_end_of_a_long_menu_is_out_of_view():
    obs = {
        "window_frame": {"x": 0, "y": 30, "w": 1024, "h": 700},
        "ax_tree_json": {
            "nodes": [
                node(0, "AXMenu", (640, 280, 220, 480)),
                node(1, "AXMenuItem", (640, 300, 220, 22), parent=0, title="Calculator"),
                node(2, "AXMenuItem", (640, 1100, 220, 22), parent=0, title="Preview"),
            ]
        },
    }
    assert [n["title"] for n in table(obs).values()] == ["Calculator"]
    assert [(n["title"], side) for n, side in scrolled_away(obs)] == [("Preview", "below")]


def test_nothing_changes_when_everything_is_in_view():
    obs = settings_pane()
    obs["ax_tree_json"]["nodes"][3]["frame"]["y"] = 600
    assert len(table(obs)) == 3
    assert scrolled_away(obs) == []


def test_a_menu_hanging_below_its_window_is_in_view():
    # Chrome's app menu sits inside the browser window's tree but extends below the window.
    obs = {
        "window_frame": {"x": 0, "y": 30, "w": 1024, "h": 678},
        "ax_tree_json": {
            "nodes": [
                node(0, "AXWindow", (0, 30, 1024, 678)),
                node(1, "AXGroup", (700, 122, 324, 644), parent=0),
                node(2, "AXMenu", (700, 122, 324, 644), parent=1),
                node(3, "AXMenuItem", (700, 738, 324, 28), parent=2, title="Settings"),
            ]
        },
    }
    assert [n["title"] for n in table(obs).values()] == ["Settings"]


def test_a_scroll_takes_neither_the_name_nor_the_risk_of_the_item_under_it():
    from handiwork_core.grounding.hybrid_grounder import Target, move_for

    obs = {
        "bundle_id": "com.google.Chrome",
        "app_name": "Google Chrome",
        "window_frame": {"x": 0, "y": 30, "w": 1024, "h": 678},
        "ax_tree_json": {
            "nodes": [node(0, "AXMenuItem", (700, 420, 324, 28), title="Delete browsing data…")]
        },
    }
    step = {"step_id": "s2", "action": "scroll", "dx": 0, "dy": -3}
    target = Target(x=860, y=434, node=obs["ax_tree_json"]["nodes"][0], signal="vlm")
    move = move_for(step, target, obs, 2)
    assert move.preview["label"] == "scroll"
    assert move.preview["risk_level"] == "safe"


def test_an_unnamed_control_scrolled_out_of_view_loses_its_number_too():
    obs = settings_pane()
    obs["ax_tree_json"]["nodes"].append(
        {
            "idx": 5,
            "parent": 1,
            "role": "AXCheckBox",
            "identifier": "show-recents",
            "frame": {"x": 807, "y": -98, "w": 36, "h": 16},
        }
    )
    assert all(n.get("identifier") != "show-recents" for n in table(obs).values())
    assert all(n.get("identifier") != "show-recents" for n, _ in scrolled_away(obs))
