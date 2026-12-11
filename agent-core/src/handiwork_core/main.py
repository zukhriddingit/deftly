import asyncio
import hmac
import logging
import os
import time
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from uuid import uuid4

from fastapi import FastAPI, HTTPException, Request, Response, WebSocket
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import ValidationError
from starlette.websockets import WebSocketDisconnect

from handiwork_core import __version__, paths
from handiwork_core.compiler.skill_compiler import compile_recording
from handiwork_core.compiler.skill_schema import ordered_steps
from handiwork_core.contracts import (
    AbortResponse,
    Conflict,
    CoreError,
    Envelope,
    Health,
    ObserveRequest,
    RecordedSkill,
    RecordRequest,
    RecordStarted,
    RunProgress,
    RunRequest,
    RunResult,
)
from handiwork_core.grounding.hybrid_grounder import model_target
from handiwork_core.ipc import Session, TreeLimits
from handiwork_core.memory.episodic_store import Store
from handiwork_core.mood import StuckTracker, element_names, help_only
from handiwork_core.observation import normalized, summary
from handiwork_core.runner import COMPILED, HYBRID, Run, log_event, memory_enabled, render_request
from handiwork_core.settings import load_settings
from handiwork_core.timeouts import Timeouts
from handiwork_core.vlm.router import Router

KEY_SYMBOLS = {"cmd": "⌘", "shift": "⇧", "alt": "⌥", "ctrl": "⌃", "fn": "fn "}
LEGACY_DB = "data/handiwork.db"
CLICKS = {"click", "double_click", "right_click"}
RECORDING_NAME = "Recorded task"
# A stop sent over REST: the daemon flushes its buffered recorded_action messages with no
# completion reply (agent-core/SCHEMA_REQUESTS.md). Keep listening until none has arrived for
# RECORD_QUIET_S, at most RECORD_SETTLE_S, so the last click or keystroke is not lost.
# A click's message waits for its context (hit test, anchor crop, a window tree that takes up to a
# second in Chrome), so the quiet window is longer than that (Gemini review).
RECORD_CONSENT_S = 65
RECORD_QUIET_S = 1.0
RECORD_SETTLE_S = 3.0


async def settle_recording(session, records, quiet=RECORD_QUIET_S, limit=RECORD_SETTLE_S):
    start = changed = time.monotonic()
    count = len(records)
    while not session.lost.is_set():
        now = time.monotonic()
        if len(records) != count:
            count, changed = len(records), now
        if now - changed >= quiet or now - start >= limit:
            return
        await asyncio.sleep(0.05)


def token_matches(expected, supplied):
    return supplied is not None and hmac.compare_digest(expected.encode(), supplied.encode())


def personal_databases():
    """Protect both installed and legacy checkout databases, even under a data-dir override."""
    return {
        paths.default_db().resolve(),
        paths.default_db({}).resolve(),
        Path(LEGACY_DB).resolve(),
        (Path(__file__).resolve().parents[2] / LEGACY_DB).resolve(),
    }


def benchmark_database():
    """True only for a database the operator named explicitly as disposable.

    HANDIWORK_BENCHMARK_DB=1 alone is not enough: without HANDIWORK_DB_PATH the store opens the
    personal database, and a benchmark reset would erase the user's skills and memory.
    """
    explicit = os.getenv("HANDIWORK_DB_PATH")
    if os.getenv("HANDIWORK_BENCHMARK_DB") != "1" or not explicit:
        return False
    database = Path(explicit).resolve()
    return all(
        database != personal and not (database.exists() and personal.exists() and database.samefile(personal))
        for personal in personal_databases()
    )


