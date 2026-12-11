"""The simulated daemon: a WebSocket client that behaves like macos-daemon at the protocol level.

Behavior (macos-daemon/CLAUDE.md "Integration Requirements"):
* `hello` once per connection; reconnects with backoff when the core goes away.
* `observe_request` -> one `observation` with `reply_to` = the request id, holding only what
  `include` asks for (window_frame / window_image_size / crop_frame are filled with their images).
* `flight_path_preview` -> exactly one `user_confirm_plan`. auto_confirm with no destructive step is
  approved with reason "autopilot". Otherwise the plan needs Space and the configured operator
  policy answers: "space" (approve, default), "esc" (reject) or "timeout" (reject).
* `clear_overlay` with what=flight_path or all ends every open plan (the contract's end-of-plan
  signal); a later step for an ended plan is refused with USER_ABORT, as the daemon does.
* `execute_step` -> exactly one `execution_result` with `reply_to` = the step's id. A destructive
  step without `confirmed: true` is refused with DESTRUCTIVE_NOT_CONFIRMED and not applied. With
  `require_approved_plan` (default) a step whose plan was never previewed is refused with
  BAD_REQUEST, and one whose plan was rejected with USER_ABORT; both are logged as violations.
  Step order follows the daemon (StepOrder.admit): a step may run when its step_id and every
  action field match one of the plan's remaining previewed steps. The remaining steps before it are
  dropped as skipped and can never run later. Any other step (already run, skipped, unknown, or
  with different fields) is refused with BAD_REQUEST and ends the plan.
* Message logs (`sent`, `received`, `executed`) cover the current scene only; `load` clears them,
  so base64 images from earlier trials are not kept for the whole benchmark.
* Clicks hit-test the sandbox model (a click on the popup's backdrop or outside any element does
  nothing but still reports ok, as a real CGEvent click would). `type` fills the focused field.
* Beacons and layouts go to the sandbox server's /beacon and /layout, exactly like the page.

Every message the sim sends is validated against ipc.schema.json; problems land in `violations`
(they never happen in tests). Inbound messages that fail validation are answered with `error`
(or a BAD_REQUEST execution_result when the step can still be identified).
"""

from __future__ import annotations

import asyncio
import contextlib
import copy
import json
import logging
import re
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

import httpx

from drift_sandboxes.model import SandboxModel
from harness.schemas import ipc_problems
from sim import render
from sim.render import SimScreen

log = logging.getLogger("handiwork.sim")

DAEMON_VERSION = "sim-0.1.0"
CONFIRM_POLICIES = ("space", "esc", "timeout")
CORE_TO_DAEMON = {
    "hud_tooltip",
    "flight_path_preview",
    "execute_step",
    "ghost_guide_step",
    "cursor_halo_state",
    "observe_request",
    "clear_overlay",
    "record_control",
    "error",
}


def now_ms() -> int:
    return int(time.time() * 1000)


def envelope(msg_type: str, payload: dict, reply_to: str | None = None) -> dict:
    return {
        "id": str(uuid.uuid4()),
        "ts": now_ms(),
        "type": msg_type,
        "reply_to": reply_to,
        "payload": payload,
    }


def page_site(url: str) -> str | None:
    """The site the real daemon reports for the simulated page (PageOrigin.classify): an http(s)
    origin, a Chromium browser page's scheme://host (chrome://newtab), else none. The sandbox's
    address has no scheme: it is http."""
    if re.match(r"[A-Za-z][A-Za-z0-9+.-]*:(?!\d|//)", url):
        return None  # about:blank, data:..., blob:https://..., not host:port
    match = re.match(r"(?:([A-Za-z][A-Za-z0-9+.-]*)://)?([^/?#]*)", url)
    scheme, host = (match[1] or "http").lower(), match[2].lower()
    if not host or any(c.isspace() for c in host):
        return None
    if scheme not in ("http", "https") and not re.fullmatch(r"[a-z0-9.-]+", host):
        return None
    if scheme in ("http", "https", "chrome", "edge", "brave", "vivaldi", "opera", "arc"):
        return f"{scheme}://{host}"
    return None


