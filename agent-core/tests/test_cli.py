import os
import plistlib
import stat
import sys

import pytest

from handiwork_core import cli, paths
from handiwork_core.contracts import RunRequest


@pytest.fixture
def env(tmp_path):
    return {
        "HANDIWORK_CONFIG_DIR": str(tmp_path / "config"),
        "HANDIWORK_DATA_DIR": str(tmp_path / "data"),
        "HANDIWORK_LOGS_DIR": str(tmp_path / "logs"),
        "HANDIWORK_APP": str(tmp_path / "Applications" / "Handiwork.app"),
    }


def test_settings_updates_keep_other_lines_and_stay_private(env):
    file = paths.core_env_file(env)
    paths.write_private(file, "# mine\nHANDIWORK_PORT=18500\nANTHROPIC_API_KEY=old\nLOCAL_VLM_URL=http://x\n")
    cli.update_env_file(
        file, {"ANTHROPIC_API_KEY": "new", "LOCAL_VLM_URL": None, "HANDIWORK_VLM": "anthropic"}
    )
    assert file.read_text() == (
        "# mine\nHANDIWORK_PORT=18500\nANTHROPIC_API_KEY=new\nHANDIWORK_VLM=anthropic\n"
    )
    assert stat.S_IMODE(os.stat(file).st_mode) == 0o600
    assert cli.read_env_file(file) == {
        "HANDIWORK_PORT": "18500",
        "ANTHROPIC_API_KEY": "new",
        "HANDIWORK_VLM": "anthropic",
    }


def test_a_new_settings_file_gets_a_header(env):
    file = paths.core_env_file(env)
    cli.update_env_file(file, {"HANDIWORK_VLM": "none"})
    lines = file.read_text().splitlines()
    assert lines[0].startswith("#") and lines[1:] == ["HANDIWORK_VLM=none"]


def test_reading_settings_tolerates_quotes_exports_and_junk(tmp_path):
    file = tmp_path / "core.env"
    file.write_text("export A='1'\nB=\"two\"\n\n# c=3\nnot a pair\nD = 4\n")
    assert cli.read_env_file(file) == {"A": "1", "B": "two", "D": "4"}
    assert cli.read_env_file(tmp_path / "missing") == {}


@pytest.mark.parametrize(
    ("values", "summary"),
    [
        ({"HANDIWORK_VLM": "anthropic", "ANTHROPIC_API_KEY": "k"}, "Anthropic, claude-haiku-5-5"),
        ({"ANTHROPIC_API_KEY": "k"}, "Anthropic, claude-haiku-5-5"),
        ({"HANDIWORK_VLM": "openai", "HANDIWORK_OPENAI_MODEL": "m"}, "OpenAI, m"),
        ({"LOCAL_VLM_URL": "http://h:1/v1"}, "local server at http://h:1/v1"),
        ({"HANDIWORK_VLM": "none", "ANTHROPIC_API_KEY": "k"}, "none (replays learned tasks only)"),
        ({}, "none (replays learned tasks only)"),
    ],
)
def test_the_model_summary_names_the_choice_and_never_a_key(values, summary):
    assert cli.model_summary(values) == summary
    assert "k" not in summary.split()


def test_the_core_runs_from_this_python_and_logs_to_the_logs_folder(env):
    plist = cli.core_plist(at_login=True, env=env)
    assert plist["Label"] == "io.github.zukhriddingit.handiwork.core"
    assert plist["ProgramArguments"] == [sys.executable, "-m", "handiwork_core"]
    assert plist["RunAtLoad"] is True
    assert plist["KeepAlive"] == {"SuccessfulExit": False}
    assert plist["StandardErrorPath"].endswith("logs/core.log")
    assert cli.core_plist(at_login=False, env=env)["RunAtLoad"] is False
    plistlib.dumps(plist)


def test_the_app_starts_at_login_through_open(env):
    plist = cli.app_plist(env)
    assert plist["ProgramArguments"][:4] == ["/usr/bin/open", "-g", "-a", env["HANDIWORK_APP"]]
    assert plist["LimitLoadToSessionType"] == "Aqua"