def guide_instruction(answer):
    """What a person should do next, in words: the raw action name is meaningless on screen."""
    action, label = answer.get("action"), (answer.get("label") or "").strip()
    if action == "type":
        text = answer.get("text") or ""
        return f"Type \u201c{text}\u201d" + (f" in {label}" if label and label.lower() != "type" else "")
    if action == "hotkey":
        key = answer.get("key") or ""
        mods = "".join(
            KEY_SYMBOLS.get(m, "")
            for m in ("ctrl", "alt", "shift", "cmd")
            if m in (answer.get("modifiers") or [])
        )
        name = key.upper() if len(key) == 1 else key.replace("_", " ").title()
        return f"Press {mods}{name}"
    if action == "scroll":
        return (
            "Scroll " + ("up" if (answer.get("dy") or 0) < 0 else "down") + (f" in {label}" if label else "")
        )
    verb = {"double_click": "Double-click", "right_click": "Right-click"}.get(action, "Click")
    return f"{verb} {label}" if label else verb


def recording_site(sites):
    """The one site a recording's actions happened on, or None. An action on a page with no site
    (about:blank, a file, an unreadable page) or on two websites leaves it with none, so it waits
    for Space on every web page and anywhere in a browser. A website wins over the browser's own
    pages (a new tab, chrome://settings) visited on the way to it."""
    if not sites or None in sites:
        return None
    web = {s for s in sites if s.startswith(("http://", "https://"))}
    if web:
        return web.pop() if len(web) == 1 else None
    return sites[0] if len(set(sites)) == 1 else None


