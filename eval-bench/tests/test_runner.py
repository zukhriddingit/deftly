"""Dry runs of runner.py in sim mode against tests/fake_core.py, launched exactly like the real core
(as a subprocess reading HANDIWORK_PORT, HANDIWORK_MOCK_SCRIPT, HANDIWORK_DB_PATH). No agent-core needed.
The fake core validates every run request against run.schema.json, so these tests also prove the
harness sends schema-valid requests (run_id, persist_heal, ...)."""

from __future__ import annotations

import json
import shlex
import sys
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

import runner
from harness.schemas import ALL_SIGNALS, row_problems
from harness.tasks import load_tasks

FAKE = Path(__file__).parent / "fake_core.py"
CORE_CMD = shlex.join([sys.executable, str(FAKE)])  # the repo path contains spaces
EXPORTER = "sandbox_exporter_export_csv"


def _read(path: Path) -> list[dict]:
    return [json.loads(x) for x in path.read_text().splitlines()] if path.exists() else []


async def _run(tmp_path: Path, *extra: str) -> tuple[int, Path]:
    out = tmp_path / "results"
    code = await runner.amain(
        [
            "--mode",
            "sim",
            "--core-cmd",
            CORE_CMD,
            "--results-dir",
            str(out),
            "--sandbox-port",
            "0",
            "--core-start-timeout-s",
            "30",
            *extra,
        ]
    )
    return code, out


def _session(out: Path) -> dict:
    return json.loads(next((out / "sessions").glob("*.json")).read_text())


def test_plan_counts():
    tasks = [t for t in load_tasks() if t.category == "drift"]
    cells = runner.plan_cells(tasks, list(runner.ARMS), trials=2, drift_types=None, ablate=False)
    rows = [c for c in cells if c.log_row]
    # per task and trial: arms A and B 2 + 5 runs each, arm C 2 + 5 runs; arm C also needs 4 setup compiles
    assert len(rows) == 5 * 2 * 21 and len(cells) - len(rows) == 5 * 2 * 4
    c_runs = [c for c in rows if c.arm == runner.ARM_C]
    assert {c.run_index for c in c_runs} == {1, 2, 3}
    assert all(c.selector_signals == ALL_SIGNALS and c.allow_heal and c.persist_heal for c in c_runs)
    abl = runner.plan_cells(tasks[:1], [runner.ARM_C], 1, ["moved", "popup"], ablate=True)
    ablation = [c for c in abl if c.purpose == "ablation"]
    # Every nonpersisting signal/heal combination shares the same compile.
    assert len(ablation) == 2 * 8
    # ablation shares the main lineage (no setup compiles) and never persists a heal
    main = abl[0].lineage
    assert all(c.lineage == main and c.persist_heal is False for c in ablation)
    order = [c.purpose for c in abl]
    assert order[:2] == ["main", "main"] and order[2 : 2 + 16] == ["ablation"] * 16
    assert [c.purpose for c in abl[18:]] == ["main", "setup", "main"]
    assert len({c.lineage for c in abl}) == 2 and sum(c.purpose == "setup" for c in abl) == 1


def test_full_plan_size():
    tasks = [t for t in load_tasks() if t.category == "drift"]
    cells = runner.plan_cells(tasks, list(runner.ARMS), trials=2, drift_types=None, ablate=True)
    assert len(cells) == 650  # was 950 when every ablation cell needed its own compile