def test_the_bundle_id_comes_from_the_installed_app(env):
    assert cli.bundle_id(env) == "io.github.zukhriddingit.handiwork"
    contents = cli.app_path(env) / "Contents"
    contents.mkdir(parents=True)
    with open(contents / "Info.plist", "wb") as handle:
        plistlib.dump({"CFBundleIdentifier": "io.example.handiwork"}, handle)
    assert cli.bundle_id(env) == "io.example.handiwork"
    assert cli.core_label(env) == "io.example.handiwork.core"


def test_the_port_comes_from_the_environment_then_the_settings_file(env):
    assert cli.core_url(env) == "http://127.0.0.1:18420"
    paths.write_private(paths.core_env_file(env), "HANDIWORK_PORT=18501\n")
    assert cli.core_url(env) == "http://127.0.0.1:18501"
    assert cli.core_url(env | {"HANDIWORK_PORT": "18502"}) == "http://127.0.0.1:18502"


def test_status_says_what_to_do_when_nothing_runs():
    assert cli.status_lines(None, False, "none") == [
        "Core              not running (start it with `handiwork start`)"
    ]


def test_status_reports_permissions_model_and_autopilot():
    state = {
        "version": "0.1.0",
        "daemon_connected": True,
        "daemon_version": "0.1.0",
        "ax_trusted": True,
        "screen_capture_ok": False,
        "memory_enabled": True,
        "busy": False,
        "recording": False,
    }
    lines = cli.status_lines(state, False, "Anthropic, claude-haiku-5-5")
    assert "Accessibility     granted" in lines
    assert "Screen Recording  missing" in lines
    assert "Autopilot         off: every plan waits for Space" in lines
    assert "Model             Anthropic, claude-haiku-5-5" in lines


def test_connecting_installs_the_plugin_from_the_given_source():
    assert cli.connect_commands("claude", "/src/handiwork") == [
        ["claude", "plugin", "marketplace", "add", "/src/handiwork"],
        ["claude", "plugin", "install", "handiwork@handiwork"],
    ]
    codex_install = cli.connect_commands("codex", "owner/handiwork")[1]
    assert codex_install == ["codex", "plugin", "add", "handiwork@handiwork"]
    with pytest.raises(ValueError):
        cli.connect_commands("cursor", "x")


def test_the_printed_mcp_config_points_at_the_plugin_server_and_holds_no_token(env):
    paths.write_private(paths.token_file(env), "secret-token\n")
    config = cli.mcp_config("/src/handiwork")
    server = config["mcpServers"]["handiwork"]
    assert server["args"][-3:] == ["--project", "/src/handiwork/plugins/handiwork/server", "handiwork-mcp"]
    assert "secret-token" not in repr(config)


def test_the_source_is_the_recorded_checkout_only_if_it_has_the_plugin(env, tmp_path):
    assert cli.source_dir(env) is None
    checkout = tmp_path / "handiwork"
    paths.write_private(paths.config_dir(env) / "source", f"{checkout}\n")
    assert cli.source_dir(env) is None
    (checkout / "plugins" / "handiwork").mkdir(parents=True)
    assert cli.source_dir(env) == checkout


def test_requests_send_the_token_header_and_explain_an_unreachable_core(env, monkeypatch):
    paths.write_private(paths.token_file(env), "t0k\n")
    seen = {}

    def fake_urlopen(req, timeout):
        seen["headers"] = {k.lower(): v for k, v in req.header_items()}
        seen["url"] = req.full_url
        raise cli.urllib.error.URLError("refused")

    monkeypatch.setattr(cli.urllib.request, "urlopen", fake_urlopen)
    with pytest.raises(cli.CoreError, match="not reachable at http://127.0.0.1:18420"):
        cli.request("GET", "/api/skills", env)
    assert seen["headers"]["x-handiwork-token"] == "t0k"
    assert "t0k" not in seen["url"]


def test_skills_rm_needs_an_id(capsys):
    with pytest.raises(SystemExit):
        cli.main(["skills", "rm"])
    assert "needs a skill ID" in capsys.readouterr().err


class FakeCore:
    """Answers cli.request from a script of responses and records every call."""

    def __init__(self, responses):
        self.responses = responses
        self.calls = []

    def __call__(self, method, path, env=None, body=None, timeout=5.0):
        self.calls.append((method, path, body))
        for (m, prefix), answer in self.responses.items():
            if m == method and path.startswith(prefix):
                answer = answer(len(self.calls)) if callable(answer) else answer
                if isinstance(answer, Exception):
                    raise answer
                return answer
        raise AssertionError(f"unexpected {method} {path}")


