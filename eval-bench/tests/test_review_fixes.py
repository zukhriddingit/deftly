"""Regression tests for the eval-bench findings of the 35-finding code review (one or more per fix)."""

from __future__ import annotations

import json
import os
import shlex
import shutil
import site
import subprocess
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

import runner
from harness import paths
from harness.core_process import TOKEN_HEADER, CoreToken
from harness.macos import MacOS, fixture_changes, fixture_inventory
from harness.paths import AGENT_CORE_DIR
from harness.stand_in import expected, parse_awaiting
from harness.tasks import load_tasks

TASKS = {t.id: t for t in load_tasks()}
EXPORTER = "sandbox_exporter_export_csv"
FAKE = Path(__file__).parent / "fake_core.py"
REPO = Path(__file__).resolve().parents[2]
needs_core = pytest.mark.skipif(
    not (AGENT_CORE_DIR / ".venv").exists(), reason="requires the in-process core environment"
)


def _runner(tmp_path, *extra):
    return runner.Runner(runner.parse_args(["--results-dir", str(tmp_path), *extra]), [])


# ----- 1: reset only a core that reports a benchmark database right now ------------------------
async def test_external_reset_rechecks_health_before_every_reset(tmp_path):
    r = _runner(tmp_path, "--core-url", "http://core")
    health = {"benchmark_database": False}
    posts = []

    def handle(req):
        if req.url.path == "/health":
            return httpx.Response(200, json=health)
        posts.append(req.url.path)
        return httpx.Response(204)

    r.http = httpx.AsyncClient(transport=httpx.MockTransport(handle))
    try:
        r.benchmark_db = True  # stale: an earlier /health said so, the core has since restarted
        with pytest.raises(RuntimeError, match="benchmark_database: true"):
            await r._reset_core()
        assert posts == [] and r.benchmark_db is False
        health["benchmark_database"] = True
        await r._reset_core()
        assert posts == ["/api/reset"] and r.totals.resets == 1
    finally:
        await r.teardown()


# ----- rule 1: the API token -------------------------------------------------------------------
async def test_token_goes_only_to_the_core():
    seen = {}

    def handle(req):
        seen[req.url.netloc.decode()] = req.headers.get(TOKEN_HEADER)
        return httpx.Response(200, json={})

    owner = SimpleNamespace(core_url="http://core:1")
    auth = CoreToken(owner, "t0k3n")
    async with httpx.AsyncClient(transport=httpx.MockTransport(handle), auth=auth) as client:
        await client.get("http://core:1/api/skills")
        await client.get("http://sandbox/state")
        await client.get("http://core:10/api/skills")  # another port is not the core
    assert seen == {"core:1": "t0k3n", "sandbox": None, "core:10": None}


def test_managed_benchmarks_generate_private_tokens(tmp_path, monkeypatch):
    monkeypatch.setenv("HANDIWORK_API_TOKEN", "caller-fixture")
    managed = _runner(tmp_path)
    other = _runner(tmp_path)
    external = _runner(tmp_path, "--core-url", "http://localhost:18420")
    try:
        assert managed.api_token and other.api_token and managed.api_token != other.api_token
        assert managed.api_token != external.api_token == "caller-fixture"
    finally:
        for run in (managed, other, external):
            shutil.rmtree(run.tmpdir)


async def test_managed_native_daemon_uses_private_benchmark_config(tmp_path, monkeypatch, capsys):
    r = _runner(tmp_path, "--mode", "real", "--sandbox-url", "http://unused")
    monkeypatch.setattr(r, "_start_core", AsyncMock())
    monkeypatch.setattr(runner, "port_in_use", lambda _: False)
    try:
        await r.setup()
        path = r.tmpdir / "token"
        assert path.stat().st_mode & 0o777 == 0o600
        assert path.read_text().strip() == r.api_token
        output = capsys.readouterr().out
        assert str(r.tmpdir) in output and r.api_token not in output
    finally:
        await r.teardown()
    assert not r.tmpdir.exists()


