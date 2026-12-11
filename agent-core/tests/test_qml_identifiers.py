"""Qt Quick's generated identifiers ("TextField_QMLTYPE_50") name no control: the counter changes
between launches, and without it every Shotcut text field shares one name. The daemon drops them;
a selector stored with one by an older build must not match or vouch for a control by it."""

from test_full35_replay import node

from handiwork_core.compiler.skill_executor import field_identity, match_ax, repair_identity
from handiwork_core.grounding.hybrid_grounder import selector_candidates, stable_identifier

WINDOW = {"x": 0, "y": 30, "w": 1024, "h": 680}


def shotcut(*extra):
    """Shotcut's Filters panel as the daemon now sends it: QML fields without identifiers."""
    tree = [node(0, "AXWindow", (0, 30, 1024, 680), title="Untitled - Automatic - Shotcut"), *extra]
    return {"bundle_id": "com.Meltytech.Shotcut", "window_frame": WINDOW, "ax_tree_json": {"nodes": tree}}


SEARCH = node(1, "AXTextField", (8, 170, 337, 24), 0, description="search")
DURATION = node(2, "AXTextField", (65, 343, 120, 24), 0)
OTHER = node(3, "AXTextField", (65, 383, 120, 24), 0)


def test_generated_identifiers_are_no_identity():
    for generated in ("TextField_QMLTYPE_50", "ScrollView_QMLTYPE_53.ToolButton_QMLTYPE_7", "Button_QMLTYPE"):
        assert stable_identifier(generated) is None
    spin = "QApplication.MainWindow.centralWidget.Player.DockToolBar.TimeSpinBox"
    for kept in (spin, "btn-export", "_NS:42"):
        assert stable_identifier(kept) == kept
    assert stable_identifier(None) is None and stable_identifier("") is None


def test_a_stored_generated_identifier_neither_blocks_nor_decides_a_match():
    obs = shotcut(SEARCH, DURATION, OTHER)
    # An older build stored the field with its launch's counter; the field still matches by place.
    stored = {"role": "AXTextField", "identifier": "TextField_QMLTYPE_50", "index": 1}
    assert match_ax(stored, obs) is DURATION
    # A selector named "search" never lands on the one other field left (Codex: with the counter
    # dropped, a singleton identifier match skipped the name check).
    named = {"role": "AXTextField", "identifier": "TextField_QMLTYPE_7", "description": "search", "index": 0}
    assert match_ax(named, shotcut(DURATION)) is None
    assert selector_candidates(named, obs) == [SEARCH]


def test_a_nameless_qml_field_is_not_vouched_for_by_its_generated_identifier():
    stored = {"role": "AXTextField", "identifier": "TextField_QMLTYPE", "page": False}
    twin = dict(OTHER, identifier="TextField_QMLTYPE")
    assert not field_identity(stored, twin)  # nameless: nothing says it is the stored field
    assert not repair_identity(stored, twin, shotcut(DURATION, twin), None)
    # A real identifier still is a nameless field's identity.
    real = {"role": "AXTextField", "identifier": "input-duration", "page": False}
    assert field_identity(real, dict(OTHER, identifier="input-duration"))
    assert not field_identity(real, dict(OTHER, identifier="input-other"))


def test_a_replay_types_into_the_qml_field_it_just_clicked():
    """No element of a Qt Quick panel reports focus; the field the replay clicked stands in."""
    from types import SimpleNamespace

    import pytest

    from handiwork_core.compiler.skill_compiler import selector_for
    from handiwork_core.compiler.skill_executor import SkillExecutor
    from handiwork_core.contracts import CoreError

    window = node(0, "AXWindow", (0, 30, 1024, 680), title="Untitled - Automatic - Shotcut")
    window["focused"] = True  # Shotcut names its window as focused
    duration = dict(DURATION, value="00:00:01.000")
    obs = {"bundle_id": "com.Meltytech.Shotcut", "window_frame": WINDOW,
           "ax_tree_json": {"nodes": [window, SEARCH, duration]}}
    selector = selector_for(duration, obs)
    executor = SkillExecutor(SimpleNamespace(obs=obs), {}, {}, "task")
    with pytest.raises(CoreError, match="FOCUS_CHANGED"):
        executor.focused_field(selector)  # nothing clicked yet
    executor.last_field = ({"step_id": "s8", "ax_selector": selector_for(SEARCH, obs)}, 0)
    with pytest.raises(CoreError, match="FOCUS_CHANGED"):
        executor.focused_field(selector)  # the replay clicked another field
    executor.last_field = ({"step_id": "s8", "ax_selector": selector}, 0)
    assert executor.focused_field(selector) is duration
    # Where the app does report a focused field, that report decides.
    focused_search = dict(SEARCH, focused=True)
    obs["ax_tree_json"]["nodes"] = [window, focused_search, duration]
    with pytest.raises(CoreError, match="FOCUS_CHANGED"):
        executor.focused_field(selector)