def run_args(**kw):
    defaults = dict(
        task=[],
        app=None,
        skill=None,
        param=None,
        ask=False,
        no_repair=False,
        max_steps=12,
        delay=0,
        timeout=600.0,
    )
    return cli.parser().parse_args(["run"]).__class__(**{**defaults, **kw})


def test_an_app_name_resolves_to_its_bundle_id(tmp_path, monkeypatch):
    app = tmp_path / "Thing.app" / "Contents"
    app.mkdir(parents=True)
    (app / "Info.plist").write_bytes(plistlib.dumps({"CFBundleIdentifier": "com.example.thing"}))
    monkeypatch.setattr(cli, "APP_DIRS", (str(tmp_path),))
    assert cli.resolve_app("Thing") == "com.example.thing"
    assert cli.resolve_app("Thing.app") == "com.example.thing"
    assert cli.resolve_app("com.apple.Preview") == "com.apple.Preview"
    assert cli.resolve_app("Nothing Here") is None


def test_run_brings_the_app_forward_and_replays_a_learned_task(monkeypatch, capsys):
    opened = []
    monkeypatch.setattr(cli, "run", lambda args, **kw: opened.append(args))
    monkeypatch.setattr(cli, "resolve_app", lambda app: "com.apple.systempreferences")
    monkeypatch.setattr(cli.time, "sleep", lambda s: None)
    polls = iter(
        [
            {"status": "running", "phase": "executing", "needs_space": True},
            {"status": "running", "phase": "executing", "needs_space": False},
            {
                "ok": True,
                "skill_id": "dark",
                "compiled": False,
                "steps": [{}, {}],
                "telemetry": {"vlm_calls": 0, "total_latency_ms": 4200},
            },
        ]
    )
    core = FakeCore({("POST", "/api/runs"): {"run_id": "r1"}, ("GET", "/api/runs/r1"): lambda n: next(polls)})
    monkeypatch.setattr(cli, "request", core)
    assert cli.cmd_run(run_args(task=["Turn", "on", "Dark", "Mode"], app="System Settings")) == 0
    assert opened == [["/usr/bin/open", "-b", "com.apple.systempreferences"]]
    body = core.calls[0][2]
    assert body["prompt"] == body["task_id"] == "Turn on Dark Mode"
    assert body["bundle_id"] == "com.apple.systempreferences"
    assert body["arm"] == "arm_c_compiled_self_heal" and body["match_skill"] and body["autopilot"]
    RunRequest.model_validate(body)  # the request the core will accept, not only what the fake takes
    out = capsys.readouterr().out
    assert out.count("press Space") == 1
    assert "Done: 2 steps, no model calls, 4.2 s." in out


def test_run_by_skill_id_uses_the_skills_app_and_name(monkeypatch):
    monkeypatch.setattr(cli, "run", lambda args, **kw: None)
    core = FakeCore(
        {
            ("GET", "/api/skills"): [{"skill_id": "s1", "name": "Export CSV", "bundle_id": "com.example.x"}],
            ("POST", "/api/runs"): {"run_id": "r2"},
            ("GET", "/api/runs/r2"): {"ok": False, "error": "WRONG_APP", "steps": [], "telemetry": {}},
        }
    )
    monkeypatch.setattr(cli, "request", core)
    assert cli.cmd_run(run_args(skill="s1", param=["month=July"], ask=True)) == 1
    body = core.calls[1][2]
    assert body["skill_id"] == "s1" and body["prompt"] == "Export CSV"
    assert body["bundle_id"] == "com.example.x" and body["parameters"] == {"month": "July"}
    assert body["autopilot"] is False
    RunRequest.model_validate(body)


def test_run_rejects_a_bad_param_and_an_empty_task(monkeypatch):
    monkeypatch.setattr(cli, "request", FakeCore({}))
    assert cli.cmd_run(run_args()) == 2
    assert cli.cmd_run(run_args(task=["x"], param=["novalue"])) == 2


