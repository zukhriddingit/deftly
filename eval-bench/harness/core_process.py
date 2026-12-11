"""Start, health-check and stop an agent-core process.

Default command (from eval-bench/): `uv run --project ../agent-core python -m handiwork_core`, with
HANDIWORK_PORT, HANDIWORK_DB_PATH and, in sim mode, HANDIWORK_VLM=mock and HANDIWORK_MOCK_SCRIPT. The
command is replaceable (`--core-cmd`) so the harness can be exercised against a fake core.
"""

from __future__ import annotations

import asyncio
import os
import shlex
import signal
import socket
import subprocess
import time
from pathlib import Path

import httpx

from harness.paths import AGENT_CORE_DIR, EVAL_ROOT

# The core's API token (agent-core reads the same variable). Sent only to the core, never printed.
TOKEN_ENV = "HANDIWORK_API_TOKEN"
TOKEN_HEADER = "X-Handiwork-Token"


class CoreToken(httpx.Auth):
    """Add X-Handiwork-Token to requests for the core's base URL, read when each request is sent
    (the managed core's URL is known only after it starts). The sandbox server never sees it."""

    def __init__(self, runner, token: str):
        self.runner = runner
        self.token = token

    def auth_flow(self, request):
        base = (self.runner.core_url or "").rstrip("/")
        url = str(request.url)
        if base and (url == base or url.startswith(base + "/")):
            request.headers[TOKEN_HEADER] = self.token
        yield request


DEFAULT_CORE_CMD = ["uv", "run", "--project", str(AGENT_CORE_DIR), "python", "-m", "handiwork_core"]


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def parse_cmd(cmd: str | None) -> list[str]:
    return shlex.split(cmd) if cmd else list(DEFAULT_CORE_CMD)


class CoreProcess:
    def __init__(self, cmd: list[str], port: int, env: dict[str, str], log_path: Path, cwd: Path = EVAL_ROOT):
        self.cmd = cmd
        self.port = port
        self.env = env
        self.log_path = log_path
        self.cwd = cwd
        self.proc: subprocess.Popen | None = None
        self._log = None

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    @property
    def ws_url(self) -> str:
        return f"ws://127.0.0.1:{self.port}/ws"

    def start(self) -> None:
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        self._log = open(self.log_path, "ab")  # noqa: SIM115 - closed in stop()
        self._log.write(
            f"\n=== start {time.strftime('%H:%M:%S')}: {shlex.join(self.cmd)} port={self.port}\n".encode()
        )
        self._log.flush()
        env = {**os.environ, **self.env, "HANDIWORK_PORT": str(self.port)}
        self.proc = subprocess.Popen(
            self.cmd,
            cwd=self.cwd,
            env=env,
            stdout=self._log,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )

    def log_tail(self, n: int = 30) -> str:
        try:
            return "\n".join(self.log_path.read_text(errors="replace").splitlines()[-n:])
        except OSError:
            return ""

    async def wait_healthy(self, timeout_s: float = 90.0) -> dict:
        deadline = time.monotonic() + timeout_s
        async with httpx.AsyncClient(timeout=2.0, headers={TOKEN_HEADER: self.env[TOKEN_ENV]}) as client:
            while True:
                if self.proc is not None and self.proc.poll() is not None:
                    raise RuntimeError(
                        f"core exited with code {self.proc.returncode} before /health answered:\n"
                        f"{self.log_tail()}"
                    )
                try:
                    r = await client.get(f"{self.base_url}/health")
                    if r.status_code == 200:
                        try:
                            return r.json()
                        except ValueError:
                            return {}
                except httpx.HTTPError:
                    pass
                if time.monotonic() > deadline:
                    raise TimeoutError(
                        f"core did not answer GET /health within {timeout_s}s:\n{self.log_tail()}"
                    )
                await asyncio.sleep(0.15)

    def stop(self, timeout_s: float = 8.0) -> None:
        if self.proc is not None and self.proc.poll() is None:
            try:
                os.killpg(self.proc.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            try:
                self.proc.wait(timeout=timeout_s)
            except subprocess.TimeoutExpired:
                os.killpg(self.proc.pid, signal.SIGKILL)
                self.proc.wait(timeout=5)
        self.proc = None
        if self._log:
            self._log.close()
            self._log = None