async def test_sim_dry_run_with_an_api_token(tmp_path, monkeypatch, capsys):
    """The fake core enforces HANDIWORK_API_TOKEN like agent-core: every route but /health needs the
    header, including /ws. The whole sim pipeline still works, and the token is never written."""
    token = "review-token-" + uuid.uuid4().hex
    monkeypatch.setenv("HANDIWORK_API_TOKEN", token)
    out = tmp_path / "results"
    code = await runner.amain(
        ["--mode", "sim", "--core-cmd", shlex.join([os.sys.executable, str(FAKE)]),
         "--results-dir", str(out), "--sandbox-port", "0", "--core-start-timeout-s", "30",
         "--tasks", EXPORTER, "--arms", "b,c", "--drift-types", "moved"]
    )
    assert code == 0
    rows = [json.loads(x) for x in (out / "runs.jsonl").read_text().splitlines()]
    assert len(rows) == 6 and all(r["success"] for r in rows)
    written = "".join(p.read_text(errors="replace") for p in out.rglob("*") if p.is_file())
    assert token not in written + capsys.readouterr().out


async def test_wrong_token_is_refused_by_the_fake_core(tmp_path, monkeypatch, loopback_allowed):
    if not loopback_allowed:
        pytest.skip("needs a localhost socket")
    from fake_core import FakeCore

    monkeypatch.setenv("HANDIWORK_API_TOKEN", "right")
    core = FakeCore({}, None)
    port = await core.start()
    try:
        async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}") as c:
            assert (await c.get("/health")).status_code == 200
            assert (await c.get("/api/skills")).status_code == 401
            assert (await c.get("/api/skills", headers={TOKEN_HEADER: "wrong"})).status_code == 401
            assert (await c.get("/api/skills", headers={TOKEN_HEADER: "right"})).status_code == 200
    finally:
        await core.close()


# ----- 22: the request names the task's app --------------------------------------------------
def test_request_sends_the_declared_bundle_id(tmp_path):
    r = _runner(tmp_path)
    native = runner.Cell(TASKS["native_finder_new_folder"], runner.ARM_B, 1, "none", 0)
    sandbox = runner.Cell(TASKS[EXPORTER], runner.ARM_B, 1, "none", 0)
    vm_sandbox = runner.Cell(TASKS["dense_safari_export_csv"], runner.ARM_B, 1, "none", 0)
    try:
        assert r._request(native, None, "run-1")["bundle_id"] == "com.apple.finder"
        assert r._request(vm_sandbox, None, "run-2")["bundle_id"] == "com.apple.Safari"
        # A drift sandbox runs in whichever --browser was chosen, so it declares no app.
        assert "bundle_id" not in r._request(sandbox, None, "run-3")
    finally:
        shutil.rmtree(r.tmpdir, ignore_errors=True)


# ----- 7: no connection-error retry once the budget is reached -------------------------------
async def test_unreachable_retry_stops_at_the_budget(tmp_path, monkeypatch, capsys):
    r = _runner(tmp_path, "--budget-usd", "0.01")
    r.provider, r.model = "anthropic", "claude-haiku-5-5"
    r.unreachable_wait_s = 0
    cell = runner.Cell(TASKS[EXPORTER], runner.ARM_B, 1, "none", 0)
    again = AsyncMock()
    monkeypatch.setattr(r, "execute", again)
    monkeypatch.setattr(r, "_cleanup_ui", AsyncMock())
    result = {"telemetry": {"cost_usd": 0.02, "vlm_calls": 3}}
    try:
        out = await r._rerun_unreachable(cell, 0, "run-x", {}, result, {})
        assert out["row"] is None and not again.called
        assert r.totals.skipped == [cell.describe()] and r.totals.spent_known == pytest.approx(0.02)
        assert "BUDGET REACHED" in capsys.readouterr().out
        # Unpriced calls before the failure count with a reservation, so they also stop the retry.
        r.totals = runner.Totals()
        unpriced = {"telemetry": {"cost_usd": 0, "vlm_calls": 2, "price_unknown": True}}
        await r._rerun_unreachable(cell, 0, "run-y", {}, unpriced, {})
        assert not again.called and r.totals.unknown_calls == 2 and r.totals.spent_bound > 0.01
        # Under the budget, the retry still runs.
        r.totals = runner.Totals()
        await r._rerun_unreachable(cell, 0, "run-z", {}, {"telemetry": {"cost_usd": 0.001}}, {})
        again.assert_awaited_once_with(cell, 1)
    finally:
        shutil.rmtree(r.tmpdir, ignore_errors=True)