def test_ctrl_c_during_a_run_aborts_it_and_waits_for_the_end(monkeypatch):
    monkeypatch.setattr(cli.time, "sleep", lambda s: None)
    state = {"n": 0}

    def poll(n):
        state["n"] += 1
        if state["n"] == 1:
            raise KeyboardInterrupt
        return {"ok": False, "error": "CALLER_ABORT", "steps": [], "telemetry": {}}

    core = FakeCore(
        {("GET", "/api/runs/r3"): poll, ("POST", "/api/runs/r3/abort"): {"abort_requested": True}}
    )
    monkeypatch.setattr(cli, "request", core)
    result = cli.follow_run("r3", sleep=lambda s: None)
    assert result["error"] == "CALLER_ABORT"
    assert ("POST", "/api/runs/r3/abort", None) in core.calls


def test_record_needs_a_name_to_start_and_says_how_to_replay(monkeypatch, capsys):
    core = FakeCore(
        {
            ("POST", "/api/record/start"): {"recording": True, "name": "Export"},
            ("POST", "/api/record/stop"): {
                "skill_id": "k9",
                "name": "Export",
                "bundle_id": "b",
                "version": 1,
                "step_count": 3,
                "parameters": ["file"],
            },
        }
    )
    monkeypatch.setattr(cli, "request", core)
    args = cli.parser().parse_args(["record", "start"])
    assert cli.cmd_record(args) == 2
    assert cli.cmd_record(cli.parser().parse_args(["record", "start", "Export"])) == 0
    assert core.calls[-1] == ("POST", "/api/record/start", {"name": "Export"})
    assert cli.cmd_record(cli.parser().parse_args(["record", "stop"])) == 0
    assert core.calls[-1] == ("POST", "/api/record/stop", {"name": None})
    assert "handiwork run --skill k9 --param file=…" in capsys.readouterr().out


def test_record_start_waits_for_the_users_answer_and_explains_a_decline(monkeypatch, capsys):
    timeouts = []

    def core(method, path, env=None, body=None, timeout=5.0):
        timeouts.append(timeout)
        raise cli.CoreError("409 RECORDING_DECLINED")

    monkeypatch.setattr(cli, "request", core)
    monkeypatch.setattr(cli, "health", lambda env=None: {"ax_trusted": True})
    assert cli.cmd_record(cli.parser().parse_args(["record", "start", "Export"])) == 1
    assert timeouts == [75.0]  # longer than the core's 65 s wait for Space
    out = capsys.readouterr().out
    assert "press Space" in out and "declined on the Mac" in out
    monkeypatch.setattr(cli, "health", lambda env=None: {"ax_trusted": False})
    assert cli.cmd_record(cli.parser().parse_args(["record", "start", "Export"])) == 1
    assert "needs the Accessibility permission" in capsys.readouterr().out


def test_dashboard_link_encodes_the_token(monkeypatch, env):
    opened = []
    monkeypatch.setattr(cli.paths, "read_token", lambda env=None: "a+b/c")
    monkeypatch.setattr(cli, "health", lambda env=None: {"version": "0.1.0"})
    monkeypatch.setattr(cli.webbrowser, "open", opened.append)
    assert cli.cmd_dashboard(None, env) == 0
    assert opened[0].endswith("/dashboard#token=a%2Bb%2Fc")


def test_sensitive_apps_add_list_and_remove(monkeypatch, capsys):
    import plistlib

    store = {}

    def fake_run(args, check=False, capture=True, timeout=None):
        if args[:2] == ["defaults", "export"]:
            return Done(0, plistlib.dumps(store).decode())
        if args[:2] == ["defaults", "write"]:
            store[args[3]] = args[5:]
        elif args[:2] == ["defaults", "delete"]:
            store.pop(args[3], None)
        return Done()

    monkeypatch.setattr(cli, "run", fake_run)
    monkeypatch.setattr(cli, "resolve_app", lambda app: {"Excel": "com.microsoft.Excel"}.get(app, app))
    parse = cli.parser().parse_args
    assert cli.cmd_sensitive(parse(["sensitive", "add", "Excel", "Excel"])) == 0
    assert cli.cmd_sensitive(parse(["sensitive", "add", "com.example.App"])) == 0
    assert store["extraSensitiveApps"] == ["com.microsoft.Excel", "com.example.App"]
    assert cli.cmd_sensitive(parse(["sensitive"])) == 0
    assert "Also in: com.microsoft.Excel, com.example.App" in capsys.readouterr().out
    monkeypatch.setattr(cli.sys.stdin, "isatty", lambda: False)
    assert cli.cmd_sensitive(parse(["sensitive", "rm", "Excel"])) == 1  # not from an agent's shell
    monkeypatch.setattr(cli.sys.stdin, "isatty", lambda: True)
    assert cli.cmd_sensitive(parse(["sensitive", "rm", "Excel", "com.example.app"])) == 0
    assert "extraSensitiveApps" not in store


