"""Handiwork benchmark runner.

    uv run python runner.py --mode sim                       # simulated daemon + the core's mock model
    uv run python runner.py --mode sim --ablate-selectors --trials 2
    uv run python runner.py --mode real --preflight --tasks sandbox_exporter_export_csv   # NOT EXERCISED
    uv run python runner.py --mode real --browser "Google Chrome" --budget-usd 2          # NOT EXERCISED

For every task and arm: run 1 (cold, drift none), run 2 (repeat, drift none) and run 3 (drifted UI),
once per drift type the task supports. Arm C run 1 compiles a skill, run 2 replays it, run 3 replays
it against drift. After an arm C run 3 that healed, run 4 replays the same drifted UI again with the
patched skill (purpose "verify").

Arm C runs in *lineages*: a lineage starts from an empty skill library and compiles once. With the
default isolation (`reset`) one core serves the whole session and the runner calls POST /api/reset
before each new lineage. Ablation cells (`--ablate-selectors`) live in the main lineage between run 2
and the first drifted run 3 and send persist_heal=false, so they all start from the same compiled
skill. Each main run 3 keeps persist_heal=true (followed by its run 4), so every further drift type
gets a fresh lineage whose compile run is a `setup` run (metadata only, not a row).

Outputs (appended, never overwritten) under results/:
  runs.jsonl          one eval_row per logged run (validated against run.schema.json#/$defs/eval_row)
  runs_meta.jsonl     per run_id: lineage, isolation, core run id, compiled skill, session, ...
  heal_checks.jsonl   run 3 -> run 4 links (which verify replay belongs to which heal)
  traces/<session>/<run_id>.json   request, result, sandbox state, layout and success evidence
  sessions/<session>.json          configuration, counts, timing, budget, skipped runs, violations
  preflight/<run_id>.json          --preflight reports

Success is decided by the app's own end state (sandbox /state or a native postcondition), never by
the agent's `ok`. A row with agent_ok=true and success=false is a silent failure.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import os
import random
import secrets
import shlex
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import uuid
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import httpx

from drift_sandboxes.model import expected_state, load_spec, resolve_view
from drift_sandboxes.server import SandboxServer
from harness.budget import unknown_call_bound
from harness.core_process import TOKEN_ENV, CoreProcess, CoreToken, free_port, parse_cmd
from harness.macos import fixture_changes, fixture_inventory
from harness.metrics import build_row, click_error_px, is_silent_failure, sandbox_success
from harness.mock_script import write_mock_script
from harness.paths import CORE_PORT, RESULTS_DIR, SANDBOX_PORT
from harness.preflight import viewport_fit
from harness.schemas import (
    ALL_SIGNALS,
    ARMS,
    DRIFT_TYPES,
    SIGNAL_SUBSETS,
    problems,
    run_request_problems,
    run_result_problems,
)
from harness.stand_in import StandIn, Watch
from harness.tasks import Task, load_tasks, select_tasks

ARM_A, ARM_B, ARM_C = ARMS
ARM_SHORT = {"a": ARMS[0], "b": ARMS[1], "c": ARMS[2]}
DEFAULT_WINDOW = (80, 60, 1200, 900)  # browser window x, y, w, h in points on the host Mac
# The core could not reach the model provider at all (no network: the host Mac slept with its lid
# closed on battery during full-haiku-25). That is not the agent's result, so the cell is run again
# after a wait, at most this many times; each retry is counted and its trace kept.
UNREACHABLE = "MODEL_CONNECTION_FAILED"
UNREACHABLE_RETRIES = 3
UNREACHABLE_WAIT_S = 60.0
# A run request lost on the way: the core, answering, has never heard of the run for this long.
# full-haiku-48: one POST never reached the core, and 180 s of 404s stopped the whole benchmark.
CORE_NOT_REACHED = "CORE_NOT_REACHED"
NOT_STARTED_S = 20.0
# ----- plan ------------------------------------------------------------------------------------
@dataclass
class Cell:
    task: Task
    arm: str
    run_index: int
    drift: str
    trial: int
    lineage: str | None = None
    selector_signals: list[str] | None = None
    allow_heal: bool = True
    purpose: str = "main"  # main | setup | ablation | verify
    verify_after_heal: bool = False
    persist_heal: bool = True

    @property
    def log_row(self) -> bool:
        return self.purpose != "setup"

    def describe(self) -> str:
        bits = [self.task.id, self.arm.split("_")[1].upper(), f"run {self.run_index}"]
        if self.run_index >= 3:
            bits.append(self.drift)
        if self.purpose != "main":
            bits.append(self.purpose)
        if self.purpose == "ablation":
            bits.append("+".join(self.selector_signals or []) + (" heal" if self.allow_heal else " no-heal"))
        return " | ".join(bits)


def plan_cells(
    tasks: list[Task],
    arms: list[str],
    trials: int,
    drift_types: list[str] | None,
    ablate: bool,
    seed: int = 0,
) -> list[Cell]:
    """Arm C order per task and trial: run 1, run 2, the ablation cells (persist_heal=false, same
    skill), the first drifted run 3 (persist_heal=true); every later drift type gets a fresh lineage
    with a setup compile. Run 4 verify replays are added at run time, only after a heal."""
    cells: list[Cell] = []
    n = 0

    def lineage() -> str:
        nonlocal n
        n += 1
        return f"L{n:04d}"

    for trial in range(trials):
        for task in tasks:
            drifts = [d for d in task.drift_types if drift_types is None or d in drift_types]
            for arm in arms:
                if arm == ARM_C:
                    continue
                cells.append(Cell(task, arm, 1, "none", trial))
                cells.append(Cell(task, arm, 2, "none", trial))
                cells += [Cell(task, arm, 3, d, trial) for d in drifts]
            if ARM_C not in arms:
                continue
            sig = list(ALL_SIGNALS)
            main = lineage()
            cells.append(Cell(task, ARM_C, 1, "none", trial, main, sig))
            cells.append(Cell(task, ARM_C, 2, "none", trial, main, sig))
            if ablate:
                for d in drifts:
                    for subset in SIGNAL_SUBSETS:
                        for heal in (False, True):
                            cells.append(
                                Cell(
                                    task,
                                    ARM_C,
                                    3,
                                    d,
                                    trial,
                                    main,
                                    list(subset),
                                    heal,
                                    purpose="ablation",
                                    persist_heal=False,
                                )
                            )
            for i, d in enumerate(drifts):
                lin = main if i == 0 else lineage()
                if i > 0:
                    cells.append(Cell(task, ARM_C, 1, "none", trial, lin, sig, purpose="setup"))
                cells.append(Cell(task, ARM_C, 3, d, trial, lin, sig, verify_after_heal=True))
    rng = random.Random(seed)
    blocks = {}
    for cell in cells:
        blocks.setdefault((cell.trial, cell.task.id), {}).setdefault(cell.arm, []).append(cell)
    shuffled = []
    for by_arm in blocks.values():
        arms_in_order = list(by_arm)
        rng.shuffle(arms_in_order)
        for arm in arms_in_order:
            shuffled.extend(by_arm[arm])
    return shuffled


# ----- helpers ---------------------------------------------------------------------------------
def close_menus(run) -> None:
    """Press Escape twice through System Events: closes an open menu or menu bar item (VM only).

    `run` is the guest's command runner (Runner.macos.run). Called through subprocess directly,
    the test suite pressed Escape twice on the host's frontmost app for every VM task it undid."""
    for _ in range(2):
        try:
            run(["osascript", "-e", 'tell application "System Events" to key code 53'])
        except RuntimeError:
            pass


def port_in_use(port: int) -> bool:
    with socket.socket() as s:
        return s.connect_ex(("127.0.0.1", port)) == 0


def new_run_id() -> str:
    return f"run-{time.strftime('%Y%m%d')}-{uuid.uuid4().hex[:10]}"


