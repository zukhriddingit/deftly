"""A small fake agent-core for testing the harness without agent-core.

It is NOT Handiwork. It implements just enough of the contract to drive the harness end to end:
  GET    /health        run.schema.json#/$defs/health
  POST   /api/run       run_request -> run_result (the request is validated; run_id is echoed;
                        persist_heal=false leaves the stored skill untouched)
  POST   /api/reset     empty the skill library (204);  DELETE /api/skills, /api/skills/{id}, /api/memory
  POST   /api/observe   observation summary like agent-core's (503 without a daemon)
  WS     /ws            the core side of ipc.schema.json (observe_request, flight_path_preview, execute_step)
on one port, like the real FastAPI core, and it reads the same environment variables:
HANDIWORK_PORT, HANDIWORK_MOCK_SCRIPT, HANDIWORK_DB_PATH (a JSON file of compiled skills here), and
HANDIWORK_API_TOKEN: every route but GET /health needs the token header, including the /ws upgrade.

Its "model" follows the mock-provider rules in agent-core/CLAUDE.md (dismiss targets first, then
the next scripted step, matched by identifier / title / containment). Arm C compiles the trace into
selectors (ax: role + identifier + exact title; phash: an 8x8 average hash of the 128 px crop;
relative_xy) and replays with the signals the request allows, healing with one "model call" per
blocker or lost target. Telemetry is fake: fixed token counts priced at FAKE_CORE_PRICE_IN/OUT USD
per million tokens (default 4/20) so the budget guard has something to count.

FAKE_CORE_LIE=1 makes every run return ok=true without touching the UI (to test that the harness
judges success by the app's state, not by the agent's claim). FAKE_CORE_BAD_RESULT=1 returns a
run_result that breaks run.schema.json (negative vlm_calls, an unknown field). FAKE_CORE_NO_ECHO=1
returns its own run id instead of the request's. FAKE_CORE_OBSERVE_FRAMES=1 adds `frame` to the
/api/observe interactive sample (the shape proposed in eval-bench/SCHEMA_REQUESTS.md #8).

    python tests/fake_core.py            # uses HANDIWORK_PORT (default 18420)
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import hmac
import io
import json
import os
import random
import time
import uuid
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator
from PIL import Image
from referencing import Registry, Resource
from websockets.frames import Opcode
from websockets.http11 import Request
from websockets.server import ServerProtocol

SCHEMAS = Path(__file__).resolve().parents[2] / "shared" / "schemas"
INTERACTIVE = {
    "AXButton",
    "AXMenuItem",
    "AXMenuBarItem",
    "AXTextField",
    "AXTextArea",
    "AXCheckBox",
    "AXRadioButton",
    "AXPopUpButton",
    "AXLink",
    "AXTab",
}


def _validator(ref: str) -> Draft202012Validator:
    reg = Registry()
    for name in ("ipc.schema.json", "skill.schema.json", "run.schema.json", "mock_script.schema.json"):
        doc = json.loads((SCHEMAS / name).read_text())
        reg = reg.with_resource(doc["$id"], Resource.from_contents(doc))
    return Draft202012Validator({"$ref": "https://handiwork.local/schemas/" + ref}, registry=reg)


RUN_REQUEST = _validator("run.schema.json#/$defs/run_request")


def name_of(n: dict) -> str | None:
    """title, or description when title is empty (agent-core's rule)."""
    return n.get("title") or n.get("description") or None


TOKENS = {
    "arm_a_pure_vlm": (1100, 40),
    "arm_b_hybrid_ax_vlm": (2600, 60),
    "arm_c_compiled_self_heal": (2600, 60),
    "heal": (2400, 80),
}
ACK_TIMEOUT_S = 5.0


def now_ms() -> int:
    return int(time.time() * 1000)


def env(t: str, payload: dict, reply_to: str | None = None) -> dict:
    return {"id": str(uuid.uuid4()), "ts": now_ms(), "type": t, "reply_to": reply_to, "payload": payload}


def match(nodes: list[dict], target: dict | None) -> dict | None:
    if not target:
        return None
    role = target.get("role")
    cands = [n for n in nodes if (role is None or n.get("role") == role) and n.get("frame")]
    if target.get("identifier"):
        for n in cands:
            if n.get("identifier") == target["identifier"]:
                return n
    title = target.get("title")
    if title:
        for n in cands:
            if name_of(n) == title:
                return n
        t = title.lower()
        for n in cands:
            nt = (name_of(n) or "").lower()
            if nt and (t in nt or nt in t):
                return n
    return None


def center(frame: dict) -> tuple[float, float]:
    return frame["x"] + frame["w"] / 2, frame["y"] + frame["h"] / 2


def ahash(img: Image.Image, cx_px: float, cy_px: float, side: int = 128) -> int:
    box = (int(cx_px - side / 2), int(cy_px - side / 2), int(cx_px + side / 2), int(cy_px + side / 2))
    small = img.crop(box).convert("L").resize((8, 8), Image.Resampling.BILINEAR)
    px = list(small.tobytes())
    avg = sum(px) / len(px)
    return sum(1 << i for i, v in enumerate(px) if v >= avg)


class Telemetry:
    def __init__(self, price_in: float, price_out: float, model: str):
        self.calls = self.tin = self.tout = 0
        self.vlm_ms = 0.0
        self.heals = 0
        self.price_in, self.price_out, self.model = price_in, price_out, model

    def add(self, kind: str, latency_ms: float) -> None:
        i, o = TOKENS[kind]
        self.calls += 1
        self.tin += i
        self.tout += o
        self.vlm_ms += latency_ms

    def as_dict(self, t0: float) -> dict:
        return {
            "model_used": self.model if self.calls else None,
            "vlm_calls": self.calls,
            "input_tokens": self.tin,
            "output_tokens": self.tout,
            "cost_usd": round(self.tin * self.price_in / 1e6 + self.tout * self.price_out / 1e6, 8),
            "vlm_latency_ms": round(self.vlm_ms, 3),
            "total_latency_ms": round((time.perf_counter() - t0) * 1000, 3),
            "heals": self.heals,
            "healed_automatically": self.heals > 0,
        }


class DaemonLink:
    def __init__(self, writer: asyncio.StreamWriter, protocol: ServerProtocol):
        self.writer = writer
        self.protocol = protocol
        self.pending: dict[str, asyncio.Future] = {}
        self.inbox: list[dict] = []
        self.closed = asyncio.Event()

    async def send(self, msg: dict) -> None:
        self.protocol.send_text(json.dumps(msg).encode())
        for d in self.protocol.data_to_send():
            self.writer.write(d)
        await self.writer.drain()

    async def request(self, msg: dict, timeout: float = ACK_TIMEOUT_S) -> dict:
        fut: asyncio.Future = asyncio.get_running_loop().create_future()
        self.pending[msg["id"]] = fut
        await self.send(msg)
        try:
            return await asyncio.wait_for(fut, timeout)
        finally:
            self.pending.pop(msg["id"], None)

    def deliver(self, msg: dict) -> None:
        fut = self.pending.get(msg.get("reply_to") or "")
        if fut is not None and not fut.done():
            fut.set_result(msg)
        else:
            self.inbox.append(msg)


class RunFailed(Exception):
    pass


class FakeCore:
    def __init__(
        self,
        script: dict,
        db_path: Path | None,
        lie: bool = False,
        price_in: float = 4.0,
        price_out: float = 20.0,
    ):
        self.script = script
        self.db_path = db_path
        self.lie = lie
        self.bad_result = os.environ.get("FAKE_CORE_BAD_RESULT") == "1"
        self.no_echo = os.environ.get("FAKE_CORE_NO_ECHO") == "1"
        self.observe_frames = os.environ.get("FAKE_CORE_OBSERVE_FRAMES") == "1"
        self.resets = 0
        self.price_in, self.price_out = price_in, price_out
        self.daemon: DaemonLink | None = None
        self.hello: dict | None = None
        self.skills: dict[str, dict] = {}
        if db_path and db_path.exists():
            self.skills = json.loads(db_path.read_text())
        self.server: asyncio.base_events.Server | None = None
        self.run_lock = asyncio.Lock()
        self.token = os.environ.get("HANDIWORK_API_TOKEN") or None

    # ----- server ------------------------------------------------------------------------
    async def start(self, host: str = "127.0.0.1", port: int = 0) -> int:
        self.server = await asyncio.start_server(self._conn, host, port, limit=2**24)
        return self.server.sockets[0].getsockname()[1]

    async def close(self) -> None:
        if self.server:
            self.server.close()
            with contextlib.suppress(Exception):
                await asyncio.wait_for(self.server.wait_closed(), 2)

    async def _conn(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            head = await reader.readuntil(b"\r\n\r\n")
        except (asyncio.IncompleteReadError, asyncio.LimitOverrunError, ConnectionError):
            writer.close()
            return
        lines = head.decode("latin-1").split("\r\n")
        method, target, _ = lines[0].split(" ", 2)
        headers = {
            k.strip().lower(): v.strip() for k, v in (ln.split(":", 1) for ln in lines[1:] if ":" in ln)
        }
        path = target.partition("?")[0]
        if not (method == "GET" and path == "/health"):
            given = headers.get("x-handiwork-token", "")
            if not self.token or not hmac.compare_digest(given.encode(), self.token.encode()):
                writer.write(b"HTTP/1.1 401 X\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
                with contextlib.suppress(ConnectionError):
                    await writer.drain()
                writer.close()
                return
        if path == "/ws" and headers.get("upgrade", "").lower() == "websocket":
            await self._websocket(head, reader, writer)
            return
        body = b""
        if int(headers.get("content-length", "0") or 0):
            body = await reader.readexactly(int(headers["content-length"]))
        status, payload = await self.http(method, path, body)
        if payload is None:
            writer.write(f"HTTP/1.1 {status} X\r\nContent-Length: 0\r\nConnection: close\r\n\r\n".encode())
            with contextlib.suppress(ConnectionError):
                await writer.drain()
            writer.close()
            return
        data = json.dumps(payload).encode()
        writer.write(
            f"HTTP/1.1 {status} X\r\nContent-Type: application/json\r\nContent-Length: {len(data)}\r\n"
            f"Connection: close\r\n\r\n".encode()
            + data
        )
        with contextlib.suppress(ConnectionError):
            await writer.drain()
        writer.close()

    async def http(self, method, path, body):
        status, payload = 404, {"error": "not found"}
        hello = (self.hello or {}).get("payload", {}) if self.daemon is not None else {}
        if method == "GET" and path == "/health":
            status, payload = (
                200,
                {
                    "status": "ok",
                    "version": "fake-core-0",
                    "provider": "mock",
                    "model": "mock",
                    "memory_enabled": False,
                    "benchmark_database": True,
                    "daemon_connected": self.daemon is not None,
                    "daemon_version": hello.get("daemon_version"),
                    "ax_trusted": hello.get("ax_trusted"),
                    "screen_capture_ok": hello.get("screen_capture_ok"),
                    "autopilot_allowed": hello.get("autopilot_allowed"),
                },
            )
        elif method == "GET" and path == "/api/skills":
            status, payload = 200, list(self.skills.values())
        elif method == "POST" and path == "/api/run":
            try:
                req = json.loads(body)
                errors = [e.message for e in RUN_REQUEST.iter_errors(req)]
                if errors:
                    status, payload = 422, {"detail": errors}
                else:
                    async with self.run_lock:
                        status, payload = 200, await self.run(req)
            except Exception as e:  # a fake: report, do not crash
                status, payload = 500, {"error": repr(e)}
        elif method == "POST" and path == "/api/record/start":
            if self.daemon is None:
                return 503, {"detail": "NO_DAEMON"}
            request = env("record_control", {"command": "start", "ask_consent": True})
            async with self.run_lock:
                try:
                    reply = await self.daemon.request(request, timeout=65)
                except (TimeoutError, RunFailed):
                    return 409, {"detail": "RECORDING_DECLINED"}
            if (
                reply["type"] != "record_consent" or reply.get("reply_to") != request["id"]
                or reply["payload"] != {"approved": True, "reason": "space"}
            ):
                return 409, {"detail": "RECORDING_DECLINED"}
            return 200, {"recording": True, "name": json.loads(body or b"{}").get("name")}
        elif method == "POST" and path == "/api/observe":
            if self.daemon is None:
                status, payload = 503, {"detail": "No connected daemon"}
            else:
                req = json.loads(body) if body else {}
                async with self.run_lock:
                    obs = await self.observe(
                        req.get("include") or ["ax_tree"], req.get("max_depth", 40), req.get("max_nodes", 600)
                    )
                status, payload = 200, self.summary(obs)
        elif (method, path) in (("POST", "/api/reset"), ("DELETE", "/api/skills")):
            self.skills.clear()
            self._save()
            self.resets += 1
            status, payload = 204, None
        elif method == "DELETE" and path == "/api/memory":
            status, payload = 204, None
        elif method == "DELETE" and path.startswith("/api/skills/"):
            found = self.skills.pop(path.rsplit("/", 1)[1], None)
            self._save()
            status, payload = (204, None) if found else (404, {"detail": "Skill not found"})
        return status, payload

    async def _websocket(
        self, head: bytes, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        proto = ServerProtocol(max_size=None)
        proto.receive_data(head)
        req = next(e for e in proto.events_received() if isinstance(e, Request))
        proto.send_response(proto.accept(req))
        for d in proto.data_to_send():
            writer.write(d)
        await writer.drain()
        link = DaemonLink(writer, proto)
        if self.daemon is not None:  # one daemon at a time; the newest wins
            with contextlib.suppress(Exception):
                self.daemon.writer.close()
        self.daemon = link
        buf = b""
        try:
            while True:
                data = await reader.read(1 << 16)
                if not data:
                    proto.receive_eof()
                    break
                proto.receive_data(data)
                for ev in proto.events_received():
                    if ev.opcode in (Opcode.TEXT, Opcode.CONT):
                        buf += ev.data
                        if ev.fin:
                            msg = json.loads(buf)
                            buf = b""
                            if msg.get("type") == "hello":
                                self.hello = msg
                            else:
                                link.deliver(msg)
                for d in proto.data_to_send():
                    writer.write(d)
                await writer.drain()
        except (ConnectionError, asyncio.IncompleteReadError):
            pass
        finally:
            for fut in link.pending.values():
                if not fut.done():
                    fut.set_exception(RunFailed("daemon disconnected"))
            if self.daemon is link:
                self.daemon = None
            link.closed.set()
            with contextlib.suppress(Exception):
                writer.close()

    # ----- daemon helpers ----------------------------------------------------------------
    def summary(self, obs: dict) -> dict:
        """The same fields as agent-core's observation.summary()."""
        nodes = (obs.get("ax_tree_json") or {}).get("nodes") or []
        inter = [n for n in nodes if n["role"] in INTERACTIVE]
        hist: dict[str, int] = {}
        for n in nodes:
            hist[n["role"]] = hist.get(n["role"], 0) + 1
        keys = ("role", "title", "identifier", "description") + (("frame",) if self.observe_frames else ())
        return {
            **{k: obs.get(k) for k in ("bundle_id", "app_name", "window_title", "window_frame")},
            "node_count": len(nodes),
            "truncated": (obs.get("ax_tree_json") or {}).get("truncated"),
            "role_histogram": hist,
            "interactive_count": len(inter),
            "deepest_depth": max((n.get("depth", 0) for n in nodes), default=0),
            "interactive_sample": [
                {k: (v[:60] if isinstance(v := n.get(k), str) else v) for k in keys} for n in inter[:60]
            ],
        }

    async def observe(self, include: list[str], max_depth: int = 40, max_nodes: int = 600) -> dict:
        if self.daemon is None:
            raise RunFailed("daemon not connected")
        try:
            rep = await self.daemon.request(
                env("observe_request", {"include": include, "max_depth": max_depth, "max_nodes": max_nodes})
            )
        except TimeoutError as e:
            raise RunFailed("observation timed out") from e
        if rep["type"] != "observation":
            raise RunFailed(f"expected observation, got {rep['type']}")
        return rep["payload"]

    @staticmethod
    def _fields(s: dict) -> dict:
        return {"action": s["action"], "x": s.get("x"), "y": s.get("y"), "text": s.get("text")}

    async def preview(self, plan_id: str, source: str, steps: list[dict]) -> bool:
        self._previewed = getattr(self, "_previewed", {})
        self._previewed[plan_id] = {s["step_id"]: self._fields(s) for s in steps}
        p = {
            "plan_id": plan_id,
            "source": source,
            "estimated_ms": 300,
            "auto_confirm": True,
            "steps": [
                {
                    "step_id": s["step_id"],
                    "index": i + 1,
                    "x": s.get("x"),
                    "y": s.get("y"),
                    "bbox": None,
                    # The same action fields execute() sends: the daemon admits a step only when
                    # they match its previewed step.
                    "text": s.get("text"),
                    "key": None,
                    "modifiers": [],
                    "dx": None,
                    "dy": None,
                    "action": s["action"],
                    "label": s.get("label") or s["action"],
                    "risk_level": "safe",
                }
                for i, s in enumerate(steps)
            ],
        }
        rep = await self.daemon.request(env("flight_path_preview", p), timeout=30)
        if rep["type"] != "user_confirm_plan":
            raise RunFailed(f"expected user_confirm_plan, got {rep['type']}")
        self._reason = rep["payload"].get("reason")
        return bool(rep["payload"]["approved"])

    async def execute(self, plan_id: str, step: dict) -> dict:
        planned = getattr(self, "_previewed", {}).get(plan_id, {})
        if planned.get(step["step_id"]) != self._fields(step):
            # The daemon runs only a previewed step with the same fields. This fake re-resolves
            # replay targets after the preview and adds heal clicks, so it previews such a step
            # again as a plan of its own.
            plan_id = f"{plan_id}-{step['step_id']}-{uuid.uuid4().hex[:6]}"
            if not await self.preview(plan_id, "compiled_skill", [step]):
                raise RunFailed("plan rejected")
        planned.pop(step["step_id"], None)
        p = {
            "plan_id": plan_id,
            "step_id": step["step_id"],
            "action": step["action"],
            "x": step.get("x"),
            "y": step.get("y"),
            "text": step.get("text"),
            "key": None,
            "modifiers": [],
            "dx": None,
            "dy": None,
            "risk_level": "safe",
            "confirmed": self._reason == "space",
        }
        try:
            rep = await self.daemon.request(env("execute_step", p))
        except TimeoutError as e:
            raise RunFailed("execution ack timed out") from e
        return rep["payload"]

    async def model_call(self, tel: Telemetry, kind: str) -> None:
        latency = float(self.script.get("latency_ms", 20))
        await asyncio.sleep(latency / 1000)
        tel.add(kind, latency)

    # ----- runs --------------------------------------------------------------------------
    async def run(self, req: dict) -> dict:
        t0 = time.perf_counter()
        arm, task_id = req["arm"], req["task_id"]
        tel = Telemetry(self.price_in, self.price_out, "fake-core-mock")
        out: dict[str, Any] = {
            "run_id": req.get("run_id")
            if req.get("run_id") and not self.no_echo
            else f"fake-{uuid.uuid4().hex[:12]}",
            "arm": arm,
            "task_id": task_id,
            "ok": False,
            "error": None,
            "skill_id": None,
            "compiled": False,
            "steps": [],
        }
        if self.lie:
            out.update(ok=True)
            out["telemetry"] = tel.as_dict(t0)
            return out
        entry = self.script.get("tasks", {}).get(task_id)
        try:
            if entry is None:
                raise RunFailed(f"no mock script entry for {task_id}")
            skill = self.skills.get(req.get("skill_id") or "") or self.skills.get(task_id)
            if arm == "arm_c_compiled_self_heal" and skill is not None:
                out["skill_id"] = skill["skill_id"]
                if req.get("persist_heal", True) is False:
                    skill = json.loads(
                        json.dumps(skill)
                    )  # heal this run only; the stored skill stays as it was
                    self._persist = False
                else:
                    self._persist = True
                await self.replay(skill, entry, req, tel, out)
            else:
                trace = await self.model_loop(arm, entry, req, tel, out)
                if arm == "arm_c_compiled_self_heal" and out["ok"]:
                    sid = "".join(c if c.isalnum() else "_" for c in task_id.lower())
                    self.skills[sid] = {"skill_id": sid, "version": 1, "steps": trace}
                    self._save()
                    out.update(skill_id=sid, compiled=True)
        except RunFailed as e:
            out["ok"] = False
            out["error"] = str(e)
        out["telemetry"] = tel.as_dict(t0)
        if self.bad_result:
            out["telemetry"]["vlm_calls"] = -1
            out["unexpected_field"] = True
        return out

    def _save(self) -> None:
        if self.db_path:
            self.db_path.write_text(json.dumps(self.skills))

    def _image(self, obs: dict) -> Image.Image | None:
        if not obs.get("window_b64"):
            return None
        return Image.open(io.BytesIO(base64.b64decode(obs["window_b64"]))).convert("RGB")

    def _to_px(self, obs: dict, x: float, y: float) -> tuple[float, float]:
        wf, size = obs["window_frame"], obs["window_image_size"]
        return (x - wf["x"]) * size["w"] / wf["w"], (y - wf["y"]) * size["h"] / wf["h"]

    async def model_loop(self, arm: str, entry: dict, req: dict, tel: Telemetry, out: dict) -> list[dict]:
        steps = entry["steps"]
        noise = float(self.script.get("click_noise_px", 0))
        rng = random.Random(req["task_id"] + arm)
        include = ["window"] if arm == "arm_a_pure_vlm" else ["ax_tree", "window", "crop"]
        include = (
            ["ax_tree", *include] if "ax_tree" not in include else include
        )  # the mock reads the tree as an oracle
        trace: list[dict] = []
        done = 0
        for i in range(int(req.get("max_steps", 12))):
            obs = await self.observe(include)
            nodes = (obs.get("ax_tree_json") or {}).get("nodes") or []
            await self.model_call(tel, arm)
            blocker = next((n for t in entry.get("dismiss", []) if (n := match(nodes, t))), None)
            if blocker is None and done >= len(steps):
                out["ok"] = True
                return trace
            sid = f"s{i + 1}"
            if blocker is not None:
                x, y = center(blocker["frame"])
                step = {"step_id": sid, "action": "click", "x": x, "y": y, "label": blocker.get("title")}
                node = blocker
            else:
                s = steps[done]
                if s["action"] == "type":
                    step = {"step_id": sid, "action": "type", "text": s["text"], "label": s.get("label")}
                    node = None
                else:
                    node = match(nodes, s.get("target"))
                    if node is None:
                        raise RunFailed(f"model could not find {s.get('label')}")
                    x, y = center(node["frame"])
                    if arm == "arm_a_pure_vlm" and noise:
                        x += rng.uniform(-noise, noise)
                        y += rng.uniform(-noise, noise)
                    step = {"step_id": sid, "action": s["action"], "x": x, "y": y, "label": s.get("label")}
            plan_id = f"plan-{uuid.uuid4().hex[:8]}"
            if not await self.preview(plan_id, "hybrid_vlm", [step]):
                raise RunFailed("plan rejected")
            res = await self.execute(plan_id, step)
            out["steps"].append(
                {
                    "step_id": sid,
                    "action": step["action"],
                    "x": step.get("x"),
                    "y": step.get("y"),
                    "label": step.get("label"),
                    "source": "vlm",
                    "resolved_by": "vlm" if step["action"] != "type" else None,
                    "ok": res["ok"],
                    "error_code": res.get("error_code"),
                    "elapsed_ms": res.get("elapsed_ms", 0),
                }
            )
            if not res["ok"]:
                raise RunFailed(f"step {sid} failed: {res.get('error_code')}")
            if blocker is None:
                done += 1
                trace.append(self._compile_step(obs, step, node))
        raise RunFailed("max_steps reached")

    def _compile_step(self, obs: dict, step: dict, node: dict | None) -> dict:
        if step["action"] == "type":
            return {"action": "type", "text": step["text"], "label": step.get("label")}
        wf = obs["window_frame"]
        x, y = center(node["frame"])
        img = self._image(obs)
        return {
            "action": step["action"],
            "label": step.get("label"),
            "ax": {"role": node["role"], "identifier": node.get("identifier"), "title": name_of(node)},
            "phash": ahash(img, *self._to_px(obs, x, y)) if img else None,
            "rel": [(x - wf["x"]) / wf["w"], (y - wf["y"]) / wf["h"]],
        }

    def _resolve(
        self, st: dict, obs: dict, signals: list[str]
    ) -> tuple[tuple[float, float] | None, str | None]:
        nodes = (obs.get("ax_tree_json") or {}).get("nodes") or []
        wf = obs["window_frame"]
        for sig in ("ax", "phash", "relative_xy"):
            if sig not in signals:
                continue
            if sig == "ax":
                ax = st["ax"]
                for n in nodes:
                    if (
                        n.get("frame")
                        and n["role"] == ax["role"]
                        and (
                            (ax.get("identifier") and n.get("identifier") == ax["identifier"])
                            or (not ax.get("identifier") and name_of(n) == ax["title"])
                        )
                    ):
                        return center(n["frame"]), "ax"
            elif sig == "phash" and st.get("phash") is not None:
                img = self._image(obs)
                if img is None:
                    continue
                ex, ey = wf["x"] + st["rel"][0] * wf["w"], wf["y"] + st["rel"][1] * wf["h"]
                px, py = self._to_px(obs, ex, ey)
                best = None
                for dx in range(-64, 65, 16):
                    for dy in range(-64, 65, 16):
                        d = bin(ahash(img, px + dx, py + dy) ^ st["phash"]).count("1")
                        key = (d, abs(dx) + abs(dy))
                        if d <= 3 and (best is None or key < best[0]):
                            best = (key, dx, dy)
                if best is not None:
                    scale = wf["w"] / obs["window_image_size"]["w"]
                    return (ex + best[1] * scale, ey + best[2] * scale), "phash"
            elif sig == "relative_xy":
                return (wf["x"] + st["rel"][0] * wf["w"], wf["y"] + st["rel"][1] * wf["h"]), "relative_xy"
        return None, None

    async def _record(self, out: dict, step: dict, res: dict, source: str, by: str | None) -> None:
        out["steps"].append(
            {
                "step_id": step["step_id"],
                "action": step["action"],
                "x": step.get("x"),
                "y": step.get("y"),
                "label": step.get("label"),
                "source": source,
                "resolved_by": by,
                "ok": res["ok"],
                "error_code": res.get("error_code"),
                "elapsed_ms": res.get("elapsed_ms", 0),
            }
        )
        if not res["ok"]:
            raise RunFailed(f"step {step['step_id']} failed: {res.get('error_code')}")

    @staticmethod
    def _signature(obs: dict) -> list:
        return [
            (n["role"], n.get("title"), n.get("identifier"), n.get("value"), n.get("focused"))
            for n in (obs.get("ax_tree_json") or {}).get("nodes") or []
        ]

    async def replay(self, skill: dict, entry: dict, req: dict, tel: Telemetry, out: dict) -> None:
        """Replay with the allowed signals. A click that changes nothing in the tree counts as a failed
        postcondition (the fake's stand-in for postcondition_ax_contains). Healing: dismiss a blocker
        with one call if one is present and retry the signals; otherwise relocate the target with one
        call and patch the skill."""
        signals = list(req.get("selector_signals") or ["ax", "phash", "relative_xy"])
        allow_heal = req.get("allow_heal", True)
        plan_id = f"plan-{uuid.uuid4().hex[:8]}"
        obs = await self.observe(["ax_tree", "window"])
        preview = []
        for i, st in enumerate(skill["steps"]):
            pos = self._resolve(st, obs, signals)[0] if st["action"] != "type" else None
            preview.append(
                {
                    "step_id": f"s{i + 1}",
                    "action": st["action"],
                    "x": pos[0] if pos else None,
                    "y": pos[1] if pos else None,
                    "label": st.get("label"),
                }
            )
        if not await self.preview(plan_id, "compiled_skill", preview):
            raise RunFailed("plan rejected")
        n_extra = 0
        patched = False
        for i, st in enumerate(skill["steps"]):
            sid = f"s{i + 1}"
            if st["action"] == "type":
                step = {"step_id": sid, "action": "type", "text": st["text"], "label": st.get("label")}
                await self._record(out, step, await self.execute(plan_id, step), "compiled", None)
                continue
            obs = await self.observe(["ax_tree", "window"])
            pos, by = self._resolve(st, obs, signals)
            if pos is not None:
                step = {
                    "step_id": sid,
                    "action": st["action"],
                    "x": pos[0],
                    "y": pos[1],
                    "label": st.get("label"),
                }
                await self._record(out, step, await self.execute(plan_id, step), "compiled", by)
                after = await self.observe(["ax_tree"])
                if self._signature(after) != self._signature(obs):
                    continue
                if not allow_heal:
                    raise RunFailed(f"{sid} had no effect and healing is off")
            elif not allow_heal:
                out["steps"].append(
                    {
                        "step_id": sid,
                        "action": st["action"],
                        "x": None,
                        "y": None,
                        "label": st.get("label"),
                        "source": "compiled",
                        "resolved_by": None,
                        "ok": False,
                        "error_code": "TARGET_NOT_FOUND",
                        "elapsed_ms": 0,
                    }
                )
                raise RunFailed(f"target for {sid} not found and healing is off")
            # ---- heal
            tel.heals += 1
            obs = await self.observe(["ax_tree", "window"])
            blocker = next(
                (n for t in entry.get("dismiss", []) if (n := match(obs["ax_tree_json"]["nodes"], t))), None
            )
            if blocker is not None:
                await self.model_call(tel, "heal")
                n_extra += 1
                bx, bys = center(blocker["frame"])
                hs = {
                    "step_id": f"h{n_extra}",
                    "action": "click",
                    "x": bx,
                    "y": bys,
                    "label": blocker.get("title"),
                }
                await self._record(out, hs, await self.execute(plan_id, hs), "healed", "vlm")
                obs = await self.observe(["ax_tree", "window"])
                pos, by = self._resolve(st, obs, signals)
                if pos is not None:
                    step = {
                        "step_id": sid,
                        "action": st["action"],
                        "x": pos[0],
                        "y": pos[1],
                        "label": st.get("label"),
                    }
                    await self._record(out, step, await self.execute(plan_id, step), "compiled", by)
                    after = await self.observe(["ax_tree", "window"])
                    if self._signature(after) != self._signature(obs):
                        continue
                    obs = after
            await self.model_call(tel, "heal")
            node = match(obs["ax_tree_json"]["nodes"], entry["steps"][i].get("target"))
            if node is None:
                raise RunFailed(f"heal could not locate {st.get('label')}")
            x, y = center(node["frame"])
            step = {
                "step_id": sid if pos is None else f"{sid}r",
                "action": st["action"],
                "x": x,
                "y": y,
                "label": st.get("label"),
            }
            await self._record(out, step, await self.execute(plan_id, step), "healed", "vlm")
            skill["steps"][i] = self._compile_step(
                obs, {"action": st["action"], "label": st.get("label")}, node
            )
            patched = True
        if patched and getattr(self, "_persist", True):
            skill["version"] += 1
            self._save()
        out["ok"] = True


async def serve_forever() -> None:
    script_path = os.environ.get("HANDIWORK_MOCK_SCRIPT")
    script = json.loads(Path(script_path).read_text()) if script_path else {"tasks": {}}
    db = os.environ.get("HANDIWORK_DB_PATH")
    core = FakeCore(
        script,
        Path(db) if db else None,
        lie=os.environ.get("FAKE_CORE_LIE") == "1",
        price_in=float(os.environ.get("FAKE_CORE_PRICE_IN", "4.0")),
        price_out=float(os.environ.get("FAKE_CORE_PRICE_OUT", "20.0")),
    )
    port = await core.start("127.0.0.1", int(os.environ.get("HANDIWORK_PORT", "18420")))
    print(f"fake core on 127.0.0.1:{port}", flush=True)
    await asyncio.Event().wait()


if __name__ == "__main__":
    with contextlib.suppress(KeyboardInterrupt):
        asyncio.run(serve_forever())
