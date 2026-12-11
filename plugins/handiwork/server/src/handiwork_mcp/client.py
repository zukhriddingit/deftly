"""Where the Handiwork core is, how to authenticate, and a small async client for its REST API.

The API token never enters a tool's arguments or results: it comes from the environment, a token
file, or the core's own .env file, and travels only in the x-handiwork-token header.
"""

import contextlib
import os
import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote, urlsplit

import httpx

DEFAULT_PORT = "18420"
ENV_FILE_KEYS = {"HANDIWORK_API_TOKEN", "HANDIWORK_PORT"}
# Harnesses that pass no environment to MCP servers (a Codex plugin cannot ask the user for
# settings) can use this file instead; the process environment wins over it.
CONFIG_FILE = "~/.config/handiwork/mcp.env"
CONFIG_KEYS = {
    "HANDIWORK_HOME",
    "HANDIWORK_URL",
    "HANDIWORK_PORT",
    "HANDIWORK_API_TOKEN",
    "HANDIWORK_TOKEN_FILE",
    "HANDIWORK_ENV_FILE",
}
LOOPBACK = {"127.0.0.1", "localhost", "::1"}


def _given(value):
    """A setting's value, or None when unset, blank, or an unfilled ${...} placeholder.

    Plugin hosts substitute values such as ${user_config.api_token}; an option the user left
    empty can arrive as the literal placeholder or an empty string.
    """
    if value is None:
        return None
    value = value.strip()
    return None if not value or value.startswith("${") else value


def read_env_file(path, keys=ENV_FILE_KEYS):
    """Only the given keys from a dotenv file (by default HANDIWORK_API_TOKEN and HANDIWORK_PORT);
    every other line, such as a model API key, is ignored."""
    values = {}
    try:
        text = Path(path).expanduser().read_text()
    except OSError:
        return values
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.removeprefix("export ").partition("=")
        key, value = key.strip(), value.strip()
        if key in keys:
            if value[:1] in ("'", '"') and (end := value.find(value[0], 1)) > 0:
                value = value[1:end]
            else:
                value = re.split(r"\s+#", value, maxsplit=1)[0].strip()  # an inline comment, as in dotenv
            values[key] = value
    return values


@dataclass(frozen=True)
class Settings:
    url: str
    token: str | None
    token_source: str

    @property
    def local(self):
        return urlsplit(self.url).hostname in LOOPBACK


def settings(env=None):
    """Each setting comes whole from the first layer that has it: the process environment, then the
    config file (~/.config/handiwork/mcp.env), then the core's own .env (port and token only). So a
    token file given in the environment beats a token saved in the config file."""
    env = os.environ if env is None else env
    config_path = _given(env.get("HANDIWORK_CONFIG")) or CONFIG_FILE
    layers = [({k: _given(v) for k, v in env.items() if k in CONFIG_KEYS}, "")]
    layers.append(({k: _given(v) for k, v in read_env_file(config_path, CONFIG_KEYS).items()}, " in mcp.env"))

    env_file = None
    for layer, _ in layers:
        if layer.get("HANDIWORK_ENV_FILE") or layer.get("HANDIWORK_HOME"):
            home = layer.get("HANDIWORK_HOME")
            env_file = layer.get("HANDIWORK_ENV_FILE") or str(Path(home).expanduser() / "agent-core" / ".env")
            break
    from_file = {k: _given(v) for k, v in (read_env_file(env_file) if env_file else {}).items()}

    url = None
    for layer, _ in [*layers, (from_file, "")]:
        if layer.get("HANDIWORK_URL"):
            url = layer["HANDIWORK_URL"]
            break
        if layer.get("HANDIWORK_PORT"):
            url = f"http://127.0.0.1:{layer['HANDIWORK_PORT']}"
            break
    url = (url or f"http://127.0.0.1:{DEFAULT_PORT}").rstrip("/")

    token, source = None, "none"
    for layer, where in layers:
        if token := layer.get("HANDIWORK_API_TOKEN"):
            source = "HANDIWORK_API_TOKEN" + where
            break
        if token_file := layer.get("HANDIWORK_TOKEN_FILE"):
            with contextlib.suppress(OSError):
                token = _given(Path(token_file).expanduser().read_text())
            if token:
                source = "HANDIWORK_TOKEN_FILE" + where
                break
    if not token and (token := from_file.get("HANDIWORK_API_TOKEN")):
        source = "HANDIWORK_ENV_FILE"
    if not token and urlsplit(url).hostname in LOOPBACK:
        folder = Path(_given(env.get("HANDIWORK_CONFIG_DIR")) or "~/.config/handiwork").expanduser()
        with contextlib.suppress(OSError):
            token = _given((folder / "token").read_text())
        if token:
            source = "config directory token file"
    return Settings(url=url, token=token or None, token_source=source if token else "none")