# ----- 26: task-suffix keys differ between sessions ------------------------------------------
def test_task_suffix_keys_are_unique_per_session(tmp_path):
    args = ["--isolation", "task-suffix"]
    first, second = _runner(tmp_path, *args), _runner(tmp_path, *args)
    cell = runner.Cell(TASKS[EXPORTER], runner.ARM_C, 1, "none", 0, "L0001")
    try:
        a, b = first._request_task_id(cell), second._request_task_id(cell)
        assert a != b and a.startswith(f"{EXPORTER}__") and a.endswith("_l0001")
        assert first._aliases() == {} and a == first._request_task_id(cell)  # stable within a session
    finally:
        for r in (first, second):
            shutil.rmtree(r.tmpdir, ignore_errors=True)


# ----- 27: in-process teardown closes the core and restores the environment ------------------
@needs_core
async def test_in_process_teardown_restores_environment(tmp_path, monkeypatch):
    monkeypatch.delenv("HANDIWORK_VLM", raising=False)
    monkeypatch.setenv("HANDIWORK_DB_PATH", "/caller/own.db")
    task = TASKS[EXPORTER]
    args = runner.parse_args(
        ["--mode", "sim", "--in-process", "--arms", "b", "--results-dir", str(tmp_path),
         "--mock-latency-ms", "0"]
    )
    r = runner.Runner(args, [task])
    await r.setup()
    assert os.environ["HANDIWORK_VLM"] == "mock" and os.environ["HANDIWORK_DB_PATH"] != "/caller/own.db"
    http = r.http
    await r.teardown()
    assert "HANDIWORK_VLM" not in os.environ and os.environ["HANDIWORK_DB_PATH"] == "/caller/own.db"
    assert r.local_stack is None and http.is_closed


# ----- 25: native grading notices damage to other fixture files ------------------------------
@pytest.fixture
def scratch():
    rel = f"tmp/review_fix_{uuid.uuid4().hex[:8]}"
    root = paths.inside_tmp(rel)
    root.mkdir(parents=True)
    try:
        yield rel, root
    finally:
        shutil.rmtree(root, ignore_errors=True)


def test_fixture_changes_report_missing_and_altered_files(scratch):
    rel, root = scratch
    (root / "readme.txt").write_text("Handiwork benchmark scratch folder")
    (root / "sub").mkdir()
    task = SimpleNamespace(
        setup=[{"reset_tmp_dir": rel}], check={"type": "path_exists", "path": f"{rel}/handiwork_reports"}
    )
    inventory = fixture_inventory(task)
    (root / "handiwork_reports").mkdir()  # the goal itself
    assert fixture_changes(inventory) == {"extra_files": [], "missing_files": [], "changed_files": []}
    (root / "readme.txt").write_text("overwritten")
    assert fixture_changes(inventory)["changed_files"] == ["readme.txt"]
    (root / "readme.txt").unlink()
    (root / "sub").rmdir()
    (root / "stray.txt").write_text("x")
    assert fixture_changes(inventory) == {
        "extra_files": ["stray.txt"], "missing_files": ["readme.txt", "sub"], "changed_files": []
    }


def test_relocated_source_and_target_may_change(scratch):
    rel, root = scratch
    (root / "draft.txt").write_text("Agenda for Friday.")
    (root / "notes.txt").write_text("keep")
    task = SimpleNamespace(
        setup=[{"reset_tmp_dir": rel}],
        check={"type": "relocated_file", "source": f"{rel}/draft.txt", "path": f"{rel}/minutes.txt"},
    )
    inventory = fixture_inventory(task)
    (root / "draft.txt").rename(root / "minutes.txt")
    assert not any(fixture_changes(inventory).values())


