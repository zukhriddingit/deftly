"""Offline regressions from full-haiku-38."""

import pytest
from test_full13_replay import dispatched
from test_full35_replay import COPY, HashedMenus, Menus, node, scripted_menus

from handiwork_core.contracts import CoreError
from handiwork_core.grounding.hybrid_grounder import default_scroll_target, model_target
from handiwork_core.runner import HYBRID, TYPE_WITHOUT_TEXT

TYPE_A_KEY = {"action": "type", "text": None, "key": "return", "modifiers": [], "ax_id": None, "label": None}
TYPE_NOTHING = {"action": "type", "text": None, "key": None, "modifiers": [], "ax_id": None, "label": None}


def test_a_type_with_only_a_key_is_sent_as_that_key(client, observation, monkeypatch, answer):
    # Finder new folder, arm B: "type" with key Return and no text, to end a rename.
    scripted_menus(monkeypatch, answer, [TYPE_A_KEY, "Tools", "Adjust Size…"])
    d = Menus(observation)
    with client.websocket_connect("/ws") as ws:
        result = d.run(client, ws, arm=HYBRID)
    assert result["ok"] and d.adjusted, result
    sent = dispatched(d)
    assert (sent[0]["action"], sent[0]["key"]) == ("hotkey", "return")
    assert [p["action"] for p in sent] == ["hotkey", "click", "click"]


def test_a_type_with_nothing_is_asked_again_once(client, observation, monkeypatch, answer):
    # App Shortcuts, arm C learning: "type" with nothing, in the shortcut field.
    prompts = scripted_menus(monkeypatch, answer, [TYPE_NOTHING, "Tools", "Adjust Size…"])
    d = Menus(observation)
    with client.websocket_connect("/ws") as ws:
        result = d.run(client, ws, arm=HYBRID)
    assert result["ok"] and d.adjusted, result
    assert [p["action"] for p in dispatched(d)] == ["click", "click"]  # nothing was typed
    assert TYPE_WITHOUT_TEXT not in prompts[0] and TYPE_WITHOUT_TEXT in prompts[1]


def test_a_second_type_with_nothing_ends_the_run(client, observation, monkeypatch, answer):
    scripted_menus(monkeypatch, answer, [TYPE_NOTHING, TYPE_NOTHING, "Tools"])
    d = Menus(observation)
    with client.websocket_connect("/ws") as ws:
        result = d.run(client, ws, arm=HYBRID)
    assert not result["ok"] and result["error"] == "INVALID_MODEL_TYPE", result
    assert dispatched(d) == []


WINDOW = {"x": 150, "y": 57, "w": 723, "h": 625}


def settings(*extra):
    """Desktop & Dock as the VM showed it: a sidebar and a taller content area, both scroll areas."""
    tree = [
        node(0, "AXWindow", (150, 57, 723, 625), title="Desktop & Dock"),
        node(1, "AXScrollArea", (158, 155, 215, 519), 0),
        # The content runs past the bottom of the window; only its visible part counts.
        node(2, "AXScrollArea", (373, 109, 500, 900), 0),
        *extra,
    ]
    return {
        "bundle_id": "com.apple.systempreferences",
        "window_frame": WINDOW,
        "ax_tree_json": {"nodes": tree, "truncated": False},
    }


SCROLL = {"action": "scroll", "ax_id": None, "x": None, "y": None, "dx": 0, "dy": 300}


def test_a_scroll_with_no_point_goes_to_the_largest_scroll_area():
    target = model_target(SCROLL, settings())
    # Content area clipped to the window: x 373..873, y 109..682.
    assert (target.x, target.y) == (623.0, 395.5) and target.node is None


def test_a_scroll_with_no_point_in_arm_a_goes_to_the_window_center():
    target = model_target(SCROLL | {"ax_id": 3}, settings(), pure=True)
    assert (target.x, target.y) == (150 + 723 / 2, 57 + 625 / 2)


def test_a_scroll_area_outside_the_window_is_not_chosen():
    obs = settings(node(3, "AXScrollArea", (900, 57, 2000, 2000), 0))
    assert (default_scroll_target(obs).x, default_scroll_target(obs).y) == (623.0, 395.5)


