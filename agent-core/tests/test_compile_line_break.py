"""Codex's review of the typed line-break work, findings 9 and 10: the compiler and a trailing Return.

"00:00:04.000\\n" typed into Shotcut's position field commits 00:00:04.000. Learning compared the
field's value with the typed text literally, so it learned no whole-field edit (the replay then
skipped select-all and the value check), and a parameter named "position" never matched the text.
"""

from test_full35_replay import node
from test_typed_keys import nodes_of, player

from handiwork_core.compiler.skill_compiler import (
    Trace,
    bind_parameters,
    bind_text,
    compile_trace,
    single_line_holds,
    whole_field_selector,
)
from handiwork_core.grounding.hybrid_grounder import Target

TYPED = "00:00:04.000\n"


def typing(before, after, text=TYPED):
    action = {"step_id": "s1", "action": "type", "text": text, "modifiers": [], "label": "type"}
    return Trace(action, before, Target(), after=after)


def test_a_single_line_field_holds_text_whose_line_break_was_a_return():
    assert single_line_holds("00:00:04.000", TYPED)
    assert single_line_holds("00:00:04.000", "00:00:04.000\r\n")
    assert single_line_holds("00:00:04.000", "00:00:04.000")
    assert not single_line_holds("00:00:10.000", TYPED)
    assert not single_line_holds("00:00:04.000\n", "00:00:04.000")
    assert not single_line_holds("x", None)


def test_a_typed_position_ending_in_a_line_break_is_learned_as_a_whole_field_edit():
    before, after = player(value="00:00:10.000"), player(value="00:00:04.000")
    selector = whole_field_selector(typing(before, after))
    assert selector and selector["role"] == "AXTextField"
    assert selector["ancestor_roles"][0] == "AXIncrementor"
    assert selector["ancestor_titles"][0] == "Current position"
    # Without the line break too, and for a plain focused text field.
    assert whole_field_selector(typing(before, after, "00:00:04.000")) == selector
    plain_before, plain_after = player("field", "00:00:10.000"), player("field", "00:00:04.000")
    assert whole_field_selector(typing(plain_before, plain_after))["role"] == "AXTextField"
    # A value that is not the typed text is no evidence.
    assert whole_field_selector(typing(before, player(value="00:00:10.000"))) is None
    # The focused spin box names its field even when the value did not change (the position was
    # already 00:00:04.000), where a search for the one changed field finds nothing.
    same = player(value="00:00:04.000")
    assert whole_field_selector(typing(same, player(value="00:00:04.000"))) == selector


def text_area(value, focused=True):
    tree = [
        node(0, "AXWindow", (0, 0, 800, 600), title="Notes"),
        node(1, "AXTextArea", (10, 40, 700, 400), 0, value=value, focused=focused),
    ]
    return {"bundle_id": "com.example.Notes", "app_name": "Notes", "window_title": "Notes",
            "window_frame": {"x": 0, "y": 0, "w": 800, "h": 600},
            "ax_tree_json": {"bundle_id": "com.example.Notes", "nodes": tree, "truncated": False}}


def test_a_text_area_is_never_a_whole_field_edit():
    assert whole_field_selector(typing(text_area(""), text_area("two\nlines"), "two\nlines\n")) is None
    assert whole_field_selector(typing(text_area(""), text_area("two\nlines\n"), "two\nlines\n")) is None


def compiled_type(text, parameters=None):
    before, after = player(value="00:00:10.000"), player(value=text.rstrip("\r\n") or "00:00:10.000")
    skill, defaults = compile_trace("trim", "Trim the clip to 00:00:04.000", [typing(before, after, text)],
                                    parameters=parameters)
    step = next(s for s in skill["steps"] if s["action"] == "type")
    return skill, step, defaults


def test_the_value_is_the_parameter_and_its_return_stays_in_the_step():
    skill, step, defaults = compiled_type(TYPED, {"position": "00:00:04.000"})
    assert step["text"] == "{{position}}\n" and defaults == {"position": "00:00:04.000"}
    assert bind_text(step, {"position": "00:00:07.000"})["text"] == "00:00:07.000\n"
    # Bound from a new request's wording, the Return is kept.
    values = bind_parameters(skill, defaults, "Trim the clip to 00:00:07.000")
    assert values == {"position": "00:00:07.000"}
    assert bind_text(step, values)["text"] == "00:00:07.000\n"


