"""analyze.py on a small hand-built runs.jsonl: charts are written, numbers are right, modes never mix."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

import analyze

FIX = Path(__file__).parent / "fixtures"


def _args(tmp_path: Path, rows: Path | None = None, *extra: str) -> list[str]:
    return [
        "--rows",
        str(rows or FIX / "runs_small.jsonl"),
        "--meta",
        str(FIX / "runs_small_meta.jsonl"),
        "--heal-checks",
        str(FIX / "heal_checks_small.jsonl"),
        "--out",
        str(tmp_path / "report"),
        *extra,
    ]


@pytest.fixture(scope="module")
def report(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("analyze")
    assert analyze.main(_args(tmp)) == 0
    return tmp / "report"


def test_all_charts_and_tables_are_written(report):
    for stem in ("1_latency", "2_pareto", "3_drift_recovery", "4_selector_heatmap"):
        for ext in ("png", "svg"):
            p = report / f"{stem}.{ext}"
            assert p.exists() and p.stat().st_size > 5000, p
    assert (report / "results_table.md").exists() and (report / "results_table.tex").exists()


def test_simulated_charts_are_watermarked(report):
    for stem in ("1_latency", "2_pareto", "3_drift_recovery", "4_selector_heatmap"):
        assert "SIMULATED" in (report / f"{stem}.svg").read_text()
    assert "Simulated interface with scripted model" in (report / "results_table.md").read_text()


def test_table_numbers(report):
    s = json.loads((report / "summary.json").read_text())
    t = {row["condition"]: row for row in s["table"]}
    assert t["A"]["n"] == 4 and t["A"]["success_rate"] == 0.75
    assert t["A"]["latency_median_ms"] == 1100.0  # median of 1000, 1200, 1100, 900
    assert "click_error_median_px" not in t["A"]  # uncalibrated raw trace metric
    assert t["B"]["success_rate"] == 1.0 and t["B"]["latency_median_ms"] == 2050.0
    assert t["C cold"]["latency_median_ms"] == 2600.0 and t["C warm"]["latency_median_ms"] == 110.0
    assert t["C warm"]["vlm_calls_mean"] == 0 and t["C warm"]["cost_mean_usd"] == 0
    # arm C run 3 main grid only: moved, popup, renamed_id, combined (ablation rows excluded)
    assert t["C drifted"]["n"] == 4 and t["C drifted"]["success_rate"] == 0.75
    md = (report / "results_table.md").read_text()
    assert "| Arm A  Pure VLM (runs 1-2) | 4 | 75% [" in md and "1100 ms [" in md
    tex = (report / "results_table.tex").read_text()
    assert "\\toprule" in tex and "75\\%" in tex


def test_drift_recovery_categories(report):
    rec = json.loads((report / "summary.json").read_text())["drift_recovery"]
    assert rec["moved"]["counts"]["no_call"] == 1 and rec["moved"]["n"] == 1  # ablation rows excluded
    assert rec["popup"]["counts"]["unverified"] == 1  # 1 call, verify replay needed only the popup dismissal
    assert rec["renamed_id"]["counts"]["unverified"] == 1
    assert rec["combined"]["counts"]["failed"] == 1
    assert rec["renamed"]["n"] == 0


def test_heatmap_cells(report):
    heat = json.loads((report / "summary.json").read_text())["heatmap"]
    assert heat["no_heal"]["moved|relative_xy"] == {
        "n": 1,
        "k": 0,
        "silent": 0,
        "known": 0,
        "resolved_by": {},
    }
    assert heat["no_heal"]["moved|ax"] == {"n": 1, "k": 1, "silent": 0, "known": 0, "resolved_by": {}}
    assert heat["heal"]["moved|ax"] == {"n": 1, "k": 1, "silent": 0, "known": 0, "resolved_by": {}}
    assert "moved|ax+phash+relative_xy" not in heat["heal"]


def test_mixing_sim_and_real_is_refused(tmp_path, capsys):
    lines = (FIX / "runs_small.jsonl").read_text().splitlines()
    real = json.loads(lines[0])
    real["mode"] = "real"
    mixed = tmp_path / "mixed.jsonl"
    mixed.write_text("\n".join([*lines, json.dumps(real)]) + "\n")
    assert analyze.main(_args(tmp_path, mixed)) == 2
    assert "REFUSED" in capsys.readouterr().err
    assert not (tmp_path / "report").exists()
    # choosing one mode explicitly reports only those rows, never both
    assert analyze.main(_args(tmp_path, mixed, "--mode", "real")) == 0
    s = json.loads((tmp_path / "report" / "summary.json").read_text())
    assert s["mode"] == "real" and s["rows"] == 1
    assert "SIMULATED" not in (tmp_path / "report" / "1_latency.svg").read_text()


def test_rows_without_mode_are_refused(tmp_path):
    lines = (FIX / "runs_small.jsonl").read_text().splitlines()
    r = json.loads(lines[0])
    del r["mode"]
    p = tmp_path / "nomode.jsonl"
    p.write_text(json.dumps(r) + "\n")
    assert analyze.main(_args(tmp_path, p)) == 2


def test_zero_cost_rows_use_labelled_reference_price(tmp_path):
    lines = [json.loads(x) for x in (FIX / "runs_small.jsonl").read_text().splitlines()]
    for r in lines:
        r["estimated_cost_usd"] = 0.0
    p = tmp_path / "free.jsonl"
    p.write_text("".join(json.dumps(r) + "\n" for r in lines))
    assert analyze.main(_args(tmp_path, p)) == 0
    s = json.loads((tmp_path / "report" / "summary.json").read_text())
    assert s["reference_price"] is None
    a = next(t for t in s["table"] if t["condition"] == "A")
    assert a["cost_mean_usd"] == 0
    assert "Free provider" in (tmp_path / "report" / "2_pareto.svg").read_text()
    shutil.rmtree(tmp_path / "report")


def _with_agent_ok(tmp_path: Path) -> Path:
    rows = [json.loads(x) for x in (FIX / "runs_small.jsonl").read_text().splitlines()]
    for r in rows:
        r["agent_ok"] = True  # the agent claimed success every time
    p = tmp_path / "claims.jsonl"
    p.write_text("".join(json.dumps(r) + "\n" for r in rows))
    return p


def test_silent_failures_are_counted_everywhere(tmp_path):
    assert analyze.main(_args(tmp_path, _with_agent_ok(tmp_path))) == 0
    report = tmp_path / "report"
    s = json.loads((report / "summary.json").read_text())
    # fixture failures: arm A t2 run 2, arm C combined run 3, arm C moved relative_xy ablation
    assert s["silent_failures"]["silent_failures"] == 3
    assert s["silent_failures"]["by_arm"]["arm_a_pure_vlm"]["silent_failures"] == 1
    t = {row["condition"]: row for row in s["table"]}
    assert t["A"]["silent_failures"] == 1 and t["A"]["silent_rate"] == 0.25
    md = (report / "results_table.md").read_text()
    assert "Silent failures" in md and "| 1 (25%) |" in md and "0/1), 1 silent" in md
    assert "Silent fail." in (report / "results_table.tex").read_text()
    assert s["heatmap"]["no_heal"]["moved|relative_xy"]["silent"] == 1
    assert "1 silent" in (report / "4_selector_heatmap.svg").read_text()
    for ext in ("png", "svg"):
        assert (report / f"5_silent_failures.{ext}").stat().st_size > 5000


def test_no_silent_failures_still_draws_chart_five(report):
    svg = (report / "5_silent_failures.svg").read_text()
    assert "No arm C" in svg and "SIMULATED" in svg


def test_results_dir_shortcut(tmp_path):
    d = tmp_path / "res"
    d.mkdir()
    shutil.copy(FIX / "runs_small.jsonl", d / "runs.jsonl")
    shutil.copy(FIX / "runs_small_meta.jsonl", d / "runs_meta.jsonl")
    shutil.copy(FIX / "heal_checks_small.jsonl", d / "heal_checks.jsonl")
    assert analyze.main(["--results-dir", str(d)]) == 0
    assert (d / "report" / "5_silent_failures.png").exists() and (d / "report" / "summary.json").exists()


def test_sim_latency_chart_makes_no_speedup_claim(report, tmp_path):
    assert "faster" not in (report / "1_latency.svg").read_text()
    lines = (FIX / "runs_small.jsonl").read_text().splitlines()
    real = tmp_path / "real.jsonl"
    real.write_text("".join(json.dumps({**json.loads(x), "mode": "real"}) + "\n" for x in lines))
    assert analyze.main(_args(tmp_path, real)) == 0
    assert "faster" not in (tmp_path / "report" / "1_latency.svg").read_text()
    real.write_text(
        "".join(
            json.dumps({**json.loads(x), "mode": "real", "provider": "local", "model": "fixture"}) + "\n"
            for x in lines
        )
    )
    assert analyze.main(_args(tmp_path, real)) == 0
    assert "faster" in (tmp_path / "report" / "1_latency.svg").read_text()


def test_run_four_rows_feed_the_verify_group(tmp_path):
    rows = [json.loads(x) for x in (FIX / "runs_small.jsonl").read_text().splitlines()]
    popup = next(r for r in rows if r["drift_type"] == "popup")
    rows.append({**popup, "run_index": 4, "purpose": "verify", "run_id": "run-fixture-v1", "vlm_calls": 1})
    p = tmp_path / "with4.jsonl"
    p.write_text("".join(json.dumps(r) + "\n" for r in rows))
    assert analyze.main(_args(tmp_path, p)) == 0
    s = json.loads((tmp_path / "report" / "summary.json").read_text())
    t = {row["condition"]: row for row in s["table"]}
    assert t["C verify"]["n"] == 1 and t["C drifted"]["n"] == 4  # run 4 is not mixed into run 3


def test_clean_replay_needs_linked_same_skill_and_zero_calls():
    third = dict(
        run_index=3,
        arm=analyze.ARM_C,
        task_id="task",
        run_id="three",
        skill_id="s",
        session="session",
        drift_type="popup",
        trial=1,
        success=True,
        heals=1,
        vlm_calls=2,
    )
    fourth = third | dict(run_index=4, run_id="four", purpose="verify", agent_ok=True, vlm_calls=0)
    checks = {"three": {"verify_run_id": "four"}}

    def classify(verify, links):
        return analyze.drift_outcome(third, analyze.verify_links([third, verify], links).get("three"))

    assert classify(fourth, checks) == "healed_clean"
    assert classify(fourth | {"skill_id": "other"}, checks) == "unverified"
    assert classify(fourth | {"vlm_calls": 1}, checks) == "unverified"
    assert classify(fourth, {}) == "unverified"
