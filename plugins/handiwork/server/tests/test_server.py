import copy
import json
import subprocess
import time
from types import SimpleNamespace

import httpx
import pytest
from conftest import EXAMPLES, TOKEN, FakeCore
from mcp import Client

from handiwork_mcp import server as server_module
from handiwork_mcp.client import HandiworkClient, Settings, read_env_file, settings
from handiwork_mcp.server import build_server


async def call(server, name, args=None, progress=None):
    async with Client(server) as client:
        return await client.call_tool(name, args or {}, progress_callback=progress)


def text(result):
    return " ".join(getattr(c, "text", "") for c in result.content)


# --- annotations ----------------------------------------------------------------------------------


async def test_only_the_tools_that_can_change_the_users_things_are_destructive(server):
    """Codex asks the user before each destructive tool call and refuses it in `codex exec`; MCP takes a
    tool that is not read-only as destructive unless it says otherwise. So an abort must say it is not."""
    async with Client(server) as client:
        tools = {t.name: t.annotations for t in (await client.list_tools()).tools}
    reads = {"status", "list_skills", "get_skill", "observe", "wait_run"}
    assert {name for name, a in tools.items() if a.read_only_hint} == reads
    destructive = {n for n, a in tools.items() if not a.read_only_hint and a.destructive_hint is not False}
    # A recording watches the user's input, and a stop may replace a learned skill: both ask, like a run.
    assert destructive == {"run_task", "start_recording", "stop_recording"}
    assert all(tools[name].destructive_hint is False for name in ("abort_run", "open_app"))
    assert all(a.open_world_hint is False for a in tools.values())


# --- settings -----------------------------------------------------------------------------------


@pytest.fixture
def no_config(tmp_path):
    return {"HANDIWORK_CONFIG": str(tmp_path / "missing.env"), "HANDIWORK_CONFIG_DIR": str(tmp_path)}


def test_settings_defaults(no_config):
    config = settings(no_config)
    assert config.url == "http://127.0.0.1:18420"
    assert config.token is None and config.token_source == "none"
    assert config.local


def test_env_file_gives_token_and_port_only(tmp_path):
    env = tmp_path / "settings-fixture"
    env.write_text(
        "ANTHROPIC_API_KEY=sk-should-never-be-read\n"
        "# comment\n"
        "export HANDIWORK_API_TOKEN='abc 123'\n"
        "HANDIWORK_PORT=18440\n"
    )
    assert read_env_file(env) == {"HANDIWORK_API_TOKEN": "abc 123", "HANDIWORK_PORT": "18440"}
    config = settings({"HANDIWORK_ENV_FILE": str(env), "HANDIWORK_CONFIG": str(tmp_path / "missing.env")})
    assert config.url == "http://127.0.0.1:18440"
    assert config.token == "abc 123" and config.token_source == "HANDIWORK_ENV_FILE"


def test_handiwork_home_finds_the_core_env_file(tmp_path, monkeypatch):
    def read(path, *_):
        return {"HANDIWORK_API_TOKEN": "from-home"} if path == str(tmp_path / "agent-core/.env") else {}

    monkeypatch.setattr("handiwork_mcp.client.read_env_file", read)
    env = {"HANDIWORK_HOME": str(tmp_path), "HANDIWORK_CONFIG": str(tmp_path / "x")}
    assert settings(env).token == "from-home"


def test_config_file_fills_what_the_environment_leaves_out(tmp_path):
    core_settings = tmp_path / "settings-fixture"
    core_settings.write_text("HANDIWORK_API_TOKEN=core-token\nHANDIWORK_PORT=18440\n")
    config_file = tmp_path / "mcp.env"
    config_file.write_text(f"HANDIWORK_ENV_FILE={core_settings}\nOPENAI_API_KEY=ignored\n")
    config = settings({"HANDIWORK_CONFIG": str(config_file)})
    assert config.token == "core-token" and config.url == "http://127.0.0.1:18440"
    config = settings({"HANDIWORK_CONFIG": str(config_file), "HANDIWORK_URL": "http://127.0.0.1:9"})
    assert config.url == "http://127.0.0.1:9"


def test_precedence_and_placeholders(tmp_path):
    token_file = tmp_path / "token"
    token_file.write_text("from-file\n")
    env = {
        "HANDIWORK_API_TOKEN": "${user_config.api_token}",  # an unfilled plugin option
        "HANDIWORK_TOKEN_FILE": str(token_file),
        "HANDIWORK_URL": "http://192.168.64.1:18440/",
        "HANDIWORK_PORT": "",
        "HANDIWORK_CONFIG": str(tmp_path / "missing.env"),
    }
    config = settings(env)
    assert config.token == "from-file" and config.token_source == "HANDIWORK_TOKEN_FILE"
    assert config.url == "http://192.168.64.1:18440" and not config.local
    assert settings(env | {"HANDIWORK_API_TOKEN": "direct"}).token == "direct"