def test_prompts_treat_the_end_of_input_as_the_default(monkeypatch):
    def closed(text):
        raise EOFError

    monkeypatch.setattr("builtins.input", closed)
    monkeypatch.setattr(cli.sys.stdin, "isatty", lambda: True)
    assert cli.ask_yes("Delete everything?") is False
    assert cli.ask_yes("Start at login?", default=True) is True


class Done:
    def __init__(self, returncode=0, stdout="", stderr=""):
        self.returncode, self.stdout, self.stderr = returncode, stdout, stderr


def test_the_core_agent_keeps_folder_overrides_launchd_would_not_inherit(env):
    plist = cli.core_plist(False, env)
    assert plist["EnvironmentVariables"]["HANDIWORK_CONFIG_DIR"] == env["HANDIWORK_CONFIG_DIR"]
    assert "HANDIWORK_APP" not in plist["EnvironmentVariables"]
    assert "EnvironmentVariables" not in cli.core_plist(False, {})


def test_the_app_logs_stderr_to_its_own_file(env):
    args = cli.app_plist(env)["ProgramArguments"]
    assert args[args.index("--stdout") + 1] == "/dev/null"
    assert args[args.index("--stderr") + 1].endswith("app.log")


def test_app_processes_match_the_exact_executable_path(env, monkeypatch):
    exe = f"{env['HANDIWORK_APP']}/Contents/MacOS/HandiworkDaemon"
    listing = (
        f"  12 {exe}\n  13 {exe}-helper\n"
        "  14 /other/Handiwork.app/Contents/MacOS/HandiworkDaemon\n"
        f" 15 {exe}\n"
    )
    monkeypatch.setattr(cli, "run", lambda args, **kw: Done(stdout=listing))
    assert cli.app_pids(env) == [12, 15]


def test_stopping_the_core_waits_until_launchd_and_the_port_let_go(monkeypatch):
    loaded = iter([True, True, True, False, False])
    healthy = iter([{"ok": True}, None])
    calls = []
    monkeypatch.setattr(cli, "core_loaded", lambda env=None: next(loaded))
    monkeypatch.setattr(cli, "health", lambda env=None: next(healthy))
    monkeypatch.setattr(cli, "run", lambda args, **kw: calls.append(args) or Done())
    monkeypatch.setattr(cli.time, "sleep", lambda s: None)
    cli.stop_core()
    assert calls == [["launchctl", "bootout", f"gui/{os.getuid()}/{cli.core_label()}"]]
    assert list(loaded) == [] and list(healthy) == []  # it polled until both let go


def test_starting_the_core_retries_a_bootstrap_launchd_is_not_ready_for(env, monkeypatch, tmp_path):
    monkeypatch.setattr(cli, "launch_agents_dir", lambda: tmp_path)
    (tmp_path / f"{cli.core_label(env)}.plist").write_bytes(b"x")
    answers = iter([Done(5, stderr="Bootstrap failed: 5"), Done(0)])
    calls = []

    def fake_run(args, **kw):
        calls.append(args[1])
        return next(answers) if args[1] == "bootstrap" else Done()

    monkeypatch.setattr(cli, "run", fake_run)
    monkeypatch.setattr(cli, "core_loaded", lambda env=None: False)
    monkeypatch.setattr(cli, "health", lambda env=None: {"ok": True})
    monkeypatch.setattr(cli.time, "sleep", lambda s: None)
    assert cli.start_core(env)
    assert calls.count("bootstrap") == 2


def test_permissions_open_one_pane_at_a_time(env, monkeypatch, capsys):
    states = iter(
        [
            {"daemon_connected": True, "ax_trusted": False, "screen_capture_ok": False},
            {"daemon_connected": True, "ax_trusted": False, "screen_capture_ok": False},
            {"daemon_connected": True, "ax_trusted": True, "screen_capture_ok": False},
            {"daemon_connected": True, "ax_trusted": True, "screen_capture_ok": True},
        ]
    )
    opened = []
    monkeypatch.setattr(cli, "health", lambda env=None: next(states))
    monkeypatch.setattr(cli, "run", lambda args, **kw: opened.append(args[1]) or Done())
    monkeypatch.setattr(cli.time, "sleep", lambda s: None)
    assert cli.wait_for_permissions(env)
    assert opened == [cli.SETTINGS_PANES["Accessibility"], cli.SETTINGS_PANES["Screen Recording"]]
    assert "Cmd-Shift-G" in capsys.readouterr().out