async def test_sim_dry_run_end_to_end(tmp_path):
    code, out = await _run(tmp_path, "--tasks", EXPORTER, "--drift-types", "moved,popup")
    assert code == 0
    rows = _read(out / "runs.jsonl")
    assert all(row_problems(r) == [] for r in rows)
    by = {(r["arm"], r["run_index"], r["drift_type"]): r for r in rows}
    # 3 arms x (run 1, run 2, run 3 moved, run 3 popup), plus run 4 after the popup heal
    assert len(rows) == 3 * 4 + 1 and (runner.ARM_C, 4, "popup") in by
    assert all(r["mode"] == "sim" and r["task_id"] == EXPORTER for r in rows)
    assert all(r["success"] for r in rows), [
        (r["arm"], r["run_index"], r["drift_type"], r["error"]) for r in rows
    ]
    assert all(r["agent_ok"] is True and r["purpose"] in ("main", "verify") for r in rows)
    assert by[(runner.ARM_C, 4, "popup")]["purpose"] == "verify"
    assert (
        by[(runner.ARM_A, 1, "none")]["allow_heal"] is None and by[(runner.ARM_C, 3, "moved")]["allow_heal"]
    )
    cold, warm = by[(runner.ARM_C, 1, "none")], by[(runner.ARM_C, 2, "none")]
    assert cold["vlm_calls"] > 0 and warm["vlm_calls"] == 0  # compile once, replay for free
    assert (
        by[(runner.ARM_C, 3, "popup")]["heals"] >= 1
        and by[(runner.ARM_C, 3, "popup")]["healed_automatically"]
    )
    assert (
        by[(runner.ARM_A, 1, "none")]["click_error_px"] > 0 == by[(runner.ARM_B, 1, "none")]["click_error_px"]
    )
    meta = _read(out / "runs_meta.jsonl")
    assert {m["purpose"] for m in meta} >= {"main", "setup", "verify"}
    assert all(m["submissions"] == 1 and m["end_state_matches"] for m in meta)
    assert all(m["core_run_id"] == m["run_id"] for m in meta)  # run_id sent and echoed
    assert len(_read(out / "heal_checks.jsonl")) == 1
    session = _session(out)
    assert session["sim_protocol_violations"] == [] and session["isolation"] == "reset"
    assert session["core_starts"] == 1 and session["resets"] == 2  # main lineage + the popup lineage
    assert session["rows"] == 13 and session["skipped_runs"] == [] and session["run_id_mismatches"] == 0
    assert session["health_problems"] == [] and session["elapsed_s"] > 0
    traces = list((out / "traces").glob("*/*.json"))
    assert len(traces) == len(meta)
    # appends, never overwrites
    code, out = await _run(tmp_path, "--tasks", EXPORTER, "--arms", "b", "--drift-types", "moved")
    assert len(_read(out / "runs.jsonl")) == 13 + 3


async def test_ablation_does_not_alter_the_skill(tmp_path):
    """renamed_id ablation cells heal by relocating targets (new ids). With persist_heal=false the stored
    skill keeps the original ids, so the main moved run 3 that follows still replays with 0 calls."""
    code, out = await _run(
        tmp_path,
        "--tasks",
        EXPORTER,
        "--arms",
        "c",
        "--drift-types",
        "renamed_id,moved",
        "--ablate-selectors",
    )
    assert code == 0
    rows = _read(out / "runs.jsonl")
    abl = [r for r in rows if r["purpose"] == "ablation"]
    assert len(abl) == 16 and all(row_problems(r) == [] for r in rows)
    healed = [r for r in abl if r["drift_type"] == "renamed_id" and r["allow_heal"] and r["heals"] > 0]
    assert healed, "expected ablation cells that heal by relocation"
    main_r3 = [r for r in rows if r["purpose"] == "main" and r["run_index"] == 3]
    assert [r["drift_type"] for r in main_r3] == ["moved", "renamed_id"]  # the task's drift order
    assert main_r3[0]["vlm_calls"] == 0 and main_r3[0]["success"]  # the skill kept its original ids
    assert _session(out)["resets"] == 2  # main lineage, then the moved lineage; none for ablation cells


async def test_restart_isolation_still_works(tmp_path):
    code, out = await _run(
        tmp_path, "--tasks", EXPORTER, "--arms", "c", "--drift-types", "moved,popup", "--isolation", "restart"
    )
    assert code == 0
    rows = _read(out / "runs.jsonl")
    assert all(r["success"] for r in rows)
    s = _session(out)
    assert s["isolation"] == "restart" and s["core_starts"] == 2 and s["resets"] == 0