# --- status ---------------------------------------------------------------------------------------


async def test_status_ready_and_token_never_shown(server, core):
    result = await call(server, "status")
    data = result.structured_content
    assert not result.is_error
    assert data["ready"] is True and data["problems"] == []
    assert data["api_token"] == "set (HANDIWORK_API_TOKEN)"
    assert TOKEN not in json.dumps(data) and TOKEN not in text(result)


async def test_status_lists_problems(server, core):
    core.health |= {"daemon_connected": False, "ax_trusted": False, "screen_capture_ok": False}
    data = (await call(server, "status")).structured_content
    assert data["ready"] is False
    assert len(data["problems"]) == 3


async def test_status_when_core_is_down():
    def refuse(request):
        raise httpx.ConnectError("refused", request=request)

    client = HandiworkClient(
        Settings("http://127.0.0.1:18420", None, "none"), transport=httpx.MockTransport(refuse)
    )
    result = await call(build_server(client), "status")
    assert not result.is_error
    assert result.structured_content["core"] == "not reachable"
    result = await call(build_server(client), "list_skills")
    assert result.is_error and "not reachable" in text(result)


async def test_wrong_token_is_explained_without_echoing_it(core):
    client = HandiworkClient(
        Settings("http://127.0.0.1:18420", "wrong", "HANDIWORK_API_TOKEN"),
        transport=httpx.MockTransport(core.handler),
    )
    result = await call(build_server(client), "list_skills")
    assert result.is_error and "rejected the API token" in text(result) and "wrong" not in text(result)


# --- skills ---------------------------------------------------------------------------------------


async def test_list_skills_and_filters(server, core):
    data = (await call(server, "list_skills")).structured_content
    assert data["count"] == 1
    skill = data["skills"][0]
    assert skill == {
        "skill_id": "sandbox_exporter_export_csv",
        "name": "Export table as CSV",
        "app": "com.google.Chrome",
        "steps": 4,
        "parameters": ["filename"],
        "learned_by": "model run",
        "version": skill["version"],
        "runs": skill["runs"],
        "repairs": skill["repairs"],
        "triggers": ["export the table as csv", "export csv"],
        "outline": "Export -> File name -> Type {{filename}} -> Save",
    }
    assert (await call(server, "list_skills", {"query": "CSV"})).structured_content["count"] == 1
    none = (await call(server, "list_skills", {"app": "com.apple.finder", "query": "x"})).structured_content
    assert (
        none["count"] == 0
        and none["note"] == "Handiwork has no skills yet for com.apple.finder. run_task learns one."
    )


async def test_a_query_matches_words_in_names_and_steps_and_never_hides_every_skill(server, core):
    """A model run names a skill after the task id it was learned under; the agent asks in its own words."""
    other = copy.deepcopy(core.skills[0]) | {
        "skill_id": "dark_mode",
        "name": "Turn on dark mode",
        "intent_triggers": ["turn on dark mode"],
        "bundle_id": "com.apple.systempreferences",
    }
    other["steps"] = [s | {"label": "Appearance"} for s in other["steps"][:1]]
    core.skills.append(other)
    found = (
        await call(server, "list_skills", {"query": "export the sales table to a file"})
    ).structured_content
    assert [s["skill_id"] for s in found["skills"]] == ["sandbox_exporter_export_csv"]
    assert "note" not in found
    by_step = (await call(server, "list_skills", {"query": "appearance"})).structured_content
    assert [s["skill_id"] for s in by_step["skills"]] == ["dark_mode"]
    unmatched = (await call(server, "list_skills", {"query": "sales"})).structured_content
    assert unmatched["count"] == 2 and "every skill is listed" in unmatched["note"]


async def test_typing_steps_never_show_their_label(server, core):
    """A model-written label can quote what it typed."""
    secret = copy.deepcopy(core.skills[0])
    secret["skill_id"] = "login"
    secret["steps"][2] |= {"text": "hunter2-password", "label": "Type 'hunter2-password'"}
    core.skills.append(secret)
    listed = (await call(server, "list_skills", {"query": "login"})).structured_content
    detail = (await call(server, "get_skill", {"skill_id": "login"})).structured_content
    for data in (listed, detail):
        assert "hunter2" not in json.dumps(data)
    assert detail["step_list"][2]["label"] == "Type fixed text"