def append_jsonl(path: Path, obj: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as f:
        f.write(json.dumps(obj, separators=(",", ":")) + "\n")


@dataclass
class Totals:
    spent_known: float = 0.0
    unknown_calls: int = 0
    reserved_usd: float = 0.0
    runs: int = 0
    rows: int = 0
    successes: int = 0
    core_errors: int = 0
    harness_errors: int = 0
    skipped: list[str] = field(default_factory=list)
    verify_runs: int = 0
    silent_failures: int = 0
    run_id_mismatches: int = 0
    resets: int = 0
    core_starts: int = 0
    unreachable_retries: int = 0

    @property
    def spent_bound(self):
        return self.spent_known + self.reserved_usd

    @property
    def cost_text(self):
        return (
            f"known=${self.spent_known:.4f} bound=${self.spent_bound:.4f} unknown_calls={self.unknown_calls}"
        )


# ----- the runner ------------------------------------------------------------------------------
class Runner:
    def __init__(self, args: argparse.Namespace, tasks: list[Task]):
        self.args = args
        self.tasks = tasks
        self.mode = args.mode
        self.unreachable_wait_s = UNREACHABLE_WAIT_S
        self.not_started_s = NOT_STARTED_S
        self.session = f"{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:6]}"
        self.results = Path(args.results_dir)
        self.trace_dir = self.results / "traces" / self.session
        self.totals = Totals()
        self.local_stack = None
        self.seed = args.seed if args.seed is not None else random.SystemRandom().randrange(2**32)
        self.cells = plan_cells(
            tasks, args.arms, args.trials, args.drift_types, args.ablate_selectors, self.seed
        )
        self.provider = None
        self.model = None
        self.benchmark_db = False
        self.documents = {}
        self.checkpoint_ids: dict[str, str] = {}
        self.managed = args.core_url is None
        iso = args.isolation
        if iso == "auto":
            iso = "reset"
        if iso == "restart" and not self.managed:
            raise SystemExit(
                "--isolation restart needs the runner to manage the core; drop --core-url "
                "or use --isolation reset"
            )
        self.isolation = iso
        self.core: CoreProcess | None = None
        self.core_url = args.core_url
        self.current_lineage: str | None = None
        self.lineage_skill: dict[str, str | None] = {}
        self.lineage_slug: dict[str, str] = {}
        self.server: SandboxServer | None = None
        self.sandbox_url = args.sandbox_url
        self.sim = None
        self.macos = None
        self.stand_in = StandIn(Path(args.daemon_log)) if getattr(args, "stand_in_confirm", False) else None
        self.fitted_window: tuple[int, int, int, int] | None = None
        self.guest_profile = None
        self.task_skips = {}
        self.tmpdir = Path(tempfile.mkdtemp(prefix="handiwork-eval-"))
        self.http: httpx.AsyncClient | None = None
        self.mock_script_path = self.tmpdir / "mock_script.json"
        self.db_count = 0
        self.health_problems: list[str] = []
        self.started = time.monotonic()
        self.browser_window_opened = False
        self.page_geometry: dict | None = None  # viewport, device pixel ratio and scale of the first page
        self.geometry_changes: list[dict] = []
        self.api_token = secrets.token_urlsafe(32) if self.managed else os.environ.get(TOKEN_ENV)

    # ----- lifecycle -------------------------------------------------------------------
    def _request_task_id(self, cell: Cell) -> str:
        if self.isolation == "task-suffix" and cell.arm == ARM_C and cell.lineage:
            # The session makes the key unique: a lineage number alone repeats in every session, so
            # a second session's cold run against the same database would find the first one's skill.
            return f"{cell.task.id}__{self.session.lower()}_{cell.lineage.lower()}"
        return cell.task.id

    def _aliases(self) -> dict[str, list[str]]:
        out: dict[str, list[str]] = {}
        if self.isolation == "task-suffix":
            for c in self.cells:
                if c.arm == ARM_C and c.lineage:
                    out.setdefault(c.task.id, [])
                    rid = self._request_task_id(c)
                    if rid not in out[c.task.id]:
                        out[c.task.id].append(rid)
        return out

    async def _start_core(self) -> None:
        self.db_count += 1
        self.totals.core_starts += 1
        # Memory off: an episode written by one run lists that run's steps, and the next run
        # (possibly another arm) would read it back in its prompt.
        env = {
            TOKEN_ENV: self.api_token,
            "HANDIWORK_DB_PATH": str(self.tmpdir / f"handiwork-{self.db_count:04d}.db"),
            "HANDIWORK_MEMORY": "off",
            "HANDIWORK_BENCHMARK_DB": "1",
        }
        if self.mode == "sim" and self.args.vlm in (None, "mock"):
            # No real model calls in sim mode: force the mock and blank the keys so that a .env
            # loaded by the core (python-dotenv does not override existing variables) cannot enable one.
            env.update(
                HANDIWORK_VLM="mock",
                HANDIWORK_MOCK_SCRIPT=str(self.mock_script_path),
                ANTHROPIC_API_KEY="",
                OPENAI_API_KEY="",
            )
        elif self.args.vlm:
            env["HANDIWORK_VLM"] = self.args.vlm
        log = self.results / "logs" / f"core-{self.session}.log"
        before = self.sim.connections if self.sim else 0  # sample before the core can accept the sim
        self.core = CoreProcess(parse_cmd(self.args.core_cmd), self.core_port, env, log)
        self.core.start()
        health = await self.core.wait_healthy(self.args.core_start_timeout_s)
        self.core_url = self.core.base_url
        self.core_fresh = True  # a new process with an empty database; cleared by the first run
        self._check_health(health)
        if self.sim is not None:
            await self.sim.wait_connected(15, min_connections=before + 1)
        await self._wait_daemon(health)

    def _check_health(self, health: dict) -> None:
        probs = problems("run.schema.json#/$defs/health", health)
        if probs and not self.health_problems:
            print(f"    ! GET /health does not match run.schema.json#/$defs/health: {probs[0]}")
        self.health_problems = probs

    async def _wait_daemon(self, health: dict, timeout_s: float = 20.0) -> None:
        """Wait until the core reports the daemon connected (health.daemon_connected). A core whose
        /health lacks that field gets a fixed wait (real mode) or none (sim: the sim's own
        connection count already proved it)."""

        deadline = time.monotonic() + timeout_s
        while True:
            r = await self.http.get(f"{self.core_url}/health")
            h = r.json() if r.status_code == 200 else {}
            if h.get("daemon_connected") is True and h.get("daemon_version"):
                self._verify_health(h)
                return
            if time.monotonic() > deadline:
                raise TimeoutError(f"the core did not report a connected daemon within {timeout_s:.0f} s")
            await asyncio.sleep(0.1)

    def _verify_health(self, health):
        version = health.get("daemon_version") or ""
        if not version or version.startswith("sim-") != (self.mode == "sim"):
            raise RuntimeError("connected daemon does not match the requested interface")
        provider = health.get("provider")
        model = self.args.model or health.get("model")
        if provider not in {"mock", "local", "anthropic", "openai"} or not model:
            raise RuntimeError("benchmark needs a pinned provider and model in /health; select --vlm")
        if self.args.vlm and provider != self.args.vlm:
            raise RuntimeError("configured provider differs from --vlm")
        if self.provider and (provider, model) != (self.provider, self.model):
            raise RuntimeError("provider or model changed during the session")
        if health.get("memory_enabled") is not False:
            raise RuntimeError("benchmark requires an isolated core with HANDIWORK_MEMORY=off")
        self.provider, self.model = provider, model
        self.benchmark_db = health.get("benchmark_database") is True

    async def _reset_core(self) -> None:
        """POST /api/reset: empty skill library, memory and run history (isolation 'reset')."""
        if not self.managed:
            # Read /health again right before every reset: the flag from an earlier read could
            # belong to a core that has since been restarted with the personal database.
            r = await self.http.get(f"{self.core_url}/health")
            health = r.json() if r.status_code == 200 else {}
            self.benchmark_db = health.get("benchmark_database") is True
            if not self.benchmark_db:
                raise RuntimeError(
                    f"refusing POST /api/reset: the core at {self.core_url} does not report "
                    "benchmark_database: true in /health, so the reset could erase a personal database. "
                    "Start that core with HANDIWORK_BENCHMARK_DB=1 and HANDIWORK_DB_PATH set to a disposable "
                    "database file (not agent-core's default data/handiwork.db), "
                    "or use --isolation task-suffix."
                )
        for attempt in range(20):
            r = await self.http.post(f"{self.core_url}/api/reset")
            if r.status_code in (200, 204):
                self.totals.resets += 1
                return
            if r.status_code == 409 and attempt < 19:  # core busy finishing background work
                await asyncio.sleep(0.25)
                continue
            if r.status_code in (404, 405):
                raise SystemExit(
                    f"the core at {self.core_url} has no POST /api/reset (HTTP {r.status_code}). "
                    "Rerun with --isolation restart (or task-suffix)."
                )
            raise RuntimeError(f"POST /api/reset failed: HTTP {r.status_code} {r.text[:200]}")

    def _stop_core(self) -> None:
        if self.core is not None:
            self.core.stop()
            self.core = None

    async def _ensure_core(self, cell: Cell) -> None:
        """Make sure a core is up and, for a new arm C lineage, that its skill library is empty."""
        if self.managed and not self.local_stack:
            dead = self.core is None or self.core.proc is None or self.core.proc.poll() is not None
            if dead:
                if self.core is not None:
                    print("    ! the core process died; starting a new one (its skills are gone)")
                    self.lineage_skill.clear()
                    self.current_lineage = None
                self._stop_core()
                await self._start_core()
        if cell.arm != ARM_C or cell.lineage is None or cell.lineage == self.current_lineage:
            return
        if self.isolation == "restart" and self.local_stack and not self.core_fresh:
            await self.local_stack.aclose()
            await self.setup()
        elif self.isolation == "restart":
            if not getattr(self, "core_fresh", False):
                self._stop_core()
                await self._start_core()
        elif self.isolation == "reset":
            await self._reset_core()
        self.current_lineage = cell.lineage

    async def setup(self) -> None:
        a = self.args
        if self.managed and self.mode == "real":
            # The native daemon is started separately. Give it only this benchmark's
            # credential, in the private temporary directory removed by teardown().
            token_path = self.tmpdir / "token"
            with os.fdopen(os.open(token_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as file:
                file.write(self.api_token + "\n")
            folder = shlex.quote(str(self.tmpdir))
            print(f"Start the benchmark daemon with HANDIWORK_CONFIG_DIR={folder}", flush=True)
        if a.in_process:
            from harness.in_process import setup

            await setup(self)
            return
        self.http = httpx.AsyncClient(
            timeout=httpx.Timeout(a.run_timeout_s, connect=5.0),
            auth=CoreToken(self, self.api_token) if self.api_token else None,
        )
        if self.sandbox_url is None:
            port = a.sandbox_port
            if port_in_use(port):
                if self.mode == "real":
                    raise SystemExit(
                        f"port {port} is busy; the real-mode task URLs need the sandbox server there"
                    )
                port = free_port()
            self.server = SandboxServer(port=port).start()
            self.sandbox_url = self.server.base_url
        self.core_port = a.core_port or (free_port() if self.mode == "sim" else CORE_PORT)
        if self.managed and port_in_use(self.core_port):
            raise SystemExit(
                f"port {self.core_port} is busy. If a core is already running there, pass "
                f"--core-url http://127.0.0.1:{self.core_port}"
            )
        if self.mode == "sim":
            write_mock_script(
                self.mock_script_path,
                aliases=self._aliases(),
                click_noise_px=a.click_noise_px,
                latency_ms=a.mock_latency_ms,
            )
            from sim.daemon import HttpReporter, SimDaemon
            from sim.render import SimScreen

            x, y = (float(v) for v in a.sim_window_origin.split(","))
            screen = SimScreen(
                window_frame={"x": x, "y": y, "w": 1200, "h": 880},
                screen_scale=a.sim_scale,
                name_field=a.sim_name_field,
            )
            ws_url = (
                f"ws://127.0.0.1:{self.core_port}/ws"
                if self.managed
                else self.core_url.replace("http", "ws", 1).rstrip("/") + "/ws"
            )
            self.sim = SimDaemon(
                ws_url,
                HttpReporter(self.sandbox_url),
                token=self.api_token,
                screen=screen,
                confirm_policy=a.sim_confirm,
                step_delay_ms=a.sim_step_ms,
                require_approved_plan=not a.sim_lenient,
            )
            await self.sim.start()
            if not self.managed:
                await self.sim.wait_connected(15)
                h = await self.http.get(f"{self.core_url}/health")
                health = h.json() if h.status_code == 200 else {}
                self._check_health(health)
                await self._wait_daemon(health)
        else:
            from harness.macos import MacOS
            from harness.vm_macos import GuestMacOS

            platform = GuestMacOS if a.vm else MacOS
            profile = a.browser_profile_dir
            if a.vm:
                parent = Path(profile) if profile else self.tmpdir
                parent.mkdir(parents=True, exist_ok=True)
                self.guest_profile = tempfile.TemporaryDirectory(prefix="chrome-", dir=parent)
                profile = self.guest_profile.name
            self.macos = platform(
                browser=a.browser,
                close_tabs=a.close_tabs,
                profile_dir=profile,
                window=self._window(),
            )
            if a.vm:
                # The guest screen is small (1024x768): a default-sized window would run past its
                # edge and behind the Dock, leaving targets the cursor cannot reach.
                self.fitted_window = await asyncio.to_thread(self.macos.visible_frame)
                self.macos.window = self._window()
        if self.managed:
            await self._start_core()
        elif self.mode == "real":
            h = await self.http.get(f"{self.core_url}/health")
            health = h.json() if h.status_code == 200 else {}
            self._check_health(health)
            await self._wait_daemon(health)

    async def teardown(self) -> None:
        if self.local_stack is not None:
            # In-process core: run its shutdown, close its client and worker, restore os.environ.
            stack, self.local_stack = self.local_stack, None
            await stack.aclose()
        if self.sim is not None:
            await self.sim.stop()
        self._stop_core()
        if self.server is not None:
            self.server.stop()
        if self.http is not None:
            await self.http.aclose()
        if self.guest_profile:
            self.guest_profile.cleanup()
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    # ----- one run ---------------------------------------------------------------------
    async def _prepare_ui(self, cell: Cell, run_id: str, ctx: dict) -> None:
        task = cell.task
        page = task.sandbox or task.check.get("sandbox")
        source = "sim" if self.mode == "sim" else "page"
        if page:
            reg = await self.http.post(
                f"{self.sandbox_url}/register",
                json=dict(run=run_id, sandbox=page, drift=cell.drift, source=source),
            )
            reg.raise_for_status()
        if task.is_sandbox:
            spec = load_spec(task.sandbox)
            url = f"{self.sandbox_url}/{task.sandbox}/?drift={cell.drift}&run={run_id}"
            if self.mode == "sim":
                await self.sim.load(resolve_view(spec, cell.drift), run_id, url.split("://", 1)[1])
                layout = await self._wait_layout(run_id, 3)
            else:
                layout = await self.open_page(url, run_id, task.app if task.vm_only else None)
            if (
                not layout.get("ready")
                or layout.get("source") != source
                or layout.get("drift") != cell.drift
                or layout.get("sandbox") != task.sandbox
                or layout.get("initial_state") != spec["initial_state"]
            ):
                raise ValueError("sandbox starting state or ready source mismatch")
            if self.mode == "sim":
                return
            problems = viewport_fit(layout)
            if problems:
                raise ValueError(
                    "the sandbox page does not fit the browser viewport, so off-screen controls would be "
                    "missing from the accessibility tree and the run would fail before its first click:\n  "
                    + "\n  ".join(problems[:6])
                    + "\nMake the browser window larger or reset its zoom for 127.0.0.1, then run "
                    "`runner.py --mode real --preflight` again."
                )
            return
        m = self.macos
        ctx["app"] = task.app
        ctx.update(await asyncio.to_thread(m.capture, task, True))
        await asyncio.to_thread(m.do_steps, task.setup, ctx)
        ctx.update(await asyncio.to_thread(m.capture, task, False))
        await asyncio.to_thread(m.do_steps, task.prepare, ctx)
        if task.vm_only and "appearance" in task.drift_types:
            await asyncio.to_thread(
                m.do_step, "appearance", "dark" if cell.drift == "appearance" else "light", ctx
            )
        if cell.run_index >= 3:
            await asyncio.to_thread(m.do_steps, task.drift_setup, ctx)
        if page:
            layout = await self._wait_layout(run_id, 10)
            if (
                not layout.get("ready")
                or layout.get("sandbox") != page
                or layout.get("source") != source
                or layout.get("drift") != cell.drift
                or layout.get("initial_state") != task.check["initial_state"]
            ):
                raise ValueError("auxiliary page starting state or ready source mismatch")
        await asyncio.to_thread(m.activate, task.app)
        if (await m.acheck(task, self.sandbox_url, run_id))[0]:
            raise ValueError("task already satisfied at the starting state")
        ctx["fixture_inventory"] = await asyncio.to_thread(fixture_inventory, task)

    async def _cleanup_ui(self, cell: Cell, ctx: dict) -> None:
        if self.mode == "sim":
            self.sim.unload()
            return
        m = self.macos
        steps = []
        if cell.run_index >= 3:
            steps.extend(cell.task.drift_undo)
        if cell.drift == "appearance":
            steps.append({"appearance": "light"})
        steps.extend(cell.task.undo.get("steps", []))
        errors = []
        if self.args.vm:
            # A menu left open by the agent blocks the app from opening windows for every later
            # task (seen with Finder in the VM). Close any open menu before undoing.
            await asyncio.to_thread(close_menus, m.run)
        for step in steps:
            try:
                await asyncio.to_thread(m.do_steps, [step], ctx)
            except Exception as exc:
                errors.append(str(exc))
                if not self.args.vm:
                    break
        if self.args.vm and cell.task.app == "Finder":
            # Finder can stay wedged after an aborted run; it relaunches by itself in about a second.
            # Through the guest's runner: the test suite killed the host's own Finder here.
            with contextlib.suppress(RuntimeError):
                await asyncio.to_thread(m.run, ["killall", "Finder"])
            await asyncio.sleep(1.5)
        if errors:
            message = f"undo for {cell.task.id} failed: {', '.join(errors)}. {cell.task.undo['description']}"
            if self.args.vm:
                # The clone is thrown away after the session: force the task's app closed so the next
                # task starts clean, instead of ending every remaining task on one stuck undo.
                app = cell.task.app
                if app:
                    try:
                        await asyncio.to_thread(m.force_quit, app)
                    except RuntimeError as exc:
                        # It is still running: what follows in this clone would share its files.
                        print(f"    ! could not quit {app} after a failed undo ({exc}); {message}")
                        raise
                    for _ in range(10):  # Wait for it to exit, or the next `open` can fail with -600.
                        await asyncio.sleep(0.5)
                        try:
                            if not (await asyncio.to_thread(m.run, ["pgrep", "-x", app])).strip():
                                break
                        except RuntimeError:
                            break  # pgrep exits 1 once nothing matches
                    await asyncio.sleep(1.0)
                print(f"    ! {message} (forced {app or 'nothing'} to quit and continued)")
                return
            print(f"    ! {message}")

    async def open_page(self, url: str, run_id: str, browser: str | None = None) -> dict | None:
        """Real mode: open a sandbox page with `open` (no AppleScript), wait for its layout report,
        optionally set the window bounds (--window-bounds, AppleScript), and return the latest layout."""
        m = self.macos
        new_window = not self.browser_window_opened
        await asyncio.to_thread(m.open_url, url, browser, new_window)
        self.browser_window_opened = True
        try:
            layout = await self._wait_layout(run_id, 20)
        except TimeoutError:
            if not self.args.vm:
                raise
            # A fresh guest's first browser launch can take longer than 20 s (first-run setup); the
            # page may also have opened before the browser was ready. Open it once more and wait.
            print(f"    ! the page for {run_id} was not ready after 20 s; opening it again")
            await asyncio.to_thread(m.open_url, url, browser, False)
            layout = await self._wait_layout(run_id, 40)
        if self.args.vm:
            await asyncio.to_thread(m.activate, browser or self.args.browser)
        if self.args.window_bounds:
            await asyncio.to_thread(m.set_browser_bounds, *self._window(), browser)
            await asyncio.sleep(0.8)  # the page re-fits and re-reports its layout after a resize
            layout = await self._wait_layout(run_id, 5)
        await asyncio.sleep(0.3)
        return layout

    def _note_geometry(self, layout: dict | None, meta: dict) -> None:
        """Record the page's viewport, device pixel ratio and scale; warn if they change mid-session
        (a skill compiled at one scale has different coordinates and image fingerprints at another)."""
        if not layout:
            return
        geo = {k: layout.get(k) for k in ("viewport", "device_pixel_ratio", "scale")}
        meta.update(
            viewport=geo["viewport"], device_pixel_ratio=geo["device_pixel_ratio"], page_scale=geo["scale"]
        )
        if self.page_geometry is None:
            self.page_geometry = geo
        elif geo != self.page_geometry:
            if not self.geometry_changes:
                print(f"    ! page geometry changed mid-session: {self.page_geometry} -> {geo}")
            self.geometry_changes.append({"run_id": meta["run_id"], **geo})

    def _window(self) -> tuple[int, int, int, int]:
        a = self.args
        given = (a.window_x, a.window_y, a.window_w, a.window_h)
        fallback = self.fitted_window or DEFAULT_WINDOW
        return tuple(v if v is not None else d for v, d in zip(given, fallback, strict=True))

    async def _wait_layout(self, run_id: str, timeout_s: float) -> dict | None:
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            r = await self.http.get(f"{self.sandbox_url}/layout", params={"run": run_id})
            if r.status_code == 200:
                return r.json()
            await asyncio.sleep(0.2)
        raise TimeoutError(f"sandbox page for {run_id} never reported its layout (page not ready)")

    def _request(self, cell: Cell, skill_id: str | None, run_id: str) -> dict:
        req: dict[str, Any] = {
            "run_id": run_id,
            "arm": cell.arm,
            "task_id": self._request_task_id(cell),
            "prompt": cell.task.prompt,
            "parameters": dict(cell.task.parameters),
            "max_steps": self.args.max_steps or cell.task.max_steps,
            "autopilot": True,
            "model": self.args.model,
        }
        if cell.task.bundle_id and not (cell.task.is_sandbox and not cell.task.vm_only):
            # Native, dense and VM tasks declare their app; the core refuses to observe or act on
            # another one. A drift sandbox runs in whichever --browser was chosen, so it sends none.
            req["bundle_id"] = cell.task.bundle_id
        if cell.arm == ARM_C:
            req.update(
                skill_id=skill_id,
                allow_heal=cell.allow_heal,
                selector_signals=list(cell.selector_signals or ALL_SIGNALS),
                persist_heal=cell.persist_heal,
            )
        problems = run_request_problems(req)
        if problems:
            raise ValueError(f"run_request does not validate: {problems}")
        return req

    async def _final_state(self, cell, run_id):
        token = uuid.uuid4().hex
        response = await self.http.post(
            f"{self.sandbox_url}/challenge", json={"run": run_id, "challenge": token}
        )
        response.raise_for_status()
        if self.sim:
            await self.sim.final_snapshot(token)
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            r = await self.http.get(f"{self.sandbox_url}/state", params={"run": run_id})
            record = r.json()
            if record.get("challenge") == token:
                history = record["history"]
                seq = [b["seq"] for b in history]
                if (
                    record.get("run") != run_id
                    or record.get("sandbox") != (cell.task.sandbox or cell.task.check.get("sandbox"))
                    or record.get("drift") != cell.drift
                    or record.get("source") != ("sim" if self.sim else "page")
                    or not seq
                    or seq != list(range(len(seq)))
                    or record.get("seq") != seq[-1]
                ):
                    raise ValueError("invalid final snapshot identity or sequence")
                return record
            await asyncio.sleep(0.05)
        raise TimeoutError("no final snapshot after last step")

    async def _stored_skill(self, skill_id):
        response = await self.http.get(f"{self.core_url}/api/skills")
        response.raise_for_status()
        return next((s for s in response.json() if s["skill_id"] == skill_id), None)

    @staticmethod
    def _skill_identity(document):
        # The requested ID and bundle are checked on lookup. A checkpoint has its own replay ID.
        metadata = {"skill_id", "stats", "created_ts", "updated_ts"}
        return {key: value for key, value in document.items() if key not in metadata}

    async def _verified_replay(self, lineage):
        skill_id = self.lineage_skill.get(lineage)
        verified = self.documents.get(lineage)
        if not skill_id or not verified:
            return None, "no_verified_compile"
        identity = self._skill_identity(verified)
        stored = await self._stored_skill(skill_id)
        if stored and self._skill_identity(stored) == identity:
            return skill_id, None
        reason = "changed" if stored else "missing"
        # On a benchmark DB the executor saves the previous document AND its private context
        # before the first persisted repair of a run. Replay that revision through the normal API.
        checkpoint_id = self.checkpoint_ids.get(lineage)
        if checkpoint_id:
            checkpoint = await self._stored_skill(checkpoint_id)
            if checkpoint and self._skill_identity(checkpoint) == identity:
                self.lineage_skill[lineage] = checkpoint_id
                self.documents[lineage] = checkpoint
                return checkpoint_id, "restored_" + reason
        return None, reason

    async def _recover(self, run_id):
        """The run's result after its request was lost, or None when the request never reached the
        core: the core, answering, has not heard of the run for `not_started_s` and never said it
        was acting on it (it answers 202 for a run it is acting on, and keeps the result of one it
        finished). Anything else that leaves the run's state unknown stops the benchmark before the
        UI is changed under a running core."""
        deadline = time.monotonic() + self.args.run_timeout_s
        unknown_since = None
        acknowledged = False  # a run the core said it was acting on never counts as not started
        while time.monotonic() < deadline:
            try:
                r = await self.http.get(f"{self.core_url}/api/runs/{run_id}", timeout=5)
            except httpx.TransportError:
                # Losing a status response says nothing about whether the core is still acting.
                unknown_since = None
            else:
                if r.status_code == 200:
                    return r
                if r.status_code == 404:
                    unknown_since = unknown_since or time.monotonic()
                    if not acknowledged and time.monotonic() - unknown_since >= self.not_started_s:
                        return None
                elif r.status_code == 202:
                    # Codex, round 31: a core that exits after acting and before storing the result
                    # then answers 404; that run did start, and its state stays unknown.
                    acknowledged = True
                    unknown_since = None
                else:
                    break
            await asyncio.sleep(0.2)
        raise RuntimeError(f"could not establish completion of {run_id}; stopping before changing the UI")

    def _skip_task(self, cell, run_id, outcome, reason):
        self.task_skips[cell.task.id] = reason
        print(f"skip {cell.task.id}: {reason}")
        append_jsonl(
            self.results / "runs_meta.jsonl",
            {
                "session": self.session,
                "run_id": run_id,
                "task_id": cell.task.id,
                "mode": self.mode,
                "vm": self.args.vm,
                "vm_run_name": os.environ.get("HANDIWORK_VM_RUN_NAME") if self.args.vm else None,
                "arm": cell.arm,
                "trial": cell.trial,
                "run_index": cell.run_index,
                "drift_type": cell.drift,
                "purpose": cell.purpose,
                "logged": False,
                "outcome": outcome,
                "reason": reason,
            },
        )

    async def execute(self, cell: Cell, attempt: int = 0) -> dict:
        """Run one cell end to end. Returns a summary dict (row or None, success, cost, result)."""
        await self._ensure_core(cell)
        self._verify_health((await self.http.get(f"{self.core_url}/health")).json())
        run_id = new_run_id()
        ctx: dict[str, Any] = {"run_id": run_id, "drift": cell.drift}
        skill_id = None
        lineage_reason = None
        replay = cell.arm == ARM_C and cell.run_index > 1
        if replay:
            skill_id, lineage_reason = await self._verified_replay(cell.lineage)
        no_skill = replay and skill_id is None
        req = self._request(cell, skill_id, run_id)
        trace: dict[str, Any] = {
            "run_id": run_id,
            "session": self.session,
            "cell": cell.describe(),
            "purpose": cell.purpose,
            "lineage": cell.lineage,
            "request": req,
        }
        result: dict | None = None
        error: str | None = None
        outcome = "attempt"
        if no_skill:
            outcome, error = "replay_unavailable", "No matching skill from a verified successful compile"
        else:
            try:
                await self._prepare_ui(cell, run_id, ctx)
            except Exception as exc:
                self.totals.harness_errors += 1
                self._skip_task(cell, run_id, "preparation_failed", str(exc))
                self._write_trace(run_id, {**trace, "outcome": "preparation_failed", "error": str(exc)})
                await self._cleanup_ui(cell, ctx)
                return {"row": None, "run_id": run_id}
            if self.args.vm:
                # Launching an app can raise banners over the top right of the screen.
                await asyncio.to_thread(self.macos.dismiss_notifications)
        t0 = time.perf_counter()
        watch = Watch()
        self.core_fresh = False
        try:
            if not error:
                try:
                    if replay and cell.persist_heal and self.benchmark_db:
                        self.checkpoint_ids[cell.lineage] = (
                            "benchmark_before_" + uuid.uuid5(uuid.NAMESPACE_URL, run_id).hex
                        )
                    confirms = cell.task.stand_in_confirms if self.stand_in else []
                    watching = self.stand_in.watch(confirms) if confirms else contextlib.nullcontext(watch)
                    with watching as watch:
                        r = await self.http.post(f"{self.core_url}/api/run", json=req)
                except httpx.TransportError:
                    r = await self._recover(run_id)
                    if r is None:
                        error = CORE_NOT_REACHED
            if error:
                pass
            elif r.status_code != 200:
                error = f"core HTTP {r.status_code}: {r.text[:300]}"
            else:
                result = r.json()
                if not isinstance(result, dict):
                    raise ValueError(f"run_result is a {type(result).__name__}, not an object")
                problems = run_result_problems(result)
                if problems:
                    trace["run_result_problems"] = problems
                    error = f"run_result does not match run.schema.json: {problems[0]}"
        except (httpx.HTTPError, ValueError) as e:
            error = f"core request failed: {type(e).__name__}: {e}"
            if not isinstance(result, dict):
                result = None
        wall_ms = (time.perf_counter() - t0) * 1000
        if outcome == "attempt" and error and result is None:
            self.totals.core_errors += 1
        if result is not None and error is None and result.get("error"):
            error = str(result["error"])[:500]
        retried = error in (UNREACHABLE, CORE_NOT_REACHED)
        if outcome == "attempt" and retried and attempt < UNREACHABLE_RETRIES:
            return await self._rerun_unreachable(cell, attempt, run_id, trace, result, ctx, error)
        echoed = (result or {}).get("run_id")
        if result is not None and echoed != run_id:
            self.totals.run_id_mismatches += 1
            trace["run_id_echo"] = echoed
            outcome, error, result = "invalid_result", "Core returned a different run_id", None
        if (
            result
            and skill_id
            and cell.run_index > 1
            and result.get("ok")
            and (result.get("skill_id") != skill_id or result.get("compiled"))
        ):
            outcome, error, result = "invalid_result", "Core did not replay the requested skill", None
        if trace.get("run_result_problems"):
            result = None
            outcome = "invalid_result"

        # success comes from the app's own end state, never from result["ok"]
        if outcome == "replay_unavailable":
            success, evidence, cerr, layout = False, {"reason": error}, None, None
        elif cell.task.is_sandbox or cell.task.check["type"] == "beacon_state":
            spec = load_spec(cell.task.sandbox) if cell.task.is_sandbox else None
            expected = expected_state(spec) if spec else cell.task.check["expected"]
            state_rec = None
            try:
                state_rec = await self._final_state(cell, run_id)
                success, evidence = sandbox_success(expected, state_rec)
            except (ValueError, TimeoutError, httpx.HTTPError) as exc:
                outcome, error = "observation_failed", str(exc)
                success, evidence = False, {"reason": error}
            lr = await self.http.get(f"{self.sandbox_url}/layout", params={"run": run_id})
            layout = lr.json() if lr.status_code == 200 else None
            cerr = None
            if spec:
                dismiss = [b["id"] for b in spec["popup"]["buttons"]] if spec.get("popup") else []
                cerr = click_error_px((result or {}).get("steps") or [], layout, spec["target_ids"], dismiss)
            trace.update(state=state_rec, layout=layout)
        else:
            layout = None
            try:
                success, evidence = await self.macos.acheck(cell.task, self.sandbox_url, run_id)
                if inventory := ctx.get("fixture_inventory"):
                    changes = await asyncio.to_thread(fixture_changes, inventory)
                    evidence.update(changes)
                    success = success and not any(changes.values())
            except Exception as e:
                outcome, error = "observation_failed", f"postcondition check failed to run: {e}"
                success, evidence = False, {"reason": error}
            cerr = None
        if outcome == "invalid_result":
            success = False
        trace.update(result=result, success=success, evidence=_jsonable(evidence), error=error)

        skill = (result or {}).get("skill_id")
        if cell.lineage and skill and result["ok"] and success:
            if cell.run_index == 1 and result.get("compiled"):
                document = await self._stored_skill(skill)
                if document:
                    self.documents[cell.lineage] = document
                    self.lineage_skill[cell.lineage] = skill
            elif cell.persist_heal and skill == skill_id:
                self.documents[cell.lineage] = await self._stored_skill(skill)

        row_kwargs = dict(
            task_id=cell.task.id,
            category=cell.task.category,
            arm=cell.arm,
            run_index=cell.run_index,
            drift_type=None if cell.drift == "appearance" else cell.drift,
            selector_signals=cell.selector_signals if cell.arm == ARM_C else None,
            trial=cell.trial,
            success=success,
            click_error=cerr,
            mode=self.mode,
            run_id=run_id,
            wall_ms=wall_ms,
            provider=self.provider,
            model=self.model,
            session=self.session,
            seed=self.seed,
            outcome=outcome,
            purpose=cell.purpose if cell.purpose != "setup" else "main",
            allow_heal=cell.allow_heal if cell.arm == ARM_C else None,
            agent_ok=(result or {}).get("ok") if isinstance((result or {}).get("ok"), bool) else None,
        )
        try:
            row = build_row(**row_kwargs, result=result, error=error)
        except (ValueError, TypeError, AttributeError) as e:
            # telemetry that cannot go into a valid row: keep the run, drop the bad telemetry, say why
            error = f"unusable telemetry in run_result ({e}); {error or ''}"[:500]
            row = build_row(**row_kwargs, result=None, error=error)
        self.totals.runs += 1
        if row["estimated_cost_usd"] is not None:
            self.totals.spent_known += row["estimated_cost_usd"]
        elif outcome != "replay_unavailable" and self.provider not in {"mock", "local"}:
            # Telemetry aggregates calls. With incomplete usage, reserve for every reported call
            # and retain any known subtotal. An entirely missing result has no reliable call count.
            tel = (result or {}).get("telemetry", {})
            calls = row["vlm_calls"] if row["vlm_calls"] is not None else req["max_steps"] + 2
            self.totals.spent_known += tel.get("cost_usd", 0)
            self.totals.unknown_calls += calls
            self.totals.reserved_usd += calls * unknown_call_bound(tel.get("model_used") or self.model)
        silent = is_silent_failure(row)
        meta = {
            "vm": self.args.vm,
            "vm_run_name": os.environ.get("HANDIWORK_VM_RUN_NAME") if self.args.vm else None,
            "run_id": run_id,
            "session": self.session,
            "provider": self.provider,
            "model": self.model,
            "purpose": cell.purpose,
            "logged": cell.log_row,
            "lineage": cell.lineage,
            "allow_heal": cell.allow_heal if cell.arm == ARM_C else None,
            "persist_heal": cell.persist_heal if cell.arm == ARM_C else None,
            "silent_failure": silent,
            "selector_signals": row["selector_signals"],
            "request_task_id": req["task_id"],
            "core_run_id": echoed,
            "agent_ok": (result or {}).get("ok"),
            "compiled": (result or {}).get("compiled"),
            "skill_id": skill,
            "success": success,
            "isolation": self.isolation,
            "lineage_had_skill": None if cell.arm != ARM_C else not no_skill,
            "lineage_skill_reason": lineage_reason,
            "mode": self.mode,
            "task_id": cell.task.id,
            "arm": cell.arm,
            "run_index": cell.run_index,
            "drift_type": cell.drift,
            "trial": cell.trial,
            "estimated_cost_usd": row["estimated_cost_usd"],
            "ts": row["ts"],
        }
        meta.update(
            {
                k: evidence[k]
                for k in ("submissions", "end_state_matches", "extra_files", "missing_files", "changed_files")
                if k in evidence
            }
        )
        if self.stand_in:
            # Confirmations a stand-in user gave because the prompt asked for them; 0 means unattended.
            meta.update(stand_in_confirmations=watch.presses, stand_in_declined=watch.declined)
        self._note_geometry(layout, meta)
        if meta["logged"]:
            append_jsonl(self.results / "runs.jsonl", row)
            self.totals.rows += 1
            self.totals.successes += int(success)
            self.totals.silent_failures += int(silent)
        append_jsonl(self.results / "runs_meta.jsonl", meta)
        trace["row"] = row
        self._write_trace(run_id, trace)
        if outcome != "replay_unavailable":
            await self._cleanup_ui(cell, ctx)
        return {
            "row": row,
            "success": success,
            "cost": row["estimated_cost_usd"],
            "result": result,
            "run_id": run_id,
            "silent": silent,
        }

    async def _rerun_unreachable(self, cell, attempt, run_id, trace, result, ctx, error=UNREACHABLE) -> dict:
        self.totals.unreachable_retries += 1
        tel = (result or {}).get("telemetry") or {}
        self.totals.spent_known += tel.get("cost_usd") or 0
        if (tel.get("price_unknown") or tel.get("usage_unknown")) and self.provider not in {"mock", "local"}:
            # Calls made before the connection failed count like any other unpriced call.
            calls = tel.get("vlm_calls") or 0
            self.totals.unknown_calls += calls
            self.totals.reserved_usd += calls * unknown_call_bound(tel.get("model_used") or self.model)
        what = "core not reached" if error == CORE_NOT_REACHED else "model unreachable"
        failed = {"result": result, "outcome": what.replace(" ", "_"), "error": error}
        self._write_trace(run_id, {**trace, **failed})
        append_jsonl(
            self.results / "runs_meta.jsonl",
            {
                "run_id": run_id, "session": self.session, "outcome": failed["outcome"], "logged": False,
                "purpose": cell.purpose, "task_id": cell.task.id, "arm": cell.arm,
                "run_index": cell.run_index, "drift_type": cell.drift, "retry": attempt + 1,
            },
        )
        await self._cleanup_ui(cell, ctx)
        if self._over_budget():
            # The failed attempt's cost is in; another full attempt would start past the budget.
            self.totals.skipped.append(cell.describe())
            print(
                f"           {what} in {cell.describe()} ({run_id}); not rerun: "
                f"BUDGET REACHED (${self.totals.spent_bound:.4f} >= ${self.args.budget_usd:.2f})"
            )
            return {"row": None, "run_id": run_id}
        print(
            f"           {what} in {cell.describe()} ({run_id}); "
            f"rerunning in {self.unreachable_wait_s:.0f} s (retry {attempt + 1} of {UNREACHABLE_RETRIES})"
        )
        await asyncio.sleep(self.unreachable_wait_s)
        return await self.execute(cell, attempt + 1)

    def _write_trace(self, run_id: str, trace: dict) -> None:
        self.trace_dir.mkdir(parents=True, exist_ok=True)
        (self.trace_dir / f"{run_id}.json").write_text(json.dumps(_jsonable(trace), indent=1))

    # ----- the loop ----------------------------------------------------------------------
    def _over_budget(self) -> bool:
        return self.totals.spent_bound >= self.args.budget_usd

    async def run(self) -> Totals:
        cells = self.cells
        total = len(cells)
        print(
            f"session {self.session}: {total} planned runs, mode={self.mode}, isolation={self.isolation}, "
            f"budget ${self.args.budget_usd:.2f}"
        )
        checked_tasks = set()
        for i, cell in enumerate(cells):
            if cell.task.id in self.task_skips:
                continue
            if self._over_budget():
                self.totals.skipped += [c.describe() for c in cells[i:] if c.task.id not in self.task_skips]
                print(
                    f"\nBUDGET REACHED: ${self.totals.spent_bound:.4f} >= ${self.args.budget_usd:.2f}. "
                    f"Stopping cleanly; skipped {len(self.totals.skipped)} of {total} planned runs."
                )
                break
            if self.macos and cell.task.id not in checked_tasks:
                checked_tasks.add(cell.task.id)
                app = self.args.browser if cell.task.is_sandbox and not cell.task.vm_only else cell.task.app
                try:
                    installed = await asyncio.to_thread(self.macos.app_installed, app)
                except Exception as exc:
                    self.totals.harness_errors += 1
                    self._skip_task(cell, new_run_id(), "preparation_failed", str(exc))
                    continue
                if not installed:
                    self._skip_task(cell, new_run_id(), "missing_app", f"{app} not installed")
                    continue
            out = await self.execute(cell)
            self._print(i, total, cell, out)
            row = out["row"]
            if (
                cell.verify_after_heal
                and row is not None
                and row["success"] and row["agent_ok"]
                and row["heals"] > 0
                and cell.allow_heal
                and cell.persist_heal
                and not self._over_budget()
            ):
                vcell = replace(cell, run_index=4, purpose="verify", verify_after_heal=False)
                v = await self.execute(vcell)
                self.totals.verify_runs += 1
                self._print(i, total, vcell, v)
                if v["row"] is not None:
                    vr = v["row"]
                    append_jsonl(
                        self.results / "heal_checks.jsonl",
                        {
                            "session": self.session,
                            "run_id": row["run_id"],
                            "verify_run_id": vr["run_id"],
                            "skill_id": row["skill_id"],
                            "task_id": cell.task.id,
                            "arm": cell.arm,
                            "drift_type": cell.drift,
                            "trial": cell.trial,
                            "mode": self.mode,
                            "success": vr["success"],
                            "vlm_calls": vr["vlm_calls"],
                            "heals": vr["heals"],
                            "estimated_cost_usd": vr["estimated_cost_usd"],
                            "ts": vr["ts"],
                        },
                    )
        return self.totals

    def _print(self, i: int, total: int, cell: Cell, out: dict) -> None:
        row = out["row"]
        if row is None:
            return
        mark = "ok    " if out["success"] else ("SILENT" if out.get("silent") else "FAIL  ")
        num = f"[{i + 1:>4}/{total}]" if cell.purpose != "verify" else " " * (len(str(total)) * 2 + 4)
        cost = row["estimated_cost_usd"]
        cost_text = "unknown" if cost is None else f"${cost:.4f}"
        print(
            f"{num} {mark} {cell.describe():<70} vm={str(self.args.vm).lower()} "
            f"calls={str(row['vlm_calls']):<3} "
            f"cost={cost_text}  {self.totals.cost_text}"
            f"{'  err=' + row['error'][:60] if row['error'] else ''}"
        )

    def write_session(self, skipped_tasks: list[str]) -> Path:
        t = self.totals
        path = self.results / "sessions" / f"{self.session}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        info = {
            "session": self.session,
            "mode": self.mode,
            "isolation": self.isolation,
            "args": {k: v for k, v in vars(self.args).items()},
            "provider": self.provider,
            "model": self.model,
            "seed": self.seed,
            "planned_runs": len(self.cells),
            "runs": t.runs,
            "rows": t.rows,
            "successes": t.successes,
            "verify_runs": t.verify_runs,
            "silent_failures": t.silent_failures,
            "run_id_mismatches": t.run_id_mismatches,
            "core_starts": t.core_starts,
            "resets": t.resets,
            "unreachable_retries": t.unreachable_retries,
            "elapsed_s": round(time.monotonic() - self.started, 1),
            "health_problems": self.health_problems,
            "page_geometry": self.page_geometry,
            "page_geometry_changes": self.geometry_changes,
            "core_errors": t.core_errors,
            "harness_errors": t.harness_errors,
            "spent_usd": None if t.unknown_calls else round(t.spent_known, 6),
            "spent_known": round(t.spent_known, 6),
            "spent_bound": round(t.spent_bound, 6),
            "unknown_calls": t.unknown_calls,
            "budget_usd": self.args.budget_usd,
            "skipped_runs": t.skipped,
            "tasks_not_run": skipped_tasks + [f"{k}: {v}" for k, v in self.task_skips.items()],
            "sim_protocol_violations": list(self.sim.violations) if self.sim else None,
        }
        path.write_text(json.dumps(_jsonable(info), indent=1))
        return path


def _jsonable(obj: Any) -> Any:
    return json.loads(json.dumps(obj, default=str))


# ----- CLI -------------------------------------------------------------------------------------
def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(
        description="Handiwork 3-arm benchmark runner", formatter_class=argparse.ArgumentDefaultsHelpFormatter
    )
    ap.add_argument("--mode", choices=("sim", "real"), default="sim")
    ap.add_argument("--tasks", help="comma-separated task ids (default: every task runnable in this mode)")
    ap.add_argument("--categories", help="comma-separated: native,dense,drift")
    ap.add_argument("--arms", default="a,b,c", help="comma-separated: a,b,c or full arm names")
    ap.add_argument(
        "--in-process", action="store_true", help="Simulate through the core ASGI routes in memory"
    )
    ap.add_argument("--seed", type=int, help="Seed for arm order within each task and trial")
    ap.add_argument("--trials", type=int, default=1)
    ap.add_argument(
        "--drift-types",
        help=f"comma-separated subset of {','.join(DRIFT_TYPES)} for run 3 (also appearance with --vm)",
    )
    ap.add_argument(
        "--ablate-selectors",
        action="store_true",
        help="also run arm C run 3 per drift type x selector subset x allow_heal",
    )
    ap.add_argument("--budget-usd", type=float, default=2.00)
    ap.add_argument(
        "--isolation",
        choices=("auto", "reset", "restart", "task-suffix", "none"),
        default="auto",
        help="how arm C lineages get an empty skill library: reset (auto) = one core, POST /api/reset "
        "between lineages; restart = fresh core process and database per lineage; task-suffix = one core, "
        "a distinct request task_id per lineage; none = share (contaminated)",
    )
    ap.add_argument(
        "--core-cmd",
        help=(
            "command that starts the core "
            "(default: uv run --project ../agent-core python -m handiwork_core)"
        ),
    )
    ap.add_argument("--core-url", help="use an already running core instead of starting one")
    ap.add_argument(
        "--core-port", type=int, help="port for a managed core (default: free port in sim, 18420 in real)"
    )
    ap.add_argument("--core-start-timeout-s", type=float, default=90.0)
    ap.add_argument("--sandbox-port", type=int, default=SANDBOX_PORT)
    ap.add_argument("--sandbox-url", help="use an already running sandbox server")
    ap.add_argument("--results-dir", default=str(RESULTS_DIR))
    ap.add_argument("--run-timeout-s", type=float, default=180.0)
    ap.add_argument("--max-steps", type=int, help="override every task's max_steps")
    ap.add_argument("--model", help="model override sent in run_request.model")
    ap.add_argument("--dry-plan", action="store_true", help="print the planned runs and exit")
    g = ap.add_argument_group("sim mode")
    g.add_argument("--click-noise-px", type=float, default=3.0, help="mock script click_noise_px (arm A)")
    g.add_argument(
        "--mock-latency-ms", type=float, default=20.0, help="mock script latency_ms per model call"
    )
    g.add_argument(
        "--sim-step-ms", type=float, default=0.0, help="simulated actuation time per executed step"
    )
    g.add_argument(
        "--sim-confirm",
        choices=("space", "esc", "timeout"),
        default="space",
        help="simulated operator answer to plans that cannot be auto-confirmed",
    )
    g.add_argument(
        "--sim-lenient", action="store_true", help="execute steps even for plans never previewed/approved"
    )
    g.add_argument(
        "--sim-window-origin", default="100,100", help="simulated window top-left in global points (x,y)"
    )
    g.add_argument("--sim-scale", type=float, default=1.0, help="simulated screen backing scale (1 or 2)")
    g.add_argument(
        "--sim-name-field",
        choices=("title", "description"),
        default="title",
        help="where the simulated AX tree puts web controls' names (Chrome often uses description)",
    )
    g = ap.add_argument_group(
        "real mode (not exercised by the harness builder)",
        "Pages open with `open` and need no extra permission. --window-bounds and --close-tabs script the "
        "browser with AppleScript, which makes macOS ask once for Automation consent (System Settings > "
        "Privacy & Security > Automation). Keep one window size and browser zoom for a whole session.",
    )
    g.add_argument("--vm", action="store_true", help="enable disposable-guest tasks and window automation")
    g.add_argument("--browser", default="Google Chrome")
    g.add_argument(
        "--browser-profile-dir",
        help="run the browser with its own profile folder (a Chromium --user-data-dir) at "
        "--window-x/y/w/h, so the benchmark never touches your own tabs, extensions or zoom "
        "setting. Recommended for any run with a real model.",
    )
    g.add_argument(
        "--vlm", help="HANDIWORK_VLM for a managed core in real mode (anthropic, openai, local, auto)"
    )
    g.add_argument(
        "--allow-personal-apps",
        action="store_true",
        help="include tasks whose screenshots show personal data (Notes, Calendar)",
    )
    g.add_argument("--daemon-reconnect-wait-s", type=float, default=6.0)
    g.add_argument(
        "--stand-in-confirm",
        action="store_true",
        help="with --vm: press Space in the guest for the confirmations a task's prompt asks for "
        "(stand_in_confirms), read from the daemon's log; each press is counted in runs_meta.jsonl",
    )
    g.add_argument("--daemon-log", help="the daemon's log file, for --stand-in-confirm")
    g.add_argument(
        "--window-bounds",
        action="store_true",
        help="set the browser window to --window-x/y/w/h with AppleScript (Automation consent prompt)",
    )
    g.add_argument(
        "--close-tabs",
        action="store_true",
        help="close each run's tab afterwards with AppleScript (Automation consent prompt); "
        "without it every run leaves a tab open",
    )
    # Unset values default to DEFAULT_WINDOW, or with --vm to the guest screen's usable area.
    g.add_argument("--window-x", type=int, help="browser window left edge, global points (default 80)")
    g.add_argument("--window-y", type=int, help="browser window top edge, global points (default 60)")
    g.add_argument("--window-w", type=int, help="browser window width, points (default 1200)")
    g.add_argument("--window-h", type=int, help="browser window height, points (default 900)")
    g = ap.add_argument_group("preflight (no clicks; real mode not exercised)")
    g.add_argument(
        "--preflight",
        action="store_true",
        help="open one sandbox page, compare what the core sees (POST /api/observe) with its spec and "
        "layout, print a report and exit without any run request",
    )
    g.add_argument("--preflight-max-depth", type=int, default=40)
    g.add_argument("--preflight-max-nodes", type=int, default=2000)
    g.add_argument("--preflight-retries", type=int, default=5)
    g.add_argument("--preflight-dump-daemon", help="also save full observations from this daemon binary")
    args = ap.parse_args(argv)
    args.arms = [ARM_SHORT.get(a.strip(), a.strip()) for a in args.arms.split(",") if a.strip()]
    bad = [a for a in args.arms if a not in ARMS]
    if bad:
        ap.error(f"unknown arm(s) {bad}")
    args.drift_types = [d.strip() for d in args.drift_types.split(",")] if args.drift_types else None
    drifts = list(DRIFT_TYPES)
    if args.stand_in_confirm and not args.vm:
        ap.error("--stand-in-confirm presses keys in a disposable guest: it needs --vm")
    if args.vm:
        if args.mode != "real":
            ap.error("--vm requires --mode real")
        if args.core_cmd or args.core_port:
            ap.error("--vm uses the host core via --core-url")
        if args.stand_in_confirm and not args.daemon_log:
            ap.error("--stand-in-confirm needs --daemon-log")
        args.core_url = args.core_url or f"http://192.168.64.1:{CORE_PORT}"
        args.close_tabs = args.window_bounds = True
        drifts.append("appearance")
    if args.drift_types and not set(args.drift_types) <= set(drifts):
        ap.error(f"--drift-types must be a subset of {drifts}")
    args.tasks = [t.strip() for t in args.tasks.split(",")] if args.tasks else None
    args.categories = [c.strip() for c in args.categories.split(",")] if args.categories else None
    if args.in_process and (
        args.mode != "sim" or args.core_url or args.core_cmd or args.vlm not in (None, "mock")
    ):
        ap.error("--in-process requires the managed sim interface and mock provider")
    if args.trials < 1:
        ap.error("--trials must be >= 1")
    return args


async def amain(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    tasks, not_run = select_tasks(
        load_tasks(), args.mode, args.tasks, args.categories, args.allow_personal_apps, args.vm
    )
    for reason in not_run:
        print(f"skip task {reason}")
    if not tasks:
        print("no tasks to run")
        return 1
    if args.preflight:
        sandbox_tasks = [t for t in tasks if t.is_sandbox]
        if len(sandbox_tasks) != 1:
            print("--preflight needs exactly one sandbox task, e.g. --tasks sandbox_exporter_export_csv")
            return 1
        return await run_preflight(args, sandbox_tasks[0])
    runner = Runner(args, tasks)
    if args.dry_plan:
        for i, c in enumerate(runner.cells, 1):
            print(f"{i:>4} {c.describe()}" + (f" [lineage {c.lineage}]" if c.lineage else ""))
        shutil.rmtree(runner.tmpdir, ignore_errors=True)
        return 0
    if args.mode == "real":
        print(
            "REAL MODE drives real applications on this Mac. Make sure the daemon is running and nothing "
            "important is open in the apps under test."
        )
    try:
        await runner.setup()
        await runner.run()
    finally:
        with contextlib.suppress(Exception):
            await runner.teardown()
    path = runner.write_session(not_run)
    t = runner.totals
    print(
        f"\n{t.rows} rows appended to {Path(args.results_dir) / 'runs.jsonl'} "
        f"({t.successes} successful by end-state check), {t.verify_runs} verify runs, "
        f"{t.core_errors} core errors, {t.harness_errors} harness errors, "
        f"{t.unreachable_retries} reruns after the model was unreachable, spent {t.cost_text}."
    )
    if t.skipped:
        print(f"Skipped because of the budget: {len(t.skipped)} runs (listed in {path}).")
    if runner.sim and runner.sim.violations:
        print(
            f"Simulated daemon saw {len(runner.sim.violations)} protocol violations, "
            f"e.g. {runner.sim.violations[0]}"
        )
    print(f"session summary: {path}  ({runner_elapsed(path)} s)")
    return 0


def runner_elapsed(path: Path) -> float:
    try:
        return json.loads(path.read_text()).get("elapsed_s")
    except (OSError, ValueError):
        return float("nan")


async def observe_summary(http: httpx.AsyncClient, core_url: str, args: argparse.Namespace) -> dict:
    """POST /api/observe, retrying while the core has no daemon (503), is busy (409) or the page's
    accessibility tree is still empty (interactive_count 0, e.g. Chrome not yet exposing web content)."""
    body = {
        "include": ["ax_tree"],
        "max_depth": args.preflight_max_depth,
        "max_nodes": args.preflight_max_nodes,
    }
    last: dict = {}
    for attempt in range(max(1, args.preflight_retries)):
        r = await http.post(f"{core_url}/api/observe", json=body)
        if r.status_code in (404, 405):
            raise SystemExit(f"the core at {core_url} has no POST /api/observe (HTTP {r.status_code})")
        if r.status_code == 200:
            last = r.json()
            if int(last.get("interactive_count") or 0) > 0:
                return last
        if attempt + 1 < args.preflight_retries:
            await asyncio.sleep(1.0)
    if not last:
        raise RuntimeError(f"POST /api/observe kept failing (last HTTP {r.status_code}: {r.text[:200]})")
    return last


async def run_preflight(args: argparse.Namespace, task: Task) -> int:
    """The no-click preflight (see harness/preflight.py). In real mode it opens the page in the browser
    (NOT EXERCISED); in sim mode the simulated daemon shows it, which checks the plumbing only."""
    from harness.preflight import compare_layout, compare_targets, format_report, verdict, viewport_fit

    runner = Runner(args, [task])
    runner.cells = []
    run_id = f"preflight-{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:6]}"
    view = resolve_view(load_spec(task.sandbox), "none")
    code = 1
    try:
        await runner.setup()
        url = f"{runner.sandbox_url}/{task.sandbox}/?drift=none&run={run_id}"
        if args.mode == "sim":
            await runner.sim.load(view, run_id, url.split("://", 1)[1])
        else:
            where = f" at {runner._window()}" if args.window_bounds else ""
            browser = task.app if task.vm_only else args.browser
            print(f"opening {url} in {browser}{where} (no clicks will be sent)")
            await runner.open_page(url, run_id, browser)
        early = None
        if args.preflight_dump_daemon:
            # What a replay sees in its first two seconds: the page's controls may not be readable yet.
            early = await asyncio.to_thread(
                subprocess.run,
                [args.preflight_dump_daemon, "--dump-observation", "--include", "ax_tree",
                 "--enable-web-ax", "--repeat", "8", "--interval-ms", "250"],
                capture_output=True, text=True, timeout=60, check=False,
            )
        summary = await observe_summary(runner.http, runner.core_url, args)
        summary_problems = problems("run.schema.json#/$defs/observe_summary", summary)
        if summary_problems:
            print(f"note: the /api/observe response does not match observe_summary: {summary_problems[0]}")
        lr = await runner.http.get(f"{runner.sandbox_url}/layout", params={"run": run_id})
        layout = lr.json() if lr.status_code == 200 else None
        targets = compare_targets(summary, view)
        layout_cmp = compare_layout(summary, layout, view)
        v = verdict(summary, targets, layout_cmp, viewport_fit(layout))
        print(format_report(task.id, summary, targets, layout_cmp, v))
        out = Path(args.results_dir) / "preflight" / f"{run_id}.json"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(
            json.dumps(
                _jsonable(
                    {
                        "run_id": run_id,
                        "task_id": task.id,
                        "mode": args.mode,
                        "summary": summary,
                        "layout": layout,
                        "targets": targets,
                        "layout_comparison": layout_cmp,
                        "summary_schema_problems": summary_problems,
                        "verdict": v,
                    }
                ),
                indent=1,
            )
        )
        print(f"report saved to {out}")
        if args.preflight_dump_daemon:
            # Full observations as the daemon reads them (frames, names, focus), a few in a row, to
            # see what the core's control list was built from just after the page loaded.
            dump = await asyncio.to_thread(
                subprocess.run,
                [args.preflight_dump_daemon, "--dump-observation", "--bundle", summary.get("bundle_id") or "",
                 "--include", "ax_tree", "--enable-web-ax", "--repeat", "3", "--interval-ms", "1500"],
                capture_output=True, text=True, timeout=60, check=False,
            )
            raw = out.with_suffix(".observations.jsonl")
            raw.write_text(dump.stdout)
            if early is not None:
                out.with_suffix(".early.jsonl").write_text(early.stdout)
            print(f"daemon observations saved to {raw} (exit {dump.returncode})")
        code = 0 if v["ok"] else 1
    finally:
        if args.mode == "real" and runner.macos is not None:
            with contextlib.suppress(Exception):
                await asyncio.to_thread(
                    runner.macos.close_browser_tabs, f"run={run_id}", task.app if task.vm_only else None
                )
        with contextlib.suppress(Exception):
            await runner.teardown()
    return code


def main(argv: list[str] | None = None) -> int:
    with contextlib.suppress(AttributeError, ValueError):
        sys.stdout.reconfigure(line_buffering=True)  # live progress even when piped to a file
    return asyncio.run(amain(argv))


if __name__ == "__main__":
    sys.exit(main())