async def test_agent_claiming_ok_without_doing_the_task_is_a_silent_failure(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("FAKE_CORE_LIE", "1")
    code, out = await _run(tmp_path, "--tasks", EXPORTER, "--arms", "a,b", "--drift-types", "moved")
    assert code == 0
    rows = _read(out / "runs.jsonl")
    assert rows and all(r["agent_ok"] is True and r["success"] is False for r in rows)
    assert _session(out)["silent_failures"] == len(rows)
    assert "SILENT" in capsys.readouterr().out


async def test_missing_run_id_echo_is_counted(tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_CORE_NO_ECHO", "1")
    code, out = await _run(tmp_path, "--tasks", EXPORTER, "--arms", "b", "--drift-types", "moved")
    assert code == 0
    assert _session(out)["run_id_mismatches"] == 3
    rows = _read(out / "runs.jsonl")
    assert all(r["run_id"].startswith("run-") for r in rows)  # rows keep the harness id


async def test_names_in_description_are_still_found(tmp_path):
    code, out = await _run(
        tmp_path,
        "--tasks",
        EXPORTER,
        "--arms",
        "b,c",
        "--drift-types",
        "renamed_id",
        "--sim-name-field",
        "description",
    )
    assert code == 0
    rows = _read(out / "runs.jsonl")
    assert rows and all(r["success"] for r in rows)


async def test_malformed_run_result_is_recorded_not_fatal(tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_CORE_BAD_RESULT", "1")
    code, out = await _run(tmp_path, "--tasks", EXPORTER, "--arms", "b", "--drift-types", "moved")
    assert code == 0
    rows = _read(out / "runs.jsonl")
    assert len(rows) == 3 and all(row_problems(r) == [] for r in rows)
    assert all("run.schema.json" in r["error"] and r["vlm_calls"] is None for r in rows)
    assert all(r["outcome"] == "invalid_result" and not r["success"] for r in rows)
    trace = json.loads(next((out / "traces").glob("*/*.json")).read_text())
    assert trace["run_result_problems"]


async def test_budget_guard_stops_cleanly_and_reports_skipped(tmp_path, capsys):
    code, out = await _run(tmp_path, "--tasks", EXPORTER, "--arms", "b", "--budget-usd", "0.10")
    assert code == 0
    rows = _read(out / "runs.jsonl")
    assert len(rows) == 2  # $0.0696 per arm-B run: the second run crosses $0.10, then the runner stops
    session = _session(out)
    assert session["spent_usd"] >= 0.10 and len(session["skipped_runs"]) == 7 - 2
    printed = capsys.readouterr().out
    assert "BUDGET REACHED" in printed and "known=$0.0696 bound=$0.0696" in printed


async def test_task_suffix_isolation_uses_one_core(tmp_path):
    code, out = await _run(
        tmp_path,
        "--tasks",
        EXPORTER,
        "--arms",
        "c",
        "--drift-types",
        "moved,renamed_id",
        "--isolation",
        "task-suffix",
    )
    assert code == 0
    rows = _read(out / "runs.jsonl")
    assert len(rows) == 4 and all(r["success"] for r in rows)
    meta = _read(out / "runs_meta.jsonl")
    s = _session(out)
    slug = s["session"].lower()
    assert {m["request_task_id"] for m in meta} == {f"{EXPORTER}__{slug}_l0001", f"{EXPORTER}__{slug}_l0002"}
    assert s["core_starts"] == 1 and s["resets"] == 0


async def test_preflight_in_sim_mode(tmp_path, monkeypatch, capsys):
    """The preflight's plumbing (open page, /api/observe, compare, report, no run request) through the
    simulated daemon. With frames in the observe summary the layout offsets are exactly zero."""
    monkeypatch.setenv("FAKE_CORE_OBSERVE_FRAMES", "1")
    code, out = await _run(tmp_path, "--tasks", EXPORTER, "--preflight", "--sim-name-field", "description")
    assert code == 0
    printed = capsys.readouterr().out
    assert "PREFLIGHT sandbox_exporter_export_csv: OK" in printed and "name in description" in printed
    report = json.loads(next((out / "preflight").glob("*.json")).read_text())
    assert report["verdict"]["ok"] and report["verdict"]["name_fields"] == ["description"]
    lay = report["layout_comparison"]
    assert lay["available"] and lay["max_center_offset"] == 0 and lay["trustworthy"]
    assert not (out / "runs.jsonl").exists()  # no run request was sent
    assert report["summary_schema_problems"]  # frames are the proposed shape (SCHEMA_REQUESTS.md #8)


async def test_preflight_without_frames_says_so(tmp_path, capsys):
    code, out = await _run(tmp_path, "--tasks", EXPORTER, "--preflight")
    assert code == 0
    assert "layout vs AX frames: not compared" in capsys.readouterr().out
    report = json.loads(next((out / "preflight").glob("*.json")).read_text())
    assert report["summary_schema_problems"] == []  # the fake's summary has the observe_summary shape
    assert report["verdict"]["fits_viewport"] is True


async def test_preflight_needs_one_sandbox_task(tmp_path):
    code, _ = await _run(tmp_path, "--preflight")
    assert code == 1


async def test_real_mode_refuses_without_tasks(tmp_path):
    code = await runner.amain(["--mode", "real", "--tasks", "nope", "--results-dir", str(tmp_path)])
    assert code == 1


def test_dry_plan_prints_without_running(capsys):
    assert runner.main(["--mode", "sim", "--dry-plan", "--tasks", EXPORTER, "--ablate-selectors"]) == 0
    out = capsys.readouterr().out
    assert "ablation" in out and "lineage" in out


def test_cli_validation():
    with pytest.raises(SystemExit):
        runner.parse_args(["--arms", "a,z"])
    with pytest.raises(SystemExit):
        runner.parse_args(["--drift-types", "sideways"])
    args = runner.parse_args(["--arms", "a,c", "--drift-types", "popup"])
    assert args.arms == [runner.ARMS[0], runner.ARMS[2]] and args.drift_types == ["popup"]
    assert args.isolation == "auto"
    # Unset window values fall back to the host default (or, with --vm, the guest's usable screen).
    assert (args.window_x, args.window_y, args.window_w, args.window_h) == (None, None, None, None)
    r = runner.Runner(args, [])
    assert r._window() == runner.DEFAULT_WINDOW == (80, 60, 1200, 900)
    r.fitted_window = (0, 30, 1024, 678)
    assert r._window() == (0, 30, 1024, 678)
    r.args.window_w = 900
    assert r._window() == (0, 30, 900, 678)  # an explicit value still wins


async def test_unverified_compile_never_enters_a_replay(tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_CORE_LIE", "1")
    code, out = await _run(tmp_path, "--tasks", EXPORTER, "--arms", "c", "--drift-types", "moved")
    assert code == 0
    cold, warm, drift = _read(out / "runs.jsonl")
    assert not cold["success"]
    assert all(r["outcome"] == "replay_unavailable" and r["vlm_calls"] is None for r in [warm, drift])


def test_seed_orders_arms_without_reordering_replays():
    task = next(t for t in load_tasks() if t.id == EXPORTER)

    def order(seed):
        return [
            (c.arm, c.run_index)
            for c in runner.plan_cells([task], list(runner.ARMS), 2, ["popup"], False, seed)
        ]

    assert order(12) == order(12) and order(12) != order(15)
    assert [i for arm, i in order(12) if arm == runner.ARM_C] == [1, 2, 3, 1, 2, 3]


@pytest.mark.asyncio
async def test_recovery_survives_a_lost_status_reply():
    replies = iter([None, 202, 200])

    def status(request):
        assert request.url.path == "/api/runs/test-id"
        code = next(replies)
        if code is None:
            raise httpx.ReadTimeout("lost status reply")
        return httpx.Response(code, json={"run_id": "test-id"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(status)) as client:
        subject = SimpleNamespace(http=client, core_url="http://core", args=SimpleNamespace(run_timeout_s=2))
        assert (await runner.Runner._recover(subject, "test-id")).json()["run_id"] == "test-id"


async def test_duplicate_export_with_correct_final_state(tmp_path, monkeypatch):
    import analyze
    from drift_sandboxes.model import SandboxModel

    apply = SandboxModel._apply

    def submit_twice(model, effect):
        apply(model, effect)
        if effect.get("beacon"):
            apply(model, effect)

    monkeypatch.setattr(SandboxModel, "_apply", submit_twice)
    code, out = await _run(tmp_path, "--tasks", EXPORTER, "--arms", "b", "--drift-types", "moved")
    assert code == 0
    rows = _read(out / "runs.jsonl")
    assert len(rows) == 3 and all(r["agent_ok"] and not r["success"] for r in rows)
    meta = {m["run_id"]: m for m in _read(out / "runs_meta.jsonl")}
    assert all(m["end_state_matches"] and m["submissions"] == 2 for m in meta.values())
    groups = analyze.condition_groups(rows, meta)
    table = analyze.main_table(groups, None, meta)
    assert next(t for t in table if t["condition"] == "B")["duplicate_actions"] == 2


@pytest.mark.asyncio
async def test_a_run_the_core_never_heard_of_was_not_started():
    """full-haiku-48: a run request never reached the core, which then answered 404 for 180 s, and
    the benchmark stopped. A core that keeps answering 404 never started the run; a 202 between
    means it is acting, and the wait goes on."""
    # Codex, round 31: once acknowledged (202), a run that turns unknown is no "not started".
    cases = (([404] * 50, False), ([404, 404, 202, 404, 200], True), ([202] + [404] * 60, None))
    for codes, started in cases:
        replies = iter(codes)

        def status(request, replies=replies):
            return httpx.Response(next(replies), json={"run_id": "test-id"})

        async with httpx.AsyncClient(transport=httpx.MockTransport(status)) as client:
            subject = SimpleNamespace(http=client, core_url="http://core", not_started_s=0.5,
                                      args=SimpleNamespace(run_timeout_s=2 if started is None else 8))
            if started is None:
                with pytest.raises(RuntimeError, match="could not establish completion"):
                    await runner.Runner._recover(subject, "test-id")
                continue
            got = await runner.Runner._recover(subject, "test-id")
            assert (got is not None) is started