async def test_native_run_fails_when_it_deletes_a_fixture_file(tmp_path, monkeypatch):
    """The Finder task creates the requested folder but also removes readme.txt: no success."""
    task = TASKS["native_finder_new_folder"]
    r = _runner(tmp_path, "--core-url", "http://core")
    r.provider, r.model, r.core_url = "mock", "mock", "http://core"
    root = paths.inside_tmp("tmp/finder_task")
    shutil.rmtree(root, ignore_errors=True)
    root.mkdir(parents=True)
    (root / "readme.txt").write_text("Handiwork benchmark scratch folder")

    async def prepare(cell, run_id, ctx):
        ctx["fixture_inventory"] = fixture_inventory(task)

    def handle(req):
        if req.url.path == "/health":
            return httpx.Response(
                200, json=dict(daemon_version="1", provider="mock", model="mock", memory_enabled=False)
            )
        body = json.loads(req.content)
        (root / "handiwork_reports").mkdir()
        (root / "readme.txt").unlink()
        tel = dict(total_latency_ms=1, input_tokens=0, output_tokens=0, vlm_calls=0, cost_usd=0)
        result = dict(run_id=body["run_id"], arm=body["arm"], task_id=task.id, ok=True, steps=[])
        result["telemetry"] = tel
        return httpx.Response(200, json=result)

    r.mode = "real"
    r.macos = MacOS(run=lambda *a, **k: None)
    monkeypatch.setattr(r, "_prepare_ui", prepare)
    monkeypatch.setattr(r, "_cleanup_ui", AsyncMock())
    try:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as r.http:
            out = await r.execute(runner.Cell(task, runner.ARM_B, 1, "none", 0))
        assert out["row"]["success"] is False
        meta = json.loads((tmp_path / "runs_meta.jsonl").read_text().splitlines()[-1])
        assert meta["missing_files"] == ["readme.txt"] and meta["extra_files"] == []
    finally:
        shutil.rmtree(root, ignore_errors=True)
        shutil.rmtree(r.tmpdir, ignore_errors=True)


# ----- 23: the stand-in confirms only the exact operation the task asks for -------------------
def test_stand_in_never_confirms_a_broader_operation():
    def steps(line):
        return parse_awaiting("[handiwork info] plan awaiting Space id=p: " + line)[1]

    replace = [{"label": "Replace"}]
    assert expected(steps("s6 click 'Replace' marked by the core"), replace)
    assert not expected(steps("s6 click 'Replace All' marked by the core"), replace)
    assert not expected(steps("s6 click 'Replace all occurrences' marked by the core"), replace)
    # A label never covers a hotkey, and a key never covers a shortcut with modifiers.
    assert not expected(steps("s4 hotkey key=r 'Replace' marked by the core"), replace)
    ret = [{"key": "Return"}]
    assert expected(steps("s4 hotkey key=return 'hotkey' marked by the core"), ret)
    assert not expected(steps("s4 hotkey key=return mods=cmd 'hotkey' marked by the core"), ret)
    assert not expected(steps("s4 hotkey key=return mods=cmd+shift 'hotkey' at '', focus [none]"), ret)
    # The TextEdit task names both controls its prompt needs; Replace All is not among them.
    task = TASKS["native_textedit_replace_word"]
    seen = "s6 click 'Replace text field' marked by the core; s7 type 'Replace text field' marked by the core"
    assert expected(steps(seen + "; s8 click 'Replace' marked by the core"), task.stand_in_confirms)
    assert not expected(steps("s8 click 'Replace All' marked by the core"), task.stand_in_confirms)


# ----- 6, 28, 29: the grounding evaluator ---------------------------------------------------
@pytest.fixture
def grounding():
    site.addsitedir(str(next((REPO / "agent-core/.venv/lib").glob("python*/site-packages"))))
    from tools import grounding_eval

    return grounding_eval