async def test_get_skill_hides_fixed_text(server, core):
    secret = copy.deepcopy(core.skills[0])
    secret["skill_id"] = "login"
    secret["steps"][2]["text"] = "hunter2-password"
    core.skills.append(secret)
    data = (await call(server, "get_skill", {"skill_id": "login"})).structured_content
    typed = data["step_list"][2]
    assert typed["text"] == "(fixed text, 16 chars)"
    assert "hunter2" not in json.dumps(data)
    shown = (await call(server, "get_skill", {"skill_id": "sandbox_exporter_export_csv"})).structured_content
    assert shown["step_list"][2]["text"] == "{{filename}}"
    assert [s["risk"] for s in shown["step_list"]] == ["safe", "safe", "safe", "caution"]


async def test_get_skill_unknown_and_ambiguous(server, core):
    assert (await call(server, "get_skill", {"skill_id": "nope"})).is_error
    twin = copy.deepcopy(core.skills[0]) | {"bundle_id": "com.apple.Safari"}
    core.skills.append(twin)
    result = await call(server, "get_skill", {"skill_id": "sandbox_exporter_export_csv"})
    assert result.is_error and "com.apple.Safari" in text(result)
    ok = await call(
        server, "get_skill", {"skill_id": "sandbox_exporter_export_csv", "app": "com.apple.Safari"}
    )
    assert not ok.is_error


async def test_observe(server, core):
    data = (await call(server, "observe")).structured_content
    assert data["bundle_id"] == "com.apple.systempreferences"
    assert data["interactive_sample"][0]["title"] == "Dark"
    assert "text_sample" not in data and "matches_app" not in data
    # Only the Accessibility tree: the summary carries no images, so none are captured.
    assert json.loads(core.requests[-1].content) == {"include": ["ax_tree"]}


async def test_observe_gives_the_visible_text_only_for_the_app_named(server):
    data = (
        await call(server, "observe", {"app": " com.apple.systempreferences ", "include_text": True})
    ).structured_content
    assert data["matches_app"] is True and data["text_sample"] == ["Appearance", "Dark mode is on"]
    # Without app, another app that came to the front would be read: refused.
    result = await call(server, "observe", {"include_text": True})
    assert result.is_error and "needs app" in text(result)
    result = await call(server, "observe", {"app": "System Settings"})
    assert result.is_error and "bundle id" in text(result)


async def test_observe_shows_nothing_of_an_app_that_was_not_expected(server):
    """Another app came to the front (Mail, say): only which app it is reaches the agent."""
    data = (
        await call(server, "observe", {"app": "com.google.Chrome", "include_text": True})
    ).structured_content
    assert data == {
        "bundle_id": "com.apple.systempreferences",
        "app_name": "System Settings",
        "matches_app": False,
    }


# --- runs -----------------------------------------------------------------------------------------


async def test_run_task_request_and_result(server, core):
    data = (
        await call(
            server,
            "run_task",
            {"task": "Export the table as CSV", "app": "com.google.Chrome", "parameters": {"filename": "q4"}},
        )
    ).structured_content
    sent = json.loads(next(r for r in core.requests if r.url.path == "/api/runs").content)
    assert sent == {
        "arm": "arm_c_compiled_self_heal",
        "task_id": "Export the table as CSV",
        "prompt": "Export the table as CSV",
        "autopilot": True,
        "allow_heal": True,
        "max_steps": 12,
        "match_skill": True,
        "bundle_id": "com.google.Chrome",
        "parameters": {"filename": "q4"},
    }
    assert data["status"] == "succeeded"
    assert data["steps_repaired"] == 1 and data["steps_replayed"] == 3
    assert "repaired 1 step" in data["summary"]


async def test_a_skill_id_alone_runs_under_the_skills_name(server, core):
    skill = core.skills[0]
    await call(server, "run_task", {"skill_id": skill["skill_id"]})
    sent = json.loads(next(r for r in core.requests if r.url.path == "/api/runs").content)
    assert sent["skill_id"] == skill["skill_id"] and sent["prompt"] == sent["task_id"] == skill["name"]
    refused = await call(server, "run_task", {"task": "  "})
    assert refused.is_error and "skill_id from list_skills" in text(refused)


async def test_replay_with_zero_calls_is_called_out(server, core):
    core.result["telemetry"]["vlm_calls"] = 0
    for step in core.result["steps"]:
        step["source"] = "compiled"
    data = (await call(server, "run_task", {"task": "export csv"})).structured_content
    assert data["summary"].startswith("Replayed a stored skill") and data["model_calls"] == 0


async def test_step_counts_leave_out_steps_that_did_not_go_through(server, core):
    core.result |= {"ok": False, "error": "USER_ABORT"}
    for step in core.result["steps"]:
        step["source"] = "compiled"
    core.result["steps"][-1]["ok"] = False
    data = (await call(server, "run_task", {"task": "export csv"})).structured_content
    assert data["steps_replayed"] == len(core.result["steps"]) - 1
    assert data["steps"][-1]["ok"] is False and "Esc" in data["hint"]


