"""Regression tests for the failures traced in `full-haiku-47` (README section 26)."""

import base64
import io
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from PIL import Image
from test_full35_replay import node

from handiwork_core.compiler.skill_compiler import Trace, screen_state
from handiwork_core.grounding.hybrid_grounder import (
    BEFORE_BANNER,
    BEFORE_COLOR,
    BEFORE_WIDTH,
    Target,
    before_image,
    table,
)
from handiwork_core.grounding.prompting import CLOSE_UP, describe, render_request
from handiwork_core.runner import HYBRID, PURE, Run

GOAL = dict(task_id="native_preview_rotate", prompt="Rotate marker.png left and save it.")
WIDE = Image.new("RGB", (1280, 720), (240, 240, 240))
_buf = io.BytesIO()
WIDE.save(_buf, format="PNG")
START = ("image/png", base64.b64encode(_buf.getvalue()).decode())  # a run's first window image
LABEL = "headed in red 'BEFORE THE FIRST ACTION'"


def picture(item):
    with Image.open(io.BytesIO(base64.b64decode(item[1]))) as image:
        return image.convert("RGB")


def is_before(item):
    """The labelled start image: JPEG, at most BEFORE_WIDTH wide, under the red banner."""
    image = picture(item)
    banner = image.getpixel((2, 2))
    return item[0] == "image/jpeg" and image.width <= BEFORE_WIDTH and all(
        abs(a - b) < 30 for a, b in zip(banner, BEFORE_COLOR, strict=True))


def test_the_start_image_says_what_it_is():
    """fix47-check-1, VS Code edit JSON, arm B: told only that "the last image" was the start, the
    check read "west" off it and called the saved "east" not achieved, twice; in TextEdit, arm A,
    it took the images the other way round. The image now says what it is, and is half the size."""
    item = before_image(START[1])
    image = picture(item)
    assert image.size == (BEFORE_WIDTH, 360 + BEFORE_BANNER) and is_before(item)
    assert sum(image.getpixel((200, 300))) > 600  # the window below the banner
    # Some of the banner is the label's white text.
    assert any(min(image.getpixel((x, y))) > 200 for x in range(8, 300) for y in range(5, 25))
    small = Image.new("RGB", (300, 200), (10, 120, 10))
    buf = io.BytesIO()
    small.save(buf, format="PNG")
    assert picture(before_image(base64.b64encode(buf.getvalue()).decode())).size == (300, 200 + BEFORE_BANNER)
    assert before_image("not an image") is None and before_image(None) is None


# --- Preview rotate: the goal check compares with the window before the first action ---------------


def test_the_goal_check_gets_the_window_as_it_was_before_the_first_action(observation):
    """full-haiku-47, Preview rotate, arm C learning: the picture was turned and saved, but the
    check saw one plain rectangle, could not tell that it had turned, and said "not achieved"
    twice. The learning run ended NO_PROGRESS, compiled nothing, and both replays had no skill."""
    request = render_request(dict(arm=HYBRID, **GOAL), observation, [], [], "verify_goal", 3,
                             start_image=START)
    assert is_before(request.images[-1]) and len(request.images) == 3  # window, close-up, start
    assert not is_before(request.images[0]) and not is_before(request.images[1])
    assert LABEL in request.system and "never read the current state from it" in request.system
    assert "Judge the goal on the current screen." in request.system
    # Fable review: a difference counts only as the asked state, and none counts not against it.
    assert "it counts only if the current screen is in the state the goal asks for" in request.system
    assert "No visible difference is not evidence against the goal." in request.system
    assert "That image has no numbered marks and may show another window." in request.system
    # The close-up is named too: the check took it for "the second screenshot".
    assert CLOSE_UP in request.system
    assert request.system.index(CLOSE_UP) < request.system.index(LABEL)
    # Arm A's check sees screenshots only: its window and the start.
    pure = render_request(dict(arm=PURE, **GOAL), observation, [], [], "verify_goal", 3,
                          start_image=START)
    assert is_before(pure.images[-1]) and len(pure.images) == 2
    assert CLOSE_UP not in pure.system and LABEL in pure.system
    # An unreadable start image is left out.
    bad = render_request(dict(arm=PURE, **GOAL), observation, [], [], "verify_goal", 3,
                         start_image=("image/png", "c3RhcnQ="))
    assert len(bad.images) == 1 and "BEFORE" not in bad.system


def test_without_a_start_image_the_goal_check_is_as_before(observation):
    request = render_request(dict(arm=HYBRID, **GOAL), observation, [], [], "verify_goal", 3)
    assert len(request.images) == 2 and "BEFORE" not in request.system
    alone = {k: v for k, v in observation.items() if k != "crop_b64"}
    single = render_request(dict(arm=HYBRID, **GOAL), alone, [], [], "verify_goal", 3)
    assert len(single.images) == 1 and CLOSE_UP not in single.system


def test_no_start_image_without_a_current_window_image(observation):
    """Fable review: with a close-up but no window image, the close-up would pass for the current
    window and the start image for the window it is compared with."""
    alone = {k: v for k, v in observation.items() if k != "window_b64"}
    request = render_request(dict(arm=HYBRID, **GOAL), alone, [], [], "verify_goal", 3,
                             start_image=START)
    assert not any(is_before(i) for i in request.images) and "BEFORE" not in request.system
    assert request.images == [(alone.get("image_media_type", "image/jpeg"), observation["crop_b64"])]


def test_only_the_goal_check_gets_the_start_image(observation):
    """The action prompt is unchanged: the start image goes only with `verify_goal`."""
    request = render_request(dict(arm=HYBRID, **GOAL), observation, [], [], "next_action", 3,
                             start_image=START)
    assert not any(is_before(i) for i in request.images) and "BEFORE" not in request.system


@pytest.mark.asyncio
async def test_the_run_keeps_its_first_window_image_for_the_goal_check(observation, monkeypatch):
    """The first look with a window image is kept; later looks do not replace it, and a look
    without one (a tree-only read) does not set it."""
    import handiwork_core.runner as runner

    seen = []

    def capture(*args, **kwargs):
        seen.append((args[4], kwargs.get("start_image")))
        return SimpleNamespace(system="", prompt="", images=[], schema={}, context={})

    async def call(request, model):
        return SimpleNamespace(calls=[], error=None, data={"observation": "x", "goal_achieved": True})

    monkeypatch.setattr(runner, "render_request", capture)
    run = Run(dict(arm=HYBRID, max_steps=10, **GOAL), SimpleNamespace(), None, SimpleNamespace(call=call))
    run.observe({k: v for k, v in observation.items() if k != "window_b64"})
    assert run.start_image is None
    run.observe(observation | {"image_media_type": "image/png"})
    first = ("image/png", observation["window_b64"])
    assert run.start_image == first
    run.observe(observation | {"window_b64": "bGF0ZXI="})
    assert run.start_image == first
    await run.model("verify_goal")
    await run.model("next_action")
    assert seen == [("verify_goal", first), ("next_action", None)]


# --- VS Code edit JSON: a double-click that selected nothing ---------------------------------------


def test_a_caret_with_nothing_selected_is_said_so():
    """full-haiku-47, VS Code edit JSON, arm B: a double-click by point selected nothing, the model
    typed "east" as if over "west", and the line ended up "...12}east". The daemon now reports an
    empty selection as "" (a caret), and the list says so."""
    area = node(2, "AXTextArea", (79, 87, 656, 384), 1, title="survey.json editor",
                value='{"station":"west","depth":12}', focused=True)
    assert describe(1, area | {"selected_text": ""}).endswith('value="{"station":"west","depth":12}" '
                                                                "(nothing selected) (focused)")
    assert describe(1, area | {"selected_text": "west"}).endswith('selected="west" (focused)')
    # Nothing at all from the daemon (an app that gives no selection): nothing said either way.
    assert "selected" not in describe(1, area)
    # A combo box's selection shows too (Fable review); other roles never show one.
    combo = node(3, "AXComboBox", (10, 10, 200, 22), 1, title="Font", focused=True)
    assert describe(1, combo | {"selected_text": "Helv"}).endswith('selected="Helv" (focused)')
    assert describe(1, combo | {"selected_text": ""}).endswith("(nothing selected) (focused)")
    button = node(4, "AXButton", (10, 40, 80, 22), 1, title="OK", focused=True)
    assert "selected" not in describe(1, button | {"selected_text": "x"})


# --- Preview resize: a number in the goal's unit ----------------------------------------------------


@pytest.mark.parametrize("arm", [HYBRID, PURE, "arm_c_compiled_self_heal"])
def test_every_arm_is_told_to_type_a_number_in_the_goals_unit(observation, arm):
    """full-haiku-43, -45 and -47, Preview resize, arm B: the model typed 800 into a width in
    inches, and "Some values are too large" came back after every OK until the run ended."""
    system = render_request(dict(arm=arm, task_id="t", prompt="Resize to 800 pixels wide"),
                            observation, [], [], "next_action", 0).system
    assert "A number goes in the unit the goal names" in system
    assert "switch that unit first, or convert the number if it cannot be switched" in system


# --- Finder rename: the rename field the daemon now adds --------------------------------------------


def finder(editing=None):
    """Finder's icon view as the VM showed it, with the rename field the daemon adds while the name
    is being edited (`AXTreeBuilder.addingFocusedInput`): its value and what is selected in it."""
    tree = [
        node(0, "AXWindow", (52, 92, 920, 436), title="finder_task2"),
        node(1, "AXScrollArea", (248, 144, 724, 384), 0),
        node(2, "AXList", (248, 144, 724, 384), 1, title="icon view", subrole="AXCollectionList",
             focused=editing is None),
        node(3, "AXList", (258, 154, 112, 112), 2, subrole="AXSectionList"),
        node(4, "AXGroup", (282, 158, 64, 64), 3),
        node(5, "AXImage", (282, 158, 64, 64), 4, title="draft.txt"),
    ]
    if editing is not None:
        value, selected = editing
        tree.append(node(6, "AXTextField", (268, 224, 92, 16), 3, value=value, focused=True,
                         selected_text=selected))
    return {"bundle_id": "com.apple.finder", "window_title": "finder_task2",
            "window_frame": {"x": 52, "y": 92, "w": 920, "h": 436}, "ax_tree_json": {"nodes": tree}}


def test_the_model_sees_the_name_being_edited():
    """full-haiku-47, Finder rename, arm C learning: with no field in the tree the model could not
    tell whether Return had opened the name for editing, and pressed Return, Command-A and Return
    in turn for 14 steps. The field now shows, with its value and the selected base name."""
    look = finder(editing=("draft.txt", "draft"))
    lines = [describe(i, n, look) for i, n in table(look).items()]
    assert any(line.startswith("[") and 'text field' in line and 'value="draft.txt"' in line
               and 'selected="draft"' in line and line.endswith("(focused)") for line in lines)
    assert not any("text field" in describe(i, n, finder()) for i, n in table(finder()).items())


def test_returns_that_open_and_close_the_name_are_a_cycle():
    """Return opens the name and Return closes it: the field appears and goes, two screens in turn,
    and the cycle rule sees the loop (where before every look was one screen)."""
    ret = {"action": "hotkey", "key": "return", "label": "hotkey"}
    on, off = finder(editing=("draft.txt", "draft")), finder()
    assert screen_state(on) != screen_state(off)
    assert screen_state(finder(editing=("minutes.txt", ""))) != screen_state(on)
    run = Run(dict(arm=HYBRID, task_id="t", max_steps=18), None, None, None)
    run.trace = [Trace(dict(ret), look, Target()) for look in (off, on, off, on)]
    assert run.cycle_length(Trace(dict(ret), off, Target())) == 2


# --- VS Code quick open: a point on the edge two frames share -------------------------------------


def edge_window():
    """VS Code's window from y 30, under the menu bar whose "Window" title ends at y 30, with a
    text area whose bottom edge is y 300."""
    tree = [
        node(0, "AXWindow", (0, 30, 1024, 678), title="vscode_nav"),
        node(1, "AXTextArea", (100, 100, 600, 200), 0, title="editor", value="a\nb"),
        node(2, "AXMenuBar", (0, 0, 1024, 30)),
        node(3, "AXMenuBarItem", (465, 0, 69, 30), 2, title="Window"),
    ]
    return {"bundle_id": "com.microsoft.VSCode", "window_title": "vscode_nav",
            "window_frame": {"x": 0, "y": 30, "w": 1024, "h": 678}, "ax_tree_json": {"nodes": tree}}


def test_a_point_on_a_shared_edge_belongs_to_the_frame_below_it():
    """fix47-check-2, VS Code quick open, arm B: a click at (0.5, 0.0) fell on the window's top edge
    (y 30). Counting edges in, the core gave it to the "Window" menu-bar title (y 0 to 30) and sent
    that frame as the step's box; the daemon (`CGRect.contains`) found the point outside it, refused
    the preview, and the run ended USER_ABORT."""
    from handiwork_core.grounding.hybrid_grounder import element_at, holds_point, model_target, move_for

    look = edge_window()
    assert element_at(look, 512, 30) is None  # not the menu title it only touches
    assert element_at(look, 512, 29.5)["title"] == "Window"
    assert holds_point({"x": 0, "y": 0, "w": 10, "h": 10}, 0, 0)
    assert not holds_point({"x": 0, "y": 0, "w": 10, "h": 10}, 10, 5)
    assert not holds_point({"x": 0, "y": 0, "w": 10, "h": 10}, 5, 10)
    answer = {"action": "click", "label": "target_module.py", "ax_id": None, "x": 0.5, "y": 0.0}
    target = model_target(answer, look)
    assert (target.x, target.y) == (512, 30) and target.node is None
    preview = move_for(answer | {"step_id": "s3"}, target, look, 1).preview
    box = preview.get("bbox")
    assert box is None or holds_point(box, preview["x"], preview["y"])


def test_a_point_on_a_text_areas_far_edge_clicks_its_middle():
    """A number for a text area with a point on its bottom edge: the daemon would refuse that point
    with the area's box, so the click goes to the area's middle, as for a point outside it."""
    from handiwork_core.grounding.hybrid_grounder import holds_point, model_target

    look = edge_window()
    ax = next(i for i, n in table(look).items() if n["role"] == "AXTextArea")
    inside = model_target({"action": "double_click", "ax_id": ax, "x": 0.3, "y": 0.2}, look)
    assert (inside.x, inside.y) == (0.3 * 1024, 30 + 0.2 * 678) and inside.signal == "ax"
    edge_y = (300 - 30) / 678  # the area's bottom edge, y 300
    on_edge = model_target({"action": "double_click", "ax_id": ax, "x": 0.3, "y": edge_y}, look)
    assert (on_edge.x, on_edge.y) == (400, 200)  # the middle of (100, 100, 600, 200)
    assert holds_point(on_edge.node["frame"], on_edge.x, on_edge.y)


# --- Finder new folder: the rename field widens about its centre ---------------------------------


def renaming(value, x, w, y=257, title=None):
    tree = [
        node(0, "AXWindow", (52, 92, 920, 436), title="finder_task"),
        node(1, "AXScrollArea", (248, 144, 724, 384), 0),
        node(2, "AXTextField", (x, y, w, 15), 0, value=value, focused=True, title=title),
    ]
    return {"bundle_id": "com.apple.finder", "window_title": "finder_task",
            "window_frame": {"x": 52, "y": 92, "w": 920, "h": 436}, "ax_tree_json": {"nodes": tree}}


def test_the_typed_field_is_found_again_where_it_kept_its_centre():
    """fix47-check-2, Finder new folder, arm C: the replay typed "handiwork_reports" into the rename
    field, which Finder keeps centred under the icon. It went from x 414, 82 wide, to x 405, 100
    wide; the readback wanted the same origin, found no field, and stopped the replay with
    POSTCONDITION_FAILED before the Return that names the folder."""
    from handiwork_core.runner import element_key, kept_place, the_element

    before = renaming("untitled folder", 414, 82)
    field = before["ax_tree_json"]["nodes"][2]
    key = element_key(before, field)
    after = renaming("handiwork_reports", 405, 100)
    assert the_element(after, field, key)["value"] == "handiwork_reports"  # the centre kept
    assert the_element(renaming("x", 414, 100), field, key) is not None  # the left edge kept
    assert the_element(renaming("x", 396, 100), field, key) is not None  # the right edge kept
    assert the_element(renaming("x", 380, 100), field, key) is None  # nothing kept
    assert the_element(renaming("x", 405, 100, y=290), field, key) is None  # moved down
    assert the_element(renaming("x", 405, 100, title="Filter"), field, key) is None  # another field
    assert not kept_place({"frame": None}, key)
    assert not kept_place(dict(field, frame={"x": 405, "y": 257, "w": None, "h": 15}), key)


# --- Codex's review of rounds 22 to 24 ----------------------------------------------------------


def two_groups(added=False):
    """Two unnamed groups, each with an unnamed text field; with `added`, the daemon has added the
    app's focused editor in the first group (`focus_added`)."""
    tree = [
        node(0, "AXWindow", (0, 30, 900, 600), title="form"),
        node(1, "AXGroup", (100, 100, 300, 200), 0),
        node(2, "AXGroup", (500, 100, 300, 200), 0),
        node(3, "AXTextField", (530, 150, 200, 22), 2, value="kept"),
    ]
    if added:
        tree.insert(2, node(9, "AXTextField", (120, 150, 200, 22), 1, value="draft", focused=True,
                            focus_added=True))
    return {"bundle_id": "com.example.form", "window_title": "form",
            "window_frame": {"x": 0, "y": 30, "w": 900, "h": 600}, "ax_tree_json": {"nodes": tree}}