def _dump(tmp_path, label, history=()):
    obs = json.loads((REPO / "agent-core/tests/fixtures/window.json").read_text())
    obs["window_b64"] = "fixture"
    item = dict(
        observation=obs, answer=label, history=list(history), options=dict(task_id="export", prompt="Export"),
        run_id="one", steps_completed=len(history), purpose="next_action",
    )
    path = tmp_path / f"{uuid.uuid4().hex}.json"
    path.write_text(json.dumps(item))
    return path


def _label(**changes):
    return json.loads((REPO / "agent-core/tests/fixtures/model_action.json").read_text()) | changes


def test_dump_with_a_wait_note_in_history_loads(grounding, tmp_path):
    looked = "looked again a moment later: the screen shown now is current"
    _dump(tmp_path, _label(), [{"action": "type", "label": "Name"}, looked])
    (item,) = grounding.load_items(tmp_path)
    assert item["history"][1] == looked


async def test_wait_predictions_are_graded_and_summarised(grounding, tmp_path):
    wait = _label(action=None, ax_id=None, label="", remaining_steps=["Click Export"])
    _dump(tmp_path, wait)
    _dump(tmp_path, _label(), [{"action": "click", "label": "Export"}])
    items = grounding.load_items(tmp_path)
    by_wait = {item["answer"]["action"] is None: item for item in items}
    assert grounding.judge(by_wait[True], wait, "b")
    assert not grounding.judge(by_wait[True], _label(), "b")

    def endpoint(req):  # the model waits on every screen
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(wait)}}]})

    transport = httpx.MockTransport(endpoint)
    async with httpx.AsyncClient(base_url="http://stub/v1/", transport=transport) as client:
        summary = await grounding.evaluate(client, items, "b", "stub", 1, None, tmp_path / "rows.jsonl")
    assert summary["by_kind"] == {"click": {"correct": 0, "total": 1}, "wait": {"correct": 1, "total": 1}}


async def test_unpriced_model_counts_against_the_budget(grounding, tmp_path):
    from handiwork_core.vlm.anthropic import AnthropicProvider
    from handiwork_core.vlm.provider import Reply, Usage

    for _ in range(3):
        _dump(tmp_path, _label())
    provider = AnthropicProvider.__new__(AnthropicProvider)
    calls = []

    async def call(req, override=None):
        calls.append(override)
        usage = Usage(override, input_tokens=5000, output_tokens=200, usage_known=True, price_unknown=True)
        return Reply(_label(), [usage])

    provider.call = call
    items = grounding.load_items(tmp_path)
    summary = await grounding.evaluate(
        provider, items, "b", "claude-unlisted-9", 1, None, tmp_path / "r.jsonl", 0.001
    )
    assert len(calls) == 1  # the first unpriced call already exceeds $0.001
    assert summary["cost_usd"] > 0.001 and summary["unpriced_calls"] == 1
    row = json.loads((tmp_path / "r.jsonl").read_text())
    assert row["price_unknown"] is True and row["cost_usd"] > 0


# ----- 30: the simulator keeps message logs for the current scene only ----------------------
async def test_sim_logs_are_cleared_between_scenes():
    from drift_sandboxes.model import load_spec, resolve_view
    from sim.daemon import MemoryReporter, SimDaemon, envelope

    d = SimDaemon(reporter=MemoryReporter())
    view = resolve_view(load_spec("exporter"), "none")
    await d.load(view, "run-1")
    await d.handle(envelope("observe_request", {}))
    assert d.sent and d.sent[-1]["payload"]["window_b64"] and d.received
    await d.load(view, "run-2")
    assert d.sent == [] and d.received == [] and d.executed == []


