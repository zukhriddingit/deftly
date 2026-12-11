from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent
EVAL_ROOT = TESTS.parent
for p in (str(EVAL_ROOT), str(TESTS)):
    if p not in sys.path:
        sys.path.insert(0, p)

from drift_sandboxes.server import SandboxServer  # noqa: E402

# Commands that act on the Mac running the tests: AppleScript (key presses, clicks), quitting or
# opening apps, screenshots, preferences. VM code runs its commands through an injected runner;
# reaching subprocess with one of these is a bug. Until 2026-11-29 the runner's VM cleanup pressed
# Escape twice and killed Finder on the host for every VM task the suite undid.
HOST_COMMANDS = {"osascript", "kill", "killall", "pkill", "open", "screencapture", "defaults", "tccutil"}


def _refuse_host_command(args) -> None:
    argv = [args] if isinstance(args, (str, bytes, os.PathLike)) else list(args)
    head = str(argv[0]).split()[0] if argv else ""
    if Path(head).name in HOST_COMMANDS:
        raise AssertionError(f"a test tried to run {argv!r} on this Mac")


@pytest.fixture(autouse=True)
def no_host_commands(monkeypatch):
    import subprocess

    real_run, real_popen = subprocess.run, subprocess.Popen

    def run(args, *a, **kw):
        _refuse_host_command(args)
        return real_run(args, *a, **kw)

    class GuardedPopen(real_popen):
        def __init__(self, args, *a, **kw):
            _refuse_host_command(args)
            super().__init__(args, *a, **kw)

    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr(subprocess, "Popen", GuardedPopen)


@pytest.fixture
def sandbox_server(loopback_allowed, monkeypatch):
    """The real sandbox server on an ephemeral localhost port."""
    if not loopback_allowed:
        from types import SimpleNamespace

        import httpx

        from harness.in_process import SandboxTransport

        with httpx.Client(transport=SandboxTransport()) as client:
            monkeypatch.setattr(httpx, "get", client.get)
            monkeypatch.setattr(httpx, "post", client.post)
            yield SimpleNamespace(base_url="http://sandbox")
        return
    srv = SandboxServer(port=0).start()
    try:
        yield srv
    finally:
        srv.stop()


@pytest.fixture(scope="session")
def loopback_allowed():
    import socket

    with socket.socket() as sock:
        try:
            sock.bind(("127.0.0.1", 0))
        except PermissionError:
            return False
    return True


@pytest.fixture(autouse=True)
def fake_core_transport(loopback_allowed, monkeypatch):
    """When TCP is denied, exercise the fake's same HTTP handlers and daemon replies in memory."""
    if loopback_allowed:
        return
    import json
    from types import SimpleNamespace

    import httpx
    from fake_core import FakeCore

    import runner
    from harness.in_process import setup

    async def factory(r, stack):
        core = FakeCore(
            json.loads(r.mock_script_path.read_text()),
            None,
            lie=os.environ.get("FAKE_CORE_LIE") == "1",
        )

        async def request(message, timeout=5):
            return (await r.sim.handle(message))[0]

        async def send(message):
            await r.sim.handle(message)

        core.daemon = SimpleNamespace(request=request, send=send)
        core.hello = r.sim.hello()

        async def dispatch(req):
            if req.url.path != "/health" and req.headers.get("x-handiwork-token") != core.token:
                return httpx.Response(401)
            code, payload = await core.http(req.method, req.url.path, req.content)
            return httpx.Response(code, json=payload)

        return httpx.MockTransport(dispatch)

    original = runner.Runner.setup

    async def launch(r):
        if r.args.core_cmd and str(TESTS / "fake_core.py") in r.args.core_cmd:
            return await setup(r, factory)
        return await original(r)

    monkeypatch.setattr(runner.Runner, "setup", launch)