@pytest.mark.parametrize("point", [{"x": 0.5}, {"y": 0.5}])
def test_half_a_point_is_still_invalid(point):
    with pytest.raises(CoreError, match="INVALID_MODEL_POINT"):
        model_target(SCROLL | point, settings())


def test_a_click_with_no_point_is_still_invalid():
    with pytest.raises(CoreError, match="INVALID_MODEL_POINT"):
        model_target(SCROLL | {"action": "click"}, settings())


def test_a_scroll_with_no_point_is_sent_not_refused(client, observation, monkeypatch, answer):
    class Scrolls(Menus):
        def act(self, p):
            if p["action"] == "scroll":
                self.scrolled = (p["x"], p["y"])
                return True
            return super().act(p)

    scripted_menus(monkeypatch, answer, [SCROLL, "Tools", "Adjust Size…"])
    d = Scrolls(observation)
    with client.websocket_connect("/ws") as ws:
        result = d.run(client, ws, arm=HYBRID)
    assert result["ok"] and d.adjusted, result
    frame = observation["window_frame"]  # no scroll area in this window: its center
    assert d.scrolled == (frame["x"] + frame["w"] / 2, frame["y"] + frame["h"] / 2)



def test_only_a_type_without_text_becomes_its_key():
    from handiwork_core.runner import clean_action

    typed = clean_action(TYPE_A_KEY | {"text": "handiwork_reports"})
    assert (typed["action"], typed["key"], typed["text"]) == ("type", None, "handiwork_reports")
    pressed = clean_action(TYPE_A_KEY | {"modifiers": ["shift"]})
    assert (pressed["action"], pressed["key"], pressed["modifiers"]) == ("hotkey", "return", ["shift"])
    assert pressed["text"] is None
    assert clean_action(TYPE_NOTHING)["action"] == "type"  # left for the loop to ask again


def anchored_obs(fill_at):
    """A white window with a blue rectangle; the stored anchor was taken inside the rectangle."""
    import base64
    import io

    from PIL import Image, ImageDraw

    image = Image.new("RGB", (400, 300), "white")
    ImageDraw.Draw(image).rectangle(fill_at, fill=(40, 120, 210))
    out = io.BytesIO()
    image.save(out, format="PNG")
    return {
        "window_frame": {"x": 0, "y": 0, "w": 400, "h": 300},
        "window_b64": base64.b64encode(out.getvalue()).decode(),
        "ax_tree_json": {"nodes": [node(0, "AXWindow", (0, 0, 400, 300))], "truncated": False},
    }


def test_a_flat_anchor_never_matches_blank_space():
    from handiwork_core.compiler.skill_executor import match_anchor

    # Canvas, moved: the anchor was the inside of the blue rectangle, a flat patch.
    flat = {"visual_anchor_phash": "8000000000000000"}
    moved = anchored_obs((300, 200, 399, 299))  # the rectangle moved; blank space at the stored point
    assert match_anchor(flat, moved, (100, 100)) is None


def test_an_anchor_with_structure_still_matches():
    import imagehash

    from handiwork_core.compiler.skill_executor import match_anchor
    from handiwork_core.grounding.hybrid_grounder import anchor, decode_image

    obs = anchored_obs((150, 100, 249, 199))
    image = decode_image(obs["window_b64"])
    corner = {"visual_anchor_phash": anchor(image, 150, 100)}  # the rectangle's corner: an edge
    assert int(imagehash.hex_to_hash(corner["visual_anchor_phash"]).hash.sum()) >= 8
    target = match_anchor(corner, obs, (150, 100))
    assert target is not None and target.signal == "phash"


def test_an_edge_anchor_is_not_flat():
    # Codex: a sharp vertical edge or a horizontal rule sets only 3 to 5 bits; still usable.
    from handiwork_core.compiler.skill_executor import flat_anchor, match_anchor
    from handiwork_core.grounding.hybrid_grounder import anchor, decode_image

    obs = anchored_obs((200, 0, 399, 299))  # the right half is blue: one vertical edge at x 200
    edge = {"visual_anchor_phash": anchor(decode_image(obs["window_b64"]), 200, 150)}
    assert not flat_anchor(edge) and flat_anchor({"visual_anchor_phash": "8000000000000000"})
    assert match_anchor(edge, obs, (200, 150)) is not None