# ----- 24: the simulator enforces the daemon's step order ------------------------------------
async def test_sim_step_order_matches_the_daemon():
    from drift_sandboxes.model import load_spec, resolve_view
    from sim.daemon import MemoryReporter, SimDaemon, envelope

    d = SimDaemon(reporter=MemoryReporter())
    await d.load(resolve_view(load_spec("exporter"), "none"), "run-order")
    steps = [
        {"step_id": f"s{i}", "index": i, "action": "click", "x": 10.0 * i, "y": 10.0, "label": "x",
         "risk_level": "safe"}
        for i in (1, 2, 3)
    ]

    async def preview(plan):
        await d.handle(envelope("flight_path_preview", {"plan_id": plan, "source": "compiled_skill",
                                                        "auto_confirm": True, "steps": steps}))

    async def step(plan, i, **change):
        body = {"plan_id": plan, "step_id": f"s{i}", "action": "click", "x": 10.0 * i, "y": 10.0} | change
        (reply,) = await d.handle(envelope("execute_step", body))
        return reply["payload"]["ok"], reply["payload"]["error_code"]

    await preview("p1")
    assert await step("p1", 1) == (True, None)
    assert await step("p1", 3) == (True, None)  # s2 already done (a set checkbox): skipped
    assert await step("p1", 2) == (False, "BAD_REQUEST")  # skipped steps never run later
    await preview("p2")
    assert await step("p2", 1) == (True, None)
    assert await step("p2", 1) == (False, "BAD_REQUEST")  # already executed
    assert await step("p2", 2) == (False, "USER_ABORT")  # the refusal ended the plan
    await preview("p3")
    assert await step("p3", 2, x=99.0) == (False, "BAD_REQUEST")  # fields differ from the preview
    await preview("p4")
    assert await step("p4", 9) == (False, "BAD_REQUEST")  # unknown step
    await preview("p5")
    await d.handle(envelope("clear_overlay", {"what": "flight_path"}))
    assert await step("p5", 1) == (False, "USER_ABORT")  # the plan has ended
    assert len(d.violations) == 6


# ----- 31: the sandbox server keeps the page's stage and scale -------------------------------
def test_layout_keeps_stage_and_scale(sandbox_server):
    from harness.preflight import viewport_fit

    base = sandbox_server.base_url
    body = {
        "run": "stage-1",
        "viewport": {"w": 600, "h": 400},
        "scale": 0.5,
        "stage": {"x": 0, "y": 0, "w": 1200, "h": 800},
        "elements": {"btn-export": {"x": 10, "y": 10, "w": 50, "h": 20}},
    }
    assert viewport_fit(body)  # the overflowing stage is visible before storage
    assert httpx.post(f"{base}/layout", json=body).status_code == 200
    stored = httpx.get(f"{base}/layout", params={"run": "stage-1"}).json()
    assert stored["scale"] == 0.5 and stored["stage"] == body["stage"]
    assert any("stage" in p for p in viewport_fit(stored))


# ----- 32: the Notes task clears its search phrase on undo ---------------------------------
def test_notes_undo_clears_the_benchmark_search():
    task = TASKS["native_notes_search"]
    kinds = [next(iter(step)) for step in task.undo["steps"]]
    assert kinds == ["reset_notes_search", "quit_app_if_launched"]
    commands = []
    mac = MacOS(run=lambda argv: commands.append(argv) or "")
    mac.do_steps(task.undo["steps"], {"was_running": True})  # Notes was already open: not quit
    assert len(commands) == 1 and 'set value of f to ""' in commands[0][-1]


# ----- 35: make app-run with spaces in the checkout path -----------------------------------
def test_app_run_quotes_paths_with_spaces(tmp_path):
    if shutil.which("make") is None:
        pytest.skip("make is not installed")
    work = tmp_path / "checkout with spaces"
    work.mkdir()
    shutil.copy(REPO / "Makefile", work / "Makefile")
    dry = subprocess.run(["make", "-n", "app-run"], cwd=work, capture_output=True, text=True, check=True)
    line = next(ln for ln in dry.stdout.splitlines() if ln.startswith("open "))
    argv = shlex.split(line)
    log = str(work / "build" / "daemon.log")
    assert argv[argv.index("--stdout") + 1] == log and argv[argv.index("--stderr") + 1] == log
    assert len(argv) == 8