async def test_failed_run_carries_a_hint(server, core):
    core.result |= {"ok": False, "error": "WRONG_APP"}
    data = (await call(server, "run_task", {"task": "export csv"})).structured_content
    assert data["status"] == "failed" and data["error"] == "WRONG_APP" and "open_app" in data["hint"]


async def test_a_timed_out_space_prompt_is_not_reopened_without_the_user(server, core):
    """Codex's fourth pass opened the same delete prompt again at once while nobody was at the Mac."""
    core.result |= {"ok": False, "error": "TIMEOUT_WAITING_FOR_USER_CONFIRM_PLAN", "steps": []}
    data = (await call(server, "run_task", {"task": "delete the drafts"})).structured_content
    assert data["error"] == "TIMEOUT_WAITING_FOR_USER_CONFIRM_PLAN"
    assert "Do not start it again on your own" in data["hint"]


async def test_an_unapproved_destructive_step_is_not_retried_without_the_user(server, core):
    core.result |= {"ok": False, "error": "DESTRUCTIVE_NOT_CONFIRMED"}
    data = (await call(server, "run_task", {"task": "delete the drafts"})).structured_content
    assert "Do not start it again on your own" in data["hint"]


def progress(**kw):
    base = {
        "run_id": "run-test-1",
        "status": "running",
        "task_id": "t",
        "phase": "executing",
        "steps_done": 1,
        "plan": [],
        "needs_space": False,
        "abort_requested": False,
        "elapsed_ms": 900,
    }
    return base | kw


async def test_run_waits_for_space_then_returns_running(server, core):
    plan = [{"label": "Send", "action": "click", "risk_level": "destructive"}]
    core.progress = [progress(phase="awaiting_confirm", plan=plan, needs_space=True)] * 1000
    notes = []

    async def on_progress(done, total, message):
        notes.append(message)

    data = (
        await call(server, "run_task", {"task": "send it", "wait_seconds": 0}, on_progress)
    ).structured_content
    assert data["status"] == "running" and data["needs_space"] is True
    assert "press Space" in data["message"] and "Send" in data["message"]
    assert "wait_run" in data["next"]
    assert any("press Space" in (n or "") for n in notes)


async def test_wait_run_follows_to_the_end(server, core):
    core.progress = [progress(phase="planning"), progress(phase="executing", steps_done=2)]
    core.result["run_id"] = "run-test-1"
    data = (await call(server, "wait_run", {"run_id": "run-test-1"})).structured_content
    assert data["status"] == "succeeded" and data["run_id"] == "run-test-1"


async def test_busy_core_names_the_active_run(server, core):
    core.start_error = (409, {"detail": "BUSY", "active_run_id": "run-other", "recording": False})
    result = await call(server, "run_task", {"task": "x"})
    assert result.is_error and "run-other" in text(result) and "wait_run" in text(result)
    core.start_error = (409, {"detail": "BUSY", "active_run_id": None, "recording": True})
    result = await call(server, "run_task", {"task": "x"})
    assert result.is_error and "stop_recording" in text(result)


async def test_fastapi_wrapped_conflict_is_unwrapped(server, core):
    core.start_error = (503, {"detail": "NO_DAEMON"})
    result = await call(server, "run_task", {"task": "x"})
    assert result.is_error and "menu-bar app" in text(result)


async def test_bad_app_is_refused_before_calling_the_core(server, core):
    result = await call(server, "run_task", {"task": "x", "app": "System Settings"})
    assert result.is_error and "bundle id" in text(result)
    assert not any(r.url.path == "/api/runs" for r in core.requests)


async def test_abort(server):
    data = (await call(server, "abort_run", {"run_id": "run-test-1"})).structured_content
    assert data["abort_requested"] is True


# --- recording ------------------------------------------------------------------------------------


async def test_record_round_trip(server, core):
    started = (await call(server, "start_recording", {"name": "Export the slides as PDF"})).structured_content
    assert core.requests[-1].extensions["timeout"]["read"] >= 70
    assert started["recording"] is True and "stop_recording" in started["next"]
    skill = (await call(server, "stop_recording")).structured_content
    assert skill["name"] == "Export the slides as PDF" and skill["parameters"] == ["file_name"]
    assert "skill_id='export_pdf'" in skill["next"]
    again = await call(server, "stop_recording")
    assert again.is_error and "NOT_RECORDING" in text(again)


# --- open_app -------------------------------------------------------------------------------------


async def test_open_app_refuses_a_remote_core(core):
    client = HandiworkClient(
        Settings("http://192.168.64.1:18440", TOKEN, "x"), transport=httpx.MockTransport(core.handler)
    )
    result = await call(build_server(client), "open_app", {"app": "com.apple.finder"})
    assert result.is_error and "same Mac" not in text(result) and "this Mac" in text(result)


