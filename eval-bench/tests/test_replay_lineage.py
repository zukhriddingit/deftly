import json
from dataclasses import replace
from unittest.mock import AsyncMock

import pytest

from harness.paths import AGENT_CORE_DIR
from harness.tasks import load_tasks
from runner import Runner, parse_args


async def test_lineage_distinguishes_statistics_missing_and_changed(tmp_path, monkeypatch):
    runner = Runner(parse_args(["--results-dir", str(tmp_path)]), [])
    try:
        doc = {
            "skill_id": "task",
            "bundle_id": "app",
            "version": 1,
            "steps": [{"ax_selector": {"identifier": "correct"}}],
        }
        runner.lineage_skill["L1"] = "task"
        runner.documents["L1"] = doc
        stored = AsyncMock(return_value=doc | {"stats": {"runs": 9}, "updated_ts": 200})
        monkeypatch.setattr(runner, "_stored_skill", stored)
        assert await runner._verified_replay("L1") == ("task", None)
        stored.return_value = None
        assert await runner._verified_replay("L1") == (None, "missing")
        stored.return_value = doc | {"steps": [{"ax_selector": {"identifier": "wrong"}}]}
        assert await runner._verified_replay("L1") == (None, "changed")
        assert await runner._verified_replay("L2") == (None, "no_verified_compile")
    finally:
        await runner.teardown()


@pytest.mark.skipif(
    not (AGENT_CORE_DIR / ".venv").exists(), reason="requires the in-process core environment"
)
async def test_drift_uses_verified_cold_revision_after_false_positive_warm(tmp_path, monkeypatch):
    task = next(t for t in load_tasks() if t.id == "sandbox_exporter_export_csv")
    args = parse_args(
        [
            "--mode",
            "sim",
            "--in-process",
            "--arms",
            "c",
            "--drift-types",
            "moved",
            "--results-dir",
            str(tmp_path),
            "--mock-latency-ms",
            "0",
        ]
    )
    runner = Runner(args, [task])
    try:
        await runner.setup()
        cold, warm, drift = runner.cells
        assert (await runner.execute(cold))["success"]
        original = runner.documents[cold.lineage]
        final_state = runner._final_state

        async def wrong_artifact(cell, run_id):
            state = await final_state(cell, run_id)
            return state | {"state": state["state"] | {"filename": "wrong.csv"}}

        observation = runner.sim.observation

        def renamed_export(req):
            message = observation(req)
            tree = message["payload"]["ax_tree_json"] or {}
            for node in tree.get("nodes", []):
                if node.get("identifier") == "btn-export":
                    node.update(identifier="export-data", title="Export data", description="Export data")
            return message

        # A changed Export button forces an actual selector repair, independent of the bad artifact.
        with monkeypatch.context() as patch:
            patch.setattr(runner, "_final_state", wrong_artifact)
            patch.setattr(runner.sim, "observation", renamed_export)
            failure = await runner.execute(replace(warm, selector_signals=["ax"]))
        assert failure["result"]["ok"] and not failure["success"]
        mutated = await runner._stored_skill(original["skill_id"])
        assert mutated["version"] > original["version"]
        assert mutated["steps"][0]["ax_selector"] != original["steps"][0]["ax_selector"]
        assert runner.documents[cold.lineage] == original

        result = await runner.execute(drift)
        assert result["success"] and result["result"]["telemetry"]["vlm_calls"] == 0
        restored = await runner._stored_skill(result["result"]["skill_id"])
        assert restored["skill_id"] != mutated["skill_id"]
        assert runner._skill_identity(restored) == runner._skill_identity(original)
        meta = json.loads((tmp_path / "runs_meta.jsonl").read_text().splitlines()[-1])
        assert meta["lineage_had_skill"] and meta["lineage_skill_reason"] == "restored_changed"
    finally:
        await runner.teardown()


