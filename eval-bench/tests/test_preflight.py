"""The no-click preflight's comparison logic, with fixture data shaped like agent-core's
POST /api/observe summary, and the viewport-fit check used before real runs."""

from __future__ import annotations

import pytest
from fake_core import FakeCore

from drift_sandboxes.model import SandboxModel, load_spec, resolve_view
from harness.macos import MacOS
from harness.preflight import compare_layout, compare_targets, format_report, verdict, viewport_fit
from sim.render import SimScreen, ax_tree


def _summary(
    drift: str = "none", name_field: str = "title", frames: bool = False, screen: SimScreen | None = None
):
    """A /api/observe summary built from the simulated tree, exactly the fields agent-core returns."""
    screen = screen or SimScreen(name_field=name_field)
    view = resolve_view(load_spec("exporter"), drift)
    model = SandboxModel(view)
    obs = {
        "bundle_id": screen.bundle_id,
        "app_name": screen.app_name,
        "window_title": "Exporter sandbox",
        "window_frame": screen.window_frame,
        "ax_tree_json": ax_tree(model, screen, "u", 40, 2000),
    }
    core = FakeCore({"tasks": {}}, None)
    core.observe_frames = frames
    return core.summary(obs), view, model, screen


def _layout(model: SandboxModel, screen: SimScreen, **extra) -> dict:
    ox, oy = screen.web_origin
    return {
        "viewport_origin": {"x": ox, "y": oy},
        "viewport": {"w": 1200, "h": 800},
        "elements": model.layout(),
        **extra,
    }


def test_targets_found_with_names_in_title():
    summary, view, _, _ = _summary()
    rows = compare_targets(summary, view)
    by = {r["key"]: r for r in rows}
    assert [r["key"] for r in rows] == view["targets"]
    assert (
        by["btn-export"]["found"] and by["btn-export"]["role"] == "AXButton" and by["btn-export"]["role_ok"]
    )
    assert by["btn-export"]["name_field"] == "title"
    # the export panel is closed at load: its controls are legitimately absent
    assert not by["radio-csv"]["found"] and by["radio-csv"]["note"] == "not visible at page load"
    v = verdict(summary, rows, {"available": False, "reason": "x"})
    assert v["ok"] and v["targets_visible_at_load"] == 1 and v["name_fields"] == ["title"]


def test_names_in_description_are_reported_as_such():
    summary, view, _, _ = _summary(name_field="description")
    by = {r["key"]: r for r in compare_targets(summary, view)}
    assert by["btn-export"]["name_field"] == "description" and by["btn-export"]["title"] is None


def test_missing_and_wrong_role_targets_fail_the_verdict():
    summary, view, _, _ = _summary()
    for n in summary["interactive_sample"]:
        if n["identifier"] == "btn-export":
            n["role"] = "AXLink"
    rows = compare_targets(summary, view)
    assert rows[0]["role_ok"] is False
    assert verdict(summary, rows, {"available": False})["ok"] is False
    summary["interactive_sample"] = [
        n for n in summary["interactive_sample"] if n["identifier"] != "btn-export"
    ]
    summary["interactive_count"] = len(summary["interactive_sample"]) + 100  # the core cut the sample
    rows = compare_targets(summary, view)
    assert not rows[0]["found"] and "first" in rows[0]["note"]
    assert "MISSING" in format_report(
        "t", summary, rows, {"available": False, "reason": "r"}, verdict(summary, rows, {})
    )


def test_renamed_id_page_is_caught():
    """A preflight against a page whose ids differ from the spec (wrong drift) must not pass."""
    summary, _, _, _ = _summary(drift="renamed_id")
    view_none = resolve_view(load_spec("exporter"), "none")
    rows = compare_targets(summary, view_none)
    assert not rows[0]["found"]