async def test_open_app_runs_open_dash_b(server, core, monkeypatch):
    calls = []

    def fake_run(args, **kw):
        calls.append(args)
        return subprocess.CompletedProcess(args, 0, "", "")

    monkeypatch.setattr(server_module.subprocess, "run", fake_run)
    monkeypatch.setattr(server_module.sys, "platform", "darwin")
    data = (await call(server, "open_app", {"app": "com.apple.systempreferences"})).structured_content
    assert calls == [["open", "-b", "com.apple.systempreferences"]]
    assert data["in_front"] is True


async def test_open_app_waits_at_most_15_seconds_however_long_it_is_asked_to(server, core, monkeypatch):
    clock = [0.0]

    def tick():
        clock[0] += 4.0
        return clock[0]

    monkeypatch.setattr(server_module, "time", SimpleNamespace(monotonic=tick))
    monkeypatch.setattr(
        server_module.subprocess, "run", lambda args, **kw: subprocess.CompletedProcess(args, 0)
    )
    monkeypatch.setattr(server_module.sys, "platform", "darwin")
    data = (
        await call(server, "open_app", {"app": "com.apple.finder", "wait_seconds": 600})
    ).structured_content
    assert data["in_front"] is False and clock[0] <= 20
    assert sum(r.url.path == "/api/observe" for r in core.requests) <= 3


@pytest.mark.parametrize("app", ["Finder", "com.apple.finder; rm -rf ~", "../x", ""])
async def test_open_app_rejects_non_bundle_ids(server, monkeypatch, app):
    monkeypatch.setattr(server_module.subprocess, "run", lambda *a, **k: pytest.fail("must not run"))
    assert (await call(server, "open_app", {"app": app})).is_error


def test_examples_cover_the_fake():
    assert set(EXAMPLES) >= {"run_progress", "conflict", "recorded_skill"}
    assert FakeCore().health["busy"] is False


# --- review fixes ------------------------------------------------------------------------------


def test_a_token_file_in_the_environment_beats_a_token_in_the_config_file(tmp_path):
    token_file = tmp_path / "token"
    token_file.write_text("from-env-file\n")
    config_file = tmp_path / "mcp.env"
    config_file.write_text("HANDIWORK_API_TOKEN=stale\n")
    config = settings({"HANDIWORK_CONFIG": str(config_file), "HANDIWORK_TOKEN_FILE": str(token_file)})
    assert config.token == "from-env-file" and config.token_source == "HANDIWORK_TOKEN_FILE"
    config = settings({"HANDIWORK_CONFIG": str(config_file)})
    assert config.token == "stale" and config.token_source == "HANDIWORK_API_TOKEN in mcp.env"


def test_an_environment_port_beats_a_url_in_the_config_file(tmp_path):
    config_file = tmp_path / "mcp.env"
    config_file.write_text("HANDIWORK_URL=http://127.0.0.1:1\n")
    assert (
        settings({"HANDIWORK_CONFIG": str(config_file), "HANDIWORK_PORT": "18440"}).url
        == "http://127.0.0.1:18440"
    )


def test_env_files_drop_inline_comments(tmp_path):
    env = tmp_path / "settings-fixture"
    env.write_text("HANDIWORK_PORT=18440 # the second core\nHANDIWORK_API_TOKEN='a # b' # quoted\n")
    config = settings({"HANDIWORK_ENV_FILE": str(env), "HANDIWORK_CONFIG": str(tmp_path / "missing.env")})
    assert config.url == "http://127.0.0.1:18440" and config.token == "a # b"


async def test_run_ids_are_quoted_and_checked(server, core):
    result = await call(server, "abort_run", {"run_id": "../record/stop"})
    assert not result.is_error
    assert core.requests[-1].url.raw_path == b"/api/runs/..%2Frecord%2Fstop/abort"
    assert (await call(server, "wait_run", {"run_id": "x#y"})).is_error
    assert (await call(server, "abort_run", {"run_id": "a b"})).is_error


def test_a_request_never_outlives_the_tool_budget(monkeypatch):
    now = [100.0]
    monkeypatch.setattr(server_module.time, "monotonic", lambda: now[0])
    assert server_module.left(100.0) == server_module.REQUEST_TIMEOUT
    now[0] = 100.0 + 45
    assert server_module.left(100.0) == 10.0
    now[0] = 100.0 + 60
    assert server_module.left(100.0) == 1.0
    assert server_module.MAX_WAIT + server_module.REQUEST_TIMEOUT > server_module.TOOL_BUDGET  # hence left()


async def test_run_requests_carry_bounded_timeouts(server, core):
    await call(server, "run_task", {"task": "export", "wait_seconds": 0})
    timeouts = [r.extensions["timeout"]["read"] for r in core.requests if r.url.path.startswith("/api/runs")]
    assert timeouts and all(1.0 <= t <= server_module.REQUEST_TIMEOUT for t in timeouts)