@pytest.mark.parametrize("key", ["backspace", "Backspace", "delete", "forward_delete"])
def test_every_spelling_of_delete_is_destructive(key):
    # Codex: "type" with key backspace and Cmd became a hotkey rated caution; in Finder that is
    # Move to Trash. The daemon now judges the physical key as well.
    from handiwork_core.grounding.hybrid_grounder import risk_for
    from handiwork_core.runner import clean_action

    pressed = clean_action(TYPE_A_KEY | {"key": key, "modifiers": ["cmd"]})
    assert pressed["action"] == "hotkey"
    assert risk_for(pressed | {"label": None}) == "destructive"


def test_an_empty_type_counts_as_no_text():
    from handiwork_core.runner import clean_action, has_text

    assert clean_action(TYPE_A_KEY | {"text": ""})["action"] == "hotkey"
    assert not has_text({"text": ""}) and has_text({"text": " "})  # a space is something to type


def test_an_empty_type_with_nothing_else_is_asked_again(client, observation, monkeypatch, answer):
    prompts = scripted_menus(monkeypatch, answer, [TYPE_NOTHING | {"text": ""}, "Tools", "Adjust Size…"])
    d = Menus(observation)
    with client.websocket_connect("/ws") as ws:
        result = d.run(client, ws, arm=HYBRID)
    assert result["ok"] and d.adjusted, result
    assert [p["action"] for p in dispatched(d)] == ["click", "click"]
    assert TYPE_WITHOUT_TEXT in prompts[1]


def test_a_repair_scroll_with_no_point_scrolls_where_the_stored_target_was():
    # Codex: revealing "Desktop & Dock" in the Settings sidebar must not scroll the larger pane.
    from handiwork_core.grounding.hybrid_grounder import global_point

    sidebar_row = global_point(WINDOW, 0.15, 0.8)  # where the row was when the skill was learned
    target = model_target(SCROLL, settings(), near=sidebar_row)
    assert (target.x, target.y) == (158 + 215 / 2, 155 + 519 / 2)  # the sidebar's center
    # A stored point outside every scroll area: the largest one, as without it.
    assert model_target(SCROLL, settings(), near=(160, 60)).x == 623.0


def test_an_edge_that_moved_away_does_not_match_blank_space():
    # Codex, second review: a stored edge (4 bits) is within 6 bits of a blank patch (1 bit).
    from handiwork_core.compiler.skill_executor import match_anchor
    from handiwork_core.grounding.hybrid_grounder import anchor, decode_image

    before = anchored_obs((200, 0, 399, 299))
    edge = {"visual_anchor_phash": anchor(decode_image(before["window_b64"]), 200, 150)}
    after = anchored_obs((399, 0, 399, 299))  # the blue half is gone: blank where the edge was
    assert match_anchor(edge, after, (200, 150)) is None


def test_a_point_free_scroll_stays_inside_an_open_sheet():
    # Codex, second review: a sheet ending at y 310 over the content area. The stored point is in
    # the sheet but outside its small list; the content area behind holds it too.
    sheet = node(3, "AXSheet", (373, 109, 500, 201), 0)
    inner = node(4, "AXScrollArea", (393, 130, 200, 100), 3)
    obs = settings(sheet, inner)
    target = model_target(SCROLL, obs, near=(700, 290))
    assert (target.x, target.y) == (493.0, 180.0)  # the sheet's list, not the pane behind
    bare = settings(node(3, "AXSheet", (373, 109, 500, 201), 0))
    target = model_target(SCROLL, bare, near=(700, 290))
    assert (target.x, target.y) == (623.0, 209.5)  # no list in the sheet: the sheet's center