class Service:
    def __init__(self):
        self.session = None
        self.timeouts = Timeouts.from_env()
        self.tree_limits = TreeLimits.from_env()
        self.token = paths.ensure_token()
        logging.getLogger("uvicorn.error").info("Handiwork API token authentication enabled")
        port = int(os.getenv("HANDIWORK_PORT") or "18420")
        bind_host = (os.getenv("HANDIWORK_HOST") or "127.0.0.1").strip().strip("[]").lower()
        hosts = {"127.0.0.1", "localhost", "[::1]", f"[{bind_host}]" if ":" in bind_host else bind_host}
        self.allowed_hosts = {f"{host}:{port}" for host in hosts}
        self.allowed_origins = {f"http://{host}:{port}" for host in ("localhost", "127.0.0.1")}
        self.store = Store(os.getenv("HANDIWORK_DB_PATH") or paths.default_db())
        self.benchmark_db = benchmark_database()
        self.router = Router(self.timeouts)
        # locked() also covers queued guide continuations during a handoff.
        self.busy = asyncio.BoundedSemaphore(1)
        self.background = set()
        self.run_task = None
        self.active_run = None
        self.unsaved = {}  # run id -> error, for detached runs whose result could not be stored

    def trusted_host(self, headers):
        hosts = headers.getlist("host")
        return len(hosts) == 1 and hosts[0].lower() in self.allowed_hosts

    def learn(self, run):
        task = asyncio.create_task(
            self.store.learn(
                run.bundle,
                run.options["task_id"],
                run.options["prompt"],
                run.result["steps"],
                corrected=bool(run.usage["heals"]),
                stuck_line=run.stuck_line,
            )
        )
        self.background.add(task)
        task.add_done_callback(self.background.discard)

    @property
    def recording(self):
        return bool(self.session and not self.session.lost.is_set() and self.session.recording is not None)

    @property
    def active_id(self):
        return self.active_run.result["run_id"] if self.active_run is not None else None

    def conflict(self, detail):
        body = Conflict.model_validate(
            dict(detail=detail, active_run_id=self.active_id, recording=self.recording)
        )
        return JSONResponse(body.root, status_code=409)

    def connected_session(self):
        if self.session is None or self.session.lost.is_set():
            raise HTTPException(503, "NO_DAEMON")
        return self.session

    async def reserve(self, run):
        # Acquiring an available slot does not yield. Reserve it here,
        # before scheduling the supervisor or returning the run id to its caller.
        if self.busy.locked() or self.recording:
            raise CoreError("BUSY")
        if run.session is None or run.session.lost.is_set():
            raise CoreError("NO_DAEMON")
        await self.busy.acquire()
        self.active_run = run

    async def blocking_run(self, options, session, initial=None, interactive=False):
        run = Run(options, session, self.store, self.router)
        try:
            await self.reserve(run)
        except CoreError as exc:
            return run.finish(str(exc))
        return await self.run(run, initial, interactive)

    async def run(self, run, initial=None, interactive=False):
        session = run.session
        try:
            execution = run.execution = asyncio.create_task(run.perform(initial, interactive))
            disconnect = asyncio.create_task(session.lost.wait())
            if run.abort_requested:
                execution.cancel()
            error = None
            try:
                await asyncio.wait([execution, disconnect], return_when=asyncio.FIRST_COMPLETED)
                if session.lost.is_set():
                    raise CoreError("DAEMON_DISCONNECTED")
                # Only request_abort cancels the execution. An abort that arrives after the last step
                # finished (during the cleanup below) must not turn a completed run into a failure.
                if execution.cancelled():
                    raise CoreError("CALLER_ABORT")
                try:
                    await execution
                except Exception:
                    if run.abort_requested:
                        raise CoreError("CALLER_ABORT") from None
                    raise
            except CoreError as exc:
                error = str(exc)
            except Exception as exc:
                # A detached run must still have a terminal result if a provider or runner fails.
                log_event("run_failed", run_id=run.result["run_id"], exception=type(exc).__name__)
                if self.run_task is None:
                    raise
                error = "INTERNAL_ERROR"
            finally:
                for task in (execution, disconnect):
                    task.cancel()
                await asyncio.gather(execution, disconnect, return_exceptions=True)
                if not session.lost.is_set():
                    with suppress(CoreError):
                        await session.send("clear_overlay", {"what": "flight_path"})
                        run.visible_plan = []
                        await session.halo("idle")
                session.active_plan = None
                session.aborted.clear()
            try:
                result = run.finish(error)
            except Exception as exc:
                log_event("run_finish_failed", run_id=run.result["run_id"], exception=type(exc).__name__)
                if self.run_task is None:
                    raise
                # A detached run's caller polls GET /api/runs/{id}: give it a terminal error, not 404.
                self.unsaved[run.result["run_id"]] = "INTERNAL_ERROR"
                return None
            if result["ok"] and memory_enabled():
                self.learn(run)
            return result
        finally:
            self.active_run = self.run_task = None
            self.busy.release()

    async def invoke(self, session, payload, advanced=None):
        mode, prompt = payload["mode"], payload["prompt"]
        options = RunRequest.model_validate(
            dict(
                arm=COMPILED if mode == "act" else HYBRID,
                task_id=prompt,
                prompt=prompt,
                autopilot=payload.get("autopilot", False),
            )
        ).options()
        if mode == "act":
            result = await self.blocking_run(options, session, payload.get("observation"), True)
            if not result["ok"]:
                raise CoreError(result["error"])
            return
        if advanced is None and self.busy.locked():
            raise CoreError("BUSY")
        async with self.busy:
            if advanced is not None and session.guide_step_id != advanced:
                return
            if mode == "guide":
                session.guide_step_id = None
            await session.halo("thinking")
            try:
                obs = normalized(payload.get("observation") or await session.observe())
                if advanced and session.guide_key != (obs["bundle_id"], prompt):
                    session.guide_key, session.guide_history = None, []
                    await session.send("clear_overlay", {"what": "ghost_guide"})
                    return
                session.latest_tree = obs.get("ax_tree_json")
                memory = self.store.recall(obs["bundle_id"], prompt) if memory_enabled() else []
                guide_key = (obs["bundle_id"], prompt)
                history = session.guide_history if session.guide_key == guide_key and mode == "guide" else []
                now = time.monotonic()
                episode = session.stuck.recent(obs["bundle_id"], now)
                stuck = episode.context(now) if episode else None
                if mode == "guide" and help_only(prompt):
                    if stuck:
                        options["prompt"] = "Help the user get past where they seem stuck."
                    elif advanced and history:
                        options["prompt"] = session.guide_goal
                request = render_request(
                    options,
                    obs,
                    memory,
                    history,
                    "explain" if mode == "explain" else "next_action",
                    len(history),
                    stuck=stuck,
                )
                if stuck:
                    log_event(
                        "stuck_context_used",
                        invoke=mode,
                        kind=episode.kind,
                        element_names=element_names(stuck),
                    )
                reply = await self.router.call(request)
                if reply.error:
                    raise CoreError(reply.error)
                data = reply.data
                if mode == "explain":
                    await session.send(
                        "hud_tooltip",
                        payload["cursor"]
                        | dict(
                            title=data["title"],
                            markdown_body=data["body"],
                            confidence=min(1, max(0, data["confidence"])),
                            memory_hint=memory[0] if memory else None,
                        ),
                    )
                elif not data["done"] and not data["action"]:
                    raise CoreError("INVALID_MODEL_ACTION")  # nothing to show the user yet
                elif data["done"]:
                    session.guide_key, session.guide_history = None, []
                    await session.send("clear_overlay", {"what": "ghost_guide"})
                else:
                    target = model_target(data, obs)
                    x = obs["cursor"]["x"] if target.x is None else target.x
                    y = obs["cursor"]["y"] if target.y is None else target.y
                    bbox = target.bbox or dict(x=x - 10, y=y - 10, w=20, h=20)
                    session.guide_step_id = str(uuid4())
                    session.guide_key, session.guide_history = guide_key, [*history, data["label"]]
                    session.guide_goal = options["prompt"]
                    # Only a click is followed by clicking the box. A typing, shortcut or scroll
                    # step advances on the daemon's first key press or scroll after it is shown.
                    session.guide_on_click = data["action"] in CLICKS
                    await session.send(
                        "ghost_guide_step",
                        dict(
                            step_id=session.guide_step_id,
                            bbox=bbox,
                            instruction=guide_instruction(data),
                            advance_on_click=session.guide_on_click,
                        ),
                    )
            finally:
                if not session.lost.is_set():
                    await session.halo("idle")

    async def probe_recording_site(self, session, initial=None):
        session.recording_site = None
        if initial is not None:
            session.remember_recording_site(initial)
        else:
            session.recording_probe = str(uuid4())
            await session.send(
                "observe_request",
                {
                    "include": ["ax_tree"],
                    "max_depth": session.tree_limits.max_depth,
                    "max_nodes": session.tree_limits.max_nodes,
                },
                message_id=session.recording_probe,
            )

    async def request_recording(self, session, name):
        async with self.busy:
            # Delivering the correlated approval activates the recording in the receive loop,
            # before a recorded_action on the very next WebSocket frame can arrive.
            session.requested_recording = (name, {})
            try:
                consent = await session.ask(
                    "record_control", {"command": "start", "ask_consent": True}, "record_consent",
                    timeout=RECORD_CONSENT_S,
                )
                if not consent["approved"] or consent["reason"] != "space" or session.lost.is_set():
                    raise CoreError("RECORDING_DECLINED")
                if session.recording is not session.requested_recording:
                    # The user's own stop ended it before this answer went out: do not report
                    # a recording that is no longer running (Gemini review).
                    raise CoreError("RECORDING_DECLINED")
                await self.probe_recording_site(session)
                if session.recording is not session.requested_recording:
                    raise CoreError("RECORDING_DECLINED")  # stopped while the probe went out
                return {"recording": True, "name": name or None}
            except (CoreError, asyncio.CancelledError) as exc:
                if session.recording is not None and session.recording is not session.requested_recording:
                    raise  # another recording replaced this one: leave it alone
                session.recording = session.recording_probe = session.recording_site = None
                session.recording_stopping = False
                if not session.lost.is_set() and str(exc) != "RECORDING_DECLINED":
                    # A missing reply leaves the recorder state unknown. Withdraw the request
                    # before releasing the slot, so a late approval cannot leave it capturing.
                    with suppress(CoreError):
                        await session.send("record_control", {"command": "stop"})
                raise
            finally:
                session.requested_recording = None

    async def record(self, session, payload, *, stop_name=None, settle=False):
        if payload["mode"] == "record_start":
            if session.recording is not None:
                return
            if self.busy.locked():
                raise CoreError("BUSY")
            session.recording = (payload["prompt"], {})
            await self.probe_recording_site(session, payload.get("observation"))
            await session.send("record_control", {"command": "start"})
            return {"recording": True, "name": payload["prompt"] or None}
        # No lock here: a daemon-initiated stop runs inside the WebSocket receive loop, which must keep
        # delivering observations to whoever holds the lock. The stopping flag turns a second stop
        # (the hotkey during a REST stop, or the reverse) into NOT_RECORDING. Runs stay refused
        # until the recording is cleared, because Service.recording is still true.
        if session.recording is None or session.recording_stopping:
            raise CoreError("NOT_RECORDING")
        session.recording_stopping = True
        name, records = session.recording
        try:
            await session.send("record_control", {"command": "stop"})
            if settle:
                # A daemon-initiated stop arrives after the daemon's queue has flushed; a REST
                # stop does not, so wait for the actions still in transit.
                await settle_recording(session, records)
                if session.lost.is_set():
                    # Actions in transit may be lost: never save, or replace a skill with, part of
                    # a demonstration.
                    raise CoreError("DAEMON_DISCONNECTED")
        finally:
            session.recording = None
            session.recording_probe = None
            session.recording_stopping = False
        result = self.save_recording(stop_name or name or payload["prompt"], records, session.recording_site)
        with suppress(CoreError):  # the skill is saved; a lost halo must not report a failure
            await session.halo("compiled_ready")
        return result

    def save_recording(self, name, records, site=None):
        if not records:
            raise CoreError("EMPTY_RECORDING")
        if name:
            skill, defaults = compile_recording(name, records.values())
            existing = self.store.lookup(skill["bundle_id"], name)
        else:
            # An unnamed recording never replaces an earlier one: give it a name of its own.
            base = f"{RECORDING_NAME} {time.strftime('%Y-%m-%d %H:%M:%S')}"
            name, counter = base, 1
            skill, defaults = compile_recording(name, records.values())
            while self.store.lookup(skill["bundle_id"], name):
                counter += 1
                name = f"{base} ({counter})"
                skill, defaults = compile_recording(name, records.values())
            existing = None
        # The site the actions happened on, from the recorded actions in the skill's app (an agent
        # starts a recording from a terminal, before the user switches to the browser). The look
        # taken when recording started counts only for a daemon too old to say where each action
        # happened (Gemini review).
        in_app = [r for r in records.values() if r.get("bundle_id") == skill["bundle_id"]]
        if any("page_origin" in r for r in in_app):
            sites = [r.get("page_origin") for r in in_app]
        else:
            sites = [site[1] if site and site[0] == skill["bundle_id"] else None]
        skill.pop("page_origin", None)  # compile_trace copied the first action's
        if origin := recording_site(sites):
            skill["page_origin"] = origin
        if existing:
            skill.update(skill_id=existing[0]["skill_id"], version=existing[0]["version"] + 1)
        else:
            skill["skill_id"] = self.store.available_skill_id(skill["skill_id"])
        self.store.save(skill, name, {"defaults": defaults})
        return {
            "skill_id": skill["skill_id"],
            "name": name,
            "bundle_id": skill["bundle_id"],
            "version": skill["version"],
            "step_count": len(skill["steps"]),
            "parameters": skill["parameters"],
            "replaced": existing is not None,
        }