async def test_open_app_gives_up_on_a_hung_open(server, monkeypatch):
    def hang(args, **kw):
        assert kw["timeout"] == 10
        raise subprocess.TimeoutExpired(args, kw["timeout"])

    monkeypatch.setattr(server_module.subprocess, "run", hang)
    monkeypatch.setattr(server_module.sys, "platform", "darwin")
    result = await call(server, "open_app", {"app": "com.apple.finder"})
    assert result.is_error and "within 10 s" in text(result)


async def test_busy_advice_does_not_invite_aborting_someone_elses_run(server, core):
    core.start_error = (409, {"detail": "BUSY", "active_run_id": "user-run", "recording": False})
    result = await call(server, "run_task", {"task": "export"})
    assert result.is_error and "wait_run" in text(result) and "did not start" in text(result)


async def test_declined_recording_explains_consent(server, monkeypatch):
    async def decline(self, name):
        raise server_module.CoreRejected(409, {"detail": "RECORDING_DECLINED"})

    monkeypatch.setattr(server_module.HandiworkClient, "record_start", decline)
    result = await call(server, "start_recording", {"name": "Export"})
    assert result.is_error
    assert "The user declined on the Mac (Esc), did not answer within 60 s" in text(result)
    assert "Accessibility permission" in text(result)
    assert "Ask them in chat before trying again." in text(result)


async def test_an_empty_recording_explains_what_to_do(server, core, monkeypatch):
    async def empty(name):
        raise server_module.CoreRejected(422, {"detail": "EMPTY_RECORDING"})

    monkeypatch.setattr(server_module.HandiworkClient, "record_stop", lambda self, name: empty(name))
    result = await call(server, "stop_recording")
    assert result.is_error and "start_recording again" in text(result)


async def test_run_results_and_progress_never_show_a_typing_label(server, core):
    """Gemini review: list_skills and get_skill hid it; a run's result and its plan did not."""
    typed = {"label": "Type 'hunter2-password'", "action": "type", "risk_level": "destructive"}
    core.progress = [progress(phase="awaiting_confirm", plan=[typed], needs_space=True)]
    for step in core.result["steps"]:
        if step["action"] == "type":
            step["label"] = "Type 'hunter2-password'"
    assert any(s["action"] == "type" for s in core.result["steps"])
    waiting = (await call(server, "run_task", {"task": "log in", "wait_seconds": 0})).structured_content
    done = (await call(server, "wait_run", {"run_id": "run-test-1"})).structured_content
    for data in (waiting, done):
        assert "hunter2" not in json.dumps(data)
    assert waiting["plan"][0]["label"] == "Type text" and "Type text" in waiting["message"]


async def test_values_a_model_may_overshoot_are_cut_or_converted_not_refused(server, core):
    await call(server, "run_task", {"task": "print it", "max_steps": 80, "wait_seconds": 0})
    assert json.loads(core.requests[-2].content)["max_steps"] == 50
    args = {
        "skill_id": "print",
        "app": "com.apple.Preview",
        "parameters": {"copies": 2, "color": True, "scale": 1.5},
    }
    await call(server, "run_task", args | {"wait_seconds": 0})
    sent = [json.loads(r.content) for r in core.requests if r.url.path == "/api/runs" and r.method == "POST"]
    assert sent[-1]["parameters"] == {"copies": "2", "color": "true", "scale": "1.5"}


async def test_recording_names_are_trimmed_and_cut_and_a_blank_one_is_refused(server, core):
    result = await call(server, "start_recording", {"name": "   "})
    assert result.is_error and "name" in text(result)
    assert not any(r.url.path == "/api/record/start" for r in core.requests)
    await call(server, "start_recording", {"name": "  " + "x" * 300})
    assert json.loads(core.requests[-1].content) == {"name": "x" * 200}
    await call(server, "stop_recording", {"name": "  "})
    assert json.loads(core.requests[-1].content) == {}
    await call(server, "start_recording", {"name": "Export"})
    skill = (await call(server, "stop_recording", {"name": "  " + "y" * 300})).structured_content
    assert json.loads(core.requests[-1].content) == {"name": "y" * 200} and skill["name"] == "y" * 200