def test_an_added_field_never_shifts_a_learned_fields_index():
    """Codex (high): an editor the daemon added in the first group made the second group's learned
    field (index 0) resolve to the added one, and the replay selected all in it and typed over it."""
    from handiwork_core.compiler.skill_compiler import selector_for
    from handiwork_core.compiler.skill_executor import match_ax

    learned = two_groups()
    kept = next(n for n in learned["ax_tree_json"]["nodes"] if n["idx"] == 3)
    selector = selector_for(kept, learned)
    assert selector["index"] == 0 and "focus_added" not in selector
    assert match_ax(selector, two_groups(added=True))["idx"] == 3
    # A selector learned on the added field matches only added fields.
    now = two_groups(added=True)
    added = next(n for n in now["ax_tree_json"]["nodes"] if n["idx"] == 9)
    own = selector_for(added, now)
    assert own["focus_added"] is True and own["index"] == 0
    assert match_ax(own, now)["idx"] == 9
    assert match_ax(own, learned) is None


def cookie_banner(*, decline_in_row=True, page_text=True):
    """A cookie banner whose button row holds "Accept all cookies" and "Decline invitation", with
    its own "Reject all cookies" beside the row (Codex's case)."""
    tree = [
        node(0, "AXWindow", (0, 30, 900, 600), title="page"),
        node(1, "AXWebArea", (0, 30, 900, 600), 0, title="page"),
        node(2, "AXGroup", (0, 500, 900, 130), 1),
        node(3, "AXStaticText", (10, 510, 600, 20), 2, value="We use cookies to improve your visit."),
        node(4, "AXGroup", (10, 560, 500, 40), 2),
        node(5, "AXButton", (10, 560, 200, 40), 4, title="Accept all cookies"),
        node(7, "AXButton", (600, 560, 200, 40), 2, title="Reject all cookies"),
    ]
    if decline_in_row:
        tree.insert(6, node(6, "AXButton", (220, 560, 200, 40), 4, title="Decline invitation"))
    return {"bundle_id": "com.google.Chrome", "window_title": "page",
            "window_frame": {"x": 0, "y": 30, "w": 900, "h": 600}, "ax_tree_json": {"nodes": tree}}


def click(obs, title):
    number = next(i for i, n in table(obs).items() if n.get("title") == title)
    return {"action": "click", "ax_id": number, "x": None, "y": None, "label": title, "dismiss": False}


def test_a_refusal_that_names_another_decision_is_not_the_banners():
    """Codex (high): with "Accept all cookies" and "Decline invitation" in one row, "cookies" on the
    accept button made the row's refusal count, and the core clicked "Decline invitation"."""
    from handiwork_core.grounding.hybrid_grounder import least_sharing, plain_accept, plain_refusal

    look = cookie_banner()
    # Round 30: the banner's own words ask, so the banner is the prompt and its own plain refusal is
    # taken; the invitation is never declined for the user.
    assert least_sharing(click(look, "Accept all cookies"), look)["label"] == "Reject all cookies"
    plain = ("Reject all", "Not now", "Decline", "Reject all cookies", "Only necessary", "Reject and close")
    for label in plain:
        assert plain_refusal({"title": label}), label
    for label in ("Decline invitation", "Reject changes", "Deny access to Bob"):
        assert not plain_refusal({"title": label}), label
    assert plain_accept({"title": "Accept all"}) and plain_accept({"title": "Agree and continue"})
    assert not plain_accept({"title": "Accept invitation"}) and not plain_accept({"title": "Enable Wi-Fi"})


def page(*buttons, footer=True, banner_text=None):
    """Buttons straight in the page, with a privacy-policy link in its footer and, optionally, a
    banner's text beside them."""
    tree = [
        node(0, "AXWindow", (0, 30, 900, 600), title="page"),
        node(1, "AXWebArea", (0, 30, 900, 600), 0, title="page"),
        node(2, "AXGroup", (0, 100, 900, 300), 1),
        node(3, "AXGroup", (0, 100, 900, 300), 2),
        node(4, "AXGroup", (0, 100, 900, 300), 3),
    ]
    for i, title in enumerate(buttons):
        tree.append(node(10 + i, "AXButton", (10 + 210 * i, 150, 200, 40), 4, title=title))
    if footer:
        tree.append(node(30, "AXLink", (10, 580, 120, 20), 1, title="Privacy policy"))
    if banner_text:
        tree.append(node(31, "AXStaticText", (10, 110, 600, 20), 4, value=banner_text))
    return {"bundle_id": "com.google.Chrome", "window_title": "page",
            "window_frame": {"x": 0, "y": 30, "w": 900, "h": 600}, "ax_tree_json": {"nodes": tree}}


def test_a_privacy_link_elsewhere_in_the_page_is_not_this_prompt():
    """Codex (medium): "Accept invitation" in three plain groups, with a "Privacy policy" link in
    the page's footer, counted as a consent grant, so the repair onto that very button was
    refused. The page is no one prompt: its other text counts only for a plain accept."""
    from handiwork_core.grounding.hybrid_grounder import consent_prompt, least_sharing

    invite = page("Accept invitation", "Decline invitation")
    accept = next(n for n in invite["ax_tree_json"]["nodes"] if n.get("title") == "Accept invitation")
    assert not consent_prompt(accept, invite)
    assert least_sharing(click(invite, "Accept invitation"), invite)["label"] == "Accept invitation"
    # A plain "Accept all" in the same page, under a banner's own text, is still a consent grant,
    # and its plain refusal is still taken.
    banner = page("Accept all", "Reject all", footer=False, banner_text="We use cookies.")
    plain = next(n for n in banner["ax_tree_json"]["nodes"] if n.get("title") == "Accept all")
    assert consent_prompt(plain, banner)
    assert least_sharing(click(banner, "Accept all"), banner)["label"] == "Reject all"
    # With the cookies said only somewhere on the page, the page is no one prompt: "Accept" and
    # "Decline" (a meeting's) are left to the model, never declined by the core.
    def said_on_the_page(*buttons):
        look = page(*buttons)
        look["ax_tree_json"]["nodes"].append(
            node(32, "AXStaticText", (10, 60, 600, 20), 1, value="We use cookies."))
        return look

    meeting = said_on_the_page("Accept", "Decline")
    assert least_sharing(click(meeting, "Accept"), meeting)["label"] == "Accept"
    invite_flat = said_on_the_page("Accept invitation", "Decline invitation")
    assert least_sharing(click(invite_flat, "Accept invitation"), invite_flat)["label"] == "Accept invitation"
    # Labels that say so themselves are the prompt's own, anywhere.
    labeled = said_on_the_page("Accept all cookies", "Reject all")
    assert least_sharing(click(labeled, "Accept all cookies"), labeled)["label"] == "Reject all"


def clipped_row(accessory=False):
    """The VS Code row inside a scroll area that shows rows from y 200 down: the row at y 74 is out
    of view. With `accessory`, a group that takes AXPress sits on the row under the point."""
    from test_full45_fixes import vscode_row

    look = vscode_row()
    tree = look["ax_tree_json"]["nodes"]
    if accessory:
        tree.append(node(400, "AXGroup", (260, 76, 30, 18), 289, actions=["AXPress"]))
        return look
    tree.insert(2, node(287, "AXScrollArea", (172, 200, 558, 300), 1))
    next(n for n in tree if n["idx"] == 288)["parent"] = 287
    return look


def test_a_row_out_of_view_or_under_an_accessory_is_not_clicked():
    """Codex (medium): a matching row wholly out of its list's view, with another row at the point,
    and a matching row with a pressable accessory group under the point, both passed the row rule."""
    from test_full45_fixes import LABEL, POINT, vscode_row

    from handiwork_core.compiler.skill_executor import reads_label

    assert reads_label(vscode_row(), *POINT, LABEL)
    assert not reads_label(clipped_row(), *POINT, LABEL)
    assert not reads_label(clipped_row(accessory=True), *POINT, LABEL)
    # The exact-text path too: one text reading the label, out of view.
    look = clipped_row()
    next(n for n in look["ax_tree_json"]["nodes"] if n["idx"] == 299)["value"] = LABEL
    assert not reads_label(look, 260, 85, LABEL)


def test_learning_never_takes_a_replacement_for_the_field_that_was_typed_into():
    """Codex (medium): before the typing the focus was an AXTextField "Query" with identifier
    articleFind; after it, an AXSearchField "Query" with no identifier held the text. A unique title
    stopped the narrowing before subrole and identifier, so the replacement was recorded."""
    from handiwork_core.compiler.skill_compiler import (
        search_field_context,
        selector_for,
        whole_field_selector,
    )

    def look(field):
        tree = [node(0, "AXWindow", (0, 30, 900, 600), title="doc", identifier="_NS:1"), field]
        return {"bundle_id": "com.example.reader", "window_title": "doc",
                "window_frame": {"x": 0, "y": 30, "w": 900, "h": 600}, "ax_tree_json": {"nodes": tree}}

    before = look(node(1, "AXTextField", (500, 40, 200, 22), 0, title="Query", identifier="articleFind",
                       focused=True))
    after = look(node(1, "AXTextField", (500, 40, 200, 22), 0, title="Query", subrole="AXSearchField",
                      value="bluefin", focused=True))
    entry = Trace({"action": "type", "text": "bluefin"}, before, Target(), after=after)
    assert whole_field_selector(entry) is None
    replacement = selector_for(after["ax_tree_json"]["nodes"][1], after)
    before_search = look(node(1, "AXTextField", (500, 40, 200, 22), 0, title="Query", focused=True))
    assert search_field_context(replacement, before_search, after) is None
    # The same field before and after is still recorded.
    same = look(node(1, "AXTextField", (500, 40, 200, 22), 0, title="Query", identifier="articleFind",
                     value="bluefin", focused=True))
    assert whole_field_selector(Trace({"action": "type", "text": "bluefin"}, before, Target(), after=same))


def deep_search(title, state, x=0):
    """A document window whose search field sits under six plain wrappers, so the window is beyond
    the five ancestors a selector keeps: only the wait's scope tells two documents apart."""
    tree = [node(0, "AXWindow", (0, 30, 1000, 680), title=title, identifier="_NS:6")]
    for i in range(1, 7):
        tree.append(node(i, "AXGroup", (700, 40, 300, 50), i - 1))
    if state:
        tree.append(node(7, "AXTextField", (764, 47, 240, 36), 6, subrole="AXSearchField",
                         focused=state == "focused"))
    return {"bundle_id": "com.example.docs", "window_title": title,
            "window_frame": {"x": x, "y": 30, "w": 1000, "h": 680}, "ax_tree_json": {"nodes": tree}}


@pytest.mark.asyncio
async def test_the_search_wait_holds_the_window_the_focus_was_missed_in(monkeypatch):
    """Codex (medium): the focus was missed in document A, the app raised document B before the
    first refresh returned, and the wait took B as its own; B's search field matches A's learned
    selector when the window lies beyond the selector's five ancestors."""
    from test_full45_fixes import notes_replay

    from handiwork_core.compiler.skill_compiler import ancestor_ids, selector_for
    from handiwork_core.contracts import CoreError

    learned = deep_search("Report A", "focused")
    field = selector_for(learned["ax_tree_json"]["nodes"][-1], learned)
    assert "Report A" not in (field.get("ancestor_titles") or [])
    assert ancestor_ids(learned["ax_tree_json"]["nodes"][-1], learned) == ["_NS:6"]

    def look(reads):
        return deep_search("Report A", "shown") if reads == 0 else deep_search("Report B", "focused")

    replay, move, sent, _ = notes_replay(monkeypatch, look, field=field)
    with pytest.raises(CoreError, match="FOCUS_CHANGED"):
        await replay.execute_move(move, "compiled", None)
    assert not sent
    # In A itself, the same wait types once the field there takes the focus.
    replay, move, sent, _ = notes_replay(
        monkeypatch, lambda reads: deep_search("Report A", "shown" if reads < 2 else "focused"), field=field)
    assert await replay.execute_move(move, "compiled", None)
    assert [step["action"] for step, _ in sent] == ["type"]


def test_no_start_image_once_a_step_has_run(observation):
    """Codex (medium): with no window image before the first action, the first image after it would
    have passed for the start, and a second turn would look like one."""
    run = Run(dict(arm=HYBRID, max_steps=10, **GOAL), SimpleNamespace(), None, None)
    run.observe({k: v for k, v in observation.items() if k != "window_b64"})
    # Round 25: the step's own refresh comes before its row is recorded; the start closes as the
    # step goes out.
    run.dispatched = True
    run.observe(observation)
    assert run.start_image is None and not run.result["steps"]


def test_the_save_rule_needs_the_apps_own_mark(observation):
    """Codex (medium): in an editor that marks unsaved tabs and never titles a window Edited, a
    hidden tab strip left only a clean title, which the earlier wording called a save."""
    system = render_request(dict(arm=HYBRID, task_id="t", prompt="Edit and save"), observation, [], [],
                            "verify_goal", 3).system
    assert "In an app that puts Edited in the window title while changes are unsaved" in system
    assert "that tab must be visible" in system and "with the tab not visible the save is not shown" in system
    assert "does not say Edited has been saved" not in system


def test_a_taller_replacement_at_the_same_centre_is_not_the_typed_field():
    """Codex (medium): a field at (100, 82, 200, 22) matched a replacement at (50, 82, 300, 95) by
    their shared centre."""
    from handiwork_core.runner import element_key, the_element

    before = renaming("untitled folder", 414, 82)
    field = before["ax_tree_json"]["nodes"][2]
    key = element_key(before, field)
    taller = renaming("handiwork_reports", 405, 100)
    taller["ax_tree_json"]["nodes"][2]["frame"]["h"] = 40
    assert the_element(taller, field, key) is None
    assert the_element(renaming("handiwork_reports", 405, 100), field, key) is not None


def test_a_cut_selection_says_so():
    """Codex (medium): a selection cut at 60 characters read like the whole of it."""
    area = node(2, "AXTextArea", (79, 87, 656, 384), 1, title="doc", value="x", focused=True)
    assert describe(1, area | {"selected_text": "y" * 61}).endswith(
        f'selected="{"y" * 60}..." (selection cut: 61 characters) (focused)')
    assert "(selection cut: 200+ characters)" in describe(1, area | {"selected_text": "y" * 200})
    assert describe(1, area | {"selected_text": "y" * 60}).endswith(f'selected="{"y" * 60}" (focused)')


def test_a_combo_box_is_numbered_and_shows_its_selection():
    """Codex (medium): a focused combo box had no number, so its selection never reached the model."""
    look = {"bundle_id": "com.apple.TextEdit", "window_title": "doc",
            "window_frame": {"x": 0, "y": 30, "w": 900, "h": 600},
            "ax_tree_json": {"nodes": [
                node(0, "AXWindow", (0, 30, 900, 600), title="doc"),
                node(1, "AXComboBox", (100, 60, 150, 22), 0, title="Font", value="Paris", focused=True,
                     selected_text="Paris"),
            ]}}
    lines = [describe(i, n, look) for i, n in table(look).items()]
    assert lines == ['[1] combo box "Font" value="Paris" selected="Paris" (focused)']


def test_inside_a_cookie_banner_only_a_plain_refusal_is_taken():
    """A banner that says cookies, holding "Accept all cookies" and only "Decline invitation": the
    core leaves the model's answer; it never declines an invitation for the user."""
    from handiwork_core.grounding.hybrid_grounder import least_sharing

    look = cookie_banner()
    look["ax_tree_json"]["nodes"] = [n for n in look["ax_tree_json"]["nodes"] if n["idx"] not in (4, 7)]
    next(n for n in look["ax_tree_json"]["nodes"] if n["idx"] == 5)["parent"] = 2
    next(n for n in look["ax_tree_json"]["nodes"] if n["idx"] == 6)["parent"] = 2
    assert least_sharing(click(look, "Accept all cookies"), look)["label"] == "Accept all cookies"


def test_buttons_straight_in_a_page_that_mentions_cookies_are_left_to_the_model():
    """The page is no one prompt: "Accept" and "Decline" placed straight in it, on a page that says
    cookies somewhere, are a meeting's, and the core declines nothing."""
    from handiwork_core.grounding.hybrid_grounder import least_sharing

    look = page(footer=False)
    nodes_ = look["ax_tree_json"]["nodes"]
    nodes_ += [node(10, "AXButton", (10, 150, 200, 40), 1, title="Accept"),
               node(11, "AXButton", (220, 150, 200, 40), 1, title="Decline"),
               node(32, "AXStaticText", (10, 60, 600, 20), 1, value="We use cookies.")]
    assert least_sharing(click(look, "Accept"), look)["label"] == "Accept"


def test_with_no_parent_links_a_refusal_must_be_plain_too():
    from handiwork_core.grounding.hybrid_grounder import least_sharing

    def button(idx, title, x):
        return {"idx": idx, "role": "AXButton", "title": title, "frame": {"x": x, "y": 0, "w": 90, "h": 20}}

    tree = [button(0, "Accept all cookies", 0), button(1, "Decline invitation", 100)]
    look = {"bundle_id": "x", "window_title": "w", "window_frame": {"x": 0, "y": 0, "w": 400, "h": 300},
            "ax_tree_json": {"nodes": tree}}
    assert least_sharing(click(look, "Accept all cookies"), look)["label"] == "Accept all cookies"
    tree.append(button(2, "Reject all", 200))
    assert least_sharing(click(look, "Accept all cookies"), look)["label"] == "Reject all"