class Reporter:
    """Where beacons and layouts go. The default posts to the sandbox server like the page does."""

    async def beacon(self, body: dict) -> None: ...
    async def layout(self, body: dict) -> None: ...
    async def aclose(self) -> None: ...


class HttpReporter(Reporter):
    def __init__(self, base_url: str, timeout_s: float = 5.0):
        self.base_url = base_url.rstrip("/")
        self.client = httpx.AsyncClient(timeout=timeout_s)

    async def beacon(self, body: dict) -> None:
        r = await self.client.post(f"{self.base_url}/beacon", json=body)
        r.raise_for_status()

    async def layout(self, body: dict) -> None:
        r = await self.client.post(f"{self.base_url}/layout", json=body)
        r.raise_for_status()

    async def aclose(self) -> None:
        await self.client.aclose()


class MemoryReporter(Reporter):
    def __init__(self) -> None:
        self.beacons: list[dict] = []
        self.layouts: list[dict] = []

    async def beacon(self, body: dict) -> None:
        self.beacons.append(copy.deepcopy(body))

    async def layout(self, body: dict) -> None:
        self.layouts.append(copy.deepcopy(body))


@dataclass
class Plan:
    plan_id: str
    approved: bool
    reason: str
    destructive: bool
    step_ids: list[str] = field(default_factory=list)
    ended: bool = False  # set by clear_overlay {what: flight_path | all}
    remaining: list[dict] = field(default_factory=list)  # previewed steps not yet run or skipped


# The fields an execute_step must share with its previewed step (the daemon's StepOrder.admit).
STEP_FIELDS = ("action", "x", "y", "text", "key", "dx", "dy")


def same_step(planned: dict, step: dict) -> bool:
    return all(planned.get(k) == step.get(k) for k in STEP_FIELDS) and list(
        planned.get("modifiers") or []
    ) == list(step.get("modifiers") or [])