@pytest.mark.skipif(
    not (AGENT_CORE_DIR / ".venv").exists(), reason="requires the in-process core environment"
)
@pytest.mark.parametrize("failures,error", [(1, None), (9, "MODEL_CONNECTION_FAILED")])
async def test_a_run_that_could_not_reach_the_model_is_run_again(tmp_path, monkeypatch, failures, error):
    """full-haiku-25: the host slept with its lid closed on battery, and 15 runs failed in 5 ms
    each with MODEL_CONNECTION_FAILED. They are not the agent's result."""
    import httpx

    task = next(t for t in load_tasks() if t.id == "sandbox_exporter_export_csv")
    args = parse_args(
        ["--mode", "sim", "--in-process", "--arms", "b", "--drift-types", "moved",
         "--results-dir", str(tmp_path), "--mock-latency-ms", "0"]
    )
    runner = Runner(args, [task])
    runner.unreachable_wait_s = 0
    try:
        await runner.setup()
        post, calls = runner.http.post, []

        async def offline(url, **kwargs):
            response = await post(url, **kwargs)
            if not url.endswith("/api/run"):
                return response
            calls.append(kwargs["json"]["run_id"])
            if len(calls) > failures:
                return response
            offline_result = response.json() | {"ok": False, "error": "MODEL_CONNECTION_FAILED"}
            return httpx.Response(200, json=offline_result)

        monkeypatch.setattr(runner.http, "post", offline)
        out = await runner.execute(runner.cells[0])
        logged = [json.loads(line) for line in (tmp_path / "runs.jsonl").read_text().splitlines()]
        assert [r["error"] for r in logged] == [error] and out["row"] == logged[0]  # one row per cell
        assert runner.totals.unreachable_retries == min(failures, 3) and len(calls) == len(set(calls))
        meta = [json.loads(line) for line in (tmp_path / "runs_meta.jsonl").read_text().splitlines()]
        assert sum(m.get("outcome") == "model_unreachable" for m in meta) == min(failures, 3)
    finally:
        await runner.teardown()


@pytest.mark.skipif(
    not (AGENT_CORE_DIR / ".venv").exists(), reason="requires the in-process core environment"
)
async def test_a_run_request_that_never_reached_the_core_is_run_again(tmp_path, monkeypatch):
    """full-haiku-48: the request was lost before the core read it; the cell is run again, not the
    whole benchmark stopped."""
    import httpx

    task = next(t for t in load_tasks() if t.id == "sandbox_exporter_export_csv")
    args = parse_args(
        ["--mode", "sim", "--in-process", "--arms", "b", "--drift-types", "moved",
         "--results-dir", str(tmp_path), "--mock-latency-ms", "0"]
    )
    runner = Runner(args, [task])
    runner.unreachable_wait_s, runner.not_started_s = 0, 0.5
    try:
        await runner.setup()
        post, calls = runner.http.post, []

        async def lost(url, **kwargs):
            if url.endswith("/api/run"):
                calls.append(kwargs["json"]["run_id"])
                if len(calls) == 1:
                    raise httpx.ConnectError("lost on the way")
            return await post(url, **kwargs)

        monkeypatch.setattr(runner.http, "post", lost)
        out = await runner.execute(runner.cells[0])
        logged = [json.loads(line) for line in (tmp_path / "runs.jsonl").read_text().splitlines()]
        assert len(logged) == 1 and out["row"] == logged[0] and logged[0]["error"] is None
        assert len(calls) == 2 and len(set(calls)) == 2 and runner.totals.unreachable_retries == 1
        meta = [json.loads(line) for line in (tmp_path / "runs_meta.jsonl").read_text().splitlines()]
        assert [m["outcome"] for m in meta if m.get("retry")] == ["core_not_reached"]
    finally:
        await runner.teardown()


@pytest.mark.skipif(
    not (AGENT_CORE_DIR / ".venv").exists(), reason="requires the in-process core environment"
)
async def test_every_sandbox_replays_its_relabeled_fields(tmp_path):
    """full-haiku-49: every arm C replay of a renamed sandbox failed with FOCUS_CHANGED. The typing
    step held its field to the learned name ("File name"), and the drift relabels it in place
    ("Output file name", "Title" for "Document title"), keeping or changing its identifier. The
    field the replay's own click put the caret in is the step's."""
    ids = ["sandbox_exporter_export_csv", "sandbox_modal_form_new_contact",
           "sandbox_settings_email_notifications", "sandbox_toolbar_editor_save_draft",
           "sandbox_wizard_create_project"]
    tasks = [t for t in load_tasks() if t.id in ids]
    args = parse_args(
        ["--mode", "sim", "--in-process", "--arms", "c", "--drift-types", "renamed,renamed_id,combined",
         "--results-dir", str(tmp_path), "--mock-latency-ms", "0", "--sim-step-ms", "0"]
    )
    runner = Runner(args, tasks)
    try:
        await runner.setup()
        await runner.run()
    finally:
        await runner.teardown()
    rows = [json.loads(line) for line in (tmp_path / "runs.jsonl").read_text().splitlines()]
    replays = [r for r in rows if r["run_index"] == 3]
    assert len(replays) == 15
    failed = [(r["task_id"], r["drift_type"], r["error"]) for r in rows if not r["success"]]
    assert not failed