def test_autopilot_on_needs_a_person_at_a_terminal(monkeypatch, capsys):
    changed = []
    monkeypatch.setattr(cli, "set_autopilot", lambda on, env=None: changed.append(on))
    monkeypatch.setattr(cli, "autopilot_allowed", lambda env=None: False)
    monkeypatch.setattr(cli.sys.stdin, "isatty", lambda: False)
    assert cli.cmd_autopilot(cli.parser().parse_args(["autopilot", "on"])) == 1
    assert changed == []
    assert cli.cmd_autopilot(cli.parser().parse_args(["autopilot", "off"])) == 0
    assert changed == [False]


def test_purge_removes_data_settings_logs_and_the_apps_defaults(env, monkeypatch):
    info = paths.Path(env["HANDIWORK_APP"]) / "Contents"
    info.mkdir(parents=True)
    (info / "Info.plist").write_bytes(plistlib.dumps({"CFBundleIdentifier": "org.example.handiwork"}))
    for folder in (paths.data_dir(env), paths.config_dir(env), paths.logs_dir(env)):
        folder.mkdir(parents=True)
    calls = []
    monkeypatch.setattr(cli, "ask_yes", lambda q, default=False: True)
    monkeypatch.setattr(cli, "stop_app", lambda env=None: True)
    monkeypatch.setattr(cli, "stop_core", lambda env=None: None)
    monkeypatch.setattr(cli, "run", lambda args, **kw: calls.append(args) or Done())
    assert cli.cmd_uninstall(cli.parser().parse_args(["uninstall", "--purge"]), env) == 0
    assert not any(f.exists() for f in (paths.data_dir(env), paths.config_dir(env), paths.logs_dir(env)))
    assert ["defaults", "delete", "org.example.handiwork"] in calls
    assert not paths.Path(env["HANDIWORK_APP"]).exists()


def test_skills_show_lists_steps_with_typed_text_and_the_space_gate(monkeypatch, capsys):
    skill = {
        "skill_id": "k1",
        "name": "Rename file",
        "bundle_id": "com.apple.finder",
        "parameters": ["name"],
        "steps": [
            {"step_id": "1", "action": "click", "label": "Rename", "risk_level": "safe"},
            {"step_id": "2", "action": "type", "text": "{{name}}", "risk_level": "safe"},
            {
                "step_id": "3",
                "action": "hotkey",
                "key": "delete",
                "modifiers": ["cmd"],
                "risk_level": "destructive",
            },
        ],
    }
    monkeypatch.setattr(cli, "request", FakeCore({("GET", "/api/skills"): [skill]}))
    assert cli.cmd_skills(cli.parser().parse_args(["skills", "show", "k1"])) == 0
    out = capsys.readouterr().out
    assert "1. click -> Rename" in out
    assert '2. type "{{name}}"' in out
    assert "3. hotkey cmd+delete  [waits for Space]" in out
    assert "Parameters: name" in out


def test_connect_print_needs_a_local_checkout_and_names_uv_by_path(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(cli.shutil, "which", lambda name: f"/opt/bin/{name}")
    args = cli.parser().parse_args(["connect", "print", "--source", "someone/handiwork"])
    assert cli.cmd_connect(args) == 1
    (tmp_path / "plugins" / "handiwork" / "server").mkdir(parents=True)
    args = cli.parser().parse_args(["connect", "print", "--source", str(tmp_path)])
    assert cli.cmd_connect(args) == 0
    assert '"command": "/opt/bin/uv"' in capsys.readouterr().out


def test_a_question_with_no_terminal_says_what_it_decided(monkeypatch, capsys):
    monkeypatch.setattr(cli.sys.stdin, "isatty", lambda: False, raising=False)
    assert cli.ask_yes("Remove it?") is False
    assert "Remove it? no (no terminal to answer in" in capsys.readouterr().out
    assert cli.cmd_uninstall(cli.parser().parse_args(["uninstall", "--purge"])) == 1
    assert "Stop Handiwork and remove the app" in capsys.readouterr().out