class CoreUnavailable(Exception):
    """The core did not answer: not running, wrong port, or a network error."""


class CoreTimedOut(CoreUnavailable):
    """The core is there but did not answer in time; it may still be working."""


class CoreRejected(Exception):
    """The core answered with an error status. body is the JSON error body (FastAPI's
    {"detail": {...}} wrapping is undone), so a 409 keeps its active_run_id."""

    def __init__(self, status, body):
        if isinstance(body, dict) and isinstance(body.get("detail"), dict):
            body = body["detail"]
        if not isinstance(body, dict):
            body = {"detail": body}
        super().__init__(f"{status}: {body.get('detail')}")
        self.status = status
        self.body = body

    @property
    def code(self):
        detail = self.body.get("detail")
        return detail if isinstance(detail, str) else None


class HandiworkClient:
    def __init__(self, config=None, transport=None, timeout=15.0):
        self.config = config or settings()
        headers = {"x-handiwork-token": self.config.token} if self.config.token else {}
        self.http = httpx.AsyncClient(
            base_url=self.config.url, headers=headers, timeout=timeout, transport=transport
        )

    async def aclose(self):
        await self.http.aclose()

    async def request(self, method, path, *, json=None, accept=(200,), timeout=None):
        try:
            response = await self.http.request(
                method, path, json=json, timeout=timeout if timeout is not None else httpx.USE_CLIENT_DEFAULT
            )
        except httpx.TimeoutException as exc:
            raise CoreTimedOut(f"{type(exc).__name__} talking to {self.config.url}") from exc
        except httpx.HTTPError as exc:
            raise CoreUnavailable(f"{type(exc).__name__} talking to {self.config.url}") from exc
        if response.status_code not in accept:
            try:
                body = response.json()
            except ValueError:
                body = {"detail": response.text[:200]}
            raise CoreRejected(response.status_code, body)
        if response.status_code == 204 or not response.content:
            return response.status_code, None
        return response.status_code, response.json()

    async def health(self):
        return (await self.request("GET", "/health"))[1]

    async def skills(self, timeout=None):
        return (await self.request("GET", "/api/skills", timeout=timeout))[1]

    async def observe(self, timeout=20.0):
        # The Accessibility tree only: the summary never carries images, so none are captured.
        return (await self.request("POST", "/api/observe", json={"include": ["ax_tree"]}, timeout=timeout))[1]

    async def start_run(self, body, timeout=None):
        return (await self.request("POST", "/api/runs", json=body, accept=(202,), timeout=timeout))[1]

    async def get_run(self, run_id, timeout=None):
        # Quote the id whole: a "/" or ".." in it must not reach another route.
        return await self.request(
            "GET", f"/api/runs/{quote(run_id, safe='')}", accept=(200, 202), timeout=timeout
        )

    async def abort_run(self, run_id):
        return (await self.request("POST", f"/api/runs/{quote(run_id, safe='')}/abort", accept=(202,)))[1]

    async def record_start(self, name):
        return (await self.request("POST", "/api/record/start", json={"name": name}, timeout=75.0))[1]

    async def record_stop(self, name):
        body = {"name": name} if name else {}
        # The core waits at most 2 s for actions in transit; stay well inside a 60 s tool timeout.
        return (await self.request("POST", "/api/record/stop", json=body, timeout=20.0))[1]