class SimDaemon:
    def __init__(
        self,
        ws_url: str | None = None,
        reporter: Reporter | None = None,
        *,
        token: str | None = None,
        screen: SimScreen | None = None,
        confirm_policy: str = "space",
        step_delay_ms: float = 0,
        preview_ms: float = 0,
        require_approved_plan: bool = True,
        reconnect: bool = True,
    ):
        if confirm_policy not in CONFIRM_POLICIES:
            raise ValueError(f"confirm_policy must be one of {CONFIRM_POLICIES}")
        self.ws_url = ws_url
        self.token = token
        self.reporter = reporter or MemoryReporter()
        self.screen = screen or SimScreen()
        self.confirm_policy = confirm_policy
        self.step_delay_ms = step_delay_ms
        self.preview_ms = preview_ms
        self.require_approved_plan = require_approved_plan
        self.reconnect = reconnect

        self.model: SandboxModel | None = None
        self.run_id = ""
        self.url = "chrome://newtab"
        wf = self.screen.window_frame
        self.cursor = {"x": wf["x"] + wf["w"] / 2, "y": wf["y"] + wf["h"] / 2}
        self.plans: dict[str, Plan] = {}
        self.violations: list[str] = []
        self.received: list[dict] = []
        self.sent: list[dict] = []
        self.executed: list[dict] = []
        self.connections = 0
        self._ws: Any = None
        self._task: asyncio.Task | None = None
        self._connected = asyncio.Event()
        self._stopping = False
        self._beacons_sent = 0
        self._last_layout: dict | None = None
        self.on_message: Callable[[dict], Awaitable[None]] | None = None

    # ----- scene control (called by the runner) ------------------------------------------
    async def load(self, view: dict, run_id: str, url: str | None = None) -> None:
        """Show a sandbox page under a drift setting for one run, like opening a fresh tab."""
        self.model = SandboxModel(view)
        self.run_id = run_id
        self.url = url or f"127.0.0.1:18431/{view['sandbox']}/?drift={view['drift']}&run={run_id}"
        self.plans.clear()
        self.sent.clear()
        self.received.clear()
        self.executed.clear()
        self._beacons_sent = 0
        self._last_layout = None
        wf = self.screen.window_frame
        self.cursor = {"x": wf["x"] + wf["w"] / 2, "y": wf["y"] + wf["h"] / 2}
        await self._report()

    def unload(self) -> None:
        self.model = None
        self.url = "chrome://newtab"

    async def final_snapshot(self, token):
        model = self.model
        await self.reporter.beacon(
            dict(
                run=self.run_id,
                sandbox=model.view["sandbox"],
                drift=model.view["drift"],
                source="sim",
                seq=self._beacons_sent,
                challenge=token,
                state=model.public_state(),
                submitted=bool(model.beacons),
            )
        )

    async def _report(self) -> None:
        m = self.model
        if m is None:
            return
        while self._beacons_sent < len(m.beacons):
            await self.reporter.beacon(
                {
                    "run": self.run_id,
                    "sandbox": m.view["sandbox"],
                    "drift": m.view["drift"],
                    "source": "sim",
                    "seq": self._beacons_sent,
                    "state": m.beacons[self._beacons_sent],
                }
            )
            self._beacons_sent += 1
        layout = m.layout()
        if layout != self._last_layout:
            ox, oy = self.screen.web_origin
            await self.reporter.layout(
                {
                    "run": self.run_id,
                    "sandbox": m.view["sandbox"],
                    "drift": m.view["drift"],
                    "source": "sim",
                    "ready": True,
                    **({"initial_state": m.public_state()} if self._last_layout is None else {}),
                    "viewport": dict(m.view["viewport"]),
                    "viewport_origin": {"x": ox, "y": oy},
                    "device_pixel_ratio": self.screen.screen_scale,
                    "elements": layout,
                }
            )
            self._last_layout = layout

    # ----- messages ------------------------------------------------------------------------
    def hello(self) -> dict:
        return envelope(
            "hello",
            {
                "autopilot_allowed": True,
                "daemon_version": DAEMON_VERSION,
                "ax_trusted": True,
                "screen_capture_ok": True,
                "screens": copy.deepcopy(self.screen.screens),
            },
        )

    def _check_out(self, env: dict) -> dict:
        probs = ipc_problems(env)
        if probs:
            self.violations.append(f"outgoing {env.get('type')} invalid: {probs}")
            log.error("sim sent an invalid %s: %s", env.get("type"), probs)
        self.sent.append(env)
        return env

    def observation(self, req: dict) -> dict:
        p = req.get("payload") or {}
        include = set(p.get("include") or ["ax_tree", "window", "crop"])
        m, sc = self.model, self.screen
        obs: dict[str, Any] = {
            "bundle_id": sc.bundle_id,
            "app_name": sc.app_name,
            "window_title": m.view["page_title"] if m else "New Tab",
            "window_frame": dict(sc.window_frame),
            "ax_tree_json": None,
            "window_b64": None,
            "window_image_size": None,
            "crop_b64": None,
            "crop_frame": None,
            "image_media_type": sc.media_type,
            "screen_scale": sc.screen_scale,
            "cursor": dict(self.cursor),
            "page_origin": page_site(self.url),
        }
        if "ax_tree" in include:
            obs["ax_tree_json"] = render.ax_tree(
                m, sc, self.url, int(p.get("max_depth", 40)), int(p.get("max_nodes", 600))
            )
        if "window" in include:
            obs["window_b64"], obs["window_image_size"] = render.window_image(m, sc, self.url)
        if "crop" in include:
            obs["crop_b64"], obs["crop_frame"] = render.cursor_crop(m, sc, self.url, self.cursor)
        return envelope("observation", obs, reply_to=req["id"])

    async def confirm(self, req: dict) -> dict:
        p = req["payload"]
        steps = p.get("steps") or []
        destructive = any(s.get("risk_level") == "destructive" for s in steps)
        if p.get("auto_confirm") and not destructive:
            approved, reason = True, "autopilot"
        else:
            approved, reason = {
                "space": (True, "space"),
                "esc": (False, "esc"),
                "timeout": (False, "timeout"),
            }[self.confirm_policy]
        self.plans[p["plan_id"]] = Plan(
            p["plan_id"],
            approved,
            reason,
            destructive,
            [s["step_id"] for s in steps],
            remaining=[copy.deepcopy(s) for s in steps],
        )
        if self.preview_ms:
            await asyncio.sleep(self.preview_ms / 1000)
        return envelope(
            "user_confirm_plan",
            {"plan_id": p["plan_id"], "approved": approved, "reason": reason},
            reply_to=req["id"],
        )

    def _result(self, req: dict, ok: bool, code: str | None, started: float) -> dict:
        p = req["payload"]
        return envelope(
            "execution_result",
            {
                "plan_id": p["plan_id"],
                "step_id": p["step_id"],
                "ok": ok,
                "error_code": code,
                "post_ax_hash": render.post_ax_hash(self.model, self.screen, self.url),
                "elapsed_ms": round((time.perf_counter() - started) * 1000, 3),
            },
            reply_to=req["id"],
        )

    async def execute(self, req: dict) -> dict:
        started = time.perf_counter()
        p = req["payload"]
        record = {
            "plan_id": p["plan_id"],
            "step_id": p["step_id"],
            "action": p["action"],
            "x": p.get("x"),
            "y": p.get("y"),
            "hit": None,
            "applied": False,
            "error_code": None,
        }
        self.executed.append(record)

        def refuse(code: str) -> dict:
            record["error_code"] = code
            return self._result(req, False, code, started)

        plan = self.plans.get(p["plan_id"])
        if self.require_approved_plan:
            if plan is None:
                self.violations.append(
                    f"execute_step {p['step_id']} for plan {p['plan_id']} that was never previewed"
                )
                return refuse("BAD_REQUEST")
            if not plan.approved:
                self.violations.append(f"execute_step {p['step_id']} for rejected plan {p['plan_id']}")
                return refuse("USER_ABORT")
            if plan.ended:
                self.violations.append(
                    f"execute_step {p['step_id']} for plan {p['plan_id']} after the plan ended"
                )
                return refuse("USER_ABORT")
            position = next(
                (i for i, s in enumerate(plan.remaining) if s["step_id"] == p["step_id"]), None
            )
            if position is None or not same_step(plan.remaining[position], p):
                self.violations.append(
                    f"execute_step {p['step_id']} for plan {p['plan_id']} is not a remaining previewed "
                    "step with the same fields"
                )
                plan.ended = True  # the daemon ends the session on an out-of-order step
                return refuse("BAD_REQUEST")
            del plan.remaining[: position + 1]
        if p.get("risk_level") == "destructive" and p.get("confirmed") is not True:
            return refuse("DESTRUCTIVE_NOT_CONFIRMED")

        action = p["action"]
        m = self.model
        if action in ("click", "double_click", "right_click", "scroll"):
            x, y = p.get("x"), p.get("y")
            if not isinstance(x, int | float) or not isinstance(y, int | float):
                return refuse("BAD_REQUEST")
            self.cursor = {"x": float(x), "y": float(y)}
            vp = self.screen.to_viewport(x, y)
            if m is not None and vp is not None and action in ("click", "double_click"):
                hit = m.click_at(*vp)
                if action == "double_click" and hit is not None:
                    m.click_at(*vp)
                record["hit"] = hit
                record["applied"] = hit is not None
        elif action == "type":
            if not isinstance(p.get("text"), str):
                return refuse("BAD_REQUEST")
            record["applied"] = bool(m and m.type_text(p["text"]))
        elif action == "hotkey":
            if not p.get("key"):
                return refuse("BAD_REQUEST")
            record["applied"] = bool(m and m.press_key(p["key"], p.get("modifiers") or []))
        await self._report()
        if self.step_delay_ms:
            await asyncio.sleep(self.step_delay_ms / 1000)
        return self._result(req, True, None, started)

    async def handle(self, env: Any) -> list[dict]:
        """Process one inbound envelope; return the replies to send (already schema-checked)."""
        self.received.append(env)
        probs = ipc_problems(env)
        msg_type = env.get("type") if isinstance(env, dict) else None
        msg_id = env.get("id") if isinstance(env, dict) and isinstance(env.get("id"), str) else None
        if probs:
            self.violations.append(f"inbound {msg_type} invalid: {probs}")
            pl = env.get("payload") if isinstance(env, dict) else None
            if (
                msg_type == "execute_step"
                and isinstance(pl, dict)
                and isinstance(pl.get("plan_id"), str)
                and isinstance(pl.get("step_id"), str)
            ):
                res = envelope(
                    "execution_result",
                    {
                        "plan_id": pl["plan_id"],
                        "step_id": pl["step_id"],
                        "ok": False,
                        "error_code": "BAD_REQUEST",
                        "post_ax_hash": None,
                        "elapsed_ms": 0,
                    },
                    reply_to=msg_id,
                )
                return [self._check_out(res)]
            err = envelope(
                "error", {"code": "BAD_REQUEST", "message": "; ".join(probs)[:500]}, reply_to=msg_id
            )
            return [self._check_out(err)]
        if msg_type not in CORE_TO_DAEMON:
            self.violations.append(f"core sent daemon-only message type {msg_type}")
            return [
                self._check_out(
                    envelope(
                        "error",
                        {"code": "BAD_REQUEST", "message": f"{msg_type} is not sent to the daemon"},
                        reply_to=msg_id,
                    )
                )
            ]
        if msg_type == "record_control":
            control = env["payload"]
            if control["command"] != "start" or not control.get("ask_consent"):
                return []
            consent = envelope("record_consent", {"approved": True, "reason": "space"}, reply_to=msg_id)
            return [self._check_out(consent)]
        if msg_type == "observe_request":
            return [self._check_out(self.observation(env))]
        if msg_type == "flight_path_preview":
            return [self._check_out(await self.confirm(env))]
        if msg_type == "execute_step":
            return [self._check_out(await self.execute(env))]
        if msg_type == "clear_overlay" and env["payload"].get("what", "all") in ("all", "flight_path"):
            for plan in self.plans.values():
                plan.ended = True
        if msg_type == "error":
            log.warning("core reported error: %s", env["payload"])
        return []  # hud_tooltip, ghost_guide_step, cursor_halo_state, clear_overlay

    # ----- connection --------------------------------------------------------------------
    async def start(self) -> SimDaemon:
        if not self.ws_url:
            raise ValueError("ws_url is required to connect")
        self._stopping = False
        self._task = asyncio.create_task(self._run(), name="sim-daemon")
        return self

    async def wait_connected(self, timeout_s: float = 10.0, min_connections: int = 1) -> None:
        deadline = time.monotonic() + timeout_s
        while self.connections < min_connections or not self._connected.is_set():
            if time.monotonic() > deadline:
                where = (self.ws_url or "").split("?", 1)[0]  # never print the API token
                raise TimeoutError(f"sim daemon could not connect to {where}")
            await asyncio.sleep(0.02)

    async def _run(self) -> None:
        from websockets.asyncio.client import connect

        backoff = 0.05
        while not self._stopping:
            try:
                headers = {"x-handiwork-token": self.token} if self.token else {}
                async with connect(
                    self.ws_url, additional_headers=headers, max_size=None, open_timeout=5, ping_interval=None
                ) as ws:
                    self._ws = ws
                    self.connections += 1
                    backoff = 0.05
                    await ws.send(_dumps(self._check_out(self.hello())))
                    self._connected.set()
                    async for raw in ws:
                        try:
                            env = _loads(raw)
                        except ValueError:
                            self.violations.append("inbound frame is not JSON")
                            await ws.send(
                                _dumps(
                                    self._check_out(
                                        envelope("error", {"code": "BAD_REQUEST", "message": "not JSON"})
                                    )
                                )
                            )
                            continue
                        for reply in await self.handle(env):
                            await ws.send(_dumps(reply))
                        if self.on_message:
                            await self.on_message(env)
            except asyncio.CancelledError:
                raise
            except Exception as e:  # connection refused, closed, handshake failure
                log.debug("sim daemon connection ended: %s", e)
            finally:
                self._ws = None
                self._connected.clear()
            if not self.reconnect or self._stopping:
                break
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, 1.0)

    async def disconnect(self) -> None:
        """Drop the current connection (the run loop reconnects if `reconnect` is on)."""
        if self._ws is not None:
            await self._ws.close()

    async def stop(self) -> None:
        self._stopping = True
        if self._ws is not None:
            with contextlib.suppress(Exception):
                await self._ws.close()
        if self._task:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._task
        await self.reporter.aclose()


def _dumps(obj: Any) -> str:
    return json.dumps(obj, separators=(",", ":"))


def _loads(raw: str | bytes) -> Any:
    return json.loads(raw)
