"""Socket-free benchmark transport. The core still handles its REST and WebSocket ASGI routes."""

import asyncio
import io
import json
import os
import site
from contextlib import AsyncExitStack
from unittest.mock import patch

import httpx

from drift_sandboxes.server import SANDBOX_ROOT, Handler, RunStore
from harness.core_process import CoreToken
from harness.mock_script import write_mock_script
from harness.paths import AGENT_CORE_DIR
from sim.daemon import HttpReporter, SimDaemon
from sim.render import SimScreen


class SandboxTransport(httpx.MockTransport):
    """Pass the HTTP request to the same sandbox handler used by the TCP server."""

    def __init__(self):
        store = RunStore()

        class LocalHandler(Handler):
            root = SANDBOX_ROOT

            def _send(self, status, body, ctype):
                self.response = httpx.Response(status, content=body, headers={"Content-Type": ctype})

            def _redirect(self, location):
                self.response = httpx.Response(301, headers={"Location": location})

        LocalHandler.store = store

        def dispatch(request):
            handler = LocalHandler.__new__(LocalHandler)
            handler.path = request.url.raw_path.decode()
            handler.headers = request.headers
            handler.rfile = io.BytesIO(request.content)
            if request.method == "POST":
                handler.do_POST()
            else:
                handler.do_GET()
            return handler.response

        super().__init__(dispatch)


async def attach_sim(app, sim, token):
    incoming = asyncio.Queue()
    scope = dict(
        type="websocket",
        path="/ws",
        raw_path=b"/ws",
        headers=[(b"host", b"127.0.0.1:18420"), (b"x-handiwork-token", token.encode())],
        query_string=b"",
        scheme="ws",
        subprotocols=[],
        asgi={"version": "3.0"},
    )

    async def send(event):
        if event["type"] == "websocket.send":
            for reply in await sim.handle(json.loads(event["text"])):
                incoming.put_nowait(dict(type="websocket.receive", text=json.dumps(reply)))

    incoming.put_nowait({"type": "websocket.connect"})
    incoming.put_nowait(dict(type="websocket.receive", text=json.dumps(sim.hello())))
    worker = asyncio.create_task(app(scope, incoming.get, send))

    async def close():
        incoming.put_nowait(dict(type="websocket.disconnect", code=1000))
        await asyncio.wait_for(worker, 5)

    return close


async def setup(runner, core_factory=None):
    a = runner.args
    stack = runner.local_stack = AsyncExitStack()
    write_mock_script(
        runner.mock_script_path,
        aliases=runner._aliases(),
        click_noise_px=a.click_noise_px,
        latency_ms=a.mock_latency_ms,
    )
    stack.enter_context(
        patch.dict(
            os.environ,
            HANDIWORK_API_TOKEN=runner.api_token,
            HANDIWORK_PORT="18420",
            HANDIWORK_VLM="mock",
            ANTHROPIC_API_KEY="",
            OPENAI_API_KEY="",
            HANDIWORK_DB_PATH=str(runner.tmpdir / f"core-{runner.totals.core_starts}.db"),
            HANDIWORK_MEMORY="off",
            HANDIWORK_BENCHMARK_DB="1",
            HANDIWORK_MOCK_SCRIPT=str(runner.mock_script_path),
        )
    )
    sandbox = SandboxTransport()
    runner.core_url, runner.sandbox_url = "http://127.0.0.1:18420", "http://sandbox"
    reporter = HttpReporter(runner.sandbox_url)
    await reporter.client.aclose()
    reporter.client = httpx.AsyncClient(transport=sandbox, timeout=5)
    stack.push_async_callback(reporter.aclose)
    x, y = map(float, a.sim_window_origin.split(","))
    runner.sim = SimDaemon(
        "",
        reporter,
        screen=SimScreen(
            window_frame=dict(x=x, y=y, w=1200, h=880), screen_scale=a.sim_scale, name_field=a.sim_name_field
        ),
        confirm_policy=a.sim_confirm,
        step_delay_ms=a.sim_step_ms,
        require_approved_plan=not a.sim_lenient,
    )
    if core_factory:
        transport = await core_factory(runner, stack)
    else:
        # The eval environment intentionally does not install model SDKs. The core has its own uv environment.
        packages = next((AGENT_CORE_DIR / ".venv/lib").glob("python*/site-packages"))
        site.addsitedir(str(packages))
        from handiwork_core.main import create_app

        app = create_app()
        await stack.enter_async_context(app.router.lifespan_context(app))
        stack.push_async_callback(await attach_sim(app, runner.sim, runner.api_token))
        transport = httpx.ASGITransport(app=app)
    runner.http = httpx.AsyncClient(
        transport=transport,
        mounts={"http://sandbox": sandbox},
        timeout=a.run_timeout_s,
        auth=CoreToken(runner, runner.api_token) if runner.api_token else None,
    )
    stack.push_async_callback(runner.http.aclose)
    runner.totals.core_starts += 1
    runner.core_fresh = True
    await runner._wait_daemon({})