def test_a_generated_parameter_leaves_the_return_out_too():
    skill, step, defaults = compiled_type("00:00:04.000\r\n")
    assert step["text"] == "{{text}}\r\n" and defaults == {"text": "00:00:04.000"}
    values = bind_parameters(skill, defaults, "Trim the clip to 00:00:07.000")
    assert bind_text(step, values)["text"] == "00:00:07.000\r\n"


def test_text_that_is_only_a_line_break_is_kept_as_it_is():
    _, step, defaults = compiled_type("\n")
    assert step["text"] == "\n" and defaults == {}
    assert bind_text(step, {})["text"] == "\n"


def test_text_without_a_line_break_is_parameterized_as_before():
    _, step, defaults = compiled_type("00:00:04.000", {"position": "00:00:04.000"})
    assert step["text"] == "{{position}}" and defaults == {"position": "00:00:04.000"}


def test_the_learned_spin_box_field_is_found_again_at_replay():
    before, after = player(value="00:00:10.000"), player(value="00:00:04.000")
    selector = whole_field_selector(typing(before, after))
    from types import SimpleNamespace

    from handiwork_core.compiler.skill_executor import SkillExecutor

    executor = SkillExecutor(SimpleNamespace(obs=player(value="00:00:00.000")), {}, {}, "trim")
    assert executor.focused_field(selector) is nodes_of(executor.run.obs)[2]


# --- Codex's second review ---------------------------------------------------------------------


def test_a_return_alone_is_not_a_whole_field_edit():
    empty_before, empty_after = player(value=""), player(value="")
    assert whole_field_selector(typing(empty_before, empty_after, "\n")) is None


def test_a_parameter_given_with_its_line_break_keeps_the_return_when_rebound():
    skill, step, defaults = compiled_type(TYPED, {"position": "00:00:04.000\n"})
    assert step["text"] == "{{position}}\n" and defaults == {"position": "00:00:04.000"}
    assert bind_text(step, {"position": "00:00:07.000"})["text"] == "00:00:07.000\n"
    # A value that brings its own line break does not press Return twice.
    assert bind_text(step, {"position": "00:00:07.000\n"})["text"] == "00:00:07.000\n"
    assert bind_text({"action": "type", "text": "{{name}}"}, {"name": "a\n"})["text"] == "a\n"


# --- Codex's third review ----------------------------------------------------------------------


def test_a_supplied_line_break_is_not_added_to_a_step_recorded_without_one():
    _, step, defaults = compiled_type("draft", {"name": "draft\n"})
    assert step["text"] != "{{name}}"
    assert bind_text(step, defaults)["text"] == "draft"


def test_learning_does_not_take_another_spin_box_s_field_for_the_one_typed_into():
    before = player(value="00:00:10.000")
    nodes_of(before)[2]["identifier"] = "TimeSpinBox.TimeSpinBoxLineEdit"
    after = player(value="00:00:04.000")
    nodes_of(after)[1]["title"] = "Duration"  # Current position is gone; Duration has the same child
    nodes_of(after)[2]["identifier"] = "TimeSpinBox.TimeSpinBoxLineEdit"
    assert whole_field_selector(typing(before, after)) is None


def test_a_focused_spin_box_in_a_cut_tree_is_no_whole_field_evidence():
    before, after = player(value="00:00:10.000"), player(value="00:00:04.000")
    before["ax_tree_json"]["truncated"] = True
    assert whole_field_selector(typing(before, after)) is None


def test_a_cut_tree_with_no_focused_field_is_no_whole_field_evidence():
    before, after = player("window", value="00:00:10.000"), player("field", value="00:00:04.000")
    before["ax_tree_json"]["truncated"] = True
    assert whole_field_selector(typing(before, after)) is None


def test_no_tree_before_typing_is_no_whole_field_evidence():
    after = player("field", value="00:00:04.000")
    assert whole_field_selector(typing(player() | {"ax_tree_json": None}, after)) is None