def test_a_three_bit_edge_never_matches_a_flat_patch():
    # A black-on-white vertical edge hashes to 3 bits, 2 from blank: only the flat rule stops it.
    import imagehash

    from handiwork_core.compiler.skill_executor import match_anchor

    edge = {"visual_anchor_phash": "c400000000000000"}
    assert imagehash.hex_to_hash("c400000000000000") - imagehash.hex_to_hash("8000000000000000") == 2
    assert match_anchor(edge, anchored_obs((399, 0, 399, 299)), (200, 150)) is None


def gradient_obs():
    import base64
    import io

    from PIL import Image, ImageDraw

    image = Image.new("RGB", (400, 300), "white")
    draw = ImageDraw.Draw(image)
    for i in range(400):
        draw.line((i, 0, i, 299), fill=(255 - (i % 128) // 8,) * 3)
    out = io.BytesIO()
    image.save(out, format="PNG")
    return {
        "window_frame": {"x": 0, "y": 0, "w": 400, "h": 300},
        "window_b64": base64.b64encode(out.getvalue()).decode(),
        "ax_tree_json": {"nodes": [node(0, "AXWindow", (0, 0, 400, 300))], "truncated": False},
    }


def test_a_sparse_anchor_must_match_closely():
    # A sparse anchor a few bits from a faint gradient is not that gradient.
    import imagehash

    from handiwork_core.compiler.skill_executor import match_anchor
    from handiwork_core.grounding.hybrid_grounder import anchor, decode_image

    obs = gradient_obs()
    image = decode_image(obs["window_b64"])
    grid = [(x, y) for x in range(168, 233, 16) for y in range(118, 183, 16)]  # match_anchor's search
    near = [imagehash.hex_to_hash(anchor(image, x, y)) for x, y in grid]
    reference = imagehash.hex_to_hash("9900000000000000")  # a sparse anchor, 4 bits
    distances = [reference - h for h in near]
    assert all(int(h.hash.sum()) >= 2 for h in near) and min(distances) <= 6  # matched before
    assert min(distances) > 2
    assert match_anchor({"visual_anchor_phash": str(reference)}, obs, (200, 150)) is None


def test_a_blank_patch_at_the_image_edge_is_not_an_edge():
    # Codex, third review: the 128-pixel patch at x 338 of a 400-pixel image runs 2 pixels past the
    # edge, where the crop pads black; a blank patch there looked like an edge.
    from handiwork_core.compiler.skill_executor import match_anchor
    from handiwork_core.grounding.hybrid_grounder import anchor, decode_image

    before = anchored_obs((338, 0, 399, 299))
    edge = {"visual_anchor_phash": anchor(decode_image(before["window_b64"]), 338, 150)}
    assert match_anchor(edge, before, (338, 150)) is not None
    after = anchored_obs((400, 0, 400, 0))  # the rectangle is gone
    assert match_anchor(edge, after, (338, 150)) is None


def test_an_identifier_is_a_nameless_fields_identity():
    # Codex, third review: a stored field known only by its identifier accepted a named field with
    # another identifier.
    from handiwork_core.compiler.skill_executor import field_identity

    stored = {"role": "AXTextField", "identifier": "input-project-name"}
    assert not field_identity(stored, {"role": "AXTextField", "description": "Description",
                                       "identifier": "input-project-desc"})
    assert field_identity(stored, {"role": "AXTextField", "description": "Project name",
                                   "identifier": "input-project-name"})
    assert field_identity({"role": "AXTextField"}, {"role": "AXTextField", "description": "Any"})


def test_an_off_screen_popover_does_not_undo_the_sheet():
    # Codex, third review: a popover outside the window was last in the tree; the empty clip fell
    # back to the whole window, behind the sheet.
    sheet = node(3, "AXSheet", (373, 109, 500, 201), 0)
    inner = node(4, "AXScrollArea", (393, 130, 200, 100), 3)
    popover = node(5, "AXPopover", (2000, 2000, 100, 100), 3)
    target = model_target(SCROLL, settings(sheet, inner, popover), near=(700, 290))
    assert (target.x, target.y) == (493.0, 180.0)


def test_a_repair_cannot_move_a_nameless_field_to_another():
    # Codex, fourth review: field_identity refused, but repair_identity accepted the named field.
    from handiwork_core.compiler.skill_executor import repair_identity

    stored = {"role": "AXTextField", "identifier": "input-project-name", "page": False}
    other = node(5, "AXTextField", (400, 200, 200, 24), 0, description="Description",
                 identifier="input-project-desc")
    same = node(6, "AXTextField", (400, 240, 200, 24), 0, description="Project name",
                identifier="input-project-name")
    obs = settings(other, same)
    assert not repair_identity(stored, other, obs, "Description")
    assert repair_identity(stored, same, obs, "Project name")


def test_learning_never_stores_the_crops_padding_as_an_anchor():
    # Codex, fourth review: a solid patch at x 338 of a 400-pixel image hashed like an edge, only
    # because the crop pads the outside with black.
    from handiwork_core.compiler.skill_compiler import Trace, signals
    from handiwork_core.grounding.hybrid_grounder import Target

    solid = anchored_obs((250, 0, 399, 299))  # blue from x 250 to the right edge
    click = {"action": "click", "label": "Blue", "step_id": "s1"}
    assert signals(Trace(click, solid, Target(338, 150, None, "vlm")))["visual_anchor_phash"] is None
    edge = signals(Trace(click, solid, Target(250, 150, None, "vlm")))  # a real edge, inside
    assert edge["visual_anchor_phash"] is not None


def test_a_faint_divider_inside_the_image_still_matches():
    # Codex, fourth review: a white to #f9f9f9 divider spans 6 gray levels; the padding rule is
    # only for patches that run past the image.
    import base64
    import io

    from PIL import Image, ImageDraw

    from handiwork_core.compiler.skill_executor import match_anchor
    from handiwork_core.grounding.hybrid_grounder import anchor, decode_image

    image = Image.new("RGB", (400, 300), "white")
    ImageDraw.Draw(image).rectangle((200, 0, 399, 299), fill=(249, 249, 249))
    out = io.BytesIO()
    image.save(out, format="PNG")
    obs = anchored_obs((0, 0, 0, 0)) | {"window_b64": base64.b64encode(out.getvalue()).decode()}
    divider = {"visual_anchor_phash": anchor(decode_image(obs["window_b64"]), 200, 150)}
    assert match_anchor(divider, obs, (200, 150)) is not None


def test_a_repeat_after_real_progress_gets_its_own_warning(client, observation, monkeypatch, answer):
    # fix38-check-1, Preview resize arm B: Cmd+A twice in the Width field, then four steps later
    # Cmd+A twice in the Export sheet. The second repeat ended the run (NO_PROGRESS).
    plan = ["File", "File", COPY, COPY, "File", "File", COPY, COPY, "Tools", "Adjust Size…"]
    prompts = scripted_menus(monkeypatch, answer, plan)
    d = HashedMenus(observation)
    with client.websocket_connect("/ws") as ws:
        result = d.run(client, ws, arm=HYBRID, max_steps=12)
    assert result["ok"] and d.adjusted, result
    assert [p["action"] for p in dispatched(d)].count("hotkey") == 2  # each second Cmd+C skipped
    assert sum("again was not sent" in p for p in prompts) >= 2


def test_two_repeats_in_a_row_still_end_the_run(client, observation, monkeypatch, answer):
    scripted_menus(monkeypatch, answer, ["File", "File", COPY, COPY, COPY, "Tools"])
    d = HashedMenus(observation)
    with client.websocket_connect("/ws") as ws:
        result = d.run(client, ws, arm=HYBRID)
    assert not result["ok"] and result["error"] == "NO_PROGRESS", result


def test_a_third_round_of_the_same_cycle_gets_a_note_once(client, observation, monkeypatch, answer):
    # fix38-check-2, Preview resize arm B: [OK on the dialog, OK on its alert] eight times. Here:
    # File opens its menu, File closes it, from the same two screens each time. Advisory only
    # (Codex, fifth review): nothing is held back, and the same cycle is noted once.
    prompts = scripted_menus(monkeypatch, answer, ["File"] * 7 + ["Tools", "Adjust Size…"])
    d = HashedMenus(observation)
    with client.websocket_connect("/ws") as ws:
        result = d.run(client, ws, arm=HYBRID, max_steps=14)
    assert result["ok"] and d.adjusted, result
    assert [p["action"] for p in dispatched(d)].count("click") == 9  # every File was sent
    noted = [i for i, p in enumerate(prompts) if "were done twice in a row" in p]
    assert noted and noted[0] == 5  # after the fifth File, the third start of the cycle
    assert sum("were done twice in a row" in line for line in prompts[-1].splitlines()) == 1


def test_arm_a_never_checks_for_cycles():
    # Codex, fifth review: arm A's trees exist only for the safety gate.
    from handiwork_core.compiler.skill_compiler import Trace
    from handiwork_core.grounding.hybrid_grounder import Target
    from handiwork_core.runner import PURE, Run

    closed, opened_menu = settings(), settings(node(7, "AXStaticText", (400, 200, 80, 20), 0, value="open"))
    button = node(8, "AXButton", (400, 300, 80, 24), 0, title="File")
    click = {"action": "click", "label": "File"}
    trace = [Trace(dict(click), obs, Target(440, 312, button, "ax")) for obs in (closed, opened_menu) * 2]
    proposal = Trace(dict(click), closed, Target(440, 312, button, "ax"))
    for arm, expected in ((HYBRID, 2), (PURE, None)):
        run = Run(dict(arm=arm, task_id="t", max_steps=10), None, None, None)
        run.trace = trace
        assert run.cycle_length(proposal) == expected


class CountingMenus(HashedMenus):
    """Each time File opens, a counter on screen goes up: the cycle changes the screen."""

    def reset(self):
        super().reset()
        self.opened = 0

    def act(self, p):
        before = self.open
        done = super().act(p)
        if self.open == "File" and before is None:
            self.opened += 1
        return done

    def snapshot(self):
        obs = super().snapshot()
        counter = node(90, "AXStaticText", (-460, 150, 80, 20), 0, value=str(self.opened))
        obs["ax_tree_json"]["nodes"].append(counter)
        return obs


def test_a_cycle_that_changes_the_screen_is_not_held_back(client, observation, monkeypatch, answer):
    scripted_menus(monkeypatch, answer, ["File"] * 5 + ["Tools", "Adjust Size…"])
    d = CountingMenus(observation)
    with client.websocket_connect("/ws") as ws:
        result = d.run(client, ws, arm=HYBRID, max_steps=12)
    assert result["ok"] and d.adjusted, result
    assert d.opened == 3 and [p["action"] for p in dispatched(d)].count("click") == 7  # all five Files


def test_a_run_together_row_still_vetoes_the_tab_it_opened():
    # fix38-check-3, VS Code arm C: the Quick Open row's text runs the name and folder together,
    # so "target_module.py src/app/core" did not read it word for word; the click was bound to the
    # editor tab that opened under it, and both replays failed (HEAL_ACTION_CHANGED).
    from test_full35_replay import opened, vscode

    from handiwork_core.compiler.skill_compiler import Trace, compile_trace, text_reads_label
    from handiwork_core.grounding.hybrid_grounder import Target

    row = node(11, "AXStaticText", (219, 74, 588, 22), 0,
               value="target_module.pysrc/app/corefile results")
    before = vscode(node(10, "AXTextField", (220, 44, 586, 23), 0, title="Search files by name"), row)
    click = Trace({"action": "click", "label": "target_module.py src/app/core"}, before,
                  Target(460.8, 80.85, None, "vlm"))
    click.after = opened()
    skill, _ = compile_trace("t", "t", [click])
    assert (skill["steps"][0].get("ax_selector") or {}).get("role") != "AXRadioButton"
    assert text_reads_label("target_module.py src/app/core", row["value"])
    assert not text_reads_label("OK", "Look book")  # short labels still need whole words
    # Codex, fifth review: one word is not found inside another ("Export" in "Exported yesterday").
    assert not text_reads_label("Export", "Exported yesterday")
    assert text_reads_label("Export", "Export as CSV")
