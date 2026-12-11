"""Row validation against eval_row, success decisions, click error, mock script and request shapes."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from drift_sandboxes.model import expected_state, load_spec
from harness.metrics import build_row, click_error_px, is_silent_failure, sandbox_success, state_diff
from harness.mock_script import build_mock_script
from harness.paths import SCHEMAS_DIR
from harness.schemas import mock_script_problems, row_problems, run_result_problems

FIX = SCHEMAS_DIR / "fixtures"
LOCAL = Path(__file__).parent / "fixtures"


def _result(ok: bool = True, **tel) -> dict:
    return {
        "run_id": "core-1",
        "arm": "arm_b_hybrid_ax_vlm",
        "task_id": "t",
        "ok": ok,
        "steps": [],
        "telemetry": {
            "vlm_calls": 3,
            "input_tokens": 300,
            "output_tokens": 30,
            "cost_usd": 0.01,
            "total_latency_ms": 1234.5,
            "model_used": "m",
            **tel,
        },
    }


def test_shared_fixture_row_and_result_validate():
    runs = json.loads((FIX / "run_examples.json").read_text())
    assert row_problems(runs["eval_row"]) == []
    assert run_result_problems(runs["run_result"]) == []


def test_build_row_validates_and_copies_telemetry():
    row = build_row(
        task_id="t",
        category="drift",
        arm="arm_b_hybrid_ax_vlm",
        run_index=1,
        drift_type="none",
        selector_signals=None,
        trial=0,
        success=True,
        click_error=2.5,
        result=_result(heals=1, healed_automatically=True),
        mode="sim",
        run_id="run-1",
        error=None,
        wall_ms=99,
    )
    assert row_problems(row) == []
    assert row["total_latency_ms"] == 1234.5 and row["vlm_calls"] == 3 and row["heals"] == 1
    assert row["estimated_cost_usd"] == 0.01 and row["model"] == "m" and row["mode"] == "sim"


def test_build_row_without_result_retains_unknown_usage():
    row = build_row(
        task_id="t",
        category="native",
        arm="arm_a_pure_vlm",
        run_index=2,
        drift_type="none",
        selector_signals=None,
        trial=1,
        success=False,
        click_error=None,
        result=None,
        mode="real",
        run_id="run-2",
        error="core HTTP 500",
        wall_ms=42.0,
    )
    assert row["total_latency_ms"] is None and row["vlm_calls"] is None and row["error"] == "core HTTP 500"


@pytest.mark.parametrize(
    "bad",
    [
        {"run_index": 5},
        {"mode": "simulated"},
        {"arm": "arm_d"},
        {"vlm_calls": -1},
        {"drift_type": "rotated"},
        {"extra_field": 1},
    ],
)
def test_invalid_rows_are_rejected(bad):
    row = json.loads((FIX / "run_examples.json").read_text())["eval_row"]
    assert row_problems({**row, **bad})


def test_build_row_refuses_to_emit_an_invalid_row():
    with pytest.raises(ValueError, match="eval_row"):
        build_row(
            task_id="t",
            category="drift",
            arm="arm_a_pure_vlm",
            run_index=5,
            drift_type="none",
            selector_signals=None,
            trial=0,
            success=True,
            click_error=None,
            result=_result(),
            mode="sim",
            run_id="r",
            error=None,
            wall_ms=1,
        )


def test_fixture_rows_for_analysis_validate():
    for line in (LOCAL / "runs_small.jsonl").read_text().splitlines():
        assert row_problems(json.loads(line)) == []


def test_success_is_the_app_state_not_the_agent_claim():
    exp = expected_state(load_spec("exporter"))
    assert exp == {"format": "csv", "filename": "q3_report", "exported": True}
    record = {"submitted": True, "history": [{"state": exp}, {"challenge": "final", "state": exp}]}
    ok, ev = sandbox_success(exp, {**record, "found": True, "state": {**exp, "panel_open": True}})
    assert ok and ev["diff"] == {}
    ok, ev = sandbox_success(exp, {**record, "state": {**exp, "filename": "q3_reprot"}})
    assert not ok and ev["diff"] == {"filename": ("q3_report", "q3_reprot")}
    ok, ev = sandbox_success(exp, None)  # agent may say ok, but the page never beaconed
    assert not ok and "no beacon" in ev["reason"]
    assert state_diff({"a": 1}, {"a": 1}) == {}


def test_click_error_alignment_with_popup_dismissal():
    layout = {
        "viewport_origin": {"x": 100, "y": 180},
        "elements": {
            "a": {"x": 0, "y": 0, "w": 20, "h": 20},
            "b": {"x": 100, "y": 0, "w": 20, "h": 20},
            "ok": {"x": 50, "y": 300, "w": 20, "h": 20},
        },
    }
    steps = [
        {"action": "click", "x": 113, "y": 190},  # a center (110,190) -> 3
        {"action": "click", "x": 160, "y": 490},  # popup ok center (160,490) -> 0
        {"action": "type", "x": None, "y": None},
        {"action": "click", "x": 210, "y": 194},  # b center (210,190) -> 4
    ]
    assert click_error_px(steps, layout, ["a", "b"], ["ok"]) == pytest.approx(7 / 3, abs=1e-3)
    assert click_error_px([], layout, ["a"]) is None
    assert click_error_px(steps, None, ["a"]) is None
    # extra clicks after the last target are measured against the last target
    assert click_error_px(
        [{"action": "click", "x": 110, "y": 190}, {"action": "click", "x": 110, "y": 200}], layout, ["a"]
    ) == pytest.approx(5.0)


def test_mock_script_is_valid_and_covers_every_sandbox():
    script = build_mock_script(
        aliases={"sandbox_exporter_export_csv": ["sandbox_exporter_export_csv__l0001"]}
    )
    assert mock_script_problems(script) == []
    assert len(script["tasks"]) == 6
    ex = script["tasks"]["sandbox_exporter_export_csv"]
    assert ex["steps"][0]["target"] == {"identifier": "btn-export", "title": "Export", "role": "AXButton"}
    assert ex["steps"][3] == {"action": "type", "text": "q3_report", "label": "Type the file name"}
    assert ex["dismiss"][0]["identifier"] == "btn-cookies-reject"
    assert script["tasks"]["sandbox_exporter_export_csv__l0001"] == ex


def test_rows_carry_purpose_allow_heal_agent_ok_and_price_flag():
    row = build_row(
        task_id="t",
        category="drift",
        arm="arm_c_compiled_self_heal",
        run_index=4,
        drift_type="popup",
        selector_signals=["ax"],
        trial=0,
        success=False,
        click_error=None,
        result=_result(price_unknown=True),
        mode="sim",
        run_id="run-9",
        error=None,
        wall_ms=1,
        purpose="verify",
        allow_heal=True,
        agent_ok=True,
    )
    assert row_problems(row) == []
    assert (row["purpose"], row["allow_heal"], row["agent_ok"], row["price_unknown"]) == (
        "verify",
        True,
        True,
        True,
    )
    assert is_silent_failure(row)
    assert not is_silent_failure({**row, "success": True})
    assert not is_silent_failure({**row, "agent_ok": None})