# --- Codex's round 25 ---------------------------------------------------------------------------


def named(added):
    tree = [node(0, "AXWindow", (0, 30, 900, 600), title="form"),
            node(1, "AXTextField", (120, 150, 200, 22), 0, title="Name", value="draft", focused=True,
                 focus_added=added)]
    return {"bundle_id": "com.example.form", "window_title": "form",
            "window_frame": {"x": 0, "y": 30, "w": 900, "h": 600}, "ax_tree_json": {"nodes": tree}}


def test_an_added_editor_never_stands_for_a_walked_field():
    """Codex (high, round 25): the walked Name field was gone, and an added focused Name editor
    took its place in the replay's fallback search, which would select all in it and type."""
    from handiwork_core.compiler.skill_compiler import selector_for
    from handiwork_core.compiler.skill_executor import SkillExecutor, named_field

    walked = named(None)
    selector = selector_for(walked["ax_tree_json"]["nodes"][1], walked)
    run = SimpleNamespace(obs=named(True), options={"selector_signals": ["ax"]})
    replay = SkillExecutor(run, {"steps": []}, {}, "form")
    from handiwork_core.contracts import CoreError

    with pytest.raises(CoreError, match="FOCUS_CHANGED"):
        replay.focused_field(selector)
    run.obs = walked
    assert replay.focused_field(selector)["title"] == "Name"
    # A named field (a stable identifier) the same way.
    with_id = named(True)
    with_id["ax_tree_json"]["nodes"][1]["identifier"] = "nameField"
    learned = dict(selector, identifier="nameField")
    assert named_field(learned, [], with_id) is None
    assert named_field(dict(learned, focus_added=True), [], with_id)["identifier"] == "nameField"


def dialog_tree(*, outside="Decline", inside=("Reject all",), sheet=False, row=False):
    """A cookie dialog (a web dialog, or a native sheet) holding its notice and "Accept all
    cookies", in a wrapper that also holds a meeting's button outside the dialog."""
    holder = ("AXSheet", None) if sheet else ("AXGroup", "AXApplicationDialog")
    tree = [
        node(0, "AXWindow", (0, 30, 900, 600), title="page"),
        node(1, "AXWebArea", (0, 30, 900, 600), 0, title="page"),
        node(19, "AXGroup", (0, 30, 900, 600), 1),
        node(2, holder[0], (100, 200, 600, 300), 19, subrole=holder[1]),
        node(3, "AXStaticText", (110, 210, 500, 20), 2, value="We use cookies."),
    ]
    parent = 2
    if row:
        tree.append(node(4, "AXGroup", (110, 400, 500, 40), 2))
        parent = 4
    tree.append(node(5, "AXButton", (110, 400, 150, 40), parent, title="Accept all cookies"))
    for i, title in enumerate(inside):
        tree.append(node(6 + i, "AXButton", (270 + 160 * i, 400, 150, 40), parent, title=title))
    if outside:
        tree.append(node(20, "AXButton", (100, 550, 150, 40), 19, title=outside))
    return {"bundle_id": "com.google.Chrome", "window_title": "page",
            "window_frame": {"x": 0, "y": 30, "w": 900, "h": 600}, "ax_tree_json": {"nodes": tree}}


@pytest.mark.parametrize("sheet", [False, True])
def test_a_refusal_outside_the_dialog_is_never_its_own(sheet):
    """Codex (high, round 25): "Accept all cookies" in a web dialog (or a native sheet), a
    meeting's Decline outside it: the core clicked the meeting's button."""
    from handiwork_core.grounding.hybrid_grounder import least_sharing

    alone = dialog_tree(inside=(), sheet=sheet)
    assert least_sharing(click(alone, "Accept all cookies"), alone)["label"] == "Accept all cookies"
    own = dialog_tree(sheet=sheet)
    assert least_sharing(click(own, "Accept all cookies"), own)["label"] == "Reject all"
    # Its buttons in a row of their own under the notice (round 25, medium).
    rowed = dialog_tree(sheet=sheet, row=True)
    assert least_sharing(click(rowed, "Accept all cookies"), rowed)["label"] == "Reject all"


def test_a_choice_that_names_another_decision_is_never_redirected():
    """Codex (high, round 25): on a flat page, "Accept invitation" was redirected to a separate
    banner's "Reject all cookies"; and "Decline invitation to Privacy Workshop" passed as plain
    because of "Privacy", while "Reject all and save my preferences" did not."""
    from handiwork_core.grounding.hybrid_grounder import least_sharing, plain_refusal

    look = page("Accept invitation", footer=False)
    look["ax_tree_json"]["nodes"] += [
        node(40, "AXGroup", (0, 500, 900, 100), 1),
        node(41, "AXStaticText", (10, 510, 400, 20), 40, value="We use cookies."),
        node(42, "AXButton", (10, 550, 200, 40), 40, title="Reject all cookies"),
    ]
    assert least_sharing(click(look, "Accept invitation"), look)["label"] == "Accept invitation"
    assert not plain_refusal({"title": "Decline invitation to Privacy Workshop"})
    assert plain_refusal({"title": "Reject all and save my preferences"})
    workshop = cookie_banner()
    next(n for n in workshop["ax_tree_json"]["nodes"] if n["idx"] == 6)["title"] = (
        "Decline invitation to Privacy Workshop")
    # Round 30: the banner's own words ask; its own refusal, never the invitation's.
    assert least_sharing(click(workshop, "Accept all cookies"), workshop)["label"] == "Reject all cookies"
    saving = cookie_banner(decline_in_row=False)
    keep = "Reject all and save my preferences"
    next(n for n in saving["ax_tree_json"]["nodes"] if n["idx"] == 7)["title"] = keep
    assert least_sharing(click(saving, "Accept all cookies"), saving)["label"] == keep


def test_a_page_wrapper_with_a_privacy_link_never_makes_an_invitation_consent():
    """Codex (medium, round 25): with the privacy link under the page's top content group, the walk
    reached it before the page and refused the invitation's repair. An accept that names another
    decision is never a consent grant."""
    from handiwork_core.grounding.hybrid_grounder import consent_prompt

    look = page("Accept invitation", "Decline invitation", footer=False)
    # As Chrome lists a link: its words in a text inside it.
    look["ax_tree_json"]["nodes"] += [
        node(30, "AXLink", (10, 580, 120, 20), 2, title="Privacy policy"),
        node(31, "AXStaticText", (10, 580, 120, 20), 30, value="Privacy policy"),
    ]
    accept = next(n for n in look["ax_tree_json"]["nodes"] if n.get("title") == "Accept invitation")
    assert not consent_prompt(accept, look)


def test_a_pressable_image_on_the_row_is_in_the_way_and_a_hidden_group_is_not():
    """Codex (medium, round 25): an image that takes AXPress at the point let the repair through;
    a pressable group scrolled out of view above the row stopped a good one."""
    from test_full45_fixes import LABEL, POINT, vscode_row

    from handiwork_core.compiler.skill_executor import reads_label

    image = vscode_row()
    image["ax_tree_json"]["nodes"].append(node(410, "AXImage", (262, 78, 16, 16), 289, actions=["AXPress"]))
    assert not reads_label(image, *POINT, LABEL)
    hidden = vscode_row()
    hidden["ax_tree_json"]["nodes"] += [
        node(420, "AXScrollArea", (172, 230, 558, 200), 1),
        node(421, "AXGroup", (172, 60, 558, 60), 420, actions=["AXPress"]),
    ]
    assert reads_label(hidden, *POINT, LABEL)


def test_learning_without_a_focus_read_still_needs_the_same_field():
    """Codex (medium, round 25): with no focus before the typing, a different "Query" search field
    holding the text afterwards was learned, focused or not."""
    from handiwork_core.compiler.skill_compiler import whole_field_selector

    def look(field):
        tree = [node(0, "AXWindow", (0, 30, 900, 600), title="doc"), field]
        return {"bundle_id": "com.example.reader", "window_title": "doc",
                "window_frame": {"x": 0, "y": 30, "w": 900, "h": 600}, "ax_tree_json": {"nodes": tree}}

    before = look(node(1, "AXTextField", (500, 40, 200, 22), 0, title="Query", identifier="articleFind",
                       value="old"))
    for focused in (True, False):
        after = look(node(1, "AXTextField", (500, 40, 200, 22), 0, title="Query", subrole="AXSearchField",
                          value="bluefin", focused=focused))
        typed = Trace({"action": "type", "text": "bluefin"}, before, Target(), after=after)
        assert whole_field_selector(typed) is None
    # The same field, unfocused before and focused after (or neither), is still learned.
    for focused in (True, False):
        same = look(node(1, "AXTextField", (500, 40, 200, 22), 0, title="Query", identifier="articleFind",
                         value="bluefin", focused=focused))
        typed = Trace({"action": "type", "text": "bluefin"}, before, Target(), after=same)
        assert whole_field_selector(typed)


def test_a_taller_field_at_the_same_origin_is_not_the_typed_one():
    """Codex (medium, round 25): height was checked only for a moved centre or right edge."""
    from handiwork_core.runner import element_key, the_element

    before = renaming("untitled folder", 414, 82)
    field = before["ax_tree_json"]["nodes"][2]
    key = element_key(before, field)
    taller = renaming("x", 414, 82)
    taller["ax_tree_json"]["nodes"][2]["frame"]["h"] = 90
    assert the_element(taller, field, key) is None
    assert the_element(renaming("x", 414, 200), field, key) is not None  # wider at its left edge


@pytest.mark.asyncio
async def test_the_search_wait_tells_two_same_titled_windows_apart(monkeypatch):
    """Codex (medium, round 25): two documents named Untitled at different places."""
    from test_full45_fixes import notes_replay

    from handiwork_core.compiler.skill_compiler import selector_for
    from handiwork_core.contracts import CoreError

    learned = deep_search("Untitled", "focused")
    field = selector_for(learned["ax_tree_json"]["nodes"][-1], learned)

    def look(reads):
        return deep_search("Untitled", "shown") if reads == 0 else deep_search("Untitled", "focused", x=300)

    replay, move, sent, _ = notes_replay(monkeypatch, look, field=field)
    with pytest.raises(CoreError, match="FOCUS_CHANGED"):
        await replay.execute_move(move, "compiled", None)
    assert not sent


