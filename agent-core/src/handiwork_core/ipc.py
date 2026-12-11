"""One daemon generation owns its requests, acknowledgments, and invocations."""

import asyncio
import os
import time
from dataclasses import dataclass
from uuid import uuid4

from starlette.websockets import WebSocketDisconnect

from handiwork_core.contracts import CoreError, Envelope
from handiwork_core.timeouts import Timeouts


@dataclass(frozen=True)
class TreeLimits:
    max_depth: int
    max_nodes: int

    @classmethod
    def from_env(cls):
        def positive(name, default):
            try:
                value = int(os.getenv(name, default))
                if value < 1:
                    raise ValueError
                return value
            except ValueError:
                raise ValueError(f"{name} must be a positive integer") from None

        return cls(positive("HANDIWORK_AX_MAX_DEPTH", 40), positive("HANDIWORK_AX_MAX_NODES", 600))


@dataclass
class Pending:
    message_id: str
    kind: str
    plan_id: str | None
    step_id: str | None
    future: asyncio.Future


class Session:
    def __init__(self, socket, timeouts=None, tree_limits=None):
        self.tree_limits = tree_limits or TreeLimits.from_env()
        self.timeouts = timeouts or Timeouts.from_env()
        self.socket = socket
        self.pending = {}
        self.lost = asyncio.Event()
        self.send_lock = asyncio.Lock()
        self.guide_step_id = None
        self.guide_on_click = True
        self.guide_key = None
        self.guide_history = []
        self.tick = {}
        self.latest_tree = None
        self.requested_recording = None
        self.recording_probe = None
        self.recording_site = None
        self.recording = None
        self.recording_stopping = False
        self.hello = {}
        self.aborted = {}
        self.active_plan = None
        self.halo_state = "idle"

    def remember_recording_site(self, observation):
        if origin := observation.get("page_origin"):
            self.recording_site = (observation["bundle_id"], origin)

    def abort_error(self, plan_id):
        if self.aborted.get(plan_id) == "caller_abort":
            return CoreError("CALLER_ABORT")
        return CoreError("FOCUS_CHANGED" if self.aborted.get(plan_id) == "focus_changed" else "USER_ABORT")

    def disconnect(self):
        self.lost.set()
        for pending in self.pending.values():
            if not pending.future.done():
                pending.future.set_exception(CoreError("DAEMON_DISCONNECTED"))

    async def send(self, kind, payload, reply_to=None, message_id=None):
        if self.lost.is_set():
            raise CoreError("DAEMON_DISCONNECTED")
        envelope = Envelope.model_validate(
            dict(
                id=message_id or str(uuid4()),
                ts=int(time.time() * 1000),
                type=kind,
                reply_to=reply_to,
                payload=payload,
            )
        ).root
        try:
            async with asyncio.timeout(self.timeouts.step_ack), self.send_lock:
                if self.lost.is_set():
                    raise CoreError("DAEMON_DISCONNECTED")
                if kind == "execute_step" and payload["plan_id"] in self.aborted:
                    raise self.abort_error(payload["plan_id"])
                await self.socket.send_json(envelope)
        except (WebSocketDisconnect, OSError, RuntimeError, TimeoutError):
            self.disconnect()
            raise CoreError("DAEMON_DISCONNECTED") from None

    async def ask(self, kind, payload, response, timeout=None, *, message_id=None):
        key = message_id or str(uuid4())
        future = asyncio.get_running_loop().create_future()
        self.pending[key] = Pending(key, response, payload.get("plan_id"), payload.get("step_id"), future)
        try:
            await self.send(kind, payload, message_id=key)
            return await asyncio.wait_for(future, self.timeouts.step_ack if timeout is None else timeout)
        except TimeoutError:
            raise CoreError(f"TIMEOUT_WAITING_FOR_{response.upper()}") from None
        finally:
            self.pending.pop(key, None)
            if future.done() and not future.cancelled():
                future.exception()
            else:
                future.cancel()

    def deliver(self, env):
        kind, payload, reply = env["type"], env["payload"], env.get("reply_to")
        if kind == "user_confirm_plan" and not payload["approved"] and payload["plan_id"] == self.active_plan:
            plan = payload["plan_id"]
            if plan not in self.aborted or self.aborted[plan] == "focus_changed":
                self.aborted[plan] = payload.get("reason")
        for p in self.pending.values():
            if p.future.done():
                continue
            if kind == "error" and reply == p.message_id:
                p.future.set_exception(CoreError("DAEMON_ERROR"))
                return
            if p.plan_id in self.aborted and p.kind == "execution_result":
                p.future.set_exception(self.abort_error(p.plan_id))
                return
            if p.kind != kind or (reply is not None and reply != p.message_id):
                continue
            if kind in {"observation", "record_consent"} and reply != p.message_id:
                continue
            if (p.plan_id, p.step_id) != (payload.get("plan_id"), payload.get("step_id")):
                continue
            if kind == "observation" and payload.get("ax_tree_json") is not None:
                self.latest_tree = payload.get("ax_tree_json")
            p.future.set_result(payload)
            return True

    async def observe(self, include=("ax_tree", "window", "crop"), *, max_depth=None, max_nodes=None):
        return await self.ask(
            "observe_request",
            {
                "include": list(include),
                "max_depth": max_depth or self.tree_limits.max_depth,
                "max_nodes": max_nodes or self.tree_limits.max_nodes,
            },
            "observation",
        )

    async def halo(self, state):
        self.halo_state = state
        await self.send("cursor_halo_state", {"state": state})
