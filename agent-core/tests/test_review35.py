"""Regressions for the 35-finding code review (agent-core findings)."""

import copy
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect
from test_full13_replay import dispatched, script
from test_service import EXAMPLE, Daemon, receive, recording_started, send

from handiwork_core import paths
from handiwork_core.compiler.skill_compiler import bind_parameters, compile_recording
from handiwork_core.contracts import SCHEMA_FILES, SCHEMAS, schema_dir
from handiwork_core.grounding.hybrid_grounder import center, nodes
from handiwork_core.main import benchmark_database, create_app
from handiwork_core.memory.episodic_store import Store
from handiwork_core.runner import COMPILED, dump_name, field_holds

PACKAGE = Path(__file__).resolve().parents[1] / "src" / "handiwork_core"


# Finding 1: a benchmark reset can erase the personal database.


def test_benchmark_database_needs_an_explicit_disposable_path(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HANDIWORK_BENCHMARK_DB", "1")
    monkeypatch.delenv("HANDIWORK_DB_PATH")
    assert benchmark_database() is False  # the flag alone: the store opens data/handiwork.db
    for personal in (
        str(paths.default_db()),
        "data/handiwork.db",
        str(tmp_path / "data/handiwork.db"),
        str(PACKAGE.parents[1] / "data/handiwork.db"),
    ):
        monkeypatch.setenv("HANDIWORK_DB_PATH", personal)
        assert benchmark_database() is False, personal
    monkeypatch.setenv("HANDIWORK_DB_PATH", str(tmp_path / "bench.db"))
    assert benchmark_database() is True
    monkeypatch.delenv("HANDIWORK_BENCHMARK_DB")
    assert benchmark_database() is False


def test_reset_and_deletes_refuse_a_personal_database(client):
    assert client.get("/health").json()["benchmark_database"] is False
    for method, path in (
        ("post", "/api/reset"),
        ("delete", "/api/skills"),

    ):
        assert getattr(client, method)(path).status_code == 409, path


def test_health_reports_a_dedicated_benchmark_database(bench_client):
    assert bench_client.get("/health").json()["benchmark_database"] is True
    assert bench_client.post("/api/reset").status_code == 204


# Findings 2 and 17: any client that can reach the core can read or erase state, or take over.


@pytest.fixture
def token_client(monkeypatch):
    monkeypatch.setenv("HANDIWORK_API_TOKEN", "s3cret-token")
    monkeypatch.setenv("HANDIWORK_BENCHMARK_DB", "1")
    with TestClient(create_app(), headers={"Host": "localhost:18420"}) as client:
        yield client


def test_token_guards_every_route_but_health(token_client):
    good = {"X-Handiwork-Token": "s3cret-token"}
    assert token_client.get("/health").status_code == 200
    for method, path in (
        ("get", "/api/skills"),
        ("get", "/api/memory"),
        ("get", "/api/dashboard"),
        ("post", "/health"),
        ("post", "/dashboard"),
        ("get", "/api/runs/x"),
        ("post", "/api/reset"),
        ("delete", "/api/memory"),
        ("post", "/api/observe"),
    ):
        assert getattr(token_client, method)(path).status_code == 401, path
        bad = getattr(token_client, method)(path, headers={"X-Handiwork-Token": "wrong"})
        assert bad.status_code == 401, path
    assert token_client.post("/api/run", json=EXAMPLE).status_code == 401
    assert token_client.get("/api/skills", headers=good).json() == []
    assert token_client.get("/api/dashboard", headers=good).status_code == 200
    assert token_client.post("/api/reset", headers=good).status_code == 204
    assert token_client.get("/api/memory", params={"token": "s3cret-token"}).status_code == 401
    page = token_client.get("/dashboard")
    assert page.status_code == 200 and "X-Handiwork-Token" in page.text
    assert all(s in page.text for s in ["location.hash", "history.replaceState", "sessionStorage"])
    assert "location.search" not in page.text


def test_websocket_without_token_cannot_replace_the_daemon(token_client):
    good = {"x-handiwork-token": os.environ["HANDIWORK_API_TOKEN"]}
    with token_client.websocket_connect("/ws", headers=good.copy()) as daemon:
        send(
            daemon, "hello", dict(daemon_version="host", ax_trusted=True, screen_capture_ok=True, screens=[])
        )
        for url, headers in (
            ("/ws", {}), ("/ws", {"x-handiwork-token": "wrong"}), ("/ws?token=s3cret-token", {}),
            ("/ws", good | {"Host": "foreign.example:18420"}),
            ("/ws", good | {"Origin": "http://localhost:18420"}),
        ):
            with token_client.websocket_connect(url, headers=headers) as intruder:
                with pytest.raises(WebSocketDisconnect) as closed:
                    intruder.receive_json()
                assert closed.value.code == 1008
        health = token_client.get("/health").json()
        assert health["daemon_connected"] and health["daemon_version"] == "host"
        # The original daemon still owns the session.
        daemon.send_text("{bad")
        assert receive(daemon)["type"] == "error"


def test_http_host_and_origin(token_client):
    for host in ("foreign.example:18420", "localhost", "127.0.0.1:2222"):
        assert token_client.get("/health", headers={"Host": host}).status_code == 403
    for origin in ("null", "https://foreign.example", "http://localhost:80"):
        assert token_client.get("/dashboard", headers={"Origin": origin}).status_code == 403
    for host in ("localhost", "127.0.0.1", "[::1]"):
        headers = {"Host": host + ":18420", "Origin": "http://localhost:18420"}
        assert token_client.get("/health", headers=headers).status_code == 200


# Finding 3: recording a second workflow replaces the first.


def record(ws, observation, prompt, node):
    base = {"prompt": prompt, "cursor": observation["cursor"]}
    send(ws, "user_invoke", base | dict(mode="record_start"))
    recording_started(ws, observation)
    send(
        ws,
        "recorded_action",
        dict(
            seq=1,
            action_type="click",
            bundle_id=observation["bundle_id"],
            ax_node=node,
            window_frame=observation["window_frame"],
            x=center(node["frame"])[0],
            y=center(node["frame"])[1],
        ),
    )
    send(ws, "user_invoke", base | dict(mode="record_stop"))
    assert receive(ws)["payload"] == {"command": "stop"}
    assert receive(ws)["payload"] == {"state": "compiled_ready"}


def test_unnamed_recordings_never_overwrite_each_other(client, observation):
    export, _, save = nodes(observation)[1:4]
    with client.websocket_connect("/ws") as ws:
        record(ws, observation, "", export)
        record(ws, observation, "", save)
        skills = client.get("/api/skills").json()
        assert len(skills) == 2 and {s["version"] for s in skills} == {1}
        names = {s["name"] for s in skills}
        assert len(names) == 2 and all(n.startswith("Recorded task 20") for n in names)
        assert {s["steps"][0]["label"] for s in skills} == {"Export", "Save"}
        # An explicit name the user chose still updates that skill.
        record(ws, observation, "Save it", save)
        record(ws, observation, "Save it", export)
        skills = client.get("/api/skills").json()
        named = [s for s in skills if s["name"] == "Save it"]
        assert len(skills) == 3 and len(named) == 1 and named[0]["version"] == 2


# Finding 5: observation dumps can leave the configured directory.


def test_dump_names_stay_inside_the_folder(tmp_path):
    for run_id in ("../../escape", "/etc/passwd", "a/b", "..", "x\\..\\y"):
        name = dump_name(run_id, 3)
        assert os.sep not in name and "/" not in name and not name.startswith(".")
        assert (tmp_path / name).resolve().parent == tmp_path.resolve()
    assert dump_name("run-20261126-abcdef0123", 1) == "run-20261126-abcdef0123-01.json"
    assert dump_name("a/b", 0) != dump_name("a_b", 0)


def test_dump_with_path_run_id_is_written_inside(client, observation, monkeypatch, tmp_path):
    folder = tmp_path / "dumps" / "inner"
    monkeypatch.setenv("HANDIWORK_OBS_DUMP_DIR", str(folder))
    with client.websocket_connect("/ws") as ws:
        result = Daemon(observation).run(client, ws, arm="arm_b_hybrid_ax_vlm", run_id="../../outside")
    assert result["ok"]
    written = list(folder.iterdir())
    assert written and all(json.loads(p.read_text())["run_id"] == "../../outside" for p in written)
    assert not list(tmp_path.glob("outside*")) and not list((tmp_path / "dumps").glob("outside*"))


# Finding 10 is covered in test_consent_guard.py.


# Finding 11: a saved skill can reverse the requested operation.


def test_opposite_request_does_not_match_a_saved_skill(tmp_path):
    store = Store(str(tmp_path / "s.db"))
    bundle = "com.example.Mail"
    record = dict(
        action_type="click", seq=0, bundle_id=bundle, x=10, y=10, ax_selector={"role": "AXCheckBox"}
    )
    for prompt in ("Turn on email notifications for this account", "Show the sidebar in this window"):
        skill, defaults = compile_recording(
            prompt, [record | {"ax_node": {"role": "AXCheckBox", "title": prompt}}]
        )
        skill["skill_id"] = store.available_skill_id(skill["skill_id"])
        store.save(skill, prompt, {"defaults": defaults})
    assert store.match(bundle, "Turn on email notifications for this account")
    assert store.match(bundle, "turn on the email notifications for this account")
    for request in (
        "Turn off email notifications for this account",
        "Don't turn on email notifications for this account",
        "Hide the sidebar in this window",
    ):
        assert store.match(bundle, request) is None, request


# Finding 12: an already-set checkbox breaks a multi-step replay (core side, rule 4).


class Settings(Daemon):
    """Three controls on one screen. Enforces the agreed daemon rule: a step may be any step
    still remaining in the approved plan; the steps before it are dropped and never run."""

    checked = False

    def snapshot(self):
        obs = copy.deepcopy(self.obs)
        nodes(obs)[2].update(role="AXCheckBox", title="Email notifications", value=str(int(self.checked)))
        nodes(obs)[2].pop("identifier", None)
        return obs

    def respond(self, ws, env):
        p = env["payload"]
        if env["type"] == "flight_path_preview":
            self.remaining = getattr(self, "remaining", {})
            self.remaining[p["plan_id"]] = [s["step_id"] for s in p["steps"]]
        if env["type"] == "execute_step":
            steps = self.remaining.get(p["plan_id"], [])
            if p["step_id"] not in steps:
                self.messages.append(env)
                send(
                    ws,
                    "execution_result",
                    dict(plan_id=p["plan_id"], step_id=p["step_id"], ok=False, error_code="BAD_REQUEST"),
                    env["id"],
                )
                return
            del steps[: steps.index(p["step_id"]) + 1]
        super().respond(ws, env)

    def act(self, p):
        if p["action"] == "click" and (p["x"], p["y"]) == center(nodes(self.obs)[2]["frame"]):
            self.checked = not self.checked
        return True


def test_already_set_checkbox_is_skipped_inside_the_approved_plan(client, observation, monkeypatch, answer):
    actions = [
        {"action": "click", "label": "Export", "ax_id": 1},
        {"action": "click", "label": "Email notifications", "ax_id": 2},
        {"action": "click", "label": "Save", "ax_id": 3},
    ]
    script(monkeypatch, answer, actions, actions[0])
    d = Settings(observation)
    with client.websocket_connect("/ws") as ws:
        assert d.run(client, ws)["compiled"] and d.checked
        d.reset()
        d.checked = True
        result = d.run(client, ws, selector_signals=["ax"])
    assert result["ok"], result
    assert result["telemetry"]["vlm_calls"] == 0
    previews = [m["payload"] for m in d.messages if m["type"] == "flight_path_preview"]
    sent = dispatched(d)
    assert [s["step_id"] for s in previews[0]["steps"]] == ["s1", "s2", "s3"]
    assert [s["step_id"] for s in sent] == ["s1", "s3"]
    assert {s["plan_id"] for s in sent} == {previews[0]["plan_id"]} and len(previews) == 1
    assert d.checked


# Finding 14: case changes and added words in a skill argument are discarded.


def test_binding_keeps_case_and_refuses_words_at_the_value_edge():
    skill = {"intent_triggers": ["Create folder named Reports"]}
    defaults = {"folder": "Reports"}
    assert bind_parameters(skill, defaults, "Create folder named REPORTS") == {"folder": "REPORTS"}
    assert bind_parameters(skill, defaults, "create folder named reports") == {"folder": "reports"}
    assert bind_parameters(skill, defaults, "Create folder named Reports") == {"folder": "Reports"}
    assert bind_parameters(skill, defaults, "Create folder named Reports.") == {"folder": "Reports"}
    assert bind_parameters(skill, defaults, "Please create folder named Reports") == {"folder": "Reports"}
    # The appended word may belong to the name: let the planner resolve it.
    assert bind_parameters(skill, defaults, "Create folder named Reports Archive") is None
    assert bind_parameters(skill, defaults, "Create folder named Q3 Reports") is None
    assert bind_parameters(skill, defaults, "Create folder named Archive") == {"folder": "Archive"}


# Findings 15 and 16: whole-field verification of replayed typing.


class Field(Daemon):
    """The export flow whose typed file name is read back from the field."""

    vanish = hide_value = False
    cap = None

    def snapshot(self):
        snap = super().snapshot()
        tree = snap["ax_tree_json"]["nodes"]
        for n in tree:
            if n.get("identifier") == "input-filename":
                value = self.typed or None
                if value and self.cap:
                    value = value[: self.cap]
                n.update(focused=self.stage in (2, 3), value=None if self.hide_value else value)
        if self.stage == 3 and self.vanish:
            tree[:] = [n for n in tree if n.get("identifier") != "input-filename"]
        return snap


def learn_field(client, ws, d):
    result = d.run(client, ws)
    assert result["compiled"]
    (skill,) = client.get("/api/skills").json()
    assert "{{filename}}" in [s.get("text") for s in skill["steps"]]

    async def context():
        return client.app.state.service.store.lookup(skill["bundle_id"], EXAMPLE["task_id"])[1]

    learned = client.portal.call(context)
    assert "s3" in learned["whole_fields"]  # a learned whole-field edit
    assert "s3" in learned["field_owners"]  # with its owners' names (Codex, round 29)


@pytest.mark.parametrize("how", ["vanish", "hide_value"])
def test_unverifiable_field_write_fails(client, observation, how):
    d = Field(observation)
    with client.websocket_connect("/ws") as ws:
        learn_field(client, ws, d)
        d.reset()
        setattr(d, how, True)
        result = d.run(client, ws, selector_signals=["ax"])
    assert result["error"] == "POSTCONDITION_FAILED"
    assert (
        result["steps"][-1]["action"] == "type"
        and result["steps"][-1]["error_code"] == "POSTCONDITION_FAILED"
    )


def test_long_text_truncated_by_the_daemon_still_verifies(client, observation):
    long = "quarterly-" * 30  # 300 characters
    d = Field(observation)
    with client.websocket_connect("/ws") as ws:
        learn_field(client, ws, d)
        d.reset()
        d.cap = 200
        result = d.run(client, ws, selector_signals=["ax"], parameters={"filename": long})
    assert result["ok"], result
    assert d.typed == long
    assert field_holds(long[:200], long) and field_holds("abc", "abc")
    assert (
        not field_holds(long[:199], long) and not field_holds("x" * 200, long) and not field_holds(None, "a")
    )


# Finding 20: keyboard-only guide steps never advance when followed.


def test_typing_guide_step_advances_on_a_key_press(client, observation, monkeypatch, answer):
    actions = [
        {"action": "type", "text": "report", "label": "File name"},
        {"action": "click", "label": "Save", "ax_id": 3},
    ]
    script(monkeypatch, answer, actions, actions[0])
    with client.websocket_connect("/ws") as ws:
        send(
            ws,
            "user_invoke",
            dict(
                mode="guide", prompt="Save as report", cursor=observation["cursor"], observation=observation
            ),
        )
        assert receive(ws)["payload"]["state"] == "thinking"
        step = receive(ws)["payload"]
        assert step["advance_on_click"] is False and step["instruction"].startswith("Type")
        assert receive(ws)["payload"]["state"] == "idle"
        send(ws, "ghost_guide_advanced", dict(step_id=step["step_id"], clicked_inside=False, x=1, y=2))
        assert receive(ws)["payload"]["state"] == "thinking"
        req = receive(ws)
        send(ws, "observation", observation, req["id"])
        click = receive(ws)["payload"]
        assert receive(ws)["payload"]["state"] == "idle"
        assert click["advance_on_click"] is True and click["instruction"] == "Click Save"
        # A click step still needs a click inside its box.
        send(ws, "ghost_guide_advanced", dict(step_id=click["step_id"], clicked_inside=False, x=1, y=2))
        ws.send_text("{}")
        assert receive(ws)["type"] == "error"
        send(ws, "ghost_guide_advanced", dict(step_id=click["step_id"], clicked_inside=True, x=1, y=2))
        assert receive(ws)["payload"]["state"] == "thinking"
        req = receive(ws)
        send(ws, "observation", observation, req["id"])
        assert receive(ws)["payload"] == {"what": "ghost_guide"}


# Finding 22: a native benchmark can observe and operate the wrong application.


class OtherAppFirst(Daemon):
    wrong_looks = 0

    def snapshot(self):
        snap = super().snapshot()
        if self.wrong_looks:
            self.wrong_looks -= 1
            snap["bundle_id"] = "com.apple.finder"
        return snap


def test_run_fails_before_any_model_call_in_the_wrong_app(client, observation, monkeypatch):
    monkeypatch.setattr("handiwork_core.runner.APP_WAIT_S", 0.3)
    d = OtherAppFirst(observation)
    d.wrong_looks = 100
    with client.websocket_connect("/ws") as ws:
        for arm in ("arm_a_pure_vlm", "arm_b_hybrid_ax_vlm", COMPILED):
            d.reset()
            result = d.run(client, ws, arm=arm, bundle_id=observation["bundle_id"])
            assert result["error"] == "WRONG_APP" and result["telemetry"]["vlm_calls"] == 0
            assert not result["steps"]
            kinds = {m["type"] for m in d.messages}
            assert "flight_path_preview" not in kinds and "execute_step" not in kinds


def test_run_waits_briefly_for_the_declared_app(client, observation):
    d = OtherAppFirst(observation)
    d.wrong_looks = 2
    with client.websocket_connect("/ws") as ws:
        result = d.run(client, ws, bundle_id=observation["bundle_id"])
    assert result["ok"] and result["compiled"]


# Finding 33: the installed wheel cannot load its schemas outside the checkout.


def test_schema_dir_prefers_bundled_copy(tmp_path):
    package = tmp_path / "lib" / "site" / "handiwork_core"
    assert schema_dir(package) == package.parents[2] / "shared" / "schemas"
    (package / "schemas").mkdir(parents=True)
    for name in SCHEMA_FILES:
        (package / "schemas" / name).write_text("{}")
    assert schema_dir(package) == package / "schemas"
    assert schema_dir(PACKAGE) == SCHEMAS == PACKAGE.parents[2] / "shared" / "schemas"


def test_standalone_package_layout_imports_outside_checkout(tmp_path):
    """Stage the package as the wheel lays it out (hatch_build.py adds handiwork_core/schemas)."""
    site = tmp_path / "site"
    shutil.copytree(PACKAGE, site / "handiwork_core", ignore=shutil.ignore_patterns("__pycache__"))
    (site / "handiwork_core" / "schemas").mkdir()
    for name in SCHEMA_FILES:
        shutil.copy(SCHEMAS / name, site / "handiwork_core" / "schemas" / name)
    code = (
        "import sys; sys.path.insert(0, sys.argv[1]);"
        "from handiwork_core.contracts import RunRequest, SCHEMAS;"
        "assert str(SCHEMAS).startswith(sys.argv[1]), SCHEMAS;"
        "print(RunRequest.model_validate({'arm': 'arm_b_hybrid_ax_vlm', 'task_id': 't', 'prompt': 'p'})"
        ".options()['max_steps'])"
    )
    out = subprocess.run(
        [sys.executable, "-I", "-c", code, str(site)],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == "12"


def test_wheel_build_bundles_the_schemas():
    hook = (PACKAGE.parents[1] / "hatch_build.py").read_text()
    pyproject = (PACKAGE.parents[1] / "pyproject.toml").read_text()
    assert '"handiwork_core/schemas/' in hook or "handiwork_core/schemas/{name}" in hook
    assert 'path = "hatch_build.py"' in pyproject
    for name in SCHEMA_FILES:
        assert f'"../shared/schemas/{name}" = "shared/schemas/{name}"' in pyproject


# Finding 34: each new run scans the full run history.


def test_run_id_lookup_uses_an_index(tmp_path):
    store = Store(str(tmp_path / "s.db"))
    plan = store.db.execute(
        "EXPLAIN QUERY PLAN SELECT document FROM runs WHERE json_extract(document,'$.run_id')=? "
        "ORDER BY id DESC LIMIT 1",
        ("x",),
    ).fetchall()
    detail = " ".join(row[3] for row in plan)
    assert "USING INDEX run_ids" in detail and "SCAN runs" not in detail


def test_uvicorn_logs_never_show_the_api_token():
    """The access log and the WebSocket "[accepted]" line print the request path with its query,
    and the daemon connects with /ws?token=<token>."""
    import logging

    from uvicorn.logging import AccessFormatter, DefaultFormatter

    from handiwork_core.__main__ import RedactTokens, log_config

    secret = "s3cr3t-token-value"
    access = logging.LogRecord(
        "uvicorn.access", logging.INFO, __file__, 1, '%s - "%s %s HTTP/%s" %d',
        ("192.168.64.54:61396", "GET", f"/dashboard?token={secret}&x=1", "1.1", 200), None,
    )  # fmt: skip
    socket = logging.LogRecord(
        "uvicorn.error", logging.INFO, __file__, 1, '%s - "WebSocket %s" [accepted]',
        ("192.168.64.54:61396", f"/ws?token={secret}"), None,
    )  # fmt: skip
    for record, formatter in (
        (access, AccessFormatter('%(client_addr)s - "%(request_line)s" %(status_code)s', use_colors=False)),
        (socket, DefaultFormatter("%(levelprefix)s %(message)s", use_colors=False)),
    ):
        assert RedactTokens().filter(record)
        line = formatter.format(record)
        assert secret not in line
        assert "token=[redacted]" in line

    config = log_config()
    assert all("redact_tokens" in handler["filters"] for handler in config["handlers"].values())
    assert config["filters"]["redact_tokens"]["()"] is RedactTokens