async def test_a_longer_wait_is_cut_to_the_budget_not_refused(server, core, monkeypatch):
    """Codex passed wait_seconds=55 and the call failed; it had to call again."""
    async with Client(server) as client:
        tools = {
            t.name: t.input_schema["properties"]["wait_seconds"]
            for t in (await client.list_tools()).tools
            if "wait_seconds" in t.input_schema["properties"]
        }
    assert set(tools) == {"run_task", "wait_run", "open_app"}
    assert not any("maximum" in field for field in tools.values())
    monkeypatch.setattr(server_module, "MAX_WAIT", 0.3)
    core.progress = [progress() for _ in range(200)]
    client = HandiworkClient(
        Settings("http://127.0.0.1:18420", TOKEN, "HANDIWORK_API_TOKEN"),
        transport=httpx.MockTransport(core.handler),
    )
    server = build_server(client, poll_interval=0.05)
    began = time.monotonic()
    data = (await call(server, "run_task", {"task": "export", "wait_seconds": 600})).structured_content
    assert data["status"] == "running" and time.monotonic() - began < 5
    data = (await call(server, "wait_run", {"run_id": "run-test-1", "wait_seconds": 55})).structured_content
    assert data["status"] == "running" and time.monotonic() - began < 10


async def test_a_poll_the_core_does_not_answer_keeps_the_run_id(server, core):
    real = core.handler

    def slow(request):
        if request.url.path.startswith("/api/runs/") and request.method == "GET":
            raise httpx.ReadTimeout("no answer", request=request)
        return real(request)

    core.handler = slow
    server = build_server(
        HandiworkClient(
            Settings("http://127.0.0.1:18420", TOKEN, "HANDIWORK_API_TOKEN"),
            transport=httpx.MockTransport(slow),
        ),
        poll_interval=0,
    )
    data = (await call(server, "run_task", {"task": "export csv"})).structured_content
    assert data["status"] == "running" and data["run_id"] == "run-test-1" and "wait_run" in data["next"]


async def test_a_core_that_is_gone_is_an_error_not_a_running_run(core):
    """Second Gemini review: a refused connection is not a slow poll."""

    def gone(request):
        if request.url.path.startswith("/api/runs/"):
            raise httpx.ConnectError("refused", request=request)
        return core.handler(request)

    server = build_server(
        HandiworkClient(
            Settings("http://127.0.0.1:18420", TOKEN, "HANDIWORK_API_TOKEN"),
            transport=httpx.MockTransport(gone),
        ),
        poll_interval=0,
    )
    result = await call(server, "wait_run", {"run_id": "run-dead"})
    assert result.is_error and "not reachable" in text(result)


async def test_apps_are_checked_and_a_skill_name_comes_from_that_app(server, core):
    other = copy.deepcopy(core.skills[0]) | {"bundle_id": "com.apple.Safari", "name": "Safari's version"}
    core.skills.append(other)
    skill = core.skills[0]
    await call(server, "run_task", {"skill_id": skill["skill_id"], "app": "com.apple.Safari"})
    sent = json.loads(next(r for r in core.requests if r.url.path == "/api/runs").content)
    assert sent["prompt"] == "Safari's version" and sent["bundle_id"] == "com.apple.Safari"
    before = len(core.requests)
    for tool, args in (
        ("run_task", {"skill_id": skill["skill_id"], "app": "Safari"}),
        ("list_skills", {"app": "Chrome"}),
        ("get_skill", {"skill_id": skill["skill_id"], "app": "Chrome"}),
    ):
        refused = await call(server, tool, args)
        assert refused.is_error and "bundle id" in text(refused)
    assert len(core.requests) == before  # refused before asking the core anything


async def test_run_task_returns_as_soon_as_a_plan_waits_for_space(server, core):
    """Twelfth Gemini review: run_task waited 40 s by default, the core gives up on Space after 30 s,
    so the agent never heard that the plan was waiting."""
    plan = [{"label": "Delete draft", "action": "click", "risk_level": "destructive"}]
    core.progress = [progress(phase="planning")] + [
        progress(phase="awaiting_confirm", plan=plan, needs_space=True)
    ] * 1000
    began = time.monotonic()
    data = (await call(server, "run_task", {"skill_id": core.skills[0]["skill_id"]})).structured_content
    assert time.monotonic() - began < 5
    assert data["status"] == "running" and data["needs_space"] is True
    assert "press Space" in data["message"] and "Delete draft" in data["message"]
    assert "Tell the user now" in data["next"] and "wait_run" in data["next"]


async def test_wait_run_follows_a_reported_wait_until_the_user_answers(server, core):
    plan = [{"label": "Delete draft", "action": "click", "risk_level": "destructive"}]
    waiting = progress(phase="awaiting_confirm", plan=plan, needs_space=True)
    core.progress = [waiting] * 4 + [progress(phase="executing", steps_done=1)]
    core.result["run_id"] = "run-test-1"
    told = (await call(server, "run_task", {"task": "delete it"})).structured_content
    assert told["needs_space"] is True and "Tell the user now" in told["next"]
    data = (await call(server, "wait_run", {"run_id": "run-test-1"})).structured_content
    assert data["status"] == "succeeded"


