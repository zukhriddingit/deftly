"""A fake Handiwork core behind httpx.MockTransport. Every JSON body it sends is checked against
shared/schemas/run.schema.json, so the fake cannot drift from the real core's contract."""

import copy
import json
from pathlib import Path

import httpx
import pytest
from jsonschema import Draft202012Validator
from referencing import Registry, Resource

from handiwork_mcp.client import HandiworkClient, Settings
from handiwork_mcp.server import build_server

SCHEMAS = Path(__file__).resolve().parents[4] / "shared" / "schemas"
RUN_SCHEMA = json.loads((SCHEMAS / "run.schema.json").read_text())
SKILL_SCHEMA = json.loads((SCHEMAS / "skill.schema.json").read_text())
EXAMPLES = json.loads((SCHEMAS / "fixtures" / "run_examples.json").read_text())
SKILL_EXAMPLE = json.loads((SCHEMAS / "fixtures" / "skill_example.json").read_text())
REGISTRY = Registry().with_resources(
    [
        (s["$id"], Resource.from_contents(s))
        for s in (json.loads(p.read_text()) for p in SCHEMAS.glob("*.schema.json"))
    ]
)
TOKEN = "test-token-not-a-secret-7c1d"


def check(definition, body):
    ref = f"https://handiwork.local/schemas/run.schema.json#/$defs/{definition}"
    Draft202012Validator({"$ref": ref}, registry=REGISTRY).validate(body)
    return body


def check_skill(body):
    Draft202012Validator({"$ref": SKILL_SCHEMA["$id"]}, registry=REGISTRY).validate(body)
    return body


class FakeCore:
    """Just enough of agent-core's REST API, driven by the test."""

    def __init__(self):
        self.requests = []
        self.health = check(
            "health", EXAMPLES["health"] | {"busy": False, "active_run_id": None, "recording": False}
        )
        self.skills = [check_skill(copy.deepcopy(SKILL_EXAMPLE))]
        self.observation = {
            "bundle_id": "com.apple.systempreferences",
            "app_name": "System Settings",
            "window_title": "Appearance",
            "node_count": 3,
            "interactive_count": 1,
            "deepest_depth": 2,
            "role_histogram": {"AXButton": 1, "AXHeading": 1, "AXStaticText": 1},
            "interactive_sample": [
                {"role": "AXButton", "title": "Dark", "identifier": None, "description": None}
            ],
            "text_sample": ["Appearance", "Dark mode is on"],
        }
        self.progress = []  # run_progress bodies GET returns, in order, before the result
        self.result = None
        self.start_error = None
        self.recording = None

    def handler(self, request):
        self.requests.append(request)
        if request.headers.get("x-handiwork-token") != TOKEN and request.url.path != "/health":
            return httpx.Response(401, json={"detail": "Missing or invalid API token"})
        path, method = request.url.path, request.method
        body = json.loads(request.content) if request.content else None
        if path == "/health":
            return httpx.Response(200, json=check("health", self.health))
        if path == "/api/skills":
            return httpx.Response(200, json=[check_skill(s) for s in self.skills])
        if path == "/api/observe":
            return httpx.Response(200, json=check("observe_summary", self.observation))
        if path == "/api/runs" and method == "POST":
            check("run_request", body)
            if self.start_error:
                status, error = self.start_error
                return httpx.Response(status, json=check("conflict", error) if status == 409 else error)
            run_id = "run-test-1"
            self.result = check("run_result", copy.deepcopy(self.result) | {"run_id": run_id})
            first = {
                "run_id": run_id,
                "status": "running",
                "task_id": body["task_id"],
                "phase": "starting",
                "steps_done": 0,
                "plan": [],
                "needs_space": False,
                "abort_requested": False,
                "elapsed_ms": 0,
            }
            return httpx.Response(202, json=check("run_progress", first))
        if path.startswith("/api/runs/") and path.endswith("/abort"):
            run_id = path.split("/")[3]
            return httpx.Response(
                202, json=check("abort_response", {"run_id": run_id, "abort_requested": True})
            )
        if path.startswith("/api/runs/") and method == "GET":
            if self.progress:
                return httpx.Response(202, json=check("run_progress", self.progress.pop(0)))
            return httpx.Response(200, json=check("run_result", self.result))
        if path == "/api/record/start":
            check("record_request", body)
            self.recording = body.get("name")
            return httpx.Response(
                200, json=check("record_started", {"recording": True, "name": self.recording})
            )
        if path == "/api/record/stop":
            check("record_request", body)
            if self.recording is None:
                return httpx.Response(409, json=check("conflict", {"detail": "NOT_RECORDING"}))
            name = body.get("name") or self.recording
            self.recording = None
            skill = {
                "skill_id": "export_pdf",
                "name": name,
                "bundle_id": "com.apple.iWork.Keynote",
                "version": 1,
                "step_count": 4,
                "parameters": ["file_name"],
                "replaced": False,
            }
            return httpx.Response(200, json=check("recorded_skill", skill))
        return httpx.Response(404, json={"detail": "Not Found"})


@pytest.fixture
def core():
    fake = FakeCore()
    fake.result = copy.deepcopy(EXAMPLES["run_result"])
    return fake


@pytest.fixture
def server(core):
    client = HandiworkClient(
        Settings("http://127.0.0.1:18420", TOKEN, "HANDIWORK_API_TOKEN"),
        transport=httpx.MockTransport(core.handler),
    )
    return build_server(client, poll_interval=0)