def test_layout_offsets_need_frames_and_measure_them():
    summary, view, model, screen = _summary()
    cmp = compare_layout(summary, _layout(model, screen), view)
    assert cmp["available"] is False and "SCHEMA_REQUESTS" in cmp["reason"]
    summary, view, model, screen = _summary(frames=True)
    cmp = compare_layout(summary, _layout(model, screen), view)
    assert cmp["available"] and cmp["max_center_offset"] == 0 and cmp["trustworthy"]
    # the page thinks it sits 10 pt lower than it does (e.g. a bookmarks bar the estimate missed)
    lay = _layout(model, screen)
    lay["viewport_origin"]["y"] += 10
    cmp = compare_layout(summary, lay, view)
    row = next(r for r in cmp["elements"] if r["key"] == "btn-export")
    assert (row["dx"], row["dy"]) == (0, -10) and not cmp["trustworthy"]
    assert compare_layout(summary, None, view)["available"] is False


def test_viewport_fit():
    _, _, model, screen = _summary()
    ok = _layout(model, screen, stage={"x": 0, "y": 0, "w": 1200, "h": 800}, scale=1)
    assert viewport_fit(ok) == []
    # the integrator's case: 125 % zoom leaves a 1165 x 721 viewport and the moved toolbar at y 716-776
    moved = SandboxModel(resolve_view(load_spec("exporter"), "moved"))
    small = {
        "viewport": {"w": 1165, "h": 721},
        "elements": moved.layout(),
        "stage": {"x": 0, "y": 0, "w": 1200, "h": 800},
        "scale": 1,
    }
    problems = viewport_fit(small)
    assert any("stage" in p for p in problems) and any(p.startswith("btn-export at") for p in problems)
    # the page scaled itself to fit: stage and boxes are inside
    fitted = {
        "viewport": {"w": 1165, "h": 721},
        "scale": 0.901,
        "stage": {"x": 0, "y": 0, "w": 1081.2, "h": 720.8},
        "elements": {k: {c: v * 0.901 for c, v in r.items()} for k, r in moved.layout().items()},
    }
    assert viewport_fit(fitted) == []
    assert viewport_fit(None) == ["the page never reported its layout"]
    assert viewport_fit({"elements": {}}) == []  # nothing to compare against


def test_report_flags_fit_problems():
    summary, view, _, _ = _summary()
    rows = compare_targets(summary, view)
    v = verdict(summary, rows, {"available": False, "reason": "r"}, ["btn-export at (1040, 728) is outside"])
    assert v["ok"] is False and v["fits_viewport"] is False
    assert "off screen" in format_report("t", summary, rows, {"available": False, "reason": "r"}, v)


@pytest.mark.parametrize("close_tabs", [False, True])
def test_browser_is_opened_without_applescript(close_tabs):
    cmds: list[list[str]] = []
    mac = MacOS(run=lambda c: cmds.append(c) or "", close_tabs=close_tabs)
    mac.open_url("http://127.0.0.1:18431/exporter/?run=r", new_window=True)
    mac.open_url("http://127.0.0.1:18431/wizard/?run=s")
    mac.close_browser_tabs("run=r")
    assert cmds[0] == [
        "open",
        "-na",
        "Google Chrome",
        "--args",
        "--new-window",
        "http://127.0.0.1:18431/exporter/?run=r",
    ]
    assert cmds[1] == ["open", "-a", "Google Chrome", "http://127.0.0.1:18431/wizard/?run=s"]
    assert (len(cmds) == 3 and cmds[2][0] == "osascript") if close_tabs else len(cmds) == 2


def test_a_separate_profile_starts_the_browser_binary_and_never_uses_open():
    ran, spawned = [], []
    mac = MacOS(
        run=lambda c: ran.append(c) or "",
        profile_dir="/tmp/handiwork-profile",
        window=(40, 40, 1280, 900),
        spawn=spawned.append,
    )
    mac.open_url("http://127.0.0.1:18431/exporter/?run=r", new_window=True)
    mac.open_url("http://127.0.0.1:18431/wizard/?run=s")
    assert ran == []
    first, second = spawned
    assert first[0] == "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
    assert "--user-data-dir=/tmp/handiwork-profile" in first
    assert "--window-size=1280,900" in first and "--window-position=40,40" in first
    assert "--no-first-run" in first and "--new-window" in first
    assert first[-1].endswith("run=r")
    assert "--new-window" not in second and second[-1].endswith("run=s")