def section(*buttons, controls=0, heading="We use cookies on this site"):
    """A page section with a heading that reads as privacy, `controls` other buttons, and `buttons`
    in a row of their own."""
    tree = [
        node(0, "AXWindow", (0, 30, 900, 600), title="page"),
        node(1, "AXWebArea", (0, 30, 900, 600), 0, title="page"),
        node(2, "AXGroup", (0, 30, 900, 600), 1),
        node(3, "AXStaticText", (10, 40, 300, 20), 2, value=heading),
        node(4, "AXGroup", (10, 500, 800, 40), 2),
    ]
    for i, title in enumerate(buttons):
        tree.append(node(10 + i, "AXButton", (10 + 210 * i, 500, 200, 40), 4, title=title))
    for i in range(controls):
        place = (10 + 60 * (i % 12), 100 + 30 * (i // 12), 50, 20)
        tree.append(node(50 + i, "AXButton", place, 2, title=f"Item {i}"))
    return {"bundle_id": "com.google.Chrome", "window_title": "page",
            "window_frame": {"x": 0, "y": 30, "w": 900, "h": 600}, "ax_tree_json": {"nodes": tree}}


def test_a_section_bigger_than_a_prompt_is_none():
    """A container with more than PROMPT_CONTROLS numbered controls is a page section: its privacy
    heading makes neither a refusal the prompt's own nor an accept a consent grant."""
    from handiwork_core.grounding.hybrid_grounder import consent_prompt, least_sharing

    small = section("Accept all", "Reject all")
    assert least_sharing(click(small, "Accept all"), small)["label"] == "Reject all"
    big = section("Accept all", "Reject all", controls=13)
    assert least_sharing(click(big, "Accept all"), big)["label"] == "Accept all"
    accept = next(n for n in big["ax_tree_json"]["nodes"] if n.get("title") == "Accept all")
    assert not consent_prompt(accept, big)
    plain = next(n for n in small["ax_tree_json"]["nodes"] if n.get("title") == "Accept all")
    assert consent_prompt(plain, small)


def test_a_refusal_beyond_the_prompt_is_not_its_own():
    """The prompt is a banner inside a section: a "Reject all" in the section, outside the banner,
    belongs to something else (say, a document's suggestions)."""
    from handiwork_core.grounding.hybrid_grounder import least_sharing

    look = section("Reject all", heading="Suggestions")
    look["ax_tree_json"]["nodes"] += [
        node(30, "AXGroup", (10, 300, 800, 120), 2),
        node(31, "AXStaticText", (20, 310, 400, 20), 30, value="We use cookies."),
        node(32, "AXButton", (20, 360, 200, 40), 30, title="Accept all"),
    ]
    assert least_sharing(click(look, "Accept all"), look)["label"] == "Accept all"


def test_two_refusals_beside_a_cookie_accept_take_the_first():
    from handiwork_core.grounding.hybrid_grounder import least_sharing

    look = page(footer=False)
    look["ax_tree_json"]["nodes"] += [
        node(10, "AXButton", (10, 150, 200, 40), 1, title="Accept all cookies"),
        node(11, "AXButton", (220, 150, 200, 40), 1, title="Reject all cookies"),
    ]
    assert least_sharing(click(look, "Accept all cookies"), look)["label"] == "Reject all cookies"
    second = node(12, "AXButton", (430, 150, 200, 40), 1, title="Reject tracking cookies")
    look["ax_tree_json"]["nodes"].append(second)
    # Round 29: both refuse beside the accept that names cookies; the first is taken.
    assert least_sharing(click(look, "Accept all cookies"), look)["label"] == "Reject all cookies"


@pytest.mark.asyncio
async def test_the_start_closes_when_the_first_step_goes_out():
    """Codex (medium, round 25): the step's own refresh came before its row was recorded, so a
    first look after the action would have passed for the start."""
    from test_typing_field import TYPE, Screen, looked
    from test_typing_field import page as settings

    from handiwork_core.grounding.hybrid_grounder import move_for

    screen = Screen(settings())
    run = await looked(screen, HYBRID)
    assert run.start_image is None and not run.dispatched
    screen.obs = dict(settings(), window_b64=START[1], image_media_type="image/png")
    await run.execute(move_for(TYPE, Target(), run.obs, 1), "vlm", "model")
    assert run.dispatched and run.start_image is None


# --- Codex's round 26 ---------------------------------------------------------------------------


def test_a_link_in_the_page_wrapper_never_makes_a_meeting_card_a_prompt():
    """Codex (high, round 26): a privacy-policy link's own text, under the page wrapper that also
    held an invitation card, made Handiwork decline the meeting."""
    from handiwork_core.grounding.hybrid_grounder import consent_prompt, least_sharing

    look = page("Accept", "Decline", footer=False)
    look["ax_tree_json"]["nodes"] += [
        node(30, "AXLink", (10, 580, 120, 20), 2, title="Privacy policy"),
        node(31, "AXStaticText", (10, 580, 120, 20), 30, value="Privacy policy"),
    ]
    assert least_sharing(click(look, "Accept"), look)["label"] == "Accept"
    accept = next(n for n in look["ax_tree_json"]["nodes"] if n.get("title") == "Accept")
    assert not consent_prompt(accept, look)


def test_a_refusal_of_another_dialog_or_page_is_never_taken():
    """Codex (high, round 26): a cookie banner beside an invitation dialog under one wrapper, and an
    Accept in a page embedded in a dialog with the cookie refusal outside it."""
    from handiwork_core.grounding.hybrid_grounder import least_sharing

    look = page(footer=False)
    look["ax_tree_json"]["nodes"] += [
        node(40, "AXGroup", (0, 400, 900, 100), 2),
        node(41, "AXButton", (10, 450, 200, 40), 40, title="Accept all cookies"),
        node(42, "AXGroup", (300, 100, 300, 200), 2, subrole="AXApplicationDialog", title="Invitation"),
        node(43, "AXButton", (310, 250, 120, 40), 42, title="Decline"),
    ]
    assert least_sharing(click(look, "Accept all cookies"), look)["label"] == "Accept all cookies"
    nested = dialog_tree(inside=(), outside="Reject all cookies")
    nested["ax_tree_json"]["nodes"] += [
        node(50, "AXWebArea", (120, 260, 400, 100), 2, title="embedded"),
        node(51, "AXButton", (130, 300, 120, 40), 50, title="Accept"),
    ]
    assert least_sharing(click(nested, "Accept"), nested)["label"] == "Accept"


def test_a_permission_dialogs_own_grants_are_plain():
    """Codex (high, round 26): "Allow Once" in a location prompt passed both checks."""
    from handiwork_core.grounding.hybrid_grounder import consent_prompt, least_sharing

    tree = [
        node(0, "AXWindow", (300, 200, 400, 300), subrole="AXDialog", title=""),
        node(1, "AXStaticText", (320, 220, 360, 40), 0, value="Allow “Maps” to use your location?"),
        node(2, "AXButton", (320, 400, 110, 30), 0, title="Allow Once"),
        node(3, "AXButton", (440, 400, 110, 30), 0, title="Allow While Using App"),
        node(4, "AXButton", (560, 400, 110, 30), 0, title="Don’t Allow"),
    ]
    look = {"bundle_id": "com.apple.Maps", "window_title": "", "ax_tree_json": {"nodes": tree},
            "window_frame": {"x": 300, "y": 200, "w": 400, "h": 300}}
    for grant in ("Allow Once", "Allow While Using App"):
        assert least_sharing(click(look, grant), look)["label"] == "Don’t Allow"
        assert consent_prompt(next(n for n in tree if n.get("title") == grant), look)


def test_a_named_cookie_dialog_is_one_prompt_whatever_its_layout():
    """Codex (high, round 26): the notice and Accept in the dialog's body with Reject all in its
    footer; and a "Cookie preferences" dialog with eleven vendor checkboxes."""
    from handiwork_core.grounding.hybrid_grounder import least_sharing

    tree = [
        node(0, "AXWindow", (0, 30, 900, 600), title="page"),
        node(1, "AXWebArea", (0, 30, 900, 600), 0, title="page"),
        node(2, "AXGroup", (100, 100, 600, 450), 1, subrole="AXApplicationDialog",
             title="Cookie preferences"),
        node(3, "AXGroup", (100, 100, 600, 350), 2),
        node(4, "AXStaticText", (110, 110, 500, 20), 3, value="Choose which vendors may store data."),
        node(5, "AXButton", (110, 400, 150, 30), 3, title="Accept all"),
        node(6, "AXGroup", (100, 460, 600, 80), 2),
        node(7, "AXButton", (110, 480, 150, 30), 6, title="Reject all"),
    ]
    for i in range(11):
        tree.append(node(20 + i, "AXCheckBox", (110, 140 + 22 * i, 200, 20), 3, title=f"Vendor {i}"))
    look = {"bundle_id": "com.google.Chrome", "window_title": "page", "ax_tree_json": {"nodes": tree},
            "window_frame": {"x": 0, "y": 30, "w": 900, "h": 600}}
    assert least_sharing(click(look, "Accept all"), look)["label"] == "Reject all"
    # The same dialog without words of its own about privacy, and labels that do not say so either:
    # nothing to go by, the model's answer stands.
    tree[2]["title"] = "Vendors"
    tree[4]["value"] = "Choose vendors."
    assert least_sharing(click(look, "Accept all"), look)["label"] == "Accept all"


def test_learning_without_a_focus_read_needs_a_change_in_the_same_place():
    """Codex (high, round 26): typing "Jane" changed Filter, then Subject, which already held
    Jane, had the focus; and Shipping's Name was replaced by Billing's Name under another parent."""
    from handiwork_core.compiler.skill_compiler import whole_field_selector

    def look(*fields):
        tree = [node(0, "AXWindow", (0, 30, 900, 600), title="mail"),
                node(1, "AXGroup", (0, 40, 900, 100), 0, identifier="shipping"),
                node(2, "AXGroup", (0, 200, 900, 100), 0, identifier="billing"), *fields]
        return {"bundle_id": "com.example.mail", "window_title": "mail",
                "window_frame": {"x": 0, "y": 30, "w": 900, "h": 600}, "ax_tree_json": {"nodes": tree}}

    subject = node(5, "AXTextField", (100, 60, 300, 22), 1, title="Subject", value="Jane")
    before = look(node(4, "AXTextField", (100, 220, 300, 22), 2, title="Filter", value=""), subject)
    after = look(node(4, "AXTextField", (100, 220, 300, 22), 2, title="Filter", value="Jane"),
                 dict(subject, focused=True))
    def typed(before, after):
        return whole_field_selector(Trace({"action": "type", "text": "Jane"}, before, Target(), after=after))

    assert typed(before, after) is None
    shipping = look(node(6, "AXTextField", (100, 60, 300, 22), 1, title="Name", value=""))
    billing = look(node(6, "AXTextField", (100, 60, 300, 22), 2, title="Name", value="Jane", focused=True))
    assert typed(shipping, billing) is None
    unfocused = look(node(6, "AXTextField", (100, 60, 300, 22), 2, title="Name", value="Jane"))
    assert typed(shipping, unfocused) is None
    # The same field in the same place, its value changed, is still learned.
    same = look(node(6, "AXTextField", (100, 60, 300, 22), 1, title="Name", value="Jane", focused=True))
    assert typed(shipping, same)


def test_a_shared_identifier_is_never_one_field():
    """Codex (medium, round 26): a walked and an added Name shared an identifier; counting after the
    focus_added filter hid the second."""
    from handiwork_core.compiler.skill_executor import named_field

    look = named(True)
    look["ax_tree_json"]["nodes"][1]["identifier"] = "nameField"
    look["ax_tree_json"]["nodes"].append(node(2, "AXTextField", (500, 150, 200, 22), 0, title="Name",
                                              identifier="nameField"))
    learned = {"role": "AXTextField", "title": "Name", "identifier": "nameField", "focus_added": True}
    assert named_field(learned, [], look) is None


def test_the_readback_never_takes_an_added_editor_for_the_walked_field():
    """Codex (medium, round 26)."""
    from handiwork_core.runner import element_key, the_element

    walked = named(None)
    field = walked["ax_tree_json"]["nodes"][1]
    key = element_key(walked, field)
    assert the_element(named(True), field, key) is None
    assert the_element(walked, field, key) is field


def test_a_blocked_label_is_a_definite_no_and_a_hidden_button_is_not_in_the_way():
    """Codex (medium, round 26): the row rule refused a pressable image over the row, and the
    repair's content fallback let it through; a button scrolled out of view stopped a good row."""
    from test_full45_fixes import LABEL, PAGE_STEP, POINT, vscode_row

    from handiwork_core.compiler.skill_executor import content_repair, reads_label

    image = vscode_row()
    image["ax_tree_json"]["nodes"].append(node(410, "AXImage", (262, 78, 16, 16), 289, actions=["AXPress"]))
    assert not content_repair(PAGE_STEP, Target(*POINT, None, "vlm"), image, LABEL, LABEL, "click")
    hidden = vscode_row()
    hidden["ax_tree_json"]["nodes"] += [
        node(420, "AXScrollArea", (172, 230, 558, 200), 1),
        node(421, "AXButton", (172, 60, 558, 60), 420, title="Elsewhere"),
    ]
    assert reads_label(hidden, *POINT, LABEL)
    assert content_repair(PAGE_STEP, Target(*POINT, None, "vlm"), hidden, LABEL, LABEL, "click")


@pytest.mark.asyncio
async def test_a_named_fields_wait_holds_its_window(monkeypatch):
    """Codex (medium, round 26): two documents, each with a field of the learned identifier; the
    other one raised during the wait. The wait holds the app and window frame (not the title, which
    a page still loading changes)."""
    from test_full45_fixes import NAMED, PLACE, notes, notes_replay

    from handiwork_core.contracts import CoreError

    def moved(reads):
        look = notes(None) if reads < 2 else notes("focused", identifier="search", lists_focused=False)
        if reads >= 1:
            look["window_frame"] = dict(look["window_frame"], x=200)
        return look

    replay, move, sent, _ = notes_replay(monkeypatch, moved, named={"s2": PLACE}, field=NAMED,
                                         recorded=False)
    with pytest.raises(CoreError, match="FOCUS_CHANGED"):
        await replay.execute_move(move, "compiled", None)
    assert not sent

    def retitled(bundle):
        def look(reads):
            shown = notes(None, title="Loading…") if reads < 2 else notes(
                "focused", identifier="search", lists_focused=False)
            return dict(shown, bundle_id=bundle)
        return look

    # A browser's page retitles its window while it loads: the same window, the wait goes on.
    replay, move, sent, _ = notes_replay(monkeypatch, retitled("com.google.Chrome"), named={"s2": PLACE},
                                         field=NAMED, recorded=False)
    assert await replay.execute_move(move, "compiled", None)
    assert [step["action"] for step, _ in sent] == ["type"]
    # A native document with the same frame and another title is another window (Codex, round 27).
    replay, move, sent, _ = notes_replay(monkeypatch, retitled("com.apple.Notes"), named={"s2": PLACE},
                                         field=NAMED, recorded=False)
    with pytest.raises(CoreError, match="FOCUS_CHANGED"):
        await replay.execute_move(move, "compiled", None)
    assert not sent


def test_a_cookie_accepts_label_vouches_only_for_its_own_row():
    """The labels count for a refusal in the accept's own row; elsewhere in a small container with no
    words of its own, a meeting's "Decline" beside a cookie accept is not the banner's."""
    from handiwork_core.grounding.hybrid_grounder import least_sharing

    look = page(footer=False)
    look["ax_tree_json"]["nodes"] += [
        node(40, "AXGroup", (0, 400, 900, 100), 2),
        node(41, "AXGroup", (0, 400, 400, 50), 40),
        node(42, "AXButton", (10, 410, 200, 40), 41, title="Accept all cookies"),
        node(43, "AXGroup", (450, 400, 400, 50), 40),
        node(44, "AXButton", (460, 410, 120, 40), 43, title="Decline"),
    ]
    assert least_sharing(click(look, "Accept all cookies"), look)["label"] == "Accept all cookies"
    look["ax_tree_json"]["nodes"].append(node(45, "AXButton", (220, 410, 120, 40), 41, title="Reject all"))
    assert least_sharing(click(look, "Accept all cookies"), look)["label"] == "Reject all"


def test_learning_without_a_focus_read_needs_the_same_window():
    from handiwork_core.compiler.skill_compiler import whole_field_selector

    def look(title, value, focused=False):
        tree = [node(0, "AXWindow", (0, 30, 900, 600), title=title),
                node(1, "AXTextField", (100, 60, 300, 22), 0, title="Name", value=value, focused=focused)]
        return {"bundle_id": "com.example.form", "window_title": title,
                "window_frame": {"x": 0, "y": 30, "w": 900, "h": 600}, "ax_tree_json": {"nodes": tree}}

    def typed(before, after):
        return whole_field_selector(Trace({"action": "type", "text": "Jane"}, before, Target(), after=after))

    assert typed(look("Order 1", ""), look("Order 1", "Jane", focused=True))
    assert typed(look("Order 1", ""), look("Order 2", "Jane", focused=True)) is None
    assert typed(look("Order 1", ""), look("Order 2", "Jane")) is None
    # Codex (medium, round 29): two same-titled windows are told apart by their number; a capture's
    # border around the same window is no other window.
    third, fourth = dict(look("Order 1", ""), window_number=3), dict(look("Order 1", "Jane"), window_number=4)
    assert typed(third, fourth) is None
    bordered = look("Order 1", "Jane")
    bordered["ax_tree_json"]["window_frame"] = dict(bordered["window_frame"])
    bordered["window_frame"] = {"x": -1, "y": 29, "w": 902, "h": 602}
    assert typed(look("Order 1", ""), bordered)


def test_a_label_blocked_by_an_image_is_refused_where_nothing_else_would_be():
    """The definite no: with only the image in the way, the content fallback would have taken it."""
    from handiwork_core.compiler.skill_executor import content_repair, reads_label

    tree = [
        node(0, "AXWindow", (0, 30, 900, 600), title="board"),
        node(1, "AXWebArea", (0, 30, 900, 600), 0, title="board"),
        node(2, "AXGroup", (100, 100, 300, 100), 1),
        node(3, "AXStaticText", (110, 110, 200, 20), 2, value="Blue rectangle"),
    ]
    look = {"bundle_id": "com.google.Chrome", "window_title": "board", "ax_tree_json": {"nodes": tree},
            "window_frame": {"x": 0, "y": 30, "w": 900, "h": 600}}
    step, label, point = {"role": None, "page": True}, "Blue rectangle", Target(150, 118, None, "vlm")
    assert content_repair(step, point, look, label, label, "click")
    tree.append(node(4, "AXImage", (140, 108, 30, 24), 2, actions=["AXPress"]))
    assert not reads_label(look, 150, 118, label)
    assert not content_repair(step, point, look, label, label, "click")


def test_a_cookie_dialog_with_many_controls_is_still_a_consent_grant():
    """The repair guard reads a dialog's own words whatever its size (eleven vendor checkboxes)."""
    from handiwork_core.grounding.hybrid_grounder import consent_prompt

    tree = [
        node(0, "AXWindow", (0, 30, 900, 600), title="page"),
        node(1, "AXWebArea", (0, 30, 900, 600), 0, title="page"),
        node(2, "AXGroup", (100, 100, 600, 450), 1, subrole="AXApplicationDialog",
             title="Cookie preferences"),
        node(5, "AXButton", (110, 400, 150, 30), 2, title="Accept all"),
    ]
    for i in range(13):
        tree.append(node(20 + i, "AXCheckBox", (110, 140 + 20 * i, 200, 18), 2, title=f"Vendor {i}"))
    look = {"bundle_id": "com.google.Chrome", "window_title": "page", "ax_tree_json": {"nodes": tree},
            "window_frame": {"x": 0, "y": 30, "w": 900, "h": 600}}
    assert consent_prompt(tree[3], look)


def test_what_lies_under_an_overlay_is_not_in_its_rows_way():
    """fix47-check-3, VS Code sort lines, moved: the command palette floats over the editor's tab
    bar, whose groups take AXPress under the row "Sort Lines Ascending". The tree does not say what
    is on top; a later branch is drawn above an earlier one. The repair onto the row was refused
    (HEAL_ACTION_CHANGED); the row's own accessory, later in the tree, still is in its way."""
    import json
    from pathlib import Path

    from handiwork_core.compiler.skill_executor import content_repair, reads_label
    from handiwork_core.grounding.hybrid_grounder import global_point, window
    from handiwork_core.runner import normalized

    fixture = Path(__file__).parent / "fixtures" / "vscode-palette-over-tabs.json"
    raw = json.loads(fixture.read_text())
    look = normalized(raw)
    x, y = global_point(window(look), 0.3, 0.098)
    label = "Sort Lines Ascending"
    assert reads_label(look, x, y, label)
    step = {"role": None, "page": True}
    assert content_repair(step, Target(x, y, None, "vlm"), look, label, label, "click")
    tree = look["ax_tree_json"]["nodes"]
    row = next(n for n in tree if n.get("value") == label)
    tree.append(node(max(n["idx"] for n in tree) + 1, "AXImage", (x - 5, y - 5, 10, 10), row["parent"],
                     actions=["AXPress"]))
    assert not reads_label(look, x, y, label)


# --- Codex's round 27 ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_wait_that_ran_out_reveals_nothing_in_another_window(monkeypatch):
    """Codex (high, round 27): the wait began in the window at x 0; another window of the app, at
    x 220 and with the folded field's opener, came forward; the reveal clicked its opener."""
    from test_chrome_focus42 import moved_replay
    from test_chrome_focus42 import page as settings

    from handiwork_core.contracts import CoreError

    replay, move, sent, calls, _ = moved_replay(
        monkeypatch, before=lambda s: settings(folded=True, window_x=0 if s["reads"] < 2 else 220))
    with pytest.raises(CoreError, match="FOCUS_CHANGED"):
        await replay.execute_move(move, "compiled", None)
    assert not sent and not calls


def test_a_sibling_notice_with_its_own_choices_speaks_for_itself():
    """Codex (high, round 27): an invitation card beside a cookie banner with its own buttons, and
    beside a "Cookie preferences" dialog: the card's Accept became its Decline."""
    from handiwork_core.grounding.hybrid_grounder import consent_prompt, least_sharing

    look = page("Accept", "Decline", footer=False)
    look["ax_tree_json"]["nodes"] += [
        node(40, "AXGroup", (0, 450, 900, 100), 2),
        node(41, "AXStaticText", (10, 460, 400, 20), 40, value="We use cookies."),
        node(42, "AXButton", (10, 500, 200, 40), 40, title="Accept all cookies"),
        node(43, "AXButton", (220, 500, 200, 40), 40, title="Reject all"),
    ]
    assert least_sharing(click(look, "Accept"), look)["label"] == "Accept"
    accept = next(n for n in look["ax_tree_json"]["nodes"] if n.get("title") == "Accept")
    assert not consent_prompt(accept, look)
    # The banner's own accept still takes the banner's refusal.
    assert least_sharing(click(look, "Accept all cookies"), look)["label"] == "Reject all"
    dialog = page("Accept", "Decline", footer=False)
    dialog["ax_tree_json"]["nodes"].append(
        node(50, "AXGroup", (500, 100, 300, 200), 2, subrole="AXApplicationDialog",
             title="Cookie preferences"))
    assert least_sharing(click(dialog, "Accept"), dialog)["label"] == "Accept"


def test_in_a_dialog_either_label_says_it_and_both_checks_agree():
    """Codex (high, round 27): in a generically titled dialog, "Accept all cookies" in its body and
    "Reject all" in its footer; and "Accept all" with "Reject all cookies", which the override took
    but the repair guard called no consent grant."""
    from handiwork_core.grounding.hybrid_grounder import consent_prompt, least_sharing

    def dialog(accept, refuse):
        tree = [
            node(0, "AXWindow", (0, 30, 900, 600), title="page"),
            node(1, "AXWebArea", (0, 30, 900, 600), 0, title="page"),
            node(2, "AXGroup", (100, 100, 600, 400), 1, subrole="AXApplicationDialog",
                 title="Before you continue"),
            node(3, "AXGroup", (100, 100, 600, 300), 2),
            node(4, "AXButton", (110, 350, 150, 30), 3, title=accept),
            node(5, "AXGroup", (100, 420, 600, 60), 2),
            node(6, "AXButton", (110, 430, 150, 30), 5, title=refuse),
        ]
        return {"bundle_id": "com.google.Chrome", "window_title": "page", "ax_tree_json": {"nodes": tree},
                "window_frame": {"x": 0, "y": 30, "w": 900, "h": 600}}

    look = dialog("Accept all cookies", "Reject all")
    assert least_sharing(click(look, "Accept all cookies"), look)["label"] == "Reject all"
    other = dialog("Accept all", "Reject all cookies")
    assert least_sharing(click(other, "Accept all"), other)["label"] == "Reject all cookies"
    assert consent_prompt(other["ax_tree_json"]["nodes"][4], other)
    plain = dialog("Accept all", "Reject all")
    assert least_sharing(click(plain, "Accept all"), plain)["label"] == "Accept all"
    assert not consent_prompt(plain["ax_tree_json"]["nodes"][4], plain)


def test_learning_without_a_focus_read_needs_one_field_and_the_same_named_owners():
    """Codex (high and medium, round 27): a prefilled copy of Name appeared after the typing (two
    Names, the focused one index 1); Name moved from a group titled Shipping to one titled Billing,
    neither with an identifier; and an unread earlier value counted as a change."""
    from handiwork_core.compiler.skill_compiler import whole_field_selector

    def look(*fields, titles=("Shipping", "Billing")):
        tree = [node(0, "AXWindow", (0, 30, 900, 600), title="order"),
                node(1, "AXGroup", (0, 40, 900, 100), 0, title=titles[0]),
                node(2, "AXGroup", (0, 200, 900, 100), 0, title=titles[1]), *fields]
        return {"bundle_id": "com.example.order", "window_title": "order",
                "window_frame": {"x": 0, "y": 30, "w": 900, "h": 600}, "ax_tree_json": {"nodes": tree}}

    def typed(before, after):
        return whole_field_selector(Trace({"action": "type", "text": "Jane"}, before, Target(), after=after))

    before = look(node(5, "AXTextField", (100, 60, 300, 22), 1, title="Name", value="x"))
    copy = look(node(5, "AXTextField", (100, 60, 300, 22), 1, title="Name", value="x"),
                node(6, "AXTextField", (100, 220, 300, 22), 1, title="Name", value="Jane", focused=True))
    assert typed(before, copy) is None
    moved = look(node(5, "AXTextField", (100, 60, 300, 22), 2, title="Name", value="Jane", focused=True))
    assert typed(before, moved) is None
    unread = look(node(5, "AXTextField", (100, 60, 300, 22), 1, title="Name"))
    same = look(node(5, "AXTextField", (100, 60, 300, 22), 1, title="Name", value="Jane", focused=True))
    assert typed(unread, same) is None
    assert typed(before, same)  # the one Name, its value changed, under the same Shipping


def test_the_window_frame_of_a_wait_is_the_trees():
    """Codex (medium, round 27): a look with a screenshot reports the captured frame, a point off the
    tree's; the wait refused the same window between the two."""
    from handiwork_core.compiler.skill_executor import scope_keys, window_scope

    tree_frame = {"x": 0, "y": 30, "w": 900, "h": 600}
    shot = {"bundle_id": "com.apple.Notes", "window_title": "Notes",
            "window_frame": {"x": -1, "y": 29, "w": 902, "h": 602},
            "ax_tree_json": {"nodes": [], "window_frame": tree_frame}}
    plain = dict(shot, window_frame=tree_frame)
    keys = scope_keys(shot)
    assert keys == ("bundle_id", "window_title", "window_frame", "window_number")
    assert window_scope(shot, keys) == window_scope(plain, keys)
    safari = scope_keys(dict(shot, bundle_id="com.apple.Safari"))
    assert safari == ("bundle_id", "window_frame", "window_number")
    # Round 28: a zero-size frame in the tree falls back to the look's own; the window number tells
    # two windows apart where titles and frames agree.
    flat = dict(shot, ax_tree_json={"nodes": [], "window_frame": {"x": 0, "y": 0, "w": 0, "h": 0}})
    assert window_scope(flat, keys)["window_frame"] == shot["window_frame"]
    first, second = dict(plain, window_number=41), dict(plain, window_number=42)
    assert window_scope(first, keys) != window_scope(second, keys)


def test_the_palettes_whole_label_is_the_row():
    """Codex (medium, round 27): on the saved look, a point on the start of "Sort Lines Ascending"
    also covered the editor's ports.txt tab under the palette, and the row rule refused it."""
    import json
    from pathlib import Path

    from handiwork_core.compiler.skill_executor import reads_label
    from handiwork_core.runner import normalized

    fixture = Path(__file__).parent / "fixtures" / "vscode-palette-over-tabs.json"
    look = normalized(json.loads(fixture.read_text()))
    for x in (161, 220, 280):
        assert reads_label(look, x, 85, "Sort Lines Ascending"), x


def test_an_accessory_on_the_first_part_is_in_its_way():
    """Codex (medium, round 27): a pressable image over the first part of a two-part row, the second
    part later in the tree: compared with the last part, the image passed."""
    from test_full45_fixes import LABEL, vscode_row

    from handiwork_core.compiler.skill_executor import reads_label

    look = vscode_row()
    tree = look["ax_tree_json"]["nodes"]
    # The second part's wrapper moves to idx 310, so the image (idx 300) sits between the parts in
    # tree order: after "target_module.py" (299), before "src/app/core" (301).
    for n in tree:
        if n["idx"] == 300:
            n["idx"] = 310
        if n.get("parent") == 300:
            n["parent"] = 310
    tree.append(node(300, "AXImage", (215, 80, 20, 12), 298, actions=["AXPress"]))
    assert not reads_label(look, 220, 85, LABEL)  # on the first part, under the image
    assert reads_label(look, 340, 85, LABEL)  # on the second part, past the image


def test_a_blocked_row_padding_is_a_definite_no():
    """Codex (medium, round 27): a pressable image beside a label, in its short row's padding: the
    row rule refused it and the content fallback took it."""
    from handiwork_core.compiler.skill_executor import content_repair, reads_label

    tree = [
        node(0, "AXWindow", (0, 30, 900, 600), title="board"),
        node(1, "AXWebArea", (0, 30, 900, 600), 0, title="board"),
        node(2, "AXGroup", (100, 100, 400, 30), 1),
        node(3, "AXStaticText", (110, 106, 150, 18), 2, value="Blue rectangle"),
        node(4, "AXImage", (300, 104, 24, 24), 2, actions=["AXPress"]),
    ]
    look = {"bundle_id": "com.google.Chrome", "window_title": "board", "ax_tree_json": {"nodes": tree},
            "window_frame": {"x": 0, "y": 30, "w": 900, "h": 600}}
    step, label = {"role": None, "page": True}, "Blue rectangle"
    assert not reads_label(look, 310, 115, label)
    assert not content_repair(step, Target(310, 115, None, "vlm"), look, label, label, "click")
    assert content_repair(step, Target(200, 115, None, "vlm"), look, label, label, "click")


# --- Codex's round 28 ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_repair_onto_the_palette_row_keeps_no_node_under_it(monkeypatch):
    """Codex (high, round 28): on the saved look, a repair onto "Sort Lines Ascending" at (161, 85)
    kept the node under the point, the editor's ports.txt tab beneath the palette, and saved it:
    the next replay clicked the tab."""
    import json
    from pathlib import Path

    from test_full21_replay import content_executor, heal_answer

    from handiwork_core.grounding.hybrid_grounder import element_at, fractions
    from handiwork_core.runner import normalized

    monkeypatch.setattr("asyncio.sleep", AsyncMock())
    fixture = Path(__file__).parent / "fixtures" / "vscode-palette-over-tabs.json"
    look = normalized(json.loads(fixture.read_text()))
    assert element_at(look, 161, 85)["role"] == "AXRadioButton"  # the tab under the palette
    nx, ny = fractions(look["window_frame"], 161, 85)
    label = "Sort Lines Ascending"
    answer = heal_answer(action="click", label=label, x=nx, y=ny)
    replay, step = content_executor(look, label, "click", answer)
    trace, *_ = await replay.model_repair(step, 1, may_dismiss=False)
    assert trace.target.node is None
    assert (round(trace.target.x), round(trace.target.y)) == (161, 85)
    # Codex (high, round 29): later replays hold to the label at that point.
    assert replay.context["read_labels"] == {step["step_id"]: True}


def cookie_dialog_with_a_link():
    tree = [
        node(0, "AXWindow", (0, 30, 900, 600), title="page"),
        node(1, "AXWebArea", (0, 30, 900, 600), 0, title="page"),
        node(2, "AXGroup", (100, 100, 600, 400), 1, subrole="AXApplicationDialog",
             title="Before you continue"),
        node(3, "AXGroup", (100, 100, 600, 300), 2),
        node(4, "AXStaticText", (110, 110, 500, 20), 3, value="We use cookies to keep this site working."),
        node(5, "AXLink", (110, 140, 100, 20), 3, title="Learn more"),
        node(6, "AXGroup", (100, 420, 600, 60), 2),
        node(7, "AXButton", (110, 430, 150, 30), 6, title="Accept all"),
        node(8, "AXButton", (270, 430, 150, 30), 6, title="Reject all"),
    ]
    return {"bundle_id": "com.google.Chrome", "window_title": "page", "ax_tree_json": {"nodes": tree},
            "window_frame": {"x": 0, "y": 30, "w": 900, "h": 600}}


def test_a_learn_more_link_is_no_decision_of_its_own():
    """Codex (high, round 28): a "Learn more" link in the message body made the body a separate set
    of choices, so the dialog's own "We use cookies" did not count."""
    from handiwork_core.grounding.hybrid_grounder import consent_prompt, least_sharing

    look = cookie_dialog_with_a_link()
    assert least_sharing(click(look, "Accept all"), look)["label"] == "Reject all"
    assert consent_prompt(look["ax_tree_json"]["nodes"][7], look)


def test_a_sibling_banners_name_and_refusal_are_its_own():
    """Codex (high, round 28): a sibling banner group titled "Cookie preferences", and an unnamed
    one whose refusal says "Reject all cookies", each redirected a meeting's Accept."""
    from handiwork_core.grounding.hybrid_grounder import least_sharing

    def meeting(banner_title=None, refuse="Reject all"):
        look = page("Accept", "Decline", footer=False)
        look["ax_tree_json"]["nodes"] += [
            node(40, "AXGroup", (0, 450, 900, 100), 2, title=banner_title),
            node(42, "AXButton", (10, 500, 200, 40), 40, title="Accept all"),
            node(43, "AXButton", (220, 500, 200, 40), 40, title=refuse),
        ]
        return look

    named = meeting(banner_title="Cookie preferences")
    assert least_sharing(click(named, "Accept"), named)["label"] == "Accept"
    labeled = meeting(refuse="Reject all cookies")
    assert least_sharing(click(labeled, "Accept"), labeled)["label"] == "Accept"
    # The banner's own Accept all still takes its refusal when its name asks for consent.
    asks = meeting(banner_title="We use cookies")
    assert least_sharing(click(asks, "Accept all"), asks)["label"] == "Reject all"


def test_a_topic_word_is_no_consent_prompt():
    """Codex (high, round 28): an invitation headed "Analytics team standup" turned Accept into
    Decline. A prompt's own words must ask for consent; "analytics" or "privacy" alone do not."""
    from handiwork_core.grounding.hybrid_grounder import consent_prompt, least_sharing

    for heading in ("Analytics team standup", "Privacy review", "Ads sync", "Permissions workshop"):
        look = page("Accept", "Decline", footer=False, banner_text=heading)
        assert least_sharing(click(look, "Accept"), look)["label"] == "Accept", heading
        accept = next(n for n in look["ax_tree_json"]["nodes"] if n.get("title") == "Accept")
        assert not consent_prompt(accept, look), heading
    asks = page("Accept", "Decline", footer=False, banner_text="We use cookies to measure analytics.")
    assert least_sharing(click(asks, "Accept"), asks)["label"] == "Decline"


def test_typing_holds_to_the_named_owners_it_was_learned_under():
    """Codex (high, round 28): with only Billing's Name on screen, a step learned in Shipping
    selected all in it and typed Shipping's value."""
    from handiwork_core.compiler.skill_compiler import selector_for
    from handiwork_core.compiler.skill_executor import SkillExecutor, owners_kept
    from handiwork_core.contracts import CoreError

    def form(section, extra_wrapper=False):
        tree = [node(0, "AXWindow", (0, 30, 900, 600), title="Checkout"),
                node(1, "AXGroup", (0, 40, 900, 300), 0, title=section)]
        parent = 1
        if extra_wrapper:
            tree.append(node(2, "AXGroup", (0, 40, 900, 300), 1))
            parent = 2
        tree.append(node(5, "AXTextField", (100, 60, 300, 22), parent, title="Name", value="Old",
                         focused=True))
        return {"bundle_id": "com.example.shop", "window_title": "Checkout",
                "window_frame": {"x": 0, "y": 30, "w": 900, "h": 600}, "ax_tree_json": {"nodes": tree}}

    learned = form("Shipping")
    selector = selector_for(learned["ax_tree_json"]["nodes"][-1], learned)
    run = SimpleNamespace(obs=form("Billing"), options={"selector_signals": ["ax"]})
    replay = SkillExecutor(run, {"steps": []}, {}, "shop")
    with pytest.raises(CoreError, match="FOCUS_CHANGED"):
        replay.focused_field(selector)
    run.obs = form("Shipping", extra_wrapper=True)  # an unnamed wrapper more: the same owners
    assert replay.focused_field(selector)["title"] == "Name"
    bare = form("")
    assert owners_kept(selector_for(bare["ax_tree_json"]["nodes"][-1], bare), form("Billing")["ax_tree_json"]
                       ["nodes"][-1], form("Billing"))  # learned under no named owner: held to none


def test_learning_needs_a_whole_tree_after_the_typing():
    """Codex (high, round 28): a cut tree after the typing showed only a same-named copy elsewhere."""
    from handiwork_core.compiler.skill_compiler import whole_field_selector

    def look(field, truncated=False):
        tree = [node(0, "AXWindow", (0, 30, 900, 600), title="order"), field]
        return {"bundle_id": "com.example.order", "window_title": "order",
                "window_frame": {"x": 0, "y": 30, "w": 900, "h": 600},
                "ax_tree_json": {"nodes": tree, "truncated": truncated}}

    before = look(node(5, "AXTextField", (100, 60, 300, 22), 0, title="Name", value="x"))
    after = node(5, "AXTextField", (100, 60, 300, 22), 0, title="Name", value="Jane", focused=True)
    typed = Trace({"action": "type", "text": "Jane"}, before, Target(), after=look(after, truncated=True))
    assert whole_field_selector(typed) is None
    whole = Trace({"action": "type", "text": "Jane"}, before, Target(), after=look(after))
    assert whole_field_selector(whole)


def test_the_readback_compares_the_trees_window_frame_and_number():
    """Codex (medium, round 28): a write read back from a look without a screenshot failed against
    the look with one, whose captured frame is a point off the tree's."""
    from handiwork_core.runner import window_of

    tree_frame = {"x": 0, "y": 30, "w": 900, "h": 600}
    shot = {"bundle_id": "com.apple.TextEdit", "window_title": "Save", "window_number": 7,
            "window_frame": {"x": -1, "y": 29, "w": 902, "h": 602},
            "ax_tree_json": {"nodes": [], "window_frame": tree_frame}}
    plain = dict(shot, window_frame=tree_frame)
    assert window_of(shot) == window_of(plain)
    assert window_of(shot) != window_of(dict(plain, window_number=8))


def test_on_a_flat_page_both_labels_must_say_it():
    """Buttons straight in the page share it as their decision: a meeting's "Accept" there is no
    grant for "Reject all cookies" beside it; "Accept all cookies" is."""
    from handiwork_core.grounding.hybrid_grounder import least_sharing

    look = page(footer=False)
    look["ax_tree_json"]["nodes"] += [
        node(10, "AXButton", (10, 150, 200, 40), 1, title="Accept"),
        node(11, "AXButton", (220, 150, 200, 40), 1, title="Reject all cookies"),
    ]
    assert least_sharing(click(look, "Accept"), look)["label"] == "Accept"
    look["ax_tree_json"]["nodes"][-2]["title"] = "Accept all cookies"
    assert least_sharing(click(look, "Accept all cookies"), look)["label"] == "Reject all cookies"


# --- Codex's round 29 ---------------------------------------------------------------------------


def test_a_prompt_asks_rather_than_names_its_topic():
    """Codex (high, round 29): an invitation titled "Cookie decorating workshop" became Decline;
    "Share anonymous usage data to help improve this app?" kept Accept."""
    from handiwork_core.grounding.hybrid_grounder import least_sharing

    workshop = page("Accept", "Decline", footer=False, banner_text="Cookie decorating workshop")
    assert least_sharing(click(workshop, "Accept"), workshop)["label"] == "Accept"
    usage = page("Accept", "Decline", footer=False,
                 banner_text="Share anonymous usage data to help improve this app?")
    assert least_sharing(click(usage, "Accept"), usage)["label"] == "Decline"
    # Codex (high, round 30): a topic is no request, whatever its words.
    review = page("Accept", "Decline", footer=False, banner_text="Quarterly usage data review")
    assert least_sharing(click(review, "Accept"), review)["label"] == "Accept"
    cookies = page("Accept all", "Reject all", footer=False,
                   banner_text="We use first- and third-party cookies.")
    assert least_sharing(click(cookies, "Accept all"), cookies)["label"] == "Reject all"


def test_a_dialogs_notice_counts_wherever_its_refusal_sits():
    """Codex (high, round 29): "We use cookies" and "Reject all" in a dialog's body, "Accept all" in
    its footer: the body counted as a decision of its own and hid the notice."""
    from handiwork_core.grounding.hybrid_grounder import consent_prompt, least_sharing

    tree = [
        node(0, "AXWindow", (0, 30, 900, 600), title="page"),
        node(1, "AXWebArea", (0, 30, 900, 600), 0, title="page"),
        node(2, "AXGroup", (100, 100, 600, 400), 1, subrole="AXApplicationDialog"),
        node(3, "AXGroup", (100, 100, 600, 300), 2),
        node(4, "AXStaticText", (110, 110, 500, 20), 3, value="We use cookies."),
        node(5, "AXButton", (110, 350, 150, 30), 3, title="Reject all"),
        node(6, "AXGroup", (100, 420, 600, 60), 2),
        node(7, "AXButton", (110, 430, 150, 30), 6, title="Accept all"),
    ]
    look = {"bundle_id": "com.google.Chrome", "window_title": "page", "ax_tree_json": {"nodes": tree},
            "window_frame": {"x": 0, "y": 30, "w": 900, "h": 600}}
    assert least_sharing(click(look, "Accept all"), look)["label"] == "Reject all"
    assert consent_prompt(tree[7], look)


def test_an_unrecognised_agree_never_draws_the_banners_refusal_to_a_meeting():
    """Codex (high, round 29): a meeting card [Accept, Decline] beside a banner [I agree, Reject all
    cookies]; the banner's "I agree" was no accept, so the decision climbed to the shared wrapper."""
    from handiwork_core.grounding.hybrid_grounder import least_sharing

    look = page("Accept", "Decline", footer=False)
    look["ax_tree_json"]["nodes"] += [
        node(40, "AXGroup", (0, 450, 900, 100), 2),
        node(41, "AXStaticText", (10, 460, 400, 20), 40, value="We use cookies."),
        node(42, "AXButton", (10, 500, 200, 40), 40, title="I agree"),
        node(43, "AXButton", (220, 500, 200, 40), 40, title="Reject all cookies"),
    ]
    assert least_sharing(click(look, "Accept"), look)["label"] == "Accept"


def palette_look():
    import json
    from pathlib import Path

    from handiwork_core.runner import normalized

    fixture = Path(__file__).parent / "fixtures" / "vscode-palette-over-tabs.json"
    return normalized(json.loads(fixture.read_text()))


def test_a_step_learned_on_a_label_finds_that_label_at_its_point(monkeypatch):
    """Codex (high, round 29): "Sort Lines Descending" in the place of "Sort Lines Ascending", the
    start of the row the same picture: the replay took the old point by its picture match."""
    from handiwork_core.compiler import skill_executor
    from handiwork_core.compiler.skill_executor import SkillExecutor

    look = palette_look()
    step = {"step_id": "s4", "action": "click", "label": "Sort Lines Ascending",
            "relative_window_xy": [0.29, 0.09], "visual_anchor_phash": "0" * 16}
    run = SimpleNamespace(obs=look, options={"allow_heal": True, "selector_signals": ["ax", "phash"]})
    replay = SkillExecutor(run, {"steps": [step]}, {"read_labels": {"s4": True},
                                                    "pointer_targets": {"s4": {"page": True}}}, "vscode")
    monkeypatch.setattr(skill_executor, "resolve", lambda step, obs, allowed: Target(220, 85, None, "phash"))
    assert replay.target(step, ["ax", "phash"]) is not None
    renamed = palette_look()
    next(n for n in renamed["ax_tree_json"]["nodes"] if n.get("value") == "Sort Lines Ascending")["value"] = (
        "Sort Lines Descending")
    run.obs = renamed
    assert replay.target(step, ["ax", "phash"]) is None
    replay.context["read_labels"] = {}  # a step not learned on its label is not held to it
    assert replay.target(step, ["ax", "phash"]) is not None


def test_a_text_area_mark_never_stands_for_a_shown_label():
    """Codex (high, round 29): on the saved look, the editor's and the chat box's text-area marks
    were taken for "Sort Lines Ascending"."""
    from handiwork_core.compiler.skill_executor import content_repair

    look = palette_look()
    area = next(n for n in look["ax_tree_json"]["nodes"] if n["role"] == "AXTextArea")
    step = {"role": None, "page": True}
    mark = Target(area["frame"]["x"] + 5, area["frame"]["y"] + 5, area, "ax")
    assert not content_repair(step, mark, look, "Sort Lines Ascending", "Sort Lines Ascending", "click")
    assert content_repair(step, mark, look, "ports.txt editor text", "ports.txt editor text", "click")


def test_learning_keeps_the_field_that_took_the_keys():
    """Codex (high, round 29): Shipping's Name had the focus; afterwards only Billing's Name showed
    the text. The learned selector named Billing."""
    from handiwork_core.compiler.skill_compiler import whole_field_selector

    def look(section, value, focused):
        tree = [node(0, "AXWindow", (0, 30, 900, 600), title="order"),
                node(1, "AXGroup", (0, 40, 900, 100), 0, title=section),
                node(5, "AXTextField", (100, 60, 300, 22), 1, title="Name", value=value, focused=focused)]
        return {"bundle_id": "com.example.order", "window_title": "order",
                "window_frame": {"x": 0, "y": 30, "w": 900, "h": 600}, "ax_tree_json": {"nodes": tree}}

    typed = Trace({"action": "type", "text": "Jane"}, look("Shipping", "", True), Target(),
                  after=look("Billing", "Jane", True))
    assert whole_field_selector(typed) is None
    same = Trace({"action": "type", "text": "Jane"}, look("Shipping", "", True), Target(),
                 after=look("Shipping", "Jane", True))
    assert whole_field_selector(same)


def test_typing_holds_to_the_whole_owner_chain_and_the_fields_own_name():
    """Codex (high, round 29): five unnamed wrappers hid Shipping from the five ancestors a selector
    keeps; and an inline editor reused one identifier for First name and Email."""
    from handiwork_core.compiler.skill_compiler import field_owner_names, selector_for
    from handiwork_core.compiler.skill_executor import SkillExecutor
    from handiwork_core.contracts import CoreError

    def deep(section, title="Name", identifier=None):
        tree = [node(0, "AXWindow", (0, 30, 900, 600), title="order"),
                node(1, "AXGroup", (0, 40, 900, 300), 0, title=section)]
        for i in range(2, 8):
            tree.append(node(i, "AXGroup", (0, 40, 900, 300), i - 1))
        tree.append(node(9, "AXTextField", (100, 60, 300, 22), 7, title=title, value="old", focused=True,
                         identifier=identifier))
        return {"bundle_id": "com.example.order", "window_title": "order",
                "window_frame": {"x": 0, "y": 30, "w": 900, "h": 600}, "ax_tree_json": {"nodes": tree}}

    learned = deep("Shipping")
    field = learned["ax_tree_json"]["nodes"][-1]
    selector = selector_for(field, learned)
    assert "Shipping" not in (selector.get("ancestor_titles") or [])
    context = {"field_owners": {"s2": field_owner_names(field, learned)}, "field_ancestry": {"s2": []}}
    run = SimpleNamespace(obs=deep("Billing"), options={"selector_signals": ["ax"]})
    replay = SkillExecutor(run, {"steps": []}, context, "order")
    with pytest.raises(CoreError, match="FOCUS_CHANGED"):
        replay.focused_field(selector, "s2")
    run.obs = deep("Shipping")
    assert replay.focused_field(selector, "s2")["title"] == "Name"
    # The identifier's direct match, named otherwise, is another field.
    first = deep("Contact", title="First name", identifier="inline-editor")
    learned_first = selector_for(first["ax_tree_json"]["nodes"][-1], first)
    run.obs = deep("Contact", title="Email", identifier="inline-editor")
    with pytest.raises(CoreError, match="FOCUS_CHANGED"):
        replay.focused_field(learned_first)


def test_the_window_before_a_click_and_in_learning_carries_its_number():
    """Codex (high and medium, round 29): the pre-click check and the reveal ignored the window
    number; learning compared captured frames."""
    from handiwork_core.compiler.skill_compiler import same_window
    from handiwork_core.runner import tree_window

    look = {"bundle_id": "com.google.Chrome", "window_title": "Settings", "window_number": 5,
            "window_frame": {"x": -1, "y": 29, "w": 1026, "h": 680},
            "ax_tree_json": {"window_frame": {"x": 0, "y": 30, "w": 1024, "h": 678},
                             "nodes": [node(0, "AXWindow", (0, 30, 1024, 678), title="Settings")]}}
    assert tree_window(look) != tree_window(dict(look, window_number=6))
    assert same_window(look, dict(look, window_frame={"x": 0, "y": 30, "w": 1024, "h": 678}))
    assert not same_window(look, dict(look, window_number=6))


def test_learning_records_a_click_on_a_labels_own_text():
    """Codex (high, round 29): the compile hook marks a click by point on a label's own text, so
    replays hold to that text (`read_labels`); not a click learned on a control, nor off the text."""
    from handiwork_core.runner import learn_pointer

    look = palette_look()
    step = {"step_id": "s4", "action": "click", "label": "Sort Lines Ascending", "ax_selector": {}}
    context = {}
    learn_pointer(context, "s4", step, Trace(step, look, Target(161, 85, None, "vlm")))
    assert context["read_labels"] == {"s4": True} and "s4" in context["pointer_targets"]
    control = dict(step, ax_selector={"role": "AXButton"})
    context = {}
    learn_pointer(context, "s4", control, Trace(control, look, Target(161, 85, None, "vlm")))
    assert "read_labels" not in context and "s4" in context["pointer_targets"]
    # Round 30: a click by point off the text is recorded as such.
    context = {}
    learn_pointer(context, "s4", step, Trace(step, look, Target(900, 600, None, "vlm")))
    assert context["read_labels"] == {"s4": False}


# --- Codex's round 30 ---------------------------------------------------------------------------


def checkout(section, *, title="Name", identifier=None, value="", focused=True, wrappers=0, group_id=None):
    """One checkout section and its Name field, under `wrappers` unnamed groups."""
    tree = [node(0, "AXWindow", (0, 30, 900, 600), title="order"),
            node(1, "AXGroup", (0, 40, 900, 300), 0, title=section, identifier=group_id)]
    parent = 1
    for i in range(wrappers):
        tree.append(node(2 + i, "AXGroup", (0, 40, 900, 300), parent))
        parent = 2 + i
    tree.append(node(20, "AXTextField", (100, 60, 300, 22), parent, title=title, value=value,
                     focused=focused, identifier=identifier))
    return {"bundle_id": "com.example.order", "window_title": "order",
            "window_frame": {"x": 0, "y": 30, "w": 900, "h": 600}, "ax_tree_json": {"nodes": tree}}


@pytest.mark.asyncio
async def test_typing_learned_with_no_field_goes_only_where_the_focus_was():
    """Codex (high, round 30): Shipping's Name had the focus and only Billing's showed the text, so
    learning rejected Billing and saved the typing with no field; a replay typed into Billing."""
    from handiwork_core.compiler.skill_executor import SkillExecutor
    from handiwork_core.contracts import CoreError
    from handiwork_core.grounding.hybrid_grounder import move_for
    from handiwork_core.runner import learn_typing

    action = {"action": "type", "text": "Jane"}
    context = {}
    billing = checkout("Billing", value="Jane")
    learn_typing(context, "s2", Trace(action, checkout("Shipping"), Target(), after=billing))
    assert "whole_fields" not in context
    assert context["typing_fields"]["s2"]["ancestor_titles"][0] == "Shipping"
    assert context["field_owners"]["s2"] == ["Shipping"] and context["field_ancestry"]["s2"] == []
    assert context["field_boundary"]["s2"] == ["AXWindow", None, None]
    # Nothing showing the text (an unreadable value): replayed as learned, into the focus.
    unread = {}
    learn_typing(unread, "s2", Trace(action, checkout("Shipping"), Target(), after=checkout("Shipping")))
    assert unread == {}

    typing = {"step_id": "s2", "action": "type", "text": "Jane", "label": "Name"}
    run = SimpleNamespace(obs=checkout("Billing"), options={"selector_signals": ["ax"]})
    run.execute = AsyncMock()
    replay = SkillExecutor(run, {}, context, "order")
    with pytest.raises(CoreError, match="FOCUS_CHANGED"):
        await replay.dispatch(move_for(typing, Target(), run.obs, 2), "compiled", None)
    run.execute.assert_not_awaited()
    assert not replay.own_field_focused(typing)
    run.obs = checkout("Shipping", value="old")
    assert replay.own_field_focused(typing)
    await replay.dispatch(move_for(typing, Target(), run.obs, 2), "compiled", None)
    (call,) = run.execute.await_args_list  # no select-all
    assert call.args[0].step["step_id"] == "s2" and call.kwargs["whole_field"] is False
    assert call.kwargs["verify_field"]["ancestor_titles"][0] == "Shipping"


def test_a_learned_field_keeps_its_whole_name_and_its_owners_identifiers():
    """Codex (high, round 30): an inline editor's one identifier passed "Recovery email" for a step
    learned on "Email"; and Name under shipping-address passed under billing-address."""
    from handiwork_core.compiler.skill_compiler import selector_for
    from handiwork_core.compiler.skill_executor import SkillExecutor
    from handiwork_core.contracts import CoreError
    from handiwork_core.runner import learn_typing

    email = checkout("Account", title="Email", identifier="inline-editor")
    selector = selector_for(email["ax_tree_json"]["nodes"][-1], email)
    run = SimpleNamespace(obs=checkout("Account", title="Recovery email", identifier="inline-editor"),
                          options={"selector_signals": ["ax"]})
    replay = SkillExecutor(run, {"steps": []}, {}, "account")
    with pytest.raises(CoreError, match="FOCUS_CHANGED"):
        replay.focused_field(selector)
    run.obs = checkout("Account", title="email:", identifier="inline-editor")
    assert replay.focused_field(selector)["title"] == "email:"  # case and a colon aside

    context = {}
    shipping = checkout(None, group_id="shipping-address")
    learn_typing(context, "s2", Trace({"action": "type", "text": "Jane"}, shipping, Target(),
                                      after=checkout(None, group_id="shipping-address", value="Jane")))
    assert context["field_ancestry"]["s2"] == ["shipping-address"]
    field = context["whole_fields"]["s2"]
    replay = SkillExecutor(run, {"steps": []}, context, "order")
    run.obs = checkout(None, group_id="billing-address", value="old")
    with pytest.raises(CoreError, match="FOCUS_CHANGED"):
        replay.focused_field(field, "s2")
    run.obs = checkout(None, group_id="shipping-address", value="old")
    assert replay.focused_field(field, "s2")


@pytest.mark.asyncio
async def test_after_the_select_all_the_step_still_holds_to_its_own_owners():
    """Codex (high, round 30): Shipping beyond five wrappers; Billing's Name took the focus during the
    select-all, and the check after it used only the live selector's five ancestors."""
    from handiwork_core.compiler.skill_compiler import field_owner_names, selector_for
    from handiwork_core.compiler.skill_executor import SkillExecutor
    from handiwork_core.contracts import CoreError
    from handiwork_core.grounding.hybrid_grounder import move_for

    learned = checkout("Shipping", value="Jane", wrappers=6)
    field = learned["ax_tree_json"]["nodes"][-1]
    selector = selector_for(field, learned)
    context = {"whole_fields": {"s2": selector}, "field_owners": {"s2": field_owner_names(field, learned)},
               "field_ancestry": {"s2": []}}
    typing = {"step_id": "s2", "action": "type", "text": "Jane", "label": "Name"}

    for swapped, number in ((checkout("Billing", value="old", wrappers=6), None),
                            (checkout("Shipping", value="old", wrappers=6), 9)):
        run = SimpleNamespace(obs=checkout("Shipping", value="old", wrappers=6),
                              options={"selector_signals": ["ax"]})

        async def execute(move, *args, swapped=swapped, number=number, run=run, **kwargs):
            if move.step["step_id"] == "s2_select_all":
                run.obs = swapped if number is None else dict(swapped, window_number=number)

        run.execute = AsyncMock(side_effect=execute)
        replay = SkillExecutor(run, {}, context, "order")
        replay.live_target = AsyncMock(return_value=Target(250, 71, field, "ax"))
        with pytest.raises(CoreError, match="FOCUS_CHANGED"):
            await replay.dispatch(move_for(typing, Target(), run.obs, 2), "compiled", None)
        assert [c.args[0].step["step_id"] for c in run.execute.await_args_list] == ["s2_select_all"]


def test_a_documents_name_above_the_page_is_no_owner_of_its_fields():
    """Codex (medium, round 30): VS Code's command palette field recorded "ports.txt", a group above
    its web area, as an owner, so the skill failed on another file."""
    from handiwork_core.compiler.skill_compiler import field_ancestry, field_owner_names, named_owners

    look = palette_look()
    field = next(n for n in look["ax_tree_json"]["nodes"] if n["role"] == "AXTextField")
    assert field_owner_names(field, look) == [] and field_ancestry(field, look) == []
    chain = (["AXGroup", "AXWebArea", "AXGroup"], ["Shipping", "page", "ports.txt"])
    assert named_owners(*chain) == ["Shipping"]
    # A web dialog bounds its fields' owners too; identifiers above the page are not the field's.
    tree = [node(0, "AXWindow", (0, 30, 900, 600), title="page"),
            node(1, "AXGroup", (0, 30, 900, 600), 0, title="Tab strip", identifier="view_1012"),
            node(2, "AXWebArea", (0, 60, 900, 570), 1, title="page"),
            node(3, "AXGroup", (0, 60, 900, 570), 2, title="Settings", identifier="settings"),
            node(4, "AXGroup", (100, 100, 600, 300), 3, subrole="AXApplicationDialog", title="Edit"),
            node(5, "AXGroup", (100, 100, 600, 300), 4, title="Shipping", identifier="shipping"),
            node(6, "AXTextField", (110, 110, 300, 22), 5, title="Name")]
    dialog = {"bundle_id": "com.google.Chrome", "ax_tree_json": {"nodes": tree}}
    assert field_owner_names(tree[-1], dialog) == ["Shipping"]
    assert field_ancestry(tree[-1], dialog) == ["shipping"]


@pytest.mark.asyncio
async def test_a_repair_of_a_step_learned_on_its_label_needs_that_label_at_the_point(monkeypatch):
    """Codex (high, round 30): with "Sort Lines Ascending" renamed, the repair took the editor's
    text-area mark for it. A step learned off its label may still take a text area."""
    from test_full21_replay import content_executor, heal_answer

    from handiwork_core.contracts import CoreError

    monkeypatch.setattr("asyncio.sleep", AsyncMock())
    look = palette_look()
    next(n for n in look["ax_tree_json"]["nodes"] if n.get("value") == "Sort Lines Ascending")["value"] = (
        "Sort Lines Descending")
    area = next(n for n in look["ax_tree_json"]["nodes"] if n["role"] == "AXTextArea")
    monkeypatch.setattr("handiwork_core.compiler.skill_executor.model_target",
                        lambda answer, obs: Target(area["frame"]["x"] + 5, area["frame"]["y"] + 5, area,
                                                   "ax"))
    label = "Sort Lines Ascending"
    from handiwork_core.compiler.skill_executor import content_repair

    point = Target(area["frame"]["x"] + 5, area["frame"]["y"] + 5, None, "vlm")
    page_step = {"role": None, "page": True}
    assert not content_repair(page_step, point, look, label, label, "click", on_label=True)
    assert content_repair(page_step, point, look, label, label, "click", on_label=False)
    for on_label, repaired in ((True, False), (False, True)):
        replay, step = content_executor(look, label, "click", heal_answer(action="click", label=label))
        replay.context["read_labels"] = {step["step_id"]: on_label}
        if repaired:
            trace, *_ = await replay.model_repair(step, 1, may_dismiss=False)
            assert trace.target.node is area
        else:
            with pytest.raises(CoreError):
                await replay.model_repair(step, 1, may_dismiss=False)


def test_a_text_area_named_as_the_step_passes_under_its_caption():
    """Codex (medium, round 30): a "Description" box under its own "Description" caption was refused
    once the caption showed; the palette's editor still is."""
    from handiwork_core.compiler.skill_executor import content_repair

    tree = [node(0, "AXWindow", (0, 30, 900, 600), title="issue"),
            node(1, "AXWebArea", (0, 30, 900, 600), 0, title="issue"),
            node(2, "AXStaticText", (100, 100, 200, 20), 1, value="Description"),
            node(3, "AXTextArea", (100, 130, 600, 200), 1, title="Description")]
    look = {"bundle_id": "com.google.Chrome", "window_title": "issue",
            "window_frame": {"x": 0, "y": 30, "w": 900, "h": 600}, "ax_tree_json": {"nodes": tree}}
    step = {"role": None, "page": True}
    mark = Target(400, 230, tree[3], "ax")
    assert content_repair(step, mark, look, "Description", "Description", "click")
    unnamed = dict(tree[3], title=None)
    plain = dict(look, ax_tree_json={"nodes": [*tree[:3], unnamed]})
    bare = Target(400, 230, unnamed, "ax")
    assert not content_repair(step, bare, plain, "Description", "Description", "click")
    assert content_repair(step, bare, plain, "Description", "Description", "click", on_label=False)
    assert not content_repair(step, mark, look, "Description", "Description", "click", on_label=True)


@pytest.mark.asyncio
async def test_a_picture_of_another_window_is_never_paired_with_this_tree():
    """Codex (high, round 30): two windows with one app, title and frame; window A's tree was paired
    with window B's picture."""
    from unittest.mock import Mock

    from handiwork_core.compiler.skill_executor import SkillExecutor

    look = dict(checkout("Shipping"), window_number=1)
    image = {k: v for k, v in look.items() if k != "ax_tree_json"} | {"window_b64": "x"}
    step = {"step_id": "s1", "action": "click", "label": "Go", "visual_anchor_phash": "0" * 16,
            "relative_window_xy": [0.5, 0.5]}
    for number, merged in ((2, False), (1, True)):
        run = SimpleNamespace(obs=look, fresh=True, options={"selector_signals": ["phash"]})
        run.session = SimpleNamespace(observe=AsyncMock(return_value=dict(image, window_number=number)))
        run.refresh, run.settle_tree = AsyncMock(), AsyncMock(return_value=False)
        run.observe = Mock(side_effect=lambda obs, run=run: setattr(run, "obs", obs))
        replay = SkillExecutor(run, {}, {}, "order")
        replay.target = lambda step, allowed: "target"
        assert await replay.resolve_live(step, ["phash"]) == "target"
        seen = run.observe.call_args.args[0]
        assert (seen.get("ax_tree_json") is look["ax_tree_json"]) is merged
        assert (run.refresh.await_count == 0) is merged


@pytest.mark.asyncio
async def test_a_repairs_second_look_and_a_late_effect_are_of_the_same_window(monkeypatch):
    """Codex (high, round 30): the repair's second look for a control that appeared late, and a
    late effect, were taken from another window with the same app, title and frame."""
    from unittest.mock import Mock

    from test_full21_replay import heal_answer

    from handiwork_core.compiler.skill_executor import SkillExecutor
    from handiwork_core.contracts import CoreError
    from handiwork_core.grounding.hybrid_grounder import fractions, move_for

    monkeypatch.setattr("asyncio.sleep", AsyncMock())

    def look(number, button=True):
        tree = [node(0, "AXWindow", (0, 30, 900, 600), title="doc"), node(1, "AXGroup", (0, 40, 900, 500), 0)]
        if button:
            tree += [node(2, "AXButton", (400, 300, 100, 30), 1, title="Save"),
                     node(3, "AXStaticText", (10, 50, 100, 20), 1, value="Saved")]
        return {"bundle_id": "com.example.doc", "window_title": "doc", "window_number": number,
                "window_frame": {"x": 0, "y": 30, "w": 900, "h": 600}, "ax_tree_json": {"nodes": tree}}

    nx, ny = fractions(look(1)["window_frame"], 450, 315)
    answer = heal_answer(action="click", label="Save", x=nx, y=ny)
    step = {"step_id": "s1", "action": "click", "label": "Save", "relative_window_xy": [0.5, 0.48],
            "ax_selector": {"role": "AXButton", "title": "Save", "page": False},
            "postcondition_ax_contains": "Saved"}
    for number, repaired in ((1, True), (2, False)):
        state = {"answered": False}
        run = SimpleNamespace(obs=look(1, button=False), fresh=True, result={"run_id": "r"},
                              options={"allow_heal": True, "selector_signals": ["ax"]})

        async def refresh(include, number=number, state=state, run=run):
            run.obs = look(number) if state["answered"] else look(1, button=False)

        async def model(*args, state=state, **kwargs):
            state["answered"] = True
            return answer

        run.refresh, run.model = refresh, model
        run.settle_tree = AsyncMock(return_value=False)
        run.model_include, run.limit = Mock(return_value=["ax_tree"]), Mock()
        run.execute = AsyncMock()
        run.model_move = lambda step, target, obs, i, *_a, **_k: move_for(step, target, obs, i)
        replay = SkillExecutor(run, {}, {}, "doc")
        replay.execute_move = AsyncMock(return_value=True)
        if repaired:
            trace, *_ = await replay.model_repair(step, 1, may_dismiss=False)
            assert trace.target.node["title"] == "Save"
        else:
            with pytest.raises(CoreError):
                await replay.model_repair(step, 1, may_dismiss=False)
        assert replay.late_effect(step, look(1, button=False), look(number)) is repaired


def section_page(*parts):
    """A page holding the given (parent, node) parts below one wrapper (idx 2)."""
    tree = [node(0, "AXWindow", (0, 30, 900, 600), title="page"),
            node(1, "AXWebArea", (0, 30, 900, 600), 0, title="page"),
            node(2, "AXGroup", (0, 40, 900, 500), 1), *parts]
    return {"bundle_id": "com.google.Chrome", "window_title": "page",
            "window_frame": {"x": 0, "y": 30, "w": 900, "h": 600}, "ax_tree_json": {"nodes": tree}}


def test_the_smallest_container_that_asks_is_the_prompt():
    """Codex (high, round 30): "Accept all cookies" and "Reject all cookies" each in a wrapper of its
    own kept Accept; a banner holding only its grant, inside a review section with a Reject of its
    own, took that Reject."""
    from handiwork_core.grounding.hybrid_grounder import consent_prompt, least_sharing

    for text in (None, "We use cookies."):
        parts = [node(10, "AXGroup", (0, 400, 900, 100), 2),
                 node(11, "AXGroup", (0, 450, 400, 40), 10),
                 node(12, "AXButton", (10, 450, 200, 40), 11, title="Accept all cookies"),
                 node(13, "AXGroup", (450, 450, 400, 40), 10),
                 node(14, "AXButton", (460, 450, 200, 40), 13, title="Reject all cookies")]
        if text:
            parts.append(node(15, "AXStaticText", (10, 410, 400, 20), 10, value=text))
        look = section_page(*parts)
        assert least_sharing(click(look, "Accept all cookies"), look)["label"] == "Reject all cookies"

    review = section_page(
        node(10, "AXGroup", (0, 100, 900, 400), 2),
        node(11, "AXStaticText", (10, 110, 400, 20), 10, value="Review the changes"),
        node(12, "AXButton", (600, 110, 100, 30), 10, title="Reject"),
        node(20, "AXGroup", (0, 400, 900, 100), 10),
        node(21, "AXStaticText", (10, 410, 400, 20), 20, value="We use cookies."),
        node(22, "AXButton", (10, 450, 200, 40), 20, title="Accept all"),
    )
    assert least_sharing(click(review, "Accept all"), review)["label"] == "Accept all"
    accept = next(n for n in review["ax_tree_json"]["nodes"] if n.get("title") == "Accept all")
    assert consent_prompt(accept, review)  # still a grant, for the repair guard
    # Within the prompt, the refusal nearest the grant, not the first in the tree.
    banner = section_page(
        node(10, "AXGroup", (0, 400, 900, 100), 2),
        node(11, "AXStaticText", (10, 410, 400, 20), 10, value="We use cookies."),
        node(12, "AXGroup", (600, 410, 200, 30), 10),
        node(13, "AXButton", (600, 410, 200, 30), 12, title="Only necessary"),
        node(14, "AXGroup", (0, 450, 500, 40), 10),
        node(15, "AXButton", (10, 450, 200, 40), 14, title="Accept all"),
        node(16, "AXButton", (220, 450, 200, 40), 14, title="Reject all"),
    )
    assert least_sharing(click(banner, "Accept all"), banner)["label"] == "Reject all"


def test_the_repair_guard_takes_the_click_paths_evidence():
    """Codex (high, round 30): "Accept all" beside "Only necessary" was redirected on the click path
    but counted as an ordinary button by the repair guard."""
    from handiwork_core.grounding.hybrid_grounder import consent_prompt, least_sharing

    look = page("Accept all", "Only necessary", footer=False)
    accept = next(n for n in look["ax_tree_json"]["nodes"] if n.get("title") == "Accept all")
    assert least_sharing(click(look, "Accept all"), look)["label"] == "Only necessary"
    assert consent_prompt(accept, look)


def test_a_browser_permission_prompt_and_an_i_agree_banner():
    """Codex (high, round 30): "Allow" with "Block" under "wants to Show notifications", and "I agree"
    with "Reject all cookies" in a cookie dialog, kept the grant."""
    from handiwork_core.grounding.hybrid_grounder import least_sharing, plain_accept, plain_refusal

    look = page("Allow", "Block", footer=False, banner_text="example.com wants to Show notifications")
    assert least_sharing(click(look, "Allow"), look)["label"] == "Block"
    dialog = section_page(
        node(10, "AXGroup", (100, 100, 600, 300), 2, subrole="AXApplicationDialog"),
        node(11, "AXStaticText", (110, 110, 500, 20), 10, value="We and our partners use cookies."),
        node(12, "AXButton", (110, 300, 150, 30), 10, title="I agree"),
        node(13, "AXButton", (300, 300, 200, 30), 10, title="Reject all cookies"),
    )
    assert least_sharing(click(dialog, "I agree"), dialog)["label"] == "Reject all cookies"
    # A chat's message request is no permission prompt.
    chat = page("Accept", "Block", footer=False, banner_text="Jane wants to send you a message")
    assert least_sharing(click(chat, "Accept"), chat)["label"] == "Accept"
    assert plain_refusal({"title": "Never allow"})
    assert plain_accept({"title": "Allow while visiting the site"})
    for text in ("We and our partners store and/or access information on a device.",
                 "Personal data we collect"):
        look = page("Accept", "Decline", footer=False, banner_text=text)
        assert least_sharing(click(look, "Accept"), look)["label"] == "Decline", text


def test_a_dialog_inside_a_banner_keeps_its_refusal():
    """A refusal in a dialog nested in the banner is that dialog's decision, not the banner's."""
    from handiwork_core.grounding.hybrid_grounder import least_sharing

    look = section_page(
        node(10, "AXGroup", (0, 100, 900, 400), 2),
        node(11, "AXStaticText", (10, 110, 400, 20), 10, value="We use cookies."),
        node(12, "AXGroup", (0, 450, 400, 40), 10),
        node(13, "AXButton", (10, 450, 200, 40), 12, title="Accept all"),
        node(14, "AXGroup", (450, 150, 400, 200), 10, subrole="AXApplicationDialog"),
        node(15, "AXStaticText", (460, 160, 300, 20), 14, value="Join the meeting?"),
        node(16, "AXButton", (460, 300, 120, 30), 14, title="Decline"),
    )
    assert least_sharing(click(look, "Accept all"), look)["label"] == "Accept all"


def test_typing_into_a_text_area_records_no_recipient():
    """Only a single-line field is pinned (`typing_recipient`): a replay holds a typing step only to
    one of those, so a document's text area with a find field showing the same word stays as learned."""
    from handiwork_core.compiler.skill_compiler import typing_recipient

    def look(area_focused, find_value):
        tree = [node(0, "AXWindow", (0, 30, 900, 600), title="notes"),
                node(1, "AXTextArea", (0, 80, 900, 500), 0, value="", focused=area_focused),
                node(2, "AXTextField", (600, 40, 200, 22), 0, title="Find", value=find_value)]
        return {"bundle_id": "com.apple.TextEdit", "window_title": "notes",
                "window_frame": {"x": 0, "y": 30, "w": 900, "h": 600}, "ax_tree_json": {"nodes": tree}}

    typed = Trace({"action": "type", "text": "draft"}, look(True, ""), Target(), after=look(True, "draft"))
    assert typing_recipient(typed) is None


# --- Codex's round 31 ---------------------------------------------------------------------------


def test_the_whole_name_holds_on_the_focus_fallback_too():
    """Codex (high, round 31): with the learned identifier gone, the focused "Recovery email" passed
    for "Email" by word containment."""
    from handiwork_core.compiler.skill_compiler import selector_for
    from handiwork_core.compiler.skill_executor import SkillExecutor
    from handiwork_core.contracts import CoreError

    email = checkout("Account", title="Email", identifier="email-editor")
    selector = selector_for(email["ax_tree_json"]["nodes"][-1], email)
    run = SimpleNamespace(obs=checkout("Account", title="Recovery email", identifier="recovery-editor"),
                          options={"selector_signals": ["ax"]})
    replay = SkillExecutor(run, {"steps": []}, {}, "account")
    with pytest.raises(CoreError, match="FOCUS_CHANGED"):
        replay.focused_field(selector)
    run.obs = checkout("Account", title="Email", identifier="new-editor")
    assert replay.focused_field(selector)["title"] == "Email"


@pytest.mark.asyncio
async def test_the_late_focus_path_holds_to_the_owners_as_well():
    """Codex (high, round 31): a named field that took the focus late passed in Billing's place,
    Shipping beyond five wrappers."""
    from handiwork_core.compiler.skill_compiler import field_owner_names, selector_for
    from handiwork_core.compiler.skill_executor import SkillExecutor
    from handiwork_core.contracts import CoreError

    learned = checkout("Shipping", identifier="name-input", value="Jane", wrappers=6)
    field = learned["ax_tree_json"]["nodes"][-1]
    selector = selector_for(field, learned)
    context = {"whole_fields": {"s2": selector}, "named_fields": {"s2": []},
               "field_owners": {"s2": field_owner_names(field, learned)}, "field_ancestry": {"s2": []}}
    run = SimpleNamespace(obs=checkout("Billing", identifier="name-input", value="old", wrappers=6),
                          options={"selector_signals": ["ax"]})
    replay = SkillExecutor(run, {"steps": []}, context, "order")
    with pytest.raises(CoreError, match="FOCUS_CHANGED"):
        await replay.named_field_focused("s2", selector, wait=False)
    run.obs = checkout("Shipping", identifier="name-input", value="old", wrappers=6)
    assert (await replay.named_field_focused("s2", selector, wait=False))["identifier"] == "name-input"


def dialog_form(dialog=True):
    """A page with a Name field, and an "Edit shipping" web dialog over it holding another."""
    tree = [node(0, "AXWindow", (0, 30, 900, 600), title="shop"),
            node(1, "AXWebArea", (0, 30, 900, 600), 0, title="shop"),
            node(2, "AXTextField", (100, 60, 300, 22), 1, title="Name", value="old", focused=not dialog)]
    if dialog:
        tree += [node(3, "AXGroup", (200, 150, 500, 300), 1, subrole="AXApplicationDialog",
                      title="Edit shipping"),
                 node(4, "AXTextField", (220, 200, 300, 22), 3, title="Name", value="old", focused=True)]
    return {"bundle_id": "com.google.Chrome", "window_title": "shop",
            "window_frame": {"x": 0, "y": 30, "w": 900, "h": 600}, "ax_tree_json": {"nodes": tree}}


def test_a_field_learned_in_a_dialog_is_held_to_that_dialog():
    """Codex (high, round 31): with the "Edit shipping" dialog gone, the page's own focused Name
    passed for the dialog's."""
    from handiwork_core.compiler.skill_compiler import field_boundary
    from handiwork_core.compiler.skill_executor import SkillExecutor
    from handiwork_core.contracts import CoreError
    from handiwork_core.runner import learn_typing

    after = dialog_form()
    next(n for n in after["ax_tree_json"]["nodes"] if n["idx"] == 4)["value"] = "Jane"
    context = {}
    typed = Trace({"action": "type", "text": "Jane"}, dialog_form(), Target(), after=after)
    learn_typing(context, "s2", typed)
    assert context["field_boundary"]["s2"] == ["AXGroup", "AXApplicationDialog", "Edit shipping"]
    run = SimpleNamespace(obs=dialog_form(dialog=False), options={"selector_signals": ["ax"]})
    replay = SkillExecutor(run, {"steps": []}, context, "shop")
    with pytest.raises(CoreError, match="FOCUS_CHANGED"):
        replay.focused_field(context["whole_fields"]["s2"], "s2")
    run.obs = dialog_form()
    assert replay.focused_field(context["whole_fields"]["s2"], "s2")["idx"] == 4
    page_field = dialog_form(dialog=False)
    assert field_boundary(page_field["ax_tree_json"]["nodes"][2], page_field) == ["AXWebArea", None, None]


def test_a_record_from_before_round_30_falls_back_to_the_selector():
    """Codex (medium, round 31): a palette skill learned with "ports.txt" (a group above the page)
    among its owners failed on its own document; such a record has names and no identifiers."""
    from handiwork_core.compiler.skill_compiler import selector_for
    from handiwork_core.compiler.skill_executor import SkillExecutor

    look = palette_look()
    field = next(n for n in look["ax_tree_json"]["nodes"] if n["role"] == "AXTextField")
    field["focused"] = True
    replay = SkillExecutor(SimpleNamespace(obs=look, options={"selector_signals": ["ax"]}), {"steps": []},
                           {"field_owners": {"s2": ["ports.txt"]}}, "vscode")
    assert replay.focused_field(selector_for(field, look), "s2") is field


def test_a_text_area_named_otherwise_is_not_the_one_bearing_the_label():
    """Codex (high, round 31): beside a "Description" editor, the "Internal notes" mark passed for a
    step labeled Description once learning recorded a click off the label."""
    from handiwork_core.compiler.skill_executor import content_repair

    tree = [node(0, "AXWindow", (0, 30, 900, 600), title="issue"),
            node(1, "AXWebArea", (0, 30, 900, 600), 0, title="issue"),
            node(2, "AXStaticText", (100, 100, 200, 20), 1, value="Description"),
            node(3, "AXTextArea", (100, 130, 600, 150), 1, title="Description"),
            node(4, "AXTextArea", (100, 330, 600, 150), 1, title="Internal notes")]
    look = {"bundle_id": "com.google.Chrome", "window_title": "issue",
            "window_frame": {"x": 0, "y": 30, "w": 900, "h": 600}, "ax_tree_json": {"nodes": tree}}
    step = {"role": None, "page": True}
    for on_label in (None, False):
        assert not content_repair(step, Target(400, 400, tree[4], "ax"), look, "Description", "Description",
                                  "click", on_label=on_label)
        assert content_repair(step, Target(400, 200, tree[3], "ax"), look, "Description", "Description",
                              "click", on_label=on_label)


def test_requests_not_topics_or_messages():
    """Codex (high, round 31): "Quarterly user data review" became Decline ("use" in "user"), and
    "Jane would like to send you a message" became Block."""
    from handiwork_core.grounding.hybrid_grounder import least_sharing

    review = page("Accept", "Decline", footer=False, banner_text="Quarterly user data review")
    assert least_sharing(click(review, "Accept"), review)["label"] == "Accept"
    message = page("Accept", "Block", footer=False, banner_text="Jane would like to send you a message")
    assert least_sharing(click(message, "Accept"), message)["label"] == "Accept"
    notify = page("Allow", "Block", footer=False,
                  banner_text="example.com would like to send you notifications")
    assert least_sharing(click(notify, "Allow"), notify)["label"] == "Block"
    flat = {"bundle_id": "com.example.chat", "window_title": "chat",
            "window_frame": {"x": 0, "y": 30, "w": 900, "h": 600},
            "ax_tree_json": {"nodes": [node(0, "AXStaticText", (10, 50, 400, 20), None,
                                            value="Jane would like to send you a message"),
                                       node(1, "AXButton", (10, 100, 100, 30), None, title="Accept"),
                                       node(2, "AXButton", (120, 100, 100, 30), None, title="Block")]}}
    assert least_sharing(click(flat, "Accept"), flat)["label"] == "Accept"
    camera = page("Allow on every visit", "Allow this time", "Don't allow", footer=False,
                  banner_text="example.com wants to use your camera")
    assert least_sharing(click(camera, "Allow on every visit"), camera)["label"] == "Don't allow"


def test_a_split_banner_and_a_card_beside_a_cookie_accept():
    """Codex (high, round 31): a banner's notice and "Accept all cookies" in one group, its "Reject
    all cookies" in the group beside, kept the accept; an accept beside an invitation card took the
    card's bare Decline."""
    from handiwork_core.grounding.hybrid_grounder import least_sharing

    split = section_page(
        node(10, "AXGroup", (0, 400, 900, 100), 2),
        node(11, "AXGroup", (0, 400, 450, 100), 10),
        node(12, "AXStaticText", (10, 410, 400, 20), 11, value="We use cookies."),
        node(13, "AXButton", (10, 450, 200, 40), 11, title="Accept all cookies"),
        node(14, "AXGroup", (450, 400, 450, 100), 10),
        node(15, "AXButton", (460, 450, 200, 40), 14, title="Reject all cookies"),
    )
    assert least_sharing(click(split, "Accept all cookies"), split)["label"] == "Reject all cookies"
    busy = section_page(*[n for n in split["ax_tree_json"]["nodes"] if n["idx"] >= 10],
                        node(16, "AXButton", (680, 450, 200, 40), 14, title="Decline invitation"))
    assert least_sharing(click(busy, "Accept all cookies"), busy)["label"] == "Accept all cookies"
    bare = section_page(*[n for n in split["ax_tree_json"]["nodes"] if n["idx"] >= 10 and n["idx"] != 15],
                        node(15, "AXButton", (460, 450, 200, 40), 14, title="Reject"))
    assert least_sharing(click(bare, "Accept all cookies"), bare)["label"] == "Accept all cookies"
    card = section_page(
        node(10, "AXGroup", (0, 400, 900, 200), 2),
        node(11, "AXButton", (10, 410, 200, 40), 10, title="Accept all cookies"),
        node(12, "AXGroup", (300, 410, 500, 150), 10),
        node(13, "AXStaticText", (310, 420, 400, 20), 12, value="Team lunch on Friday"),
        node(14, "AXButton", (310, 500, 120, 40), 12, title="Decline"),
    )
    assert least_sharing(click(card, "Accept all cookies"), card)["label"] == "Accept all cookies"


def test_a_control_in_the_apps_next_window_is_not_learned_for_the_click():
    """Codex (high, round 31): a click by point in window 7, then a look at window 8 with an Open
    button there: the skill stored window 8's button. A sheet of the window keeps its own number."""
    from handiwork_core.compiler.skill_compiler import observed_control_after

    def look(number, sheet=False):
        tree = [node(0, "AXWindow", (0, 30, 900, 600), title="doc"), node(1, "AXGroup", (0, 40, 900, 500), 0)]
        if sheet:
            tree += [node(2, "AXSheet", (200, 100, 500, 300), 0),
                     node(3, "AXButton", (400, 300, 100, 30), 2, title="Open")]
        else:
            tree.append(node(3, "AXButton", (400, 300, 100, 30), 1, title="Open"))
        return {"bundle_id": "com.example.doc", "window_title": "doc", "window_number": number,
                "window_frame": {"x": 0, "y": 30, "w": 900, "h": 600}, "ax_tree_json": {"nodes": tree}}

    before = look(7)
    before["ax_tree_json"]["nodes"] = before["ax_tree_json"]["nodes"][:2]
    click_open = {"action": "click", "label": "Open"}
    point = Target(450, 315, None, "vlm")
    assert observed_control_after(Trace(click_open, before, point, after=look(8))) is None
    assert observed_control_after(Trace(click_open, before, Target(450, 315, None, "vlm"), after=look(7)))
    assert observed_control_after(Trace(click_open, before, Target(450, 315, None, "vlm"),
                                        after=look(8, sheet=True)))


def test_a_retry_is_only_in_the_same_window():
    """Codex (high, round 31): two documents with one title, tree and frame passed as unchanged."""
    from handiwork_core.compiler.skill_executor import unchanged

    one = dict(checkout("Shipping"), window_number=7)
    assert unchanged(one, dict(one)) and not unchanged(one, dict(one, window_number=8))


@pytest.mark.asyncio
async def test_a_recipient_held_typing_may_insert_into_text_already_there():
    """Codex (medium, round 31): "bar" appended to "foo" in Replace, learned with "bar" shown in Find,
    failed the whole-value check; only a learned whole-field edit is read back whole."""
    from test_typing_field import TYPE, Screen, looked, page, search_field

    from handiwork_core.compiler.skill_compiler import selector_for
    from handiwork_core.contracts import CoreError
    from handiwork_core.grounding.hybrid_grounder import move_for

    class Inserting(Screen):
        async def ask(self, kind, payload, *args, **kwargs):
            reply = await super().ask(kind, payload, *args, **kwargs)
            if kind == "execute_step" and payload.get("action") == "type" and (live := self.focused()):
                live["value"] = "foo" + payload["text"]
            return reply

    for whole, passes in ((False, True), (True, False)):
        screen = Inserting(page())
        run = await looked(screen)
        move = move_for(TYPE, Target(), run.obs, 1)
        selector = selector_for(search_field(run), run.obs)
        if passes:
            await run.execute(move, "compiled", "ax", verify_field=selector, whole_field=whole)
        else:
            with pytest.raises(CoreError):
                await run.execute(move, "compiled", "ax", verify_field=selector, whole_field=whole)
        assert screen.sent[-1][1].get("field")  # the recipient is checked by the daemon either way


def test_a_toggle_in_the_apps_next_window_is_not_learned_for_the_click():
    """Codex (high, round 31): the toggle learner took a checkbox at the point in another window."""
    from handiwork_core.compiler.skill_compiler import observed_toggle_after

    def look(number, box=True):
        tree = [node(0, "AXWindow", (0, 30, 900, 600), title="prefs"),
                node(1, "AXGroup", (0, 40, 900, 500), 0)]
        if box:
            tree.append(node(2, "AXCheckBox", (400, 300, 20, 20), 1, title="Show seconds", value=1))
        return {"bundle_id": "com.example.prefs", "window_title": "prefs", "window_number": number,
                "window_frame": {"x": 0, "y": 30, "w": 900, "h": 600}, "ax_tree_json": {"nodes": tree}}

    click_box = {"action": "click", "label": "Show seconds"}
    point = Target(410, 310, None, "vlm")
    assert observed_toggle_after(Trace(click_box, look(7, box=False), point, after=look(7)))
    assert observed_toggle_after(Trace(click_box, look(7, box=False), point, after=look(8))) is None


# --- full-haiku-49 ------------------------------------------------------------------------------


def test_a_field_relabeled_in_place_is_the_one_the_replays_click_went_into():
    """full-haiku-49: every renamed sandbox replay failed with FOCUS_CHANGED. The drift relabels a
    field in place ("File name" to "Output file name", "Document title" to "Title"), keeping or
    changing its identifier; the replay's own click had put the caret in it. An editor swapped in
    after that click is another element and still fails (Codex, rounds 30 and 31)."""
    from handiwork_core.compiler.skill_compiler import selector_for
    from handiwork_core.compiler.skill_executor import SkillExecutor
    from handiwork_core.contracts import CoreError

    def form(title, identifier):
        return checkout("Export options", title=title, identifier=identifier)

    learned = form("File name", "input-filename")
    selector = selector_for(learned["ax_tree_json"]["nodes"][-1], learned)
    for title, identifier in (("Output file name", "input-filename"), ("Output file name", "el-be00bcea"),
                              ("Title", "el-b479ba72")):
        run = SimpleNamespace(obs=form(title, identifier), options={"selector_signals": ["ax"]})
        replay = SkillExecutor(run, {"steps": []}, {}, "exporter")
        with pytest.raises(CoreError, match="FOCUS_CHANGED"):
            replay.focused_field(selector)  # no click of the replay's own went there
        clicked = run.obs["ax_tree_json"]["nodes"][-1]
        replay.last_field = {"step_id": "s3", "ax_selector": selector_for(clicked, run.obs)}, 3
        assert replay.focused_field(selector) is clicked

    # The replay clicked Email's editor; Recovery email's took its place with the focus.
    email = checkout("Account", title="Email", identifier="email-editor")
    run = SimpleNamespace(obs=checkout("Account", title="Recovery email", identifier="recovery-editor"),
                          options={"selector_signals": ["ax"]})
    replay = SkillExecutor(run, {"steps": []}, {}, "account")
    email_selector = selector_for(email["ax_tree_json"]["nodes"][-1], email)
    replay.last_field = {"step_id": "s3", "ax_selector": email_selector}, 3
    with pytest.raises(CoreError, match="FOCUS_CHANGED"):
        replay.focused_field(email_selector)



# --- full-haiku-49: the goal check gets the region that changed --------------------------------


def window_with(*shapes, size=(1280, 600)):
    """A white window image with the given (box, color) shapes, base64 PNG."""
    from PIL import ImageDraw

    image = Image.new("RGB", size, "white")
    draw = ImageDraw.Draw(image)
    for box, color in shapes:
        draw.rectangle(box, fill=color)
    buf = io.BytesIO()
    image.save(buf, format="PNG")
    return base64.b64encode(buf.getvalue()).decode()


def test_the_region_that_changed_most_is_found():
    """full-haiku-49, Preview rotate: a small red marker turned from landscape to portrait and moved;
    a toolbar icon changed elsewhere. The marker's old and new places are one region, the icon is
    left out, and a change over most of the window or of its size gives none."""
    from handiwork_core.grounding.hybrid_grounder import change_image, changed_region

    toolbar_off, toolbar_on = ((990, 30, 1030, 64), (200, 200, 200)), ((990, 30, 1030, 64), (20, 20, 20))
    start = window_with(((568, 332, 604, 360), "red"), toolbar_off)
    now = window_with(((597, 412, 626, 448), "red"), toolbar_on)
    a, b = picture(("image/png", start)), picture(("image/png", now))
    x0, y0, x1, y1 = changed_region(a, b)
    assert x0 <= 568 and x1 >= 626 and y0 <= 332 and y1 >= 448  # both places of the marker
    assert x1 < 990  # not the icon
    pic = picture(change_image(start, now))
    assert pic.height > 200 and pic.width > 2 * 64  # two enlarged crops under their band
    # Stray pixels (JPEG noise) all over the window are no region; the marker still is.
    noise = [((x, y, x, y), (180, 180, 180)) for x in range(10, 1280, 48) for y in range(10, 600, 48)]
    noisy = picture(("image/png", window_with(((597, 412, 626, 448), "red"), toolbar_on, *noise)))
    x0, y0, x1, y1 = changed_region(a, noisy)
    assert x0 <= 568 and x1 >= 626 and x1 < 990
    assert changed_region(a, a) is None
    assert changed_region(a, picture(("image/png", window_with(((0, 0, 1280, 600), "black"))))) is None
    assert changed_region(a, picture(("image/png", window_with(size=(1000, 600))))) is None
    assert change_image("not an image", now) is None


def test_the_goal_check_gets_the_changed_region_last(observation):
    start = window_with(((568, 332, 604, 360), "red"))
    now = window_with(((597, 412, 626, 448), "red"))
    request = render_request(dict(arm=PURE, **GOAL), dict(observation, window_b64=now), [], [], "verify_goal",
                             3, start_image=("image/png", start))
    assert len(request.images) == 3 and is_before(request.images[1])  # window, start, change
    assert "two crops headed BEFORE and NOW" in request.system and LABEL in request.system
    same = render_request(dict(arm=PURE, **GOAL), dict(observation, window_b64=start), [], [], "verify_goal",
                          3, start_image=("image/png", start))
    assert len(same.images) == 2 and "two crops" not in same.system