def dashboard_data(service):
    session = service.session
    connected = bool(session and not session.lost.is_set())
    hello = session.hello if connected else {}
    skills = []
    fields = {"ax": "ax_selector", "phash": "visual_anchor_phash", "relative_xy": "relative_window_xy"}
    for skill in service.store.skills():
        steps = [
            {
                "action": s["action"],
                "label": s.get("label"),
                "signals": [name for name, key in fields.items() if s.get(key) is not None],
            }
            for s in ordered_steps(skill["steps"])
        ]
        skills.append(
            dict(
                name=skill.get("name", skill["skill_id"]),
                version=skill["version"],
                heals=skill["stats"]["heals"],
                steps=steps,
            )
        )
    return dict(
        connected=connected,
        ax_trusted=hello.get("ax_trusted"),
        screen_capture_ok=hello.get("screen_capture_ok"),
        skill_count=len(skills),
        savings=service.store.replay_savings(),
        skills=skills,
        runs=service.store.recent(),
        ax_tree=session.latest_tree if connected else None,
        memory=service.store.memory(),
    )


def create_app():
    @asynccontextmanager
    async def lifespan(app):
        load_settings()
        service = app.state.service = Service()
        try:
            yield
        finally:
            if service.session:
                service.session.disconnect()
            if service.run_task:
                await service.run_task  # disconnect cancels the execution and wakes its supervisor
            if service.background:
                await asyncio.gather(*service.background)
            await service.router.close()
            service.store.db.close()

    app = FastAPI(title="Handiwork agent core", lifespan=lifespan)

    @app.middleware("http")
    async def require_token(request: Request, call_next):
        service = request.app.state.service
        if not service.trusted_host(request.headers) or (
            (origins := request.headers.getlist("origin"))
            and (len(origins) != 1 or origins[0] not in service.allowed_origins)
        ):
            return JSONResponse({"detail": "Forbidden host or origin"}, status_code=403)
        if request.method != "GET" or request.url.path not in {"/health", "/dashboard"}:
            if not token_matches(service.token, request.headers.get("x-handiwork-token")):
                return JSONResponse({"detail": "Missing or invalid API token"}, status_code=401)
        return await call_next(request)

    @app.get("/health", response_model=Health)
    async def health():
        service = app.state.service
        session = service.session
        hello = session.hello if session and not session.lost.is_set() else {}
        router = app.state.service.router
        provider = router.mode
        model = (
            router.provider(provider).model if provider in {"mock", "local", "openai", "anthropic"} else None
        )
        return {
            "provider": provider,
            "model": model,
            "memory_enabled": memory_enabled(),
            "benchmark_database": app.state.service.benchmark_db,
            **{k: hello.get(k) for k in ("daemon_version", "ax_trusted", "screen_capture_ok")},
            "autopilot_allowed": hello.get("autopilot_allowed"),
            "status": "ok",
            "version": __version__,
            "busy": service.busy.locked() or service.recording,
            "active_run_id": service.active_id,
            "recording": service.recording,
            "daemon_connected": bool(session and not session.lost.is_set()),
        }

    @app.post("/api/run", response_model=RunResult)
    async def run(request: RunRequest):
        service = app.state.service
        options = request.options()
        rid = options.get("run_id") or str(uuid4())
        if rid == service.active_id or service.store.run_result(rid):
            raise HTTPException(409, "Run id already used")
        return await service.blocking_run(options | {"run_id": rid}, service.session)

    @app.post("/api/runs", status_code=202, response_model=RunProgress)
    async def start_run(request: RunRequest):
        service = app.state.service
        session = service.connected_session()
        run = Run(request.options(), session, service.store, service.router)
        rid = run.result["run_id"]
        if rid == service.active_id or service.store.run_result(rid):
            return service.conflict("RUN_ID_USED")
        try:
            await service.reserve(run)
        except CoreError:
            return service.conflict("BUSY")
        service.run_task = asyncio.create_task(service.run(run))
        return run.snapshot()

    @app.get("/api/runs/{run_id:path}", response_model=RunResult, responses={202: {"model": RunProgress}})
    async def run_by_id(run_id: str):
        service = app.state.service
        if service.active_id == run_id:
            body = RunProgress.model_validate(service.active_run.snapshot())
            return JSONResponse(body.root, status_code=202)
        if result := service.store.run_result(run_id):
            return result
        if error := service.unsaved.get(run_id):
            raise HTTPException(500, error)
        raise HTTPException(404, "Unknown run")

    @app.post("/api/runs/{run_id:path}/abort", status_code=202, response_model=AbortResponse)
    async def abort_run(run_id: str):
        service = app.state.service
        if service.active_id == run_id:
            service.active_run.request_abort()
            return {"run_id": run_id, "abort_requested": True}
        if service.store.run_result(run_id):
            return service.conflict("RUN_FINISHED")
        raise HTTPException(404, "Unknown run")

    @app.post("/api/record/start", response_model=RecordStarted)
    async def start_record(request: RecordRequest | None = None):
        service = app.state.service
        session = service.connected_session()
        if service.recording or service.busy.locked():
            return service.conflict("BUSY")
        name = request.root.get("name") if request else None
        try:
            return await service.request_recording(session, name)
        except CoreError as exc:
            raise HTTPException(409, "RECORDING_DECLINED") from exc

    @app.post("/api/record/stop", response_model=RecordedSkill)
    async def stop_record(request: RecordRequest | None = None):
        service = app.state.service
        session = service.connected_session()
        name = request.root.get("name") if request else None
        try:
            return await service.record(
                session, {"mode": "record_stop", "prompt": name}, stop_name=name, settle=True
            )
        except CoreError as exc:
            if str(exc) == "NOT_RECORDING":
                return service.conflict("NOT_RECORDING")
            if str(exc) == "DAEMON_DISCONNECTED":
                raise HTTPException(503, "NO_DAEMON") from exc
            detail = "EMPTY_RECORDING" if str(exc) == "EMPTY_TRACE" else str(exc)
            raise HTTPException(422, detail) from exc

    @app.post("/api/observe")
    async def observe(request: ObserveRequest | None = None):
        service = app.state.service
        session = service.session
        if session is None or session.lost.is_set():
            raise HTTPException(503, "No connected daemon")
        if service.busy.locked():
            raise HTTPException(409, "Core is busy")
        async with service.busy:
            try:
                obs = await session.observe(**(request.root if request else {}))
            except CoreError as exc:
                raise HTTPException(504 if str(exc).startswith("TIMEOUT") else 503, str(exc)) from exc
            return summary(obs)

    async def clear_state(*, benchmark_only=False, **selection):
        service = app.state.service
        if benchmark_only and not service.benchmark_db:
            raise HTTPException(
                409,
                "Refusing to clear this database: it is not a dedicated benchmark database. "
                "Set HANDIWORK_BENCHMARK_DB=1 and HANDIWORK_DB_PATH to a disposable file.",
            )
        if service.busy.locked():
            raise HTTPException(409, "Core is busy")
        async with service.busy:
            if selection.get("memory") and service.background:
                await asyncio.gather(*service.background)
            matches = service.store.clear(**selection)
            if matches == 0:
                raise HTTPException(404, "Skill not found")
            if matches is not None and matches > 1:
                raise HTTPException(409, "Skill ID exists in multiple applications. Supply bundle_id.")
            return Response(status_code=204)

    @app.delete("/api/skills")
    async def clear_skills():
        return await clear_state(benchmark_only=True, skills=True)

    @app.delete("/api/skills/{skill_id}")
    async def delete_skill(skill_id: str, bundle_id: str | None = None):
        return await clear_state(skill_id=skill_id, bundle_id=bundle_id)

    @app.delete("/api/memory")
    async def clear_memory():
        return await clear_state(memory=True)

    @app.post("/api/reset")
    async def reset():
        return await clear_state(benchmark_only=True, skills=True, memory=True, runs=True)

    @app.get("/api/skills")
    async def skills():
        return app.state.service.store.skills()

    @app.get("/api/memory")
    async def memory():
        return app.state.service.store.memory()

    @app.get("/dashboard", response_class=HTMLResponse)
    async def inspector():
        return Path(__file__).with_name("dashboard.html").read_text()

    @app.get("/api/dashboard")
    async def inspector_data():
        return dashboard_data(app.state.service)

    @app.websocket("/ws")
    async def ws(socket: WebSocket):
        await socket.accept()
        service = app.state.service
        if (
            not service.trusted_host(socket.headers)
            or "origin" in socket.headers
            or not token_matches(service.token, socket.headers.get("x-handiwork-token"))
        ):
            # Refuse before this peer can replace (and disconnect) the current daemon.
            await socket.close(code=1008)
            return
        previous = service.session
        session = service.session = Session(socket, service.timeouts, service.tree_limits)
        session.stuck = StuckTracker()
        if previous:
            previous.disconnect()
            with suppress(RuntimeError, WebSocketDisconnect, OSError, TimeoutError):
                async with asyncio.timeout(5):
                    await previous.socket.close(code=1001)
        tasks = set()

        async def invoke(payload, message_id, advanced=None):
            try:
                await service.invoke(session, payload, advanced)
            except CoreError as exc:
                if not session.lost.is_set():
                    await session.send(
                        "error", {"code": str(exc), "message": "Invocation stopped."}, message_id
                    )

        try:
            while not session.lost.is_set():
                raw = await socket.receive()
                if raw["type"] == "websocket.disconnect":
                    break
                try:
                    env = Envelope.model_validate_json(raw.get("text") or raw.get("bytes") or b"").root
                except ValidationError:
                    await session.send("error", {"code": "BAD_REQUEST", "message": "Invalid IPC envelope."})
                    continue
                kind, payload = env["type"], env["payload"]
                if kind == "hello":
                    session.hello = payload
                elif kind == "cursor_context_tick":
                    was = session.stuck.frustrated
                    now = time.monotonic()
                    session.stuck.update(payload, now)
                    run = service.active_run
                    if run and run.session is session:
                        run.track_overlap(session.stuck.recent(run.bundle, now))
                    if not service.busy.locked() and was != session.stuck.frustrated:
                        await session.halo("frustrated" if session.stuck.frustrated else "idle")
                elif kind == "ghost_guide_advanced":
                    # A click step needs a click inside its box; any other step advances on the
                    # daemon's key press or scroll report (clicked_inside false).
                    if payload["step_id"] == session.guide_step_id and (
                        payload["clicked_inside"] or not session.guide_on_click
                    ):
                        follow = {"mode": "guide", "prompt": session.guide_key[1]}
                        task = asyncio.create_task(invoke(follow, env["id"], payload["step_id"]))
                        tasks.add(task)
                        task.add_done_callback(tasks.discard)
                elif kind == "user_invoke":
                    if payload["mode"].startswith("record_"):
                        try:
                            await service.record(session, payload)
                        except CoreError as exc:
                            await session.send(
                                "error", {"code": str(exc), "message": "Recording stopped."}, env["id"]
                            )
                    else:
                        task = asyncio.create_task(invoke(payload, env["id"]))
                        tasks.add(task)
                        task.add_done_callback(tasks.discard)
                elif kind == "recorded_action" and session.recording is not None:
                    log_event(
                        "recorded_action",
                        seq=payload["seq"],
                        action=payload.get("action_type"),
                        key=payload.get("key"),
                        text_length=len(payload.get("text") or ""),
                        duplicate=payload["seq"] in session.recording[1],
                    )
                    session.recording[1].setdefault(payload["seq"], payload)
                elif (
                    kind == "observation" and session.recording_probe
                    and env.get("reply_to") == session.recording_probe
                ):
                    session.remember_recording_site(payload)
                    session.recording_probe = None
                elif kind == "record_consent":
                    if session.deliver(env) and payload["approved"] and payload["reason"] == "space":
                        session.recording = session.requested_recording
                elif kind in {"observation", "user_confirm_plan", "execution_result", "error"}:
                    session.deliver(env)
                else:
                    await session.send(
                        "error", {"code": "UNEXPECTED_MESSAGE", "message": "Unexpected IPC event."}, env["id"]
                    )
        except (WebSocketDisconnect, CoreError):
            pass
        finally:
            session.disconnect()
            if service.session is session:
                service.session = None
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    return app


app = create_app()