async def test_wait_run_tells_of_a_wait_it_was_not_told_of(server, core):
    """Thirteenth Gemini review: wait_run took a wait already there at its first poll for one already
    reported, so a wait that began after run_task returned, one in a run joined while busy, or a
    second plan right after the first, timed out unreported."""
    first = [{"label": "Delete draft", "action": "click", "risk_level": "destructive"}]
    second = [{"label": "Delete note", "action": "click", "risk_level": "destructive"}]
    # run_task returned before the wait began; wait_run's first poll finds it.
    core.progress = [progress(phase="planning")] + [
        progress(phase="awaiting_confirm", plan=first, needs_space=True)
    ] * 1000
    began = (await call(server, "run_task", {"task": "delete it", "wait_seconds": 0})).structured_content
    assert began["needs_space"] is False
    data = (await call(server, "wait_run", {"run_id": "run-test-1"})).structured_content
    assert data["needs_space"] is True and "Tell the user now" in data["next"]
    # The user answered; another plan, after as many steps, already waits at wait_run's first poll,
    # and then a third follows it at once with no poll between them that was not waiting.
    core.progress = [progress(phase="awaiting_confirm", plan=second, needs_space=True, steps_done=1)] * 2 + [
        progress(phase="awaiting_confirm", plan=first, needs_space=True, steps_done=2)
    ] * 1000
    data = (await call(server, "wait_run", {"run_id": "run-test-1"})).structured_content
    assert data["needs_space"] is True and data["plan"][0]["label"] == "Delete note"
    data = (await call(server, "wait_run", {"run_id": "run-test-1"})).structured_content
    assert data["needs_space"] is True and data["steps_done"] == 2
    # A wait that ends and comes back with the same plan is a new wait.
    core.progress = [progress(phase="executing", steps_done=2)] + [
        progress(phase="awaiting_confirm", plan=first, needs_space=True, steps_done=2)
    ] * 1000
    data = (await call(server, "wait_run", {"run_id": "run-test-1"})).structured_content
    assert data["needs_space"] is True and data["steps_done"] == 2
    # A run joined while busy (another agent's or the user's): its wait is told at once.
    core.progress = [
        progress(run_id="run-other", phase="awaiting_confirm", plan=first, needs_space=True)
    ] * 1000
    data = (await call(server, "wait_run", {"run_id": "run-other"})).structured_content
    assert data["needs_space"] is True and data["run_id"] == "run-other"


async def test_a_skill_id_alone_runs_in_the_skills_app(server, core):
    """Twelfth Gemini review: without app, the skill's app was not sent, so a replay started from a
    terminal looked for the skill in the terminal (SKILL_NOT_FOUND) instead of asking for the app."""
    skill = core.skills[0]
    await call(server, "run_task", {"skill_id": skill["skill_id"]})
    sent = json.loads(next(r for r in core.requests if r.url.path == "/api/runs").content)
    assert sent["bundle_id"] == skill["bundle_id"] and sent["prompt"] == skill["name"]
    twin = copy.deepcopy(skill) | {"bundle_id": "com.apple.Safari"}
    core.skills.append(twin)
    refused = await call(server, "run_task", {"skill_id": skill["skill_id"]})
    assert refused.is_error and "pass app" in text(refused) and "com.apple.Safari" in text(refused)
    core.requests.clear()
    await call(server, "run_task", {"skill_id": skill["skill_id"], "app": "com.apple.Safari", "task": "x"})
    sent = json.loads(next(r for r in core.requests if r.url.path == "/api/runs").content)
    assert sent["bundle_id"] == "com.apple.Safari" and sent["prompt"] == "x"


def test_default_token_file_and_overrides(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    folder = tmp_path / ".config/handiwork"
    folder.mkdir(parents=True)
    (folder / "token").write_text(TOKEN + "\n")
    assert settings({}).token == TOKEN
    other = tmp_path / "config"
    other.mkdir()
    (other / "token").write_text("config-fixture\n")
    env = {"HANDIWORK_CONFIG_DIR": str(other)}
    assert settings(env).token == "config-fixture"
    assert settings(env | {"HANDIWORK_URL": "http://remote.example:18420"}).token is None
    assert settings(env | {"HANDIWORK_API_TOKEN": TOKEN}).token == TOKEN


async def test_release_hints_and_autopilot_description(server):
    assert server_module.hint("MODEL_NOT_CONFIGURED") == (
        "Handiwork has no model set up, so it can only replay tasks it has learned. "
        "Run `handiwork setup` to add one, or teach the task with start_recording."
    )
    message = server_module.progress_view(progress(needs_space=True))["message"]
    assert all(word in message for word in ("Space", "Autopilot", "menu bar"))
    async with Client(server) as client:
        tool = next(t for t in (await client.list_tools()).tools if t.name == "run_task")
    description = tool.input_schema["properties"]["autopilot"]["description"]
    assert "Mac" in description and "hold a plan for Space" in description
