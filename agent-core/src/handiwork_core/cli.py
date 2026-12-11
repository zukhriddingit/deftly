"""handiwork: set up, run and check Handiwork on this Mac.

The core runs as a LaunchAgent; the menu-bar app is started with `open`, so macOS files its
permissions under Handiwork itself. Nothing here needs sudo, and the API token and model keys are
never printed.
"""

import argparse
import getpass
import json
import os
import plistlib
import shutil
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.request
import webbrowser
from pathlib import Path
from urllib.parse import quote

from handiwork_core import __version__, paths

APP_NAME = "Handiwork"
EXECUTABLE = "HandiworkDaemon"
DEFAULT_BUNDLE_ID = "io.github.zukhriddingit.handiwork"
ANTHROPIC_MODEL = "claude-haiku-5-5"
SETTINGS_PANES = {
    "Accessibility": "x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility",
    "Screen Recording": "x-apple.systempreferences:com.apple.preference.security?Privacy_ScreenCapture",
}
MODEL_KEYS = (
    "HANDIWORK_VLM",
    "ANTHROPIC_API_KEY",
    "HANDIWORK_ANTHROPIC_MODEL",
    "OPENAI_API_KEY",
    "HANDIWORK_OPENAI_MODEL",
    "LOCAL_VLM_URL",
    "HANDIWORK_LOCAL_MODEL",
)
SECRET_KEYS = {"ANTHROPIC_API_KEY", "OPENAI_API_KEY"}


# ---------------------------------------------------------------- where things are


def app_path(env=None):
    env = os.environ if env is None else env
    return Path(env.get("HANDIWORK_APP") or f"~/Applications/{APP_NAME}.app").expanduser()


def bundle_id(env=None):
    """The installed app's bundle ID (scripts/make-app.sh sets it), or the default."""
    try:
        with open(app_path(env) / "Contents" / "Info.plist", "rb") as handle:
            return plistlib.load(handle).get("CFBundleIdentifier") or DEFAULT_BUNDLE_ID
    except (OSError, plistlib.InvalidFileException):
        return DEFAULT_BUNDLE_ID


def core_url(env=None):
    env = os.environ if env is None else env
    file = read_env_file(paths.core_env_file(env))
    return f"http://127.0.0.1:{env.get('HANDIWORK_PORT') or file.get('HANDIWORK_PORT') or 18420}"


def launch_agents_dir():
    return Path("~/Library/LaunchAgents").expanduser()


def core_label(env=None):
    return f"{bundle_id(env)}.core"


def app_label(env=None):
    return f"{bundle_id(env)}.app"


def source_dir(env=None):
    """The checkout Handiwork was installed from (install.sh records it), or None."""
    try:
        path = Path((paths.config_dir(env) / "source").read_text().strip())
    except OSError:
        return None
    return path if (path / "plugins" / "handiwork").is_dir() else None


# ---------------------------------------------------------------- settings files


def read_env_file(path):
    """KEY=VALUE lines of a dotenv file, ignoring comments; {} if there is no file."""
    values = {}
    try:
        lines = Path(path).read_text().splitlines()
    except OSError:
        return values
    for line in lines:
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        values[key.strip().removeprefix("export ").strip()] = value.strip().strip("'\"")
    return values


def update_env_file(path, changes):
    """Set or remove (value None) keys in a dotenv file, keeping every other line. Written 0600."""
    path = Path(path)
    try:
        lines = path.read_text().splitlines()
    except OSError:
        lines = ["# Handiwork core settings. Written by `handiwork setup`; keep this file private (0600)."]
    pending = dict(changes)
    kept = []
    for line in lines:
        key = line.split("=", 1)[0].strip().removeprefix("export ").strip() if "=" in line else None
        if key in pending:
            value = pending.pop(key)
            if value is not None:
                kept.append(f"{key}={value}")
        else:
            kept.append(line)
    kept += [f"{key}={value}" for key, value in pending.items() if value is not None]
    paths.write_private(path, "\n".join(kept) + "\n")


def model_summary(values):
    """How the model is set up, in words, without any key."""
    mode = values.get("HANDIWORK_VLM") or "auto"
    if mode == "anthropic" or (mode == "auto" and values.get("ANTHROPIC_API_KEY")):
        return f"Anthropic, {values.get('HANDIWORK_ANTHROPIC_MODEL') or ANTHROPIC_MODEL}"
    if mode == "openai" or (mode == "auto" and values.get("OPENAI_API_KEY")):
        return f"OpenAI, {values.get('HANDIWORK_OPENAI_MODEL') or 'no model named'}"
    if mode == "local" or (mode == "auto" and values.get("LOCAL_VLM_URL")):
        return f"local server at {values.get('LOCAL_VLM_URL') or 'http://127.0.0.1:8080/v1'}"
    return "none (replays learned tasks only)"


# ---------------------------------------------------------------- talking to the core


class CoreError(Exception):
    pass


def request(method, path, env=None, body=None, timeout=5.0):
    """Call the core. Returns the decoded JSON body. Raises CoreError with a readable message."""
    headers = {"accept": "application/json"}
    if token := paths.read_token(env):
        headers["x-handiwork-token"] = token
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        headers["content-type"] = "application/json"
    req = urllib.request.Request(core_url(env) + path, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as response:
            raw = response.read()
    except urllib.error.HTTPError as error:
        try:
            detail = json.loads(error.read() or b"{}").get("detail")
        except ValueError:
            detail = None
        raise CoreError(f"{error.code}: {detail or error.reason}") from None
    except (urllib.error.URLError, OSError) as error:
        raise CoreError(
            f"the core is not reachable at {core_url(env)} ({getattr(error, 'reason', error)})"
        ) from None
    return json.loads(raw) if raw else {}


def health(env=None):
    try:
        return request("GET", "/health", env, timeout=2.0)
    except CoreError:
        return None


# ---------------------------------------------------------------- processes


def run(args, check=False, capture=True, timeout=None):
    return subprocess.run(args, check=check, capture_output=capture, text=True, timeout=timeout)


FOLDER_OVERRIDES = ("HANDIWORK_CONFIG_DIR", "HANDIWORK_DATA_DIR", "HANDIWORK_LOGS_DIR")


def core_plist(at_login, env=None):
    logs = paths.logs_dir(env)
    source = os.environ if env is None else env
    overrides = {k: source[k] for k in FOLDER_OVERRIDES if source.get(k)}
    plist = {
        "Label": core_label(env),
        "ProgramArguments": [sys.executable, "-m", "handiwork_core"],
        "RunAtLoad": bool(at_login),
        "KeepAlive": {"SuccessfulExit": False},
        "LimitLoadToSessionType": "Aqua",
        "ProcessType": "Interactive",
        "StandardOutPath": str(logs / "core.log"),
        "StandardErrorPath": str(logs / "core.log"),
    }
    if overrides:
        # launchd does not inherit this shell's environment: keep the folders setup used.
        plist["EnvironmentVariables"] = overrides
    return plist


def app_plist(env=None):
    logs = paths.logs_dir(env)
    return {
        "Label": app_label(env),
        "ProgramArguments": [
            "/usr/bin/open",
            "-g",
            "-a",
            str(app_path(env)),
            "--stdout",
            "/dev/null",
            "--stderr",
            str(logs / "app.log"),
        ],
        "RunAtLoad": True,
        "LimitLoadToSessionType": "Aqua",
    }


def write_plist(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "wb") as handle:
        plistlib.dump(data, handle)


def domain():
    return f"gui/{os.getuid()}"


def core_loaded(env=None):
    return run(["launchctl", "print", f"{domain()}/{core_label(env)}"]).returncode == 0


def install_agents(at_login, env=None):
    """Write the core's LaunchAgent (and the app's, when it should start at login)."""
    paths.private_dir(paths.logs_dir(env))
    agents = launch_agents_dir()
    core = agents / f"{core_label(env)}.plist"
    stop_core(env)
    write_plist(core, core_plist(at_login, env))
    app = agents / f"{app_label(env)}.plist"
    if at_login:
        write_plist(app, app_plist(env))
    else:
        app.unlink(missing_ok=True)


def start_core(env=None, wait=15.0):
    plist = launch_agents_dir() / f"{core_label(env)}.plist"
    if not plist.exists():
        install_agents(at_login=False, env=env)
    for attempt in range(4):
        if core_loaded(env):
            break
        result = run(["launchctl", "bootstrap", domain(), str(plist)])
        if result.returncode == 0 or core_loaded(env):
            break
        # Right after a bootout launchd can still be tearing the old job down (error 5 or 37).
        if attempt == 3:
            raise CoreError(f"launchctl could not load the core: {result.stderr.strip()}")
        time.sleep(0.5 * (attempt + 1))
    run(["launchctl", "kickstart", f"{domain()}/{core_label(env)}"])
    deadline = time.monotonic() + wait
    while time.monotonic() < deadline:
        if health(env):
            return True
        time.sleep(0.3)
    return False


def stop_core(env=None, wait=10.0):
    """Unload the core and wait until it is gone, so a following start never talks to the old one."""
    if not core_loaded(env):
        return
    run(["launchctl", "bootout", f"{domain()}/{core_label(env)}"])
    deadline = time.monotonic() + wait
    while time.monotonic() < deadline and (core_loaded(env) or health(env)):
        time.sleep(0.2)


def app_pids(env=None):
    """PIDs whose executable is exactly this install's app binary (no pattern matching)."""
    target = str(app_path(env) / "Contents" / "MacOS" / EXECUTABLE)
    pids = []
    for line in run(["ps", "-axww", "-o", "pid=,comm="]).stdout.splitlines():
        pid, _, command = line.strip().partition(" ")
        if command.strip() == target and pid.isdigit():
            pids.append(int(pid))
    return pids


def app_running(env=None):
    return bool(app_pids(env))


def start_app(env=None):
    if not app_path(env).exists():
        raise CoreError(f"{app_path(env)} is not installed. Run ./install.sh from your Handiwork checkout.")
    if app_running(env):
        return
    logs = paths.private_dir(paths.logs_dir(env))
    log = logs / "app.log"
    if log.exists():
        log.replace(logs / "app.previous.log")
    run(
        ["open", "-g", "-a", str(app_path(env)), "--stdout", "/dev/null", "--stderr", str(log)],
        check=True,
    )


def stop_app(env=None):
    """Ask the app to quit; True once no copy of it runs."""
    for pid in app_pids(env):
        try:
            os.kill(pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
    for _ in range(25):
        if not app_running(env):
            return True
        time.sleep(0.2)
    return False


# ---------------------------------------------------------------- the app's settings


def autopilot_allowed(env=None):
    result = run(["defaults", "read", bundle_id(env), "autopilotAllowed"])
    return result.returncode == 0 and result.stdout.strip() == "1"


def set_autopilot(on, env=None):
    run(
        ["defaults", "write", bundle_id(env), "autopilotAllowed", "-bool", "true" if on else "false"],
        check=True,
    )


BUILT_IN_SENSITIVE = (
    "terminals (Terminal, iTerm2, Warp, Ghostty, kitty, Alacritty, WezTerm), password managers "
    "(1Password, Bitwarden, KeePassXC, Passwords, Keychain Access), System Settings, Disk Utility "
    "and Activity Monitor"
)


def extra_sensitive(env=None):
    """Bundle IDs the user added to the app's extraSensitiveApps list."""
    result = run(["defaults", "export", bundle_id(env), "-"])
    if result.returncode != 0:
        return []
    try:
        data = plistlib.loads(result.stdout.encode())
    except (plistlib.InvalidFileException, ValueError):
        return []
    items = data.get("extraSensitiveApps") if isinstance(data, dict) else None
    return [i for i in items or [] if isinstance(i, str)]


def set_extra_sensitive(ids, env=None):
    if ids:
        run(["defaults", "write", bundle_id(env), "extraSensitiveApps", "-array", *ids], check=True)
    else:
        run(["defaults", "delete", bundle_id(env), "extraSensitiveApps"])


# ---------------------------------------------------------------- prompts


def prompt(text):
    """input(), but the end of input (Ctrl-D, a closed pipe) is an empty answer, not a traceback."""
    try:
        return input(text)
    except EOFError:
        print()
        return ""


def secret(text):
    """getpass(), with the same handling of the end of input as prompt()."""
    try:
        return getpass.getpass(text)
    except EOFError:
        print()
        return ""


def ask_yes(question, default=False):
    if not sys.stdin.isatty():
        # Say what was decided: a piped or scripted run must not end silently.
        say(f"{question} {'yes' if default else 'no'} (no terminal to answer in; run it in a terminal)")
        return default
    hint = "[Y/n]" if default else "[y/N]"
    answer = prompt(f"{question} {hint} ").strip().lower()
    return default if not answer else answer.startswith("y")


def ask_choice(question, options, default=1):
    print(question)
    for number, label in enumerate(options, 1):
        print(f"  {number}) {label}")
    if not sys.stdin.isatty():
        return default
    while True:
        answer = prompt(f"Choose 1-{len(options)} [{default}]: ").strip()
        if not answer:
            return default
        if answer.isdigit() and 1 <= int(answer) <= len(options):
            return int(answer)


def say(text=""):
    print(text, flush=True)


def heading(text):
    say(f"\n\033[1m{text}\033[0m")


# ---------------------------------------------------------------- commands


def configure_model(env=None):
    """Ask for the model and its key. True when the saved setting changed."""
    file = paths.core_env_file(env)
    current = read_env_file(file)
    say(f"Model now: {model_summary(current)}")
    say("Handiwork uses a vision model to learn a new task and to repair a step when an app changes.")
    say("A replay that needs no repair never calls a model.")
    if not sys.stdin.isatty():
        say("Not an interactive terminal: run `handiwork model` in Terminal to choose one.")
        return False
    choice = ask_choice(
        "Which model should it use?",
        [
            f"Anthropic Claude ({ANTHROPIC_MODEL}), with your Anthropic API key (recommended)",
            "OpenAI, with your OpenAI API key and a vision model name",
            "A model server on this Mac (mlx-vlm, Ollama, LM Studio: OpenAI-compatible URL)",
            "None: only replay tasks you teach by showing them",
            "Keep the current setting",
        ],
        default=5 if any(current.get(k) for k in MODEL_KEYS) else 1,
    )
    changes = {}
    if choice == 1:
        key = secret("Anthropic API key (hidden; Enter keeps the saved one): ").strip()
        if not key and not current.get("ANTHROPIC_API_KEY"):
            say("No key given; the model setting is unchanged.")
            return False
        model = current.get("HANDIWORK_ANTHROPIC_MODEL") or ANTHROPIC_MODEL
        model = prompt(f"Claude model [{model}]: ").strip() or model
        changes = {"HANDIWORK_VLM": "anthropic", "HANDIWORK_ANTHROPIC_MODEL": model}
        if key:
            changes["ANTHROPIC_API_KEY"] = key
    elif choice == 2:
        key = secret("OpenAI API key (hidden; Enter keeps the saved one): ").strip()
        saved = current.get("HANDIWORK_OPENAI_MODEL")
        model = prompt(f"Vision-capable model your key can use{f' [{saved}]' if saved else ''}: ").strip()
        model = model or saved
        if not model or (not key and not current.get("OPENAI_API_KEY")):
            say("A key and a model name are both needed; the model setting is unchanged.")
            return False
        changes = {"HANDIWORK_VLM": "openai", "HANDIWORK_OPENAI_MODEL": model}
        if key:
            changes["OPENAI_API_KEY"] = key
    elif choice == 3:
        saved_url = current.get("LOCAL_VLM_URL") or "http://127.0.0.1:8080/v1"
        url = prompt(f"Server URL [{saved_url}]: ").strip() or saved_url
        saved = current.get("HANDIWORK_LOCAL_MODEL")
        model = prompt(f"Model name on that server{f' [{saved}]' if saved else ''}: ").strip() or saved
        changes = {"HANDIWORK_VLM": "local", "LOCAL_VLM_URL": url, "HANDIWORK_LOCAL_MODEL": model or None}
    elif choice == 4:
        changes = {"HANDIWORK_VLM": "none"}
    else:
        return False
    update_env_file(file, changes)
    say(f"Saved to {file} (readable only by you). Model: {model_summary(read_env_file(file))}")
    return True


def wait_for_permissions(env=None, timeout=600.0):
    """Open the Settings panes for missing permissions and wait until the app reports both."""
    opened = set()
    deadline = time.monotonic() + timeout
    said_waiting = False
    say("(Ctrl-C skips this step; `handiwork doctor` checks the permissions later.)")
    while time.monotonic() < deadline:
        state = health(env) or {}
        if not state.get("daemon_connected"):
            if not said_waiting:
                say("Waiting for the Handiwork app to connect…")
                said_waiting = True
            time.sleep(1)
            continue
        missing = [
            name
            for name, key in (("Accessibility", "ax_trusted"), ("Screen Recording", "screen_capture_ok"))
            if not state.get(key)
        ]
        if not missing:
            say("Accessibility and Screen Recording are on.")
            return True
        name = missing[0]  # one pane at a time: System Settings shows only one
        if name not in opened:
            say(f"Turn on {APP_NAME} under Privacy & Security > {name} (opening it now).")
            say(f"  Not in the list? Click +, press Cmd-Shift-G, type {app_path(env)} and choose Open.")
            say(f"  Listed and on, but this still waits? A rebuild changed the app: select {APP_NAME},")
            say("  click - to remove it, then add it again with +.")
            if name == "Screen Recording":
                say("  If macOS asks Handiwork to quit and reopen, choose Quit & Reopen, or pick")
                say(f'  "Relaunch {APP_NAME} to finish setup" in its menu-bar menu.')
            run(["open", SETTINGS_PANES[name]])
            opened.add(name)
        time.sleep(1)
    say("Still waiting for permissions. Run `handiwork doctor` when they are on.")
    return False


def connect_commands(agent, source):
    """The commands that install the plugin for one coding agent, from a checkout or a GitHub repo."""
    if agent == "claude":
        return [
            ["claude", "plugin", "marketplace", "add", source],
            ["claude", "plugin", "install", "handiwork@handiwork"],
        ]
    if agent == "codex":
        return [
            ["codex", "plugin", "marketplace", "add", source],
            ["codex", "plugin", "add", "handiwork@handiwork"],
        ]
    raise ValueError(agent)


def mcp_config(source):
    # GUI MCP clients often start servers without ~/.local/bin or Homebrew on PATH.
    return {
        "mcpServers": {
            "handiwork": {
                "command": shutil.which("uv") or "uv",
                "args": [
                    "run",
                    "--quiet",
                    "--frozen",
                    "--no-dev",
                    "--project",
                    str(Path(source) / "plugins" / "handiwork" / "server"),
                    "handiwork-mcp",
                ],
            }
        }
    }


def cmd_connect(args, env=None):
    source = args.source or (str(source_dir(env)) if source_dir(env) else None)
    if not source:
        say("Give the Handiwork checkout or GitHub repo with --source (install.sh records it when it runs).")
        return 1
    if args.agent == "print":
        if not (Path(source) / "plugins" / "handiwork" / "server").is_dir():
            say(f"{source} is not a Handiwork checkout; `connect print` needs one (install.sh records it).")
            return 1
        say(json.dumps(mcp_config(source), indent=2))
        say("\nAdd this to your MCP client's settings. The server finds the core and its token by itself.")
        return 0
    agents = [args.agent] if args.agent != "all" else [a for a in ("claude", "codex") if shutil.which(a)]
    if not agents:
        say("Neither Claude Code (`claude`) nor Codex (`codex`) is on your PATH.")
        return 1
    status = 0
    for agent in agents:
        if not shutil.which(agent):
            say(f"`{agent}` is not on your PATH; skipped.")
            status = 1
            continue
        for command in connect_commands(agent, source):
            result = run(command, timeout=120)
            output = (result.stdout + result.stderr).strip()
            if result.returncode != 0 and "already" not in output.lower():
                say(f"`{' '.join(command)}` failed:\n{output}")
                status = 1
                break
        else:
            say(
                f"Connected {'Claude Code' if agent == 'claude' else 'Codex'}. Start a new session to use it."
            )
    return status


def cmd_setup(args, env=None):
    say(f"Handiwork {__version__} setup. Safe to run again; it keeps what you already set.")
    if not app_path(env).exists():
        say(f"{app_path(env)} is not installed yet. Run ./install.sh from your Handiwork checkout first.")
        return 1

    heading("1. API token")
    paths.ensure_token(env)
    say(f"The core and its clients share a private token in {paths.token_file(env)}.")

    heading("2. Model")
    configure_model(env)

    heading("3. Autopilot")
    say("Handiwork always shows its plan on screen first. With Autopilot off, every plan waits for you to")
    say("press Space. With it on, safe steps run by themselves; steps that send, pay or delete, and")
    say("anything in a terminal, password manager or System Settings, still wait for Space.")
    set_autopilot(ask_yes("Turn Autopilot on?", default=autopilot_allowed(env)), env)
    say(f"Autopilot is {'on' if autopilot_allowed(env) else 'off'}. Change it any time in the menu bar.")

    heading("4. Start")
    at_login = ask_yes("Start Handiwork when you log in?", default=True)
    install_agents(at_login, env)
    if not start_core(env):
        say(f"The core did not answer. See {paths.logs_dir(env) / 'core.log'} or run `handiwork doctor`.")
        return 1
    start_app(env)
    say("The core is running and the Handiwork app is in your menu bar.")

    heading("5. Permissions")
    say("Handiwork reads the screen through Accessibility and Screen Recording, and only acts when asked.")
    try:
        wait_for_permissions(env)
    except KeyboardInterrupt:
        say("\nSkipped. `handiwork doctor` checks the permissions later.")

    heading("6. Coding agents")
    available = [a for a in ("claude", "codex") if shutil.which(a)]
    for agent in available:
        name = "Claude Code" if agent == "claude" else "Codex"
        if ask_yes(f"Install the Handiwork plugin in {name}?", default=True):
            cmd_connect(argparse.Namespace(agent=agent, source=None), env)
    if not available:
        say("No Claude Code or Codex found. Later: `handiwork connect claude`, `handiwork connect codex`,")
        say("or `handiwork connect print` for any other MCP client.")

    heading("Done")
    say('Try it: handiwork run "Turn on Dark Mode" --app "System Settings"')
    say('Or teach a task: handiwork record start "What the task is", do it once, then handiwork record stop.')
    say("`handiwork status` shows how it is doing; `handiwork doctor` checks everything.")
    if not shutil.which("handiwork"):
        say("\nTo use `handiwork` here, open a new terminal window, or run:")
        say(f'  export PATH="{Path(sys.argv[0]).resolve().parent}:$PATH"')
    return 0


def cmd_start(args, env=None):
    if args.what in ("all", "core") and not start_core(env):
        say(f"The core did not answer. See {paths.logs_dir(env) / 'core.log'}.")
        return 1
    if args.what in ("all", "app"):
        start_app(env)
    say("Started.")
    return 0


def cmd_stop(args, env=None):
    if args.what in ("all", "app"):
        stop_app(env)
    if args.what in ("all", "core"):
        stop_core(env)
    say("Stopped.")
    return 0


def cmd_restart(args, env=None):
    cmd_stop(args, env)
    return cmd_start(args, env)


def status_lines(state, autopilot, model):
    if not state:
        return ["Core              not running (start it with `handiwork start`)"]
    yes = {True: "granted", False: "missing", None: "unknown"}
    lines = [f"Core              running, version {state.get('version')}"]
    if state.get("daemon_connected"):
        lines += [
            f"App               connected, version {state.get('daemon_version')}",
            f"Accessibility     {yes[state.get('ax_trusted')]}",
            f"Screen Recording  {yes[state.get('screen_capture_ok')]}",
        ]
    else:
        lines.append("App               not connected (start it with `handiwork start app`)")
    lines += [
        f"Model             {model}",
        f"Autopilot         {'on' if autopilot else 'off: every plan waits for Space'}",
        f"Memory            {'on' if state.get('memory_enabled') else 'off'}",
    ]
    if state.get("recording"):
        lines.append("Now               recording a demonstration")
    elif state.get("busy"):
        lines.append(f"Now               running {state.get('active_run_id') or 'a task'}")
    return lines


def cmd_status(args, env=None):
    state = health(env)
    model = model_summary(read_env_file(paths.core_env_file(env)) | dict(os.environ if env is None else env))
    for line in status_lines(state, autopilot_allowed(env), model):
        say(line)
    return 0 if state else 1


def doctor_checks(env=None):
    """(ok, label, fix) for each check, in order. `ok` is True, False, or None for a warning."""
    checks = []
    version = run(["sw_vers", "-productVersion"]).stdout.strip()
    checks.append(
        (
            int(version.split(".")[0] or 0) >= 15 if version else False,
            f"macOS {version or '?'}",
            "Handiwork needs macOS 15 or later.",
        )
    )
    checks.append(
        (os.uname().machine == "arm64", f"Mac with {os.uname().machine}", "Handiwork needs Apple silicon.")
    )
    app = app_path(env)
    signed = app.exists() and run(["codesign", "--verify", str(app)]).returncode == 0
    checks.append((signed, f"App at {app}", "Run ./install.sh from your Handiwork checkout."))
    token = paths.token_file(env)
    private = token.exists() and (token.stat().st_mode & 0o077) == 0
    checks.append(
        (
            private or bool((os.environ if env is None else env).get("HANDIWORK_API_TOKEN")),
            "Private API token",
            f"Run `handiwork setup`, or `chmod 600 {token}`.",
        )
    )
    settings = paths.core_env_file(env)
    if settings.exists():
        checks.append(
            (
                (settings.stat().st_mode & 0o077) == 0,
                "Settings file is private",
                f"Run `chmod 600 {settings}`: it holds your model key.",
            )
        )
    state = health(env)
    checks.append(
        (
            bool(state),
            "Core answers",
            f"Run `handiwork start`; its log is {paths.logs_dir(env) / 'core.log'}.",
        )
    )
    if state:
        checks.append(
            (bool(state.get("daemon_connected")), "App connected to the core", "Run `handiwork start app`.")
        )
        if state.get("daemon_connected"):
            checks.append(
                (
                    state.get("ax_trusted") is True,
                    "Accessibility permission",
                    "System Settings > Privacy & Security > Accessibility: turn on Handiwork.",
                )
            )
            checks.append(
                (
                    state.get("screen_capture_ok") is True,
                    "Screen Recording permission",
                    "System Settings > Privacy & Security > Screen Recording: turn on Handiwork, "
                    "then relaunch it.",
                )
            )
        model_ok = state.get("provider") not in (None, "none", "mock")
        checks.append(
            (
                True if model_ok else None,
                f"Model: {state.get('provider')} {state.get('model') or ''}".strip(),
                "Only learned tasks can run. Run `handiwork model` to add one.",
            )
        )
    on_path = shutil.which("handiwork") is not None
    checks.append(
        (
            True if on_path else None,
            "`handiwork` is on your PATH",
            "Run `uv tool update-shell` and open a new terminal.",
        )
    )
    return checks


def cmd_doctor(args, env=None):
    failed = False
    for ok, label, fix in doctor_checks(env):
        mark = {True: "\033[32m✓\033[0m", False: "\033[31m✗\033[0m", None: "\033[33m!\033[0m"}[ok]
        say(f"{mark} {label}")
        if ok is not True:
            say(f"    {fix}")
        failed |= ok is False
    return 1 if failed else 0


def cmd_logs(args, env=None):
    log = paths.logs_dir(env) / ("app.log" if args.what == "app" else "core.log")
    if not log.exists():
        say(f"No log yet at {log}.")
        return 1
    command = ["tail", "-n", "200"] + (["-f"] if args.follow else []) + [str(log)]
    return subprocess.call(command)


def cmd_dashboard(args, env=None):
    token = paths.read_token(env)
    if not token or not health(env):
        say("The core is not running; start it with `handiwork start`.")
        return 1
    webbrowser.open(f"{core_url(env)}/dashboard#token={quote(token, safe='')}")
    return 0


def cmd_autopilot(args, env=None):
    if args.state == "on" and not sys.stdin.isatty():
        # A coding agent's shell is not a terminal. It could still change the setting another way;
        # SECURITY.md says so. This keeps an agent from turning it on in passing.
        say("Turn Autopilot on from Handiwork's menu bar, or run this in your own terminal.")
        return 1
    if args.state in ("on", "off"):
        set_autopilot(args.state == "on", env)
    say(f"Autopilot is {'on' if autopilot_allowed(env) else 'off'}.")
    return 0


def cmd_sensitive(args, env=None):
    current = extra_sensitive(env)
    if args.action == "list":
        say(f"Every plan waits for Space in {BUILT_IN_SENSITIVE}.")
        say(
            "Also in: " + ", ".join(current)
            if current
            else "No apps added; add one with `handiwork sensitive add APP`."
        )
        return 0
    if not args.apps:
        say(f'Name the app, e.g. handiwork sensitive {args.action} "Microsoft Excel".')
        return 2
    if args.action == "rm" and not sys.stdin.isatty():
        say("Remove apps from the list in your own terminal.")  # an agent should not lower protection
        return 1
    ids = []
    for app in args.apps:
        bid = resolve_app(app)
        if not bid:
            say(f"No app named {app!r} in /Applications or ~/Applications; give its bundle ID instead.")
            return 1
        ids.append(bid)
    if args.action == "add":
        updated = list(current)
        for i in ids:
            if i.casefold() not in {u.casefold() for u in updated}:
                updated.append(i)
    else:
        gone = {i.casefold() for i in ids}
        updated = [c for c in current if c.casefold() not in gone]
    set_extra_sensitive(updated, env)
    say("Every plan now waits for Space in: " + (", ".join(updated) or "the built-in apps only") + ".")
    return 0


def cmd_model(args, env=None):
    if configure_model(env) and health(env):
        say("Restarting the core so it uses the new setting…")
        stop_core(env)
        start_core(env)
    return 0


def describe_step(step):
    """One line for a skill step: what it does and to which control, with typed text shown."""
    action = step.get("action", "?")
    target = step.get("label") or (step.get("ax_selector") or {}).get("title") or ""
    detail = ""
    if step.get("text") is not None:
        detail = f" {json.dumps(step['text'])}"
    elif step.get("key"):
        detail = " " + "+".join([*(step.get("modifiers") or []), step["key"]])
    risk = step.get("risk_level")
    flag = "  [waits for Space]" if risk == "destructive" else ""
    return f"{action}{detail}{f' -> {target}' if target else ''}{flag}"


def cmd_skills(args, env=None):
    try:
        if args.action == "show":
            found = find_skill(args.skill_id, env)
            if not found:
                say(f"No learned task {args.skill_id!r}. See `handiwork skills`.")
                return 1
            for skill in found:
                say(f"{skill.get('name') or skill['skill_id']}  [{skill.get('bundle_id')}]")
                if skill.get("page_origin"):
                    say(f"Learned on {skill['page_origin']}")
                if skill.get("parameters"):
                    names = [p.get("name", p) if isinstance(p, dict) else p for p in skill["parameters"]]
                    say("Parameters: " + ", ".join(str(n) for n in names))
                for number, step in enumerate(skill.get("steps") or [], 1):
                    say(f"  {number}. {describe_step(step)}")
            return 0
        if args.action == "rm":
            request("DELETE", f"/api/skills/{args.skill_id}", env)
            say(f"Deleted {args.skill_id}.")
            return 0
        skills = request("GET", "/api/skills", env)
    except CoreError as error:
        say(f"Could not reach the skills: {error}")
        return 1
    skills = skills.get("skills", skills) if isinstance(skills, dict) else skills
    if not skills:
        say("No learned tasks yet.")
        return 0
    for skill in skills:
        stats = skill.get("stats") or {}
        say(
            f"{skill.get('skill_id')}  {skill.get('name') or '(unnamed)'}  [{skill.get('bundle_id')}]  "
            f"{len(skill.get('steps') or [])} steps, {stats.get('runs', 0)} runs"
        )
    return 0


# ---------------------------------------------------------------- run and record

APP_DIRS = ("/Applications", "/System/Applications", "/System/Applications/Utilities", "~/Applications")
RUN_ERROR_HINTS = {
    "WRONG_APP": "The app was not in front when Handiwork looked. Pass --app, or switch to it sooner.",
    "MODEL_NOT_CONFIGURED": "Learning a new task needs a model: run `handiwork model`. "
    "Learned tasks replay without one.",
    "NO_DAEMON": "The menu-bar app is not connected: `handiwork start app`, then `handiwork doctor`.",
    "CALLER_ABORT": "Stopped.",
    "USER_ABORT": "You stopped it on the Mac (mouse moved, or Esc).",
    "MAX_STEPS": "It ran out of steps before the task was done. Try smaller steps, or --max-steps.",
}


def resolve_app(app):
    """A bundle id from a bundle id or an app name ("System Settings"). None if no app matches."""
    app = app.strip()
    if "." in app and not app.endswith(".app") and "/" not in app and " " not in app:
        return app
    name = app[:-4] if app.endswith(".app") else app
    for folder in APP_DIRS:
        info = Path(folder).expanduser() / f"{name}.app" / "Contents" / "Info.plist"
        try:
            with info.open("rb") as f:
                return plistlib.load(f).get("CFBundleIdentifier")
        except (OSError, plistlib.InvalidFileException):
            continue
    return None


def find_skill(skill_id, env=None):
    skills = request("GET", "/api/skills", env)
    skills = skills.get("skills", skills) if isinstance(skills, dict) else skills
    return [s for s in skills or [] if s.get("skill_id") == skill_id]


def run_summary(result):
    t = result.get("telemetry") or {}
    calls = t.get("vlm_calls") or 0
    parts = [f"{len(result.get('steps') or [])} steps"]
    parts.append("no model calls" if not calls else f"{calls} model call{'s' if calls != 1 else ''}")
    if t.get("cost_usd"):
        parts.append(f"${t['cost_usd']:.4f}")
    if t.get("total_latency_ms") is not None:
        parts.append(f"{t['total_latency_ms'] / 1000:.1f} s")
    return ", ".join(parts)


def follow_run(run_id, env=None, poll=0.5, timeout=600.0, clock=time.monotonic, sleep=time.sleep):
    """Poll a run until it ends; print what the user needs to know. Ctrl-C aborts it."""
    told_space = False
    phase = None
    deadline = clock() + timeout
    aborted = False
    while True:
        try:
            state = request("GET", f"/api/runs/{run_id}", env)
            if state.get("status") != "running":
                return state
            if state.get("needs_space") and not told_space:
                say("Waiting for you: press Space on the plan on screen to run it, or Esc to cancel.")
                told_space = True
            elif not state.get("needs_space"):
                told_space = False
            if state.get("phase") != phase:
                phase = state.get("phase")
                if phase in ("planning", "healing"):
                    say("Asking the model…" if phase == "planning" else "Repairing a step that changed…")
            if clock() > deadline and not aborted:
                say("Taking too long; stopping it.")
                request("POST", f"/api/runs/{run_id}/abort", env)
                aborted = True
            sleep(poll)
        except KeyboardInterrupt:
            if aborted:
                raise
            say("\nStopping…")
            try:
                request("POST", f"/api/runs/{run_id}/abort", env)
            except CoreError:
                pass
            aborted = True


def cmd_run(args, env=None):
    task = " ".join(args.task).strip()
    if not task and not args.skill:
        say('Say what to do, e.g. handiwork run "Turn on Dark Mode" --app "System Settings".')
        return 2
    target = None
    if args.app:
        target = resolve_app(args.app)
        if not target:
            say(f"No app named {args.app!r} in /Applications or ~/Applications. Pass its bundle id instead.")
            return 2
    if args.skill:
        stored = [s for s in find_skill(args.skill, env) if not target or s.get("bundle_id") == target]
        if not stored:
            say(f"No learned task {args.skill!r}. See `handiwork skills`.")
            return 1
        apps = sorted({s["bundle_id"] for s in stored if s.get("bundle_id")})
        if not target and len(apps) > 1:
            say(f"{args.skill!r} exists in several apps ({', '.join(apps)}); pass --app.")
            return 2
        target = target or (apps[0] if apps else None)
        task = task or next((s["name"] for s in stored if (s.get("name") or "").strip()), args.skill)
    params = {}
    for item in args.param or []:
        key, sep, value = item.partition("=")
        if not sep or not key.strip():
            say(f"--param takes NAME=VALUE, not {item!r}.")
            return 2
        params[key.strip()] = value
    if target:
        run(["/usr/bin/open", "-b", target])
    else:
        say("Handiwork acts in the app in front. Switch to it now.")
        for n in range(args.delay, 0, -1):
            say(f"  {n}…")
            time.sleep(1)
    body = {
        "arm": "arm_c_compiled_self_heal",  # learn, replay, repair
        "task_id": task,
        "prompt": task,
        "autopilot": not args.ask,
        "allow_heal": not args.no_repair,
        "max_steps": min(args.max_steps, 50),
        "match_skill": True,
    }
    if target:
        body["bundle_id"] = target
    if args.skill:
        body["skill_id"] = args.skill
    if params:
        body["parameters"] = params
    try:
        started = request("POST", "/api/runs", env, body=body)
    except CoreError as error:
        if "BUSY" in str(error):
            say("Handiwork is busy with another task or a recording. Wait, or stop it on the Mac with Esc.")
            return 1
        raise
    result = follow_run(started["run_id"], env, timeout=args.timeout)
    if result.get("ok"):
        what = "Learned and saved as a skill" if result.get("compiled") else "Done"
        say(f"{what}: {run_summary(result)}.")
        if result.get("skill_id"):
            say(f"Skill: {result['skill_id']}")
        return 0
    code = result.get("error") or "FAILED"
    hint = RUN_ERROR_HINTS.get(code) or (
        "Nobody pressed Space in time." if code.startswith("TIMEOUT_WAITING_FOR_USER") else ""
    )
    say(f"Not done ({code}). {hint}".rstrip())
    return 1


def cmd_record(args, env=None):
    name = (" ".join(args.name).strip()[:200]) or None
    try:
        if args.action == "start":
            if not name:
                say('Name the task, e.g. handiwork record start "Export the slides as PDF".')
                return 2
            say("Handiwork asks on your Mac first: press Space on its bar to start recording,")
            say("or Esc to decline.")
            # The core waits up to 65 s for that answer.
            request("POST", "/api/record/start", env, body={"name": name}, timeout=75.0)
            say(f"Recording {name!r}. Do the task once by hand, then run `handiwork record stop`.")
            say("(Or use Start/Stop Recording in Handiwork's menu-bar menu, shortcut Option-Shift-R.)")
            return 0
        skill = request("POST", "/api/record/stop", env, body={"name": name}, timeout=60.0)
    except CoreError as error:
        if "NOT_RECORDING" in str(error):
            say("Handiwork is not recording.")
            return 1
        if "RECORDING_DECLINED" in str(error):
            if (health(env) or {}).get("ax_trusted") is False:
                # Without Accessibility the app cannot tell your Space from a script's, so it declines.
                say("Not recording: Handiwork needs the Accessibility permission first.")
                say("`handiwork doctor` shows how to turn it on.")
            else:
                say("Not recording: it was declined on the Mac (Esc),")
                say("or nobody pressed Space within 60 seconds.")
            return 1
        if "BUSY" in str(error):
            say("Handiwork is busy with a task; try again when it ends.")
            return 1
        raise
    params = skill.get("parameters") or []
    say(f"Saved {skill.get('name')!r} ({skill.get('step_count')} steps) as {skill.get('skill_id')}.")
    replay = f"handiwork run --skill {skill.get('skill_id')}" + "".join(f" --param {p}=…" for p in params)
    say(f"Replay it: {replay}")
    return 0


def cmd_memory(args, env=None):
    if not ask_yes("Forget everything Handiwork remembers about how you use your apps?"):
        return 1
    try:
        request("DELETE", "/api/memory", env)
    except CoreError as error:
        say(f"Could not clear memory: {error}")
        return 1
    say("Memory cleared. Learned tasks are kept; remove those with `handiwork skills rm ID`.")
    return 0


def cmd_uninstall(args, env=None):
    if not ask_yes("Stop Handiwork and remove the app and its LaunchAgents?"):
        return 1
    bid = bundle_id(env)  # read before the app (and its Info.plist) is gone
    stop_app(env)
    stop_core(env)
    run(["launchctl", "bootout", f"{domain()}/{app_label(env)}"])
    for label in (core_label(env), app_label(env)):
        (launch_agents_dir() / f"{label}.plist").unlink(missing_ok=True)
    shutil.rmtree(app_path(env), ignore_errors=True)
    say(f"Removed the app and LaunchAgents. Remove {APP_NAME} from System Settings > Privacy & Security too.")
    if args.purge and ask_yes(
        f"Also delete your learned tasks, memory, settings, token and logs "
        f"({paths.data_dir(env)}, {paths.config_dir(env)}, {paths.logs_dir(env)})?"
    ):
        for folder in (paths.data_dir(env), paths.config_dir(env), paths.logs_dir(env)):
            shutil.rmtree(folder, ignore_errors=True)
        run(["defaults", "delete", bid])
        say("Deleted.")
    say("Finally: `uv tool uninstall handiwork-core`, and remove the plugin from your coding agents.")
    return 0


def parser():
    top = argparse.ArgumentParser(
        prog="handiwork", description="Set up, run and check Handiwork on this Mac."
    )
    top.add_argument("--version", action="version", version=f"handiwork {__version__}")
    sub = top.add_subparsers(dest="command", required=True, metavar="COMMAND")
    sub.add_parser("setup", help="first-run setup (safe to run again)").set_defaults(func=cmd_setup)
    for name, func, text in (
        ("start", cmd_start, "start the core and the app"),
        ("stop", cmd_stop, "stop them"),
        ("restart", cmd_restart, "restart them"),
    ):
        p = sub.add_parser(name, help=text)
        p.add_argument("what", nargs="?", choices=("all", "core", "app"), default="all")
        p.set_defaults(func=func)
    sub.add_parser("status", help="what is running and how it is set up").set_defaults(func=cmd_status)
    sub.add_parser("doctor", help="check everything and say how to fix it").set_defaults(func=cmd_doctor)
    p = sub.add_parser("logs", help="show the core's or the app's log")
    p.add_argument("what", nargs="?", choices=("core", "app"), default="core")
    p.add_argument("-f", "--follow", action="store_true")
    p.set_defaults(func=cmd_logs)
    sub.add_parser("dashboard", help="open the dashboard in your browser").set_defaults(func=cmd_dashboard)
    p = sub.add_parser("autopilot", help="let safe steps run without Space, or not")
    p.add_argument("state", nargs="?", choices=("on", "off"))
    p.set_defaults(func=cmd_autopilot)
    p = sub.add_parser("sensitive", help="apps where every plan waits for Space")
    p.add_argument("action", nargs="?", choices=("list", "add", "rm"), default="list")
    p.add_argument("apps", nargs="*", metavar="APP", help="app name or bundle ID")
    p.set_defaults(func=cmd_sensitive)
    sub.add_parser("model", help="choose the model and set its key").set_defaults(func=cmd_model)
    p = sub.add_parser("skills", help="list learned tasks, show one's steps, or remove one")
    p.add_argument("action", nargs="?", choices=("list", "show", "rm"), default="list")
    p.add_argument("skill_id", nargs="?")
    p.set_defaults(func=cmd_skills)
    p = sub.add_parser(
        "run",
        help="do a task in a Mac app",
        description="Do a task in a Mac app: replay a learned skill (no model call), or learn it.",
    )
    p.add_argument("task", nargs="*", help='what to do, e.g. "Turn on Dark Mode"')
    p.add_argument(
        "--app", help='the app, by name ("System Settings") or bundle id; it is brought to the front'
    )
    p.add_argument("--skill", help="replay this learned task (see `handiwork skills`)")
    p.add_argument("--param", action="append", metavar="NAME=VALUE", help="a value for the skill's parameter")
    p.add_argument(
        "--ask", action="store_true", help="wait for Space before every plan, even with Autopilot on"
    )
    p.add_argument("--no-repair", action="store_true", help="fail instead of repairing a step that changed")
    p.add_argument("--max-steps", type=int, default=12, help="most steps when learning (up to 50)")
    p.add_argument("--delay", type=int, default=3, help="seconds to switch apps when --app is not given")
    p.add_argument("--timeout", type=float, default=600.0, help="stop the task after this many seconds")
    p.set_defaults(func=cmd_run)
    p = sub.add_parser("record", help="learn a task by watching you do it once")
    p.add_argument("action", choices=("start", "stop"))
    p.add_argument("name", nargs="*", help="what the task is; it becomes the skill's name")
    p.set_defaults(func=cmd_record)
    p = sub.add_parser("memory", help="clear what Handiwork remembers about your apps")
    p.add_argument("action", choices=("clear",))
    p.set_defaults(func=cmd_memory)
    p = sub.add_parser("connect", help="install the plugin in a coding agent")
    p.add_argument("agent", nargs="?", choices=("all", "claude", "codex", "print"), default="all")
    p.add_argument("--source", help="Handiwork checkout folder or GitHub repo (owner/name)")
    p.set_defaults(func=cmd_connect)
    p = sub.add_parser("uninstall", help="remove the app and its LaunchAgents")
    p.add_argument("--purge", action="store_true", help="also delete learned tasks, memory and settings")
    p.set_defaults(func=cmd_uninstall)
    return top


def main(argv=None):
    args = parser().parse_args(argv)
    if args.command == "skills" and args.action in ("show", "rm") and not args.skill_id:
        parser().error(f"skills {args.action} needs a skill ID (see `handiwork skills`)")
    try:
        return args.func(args)
    except CoreError as error:
        say(f"Error: {error}")
        return 1
    except KeyboardInterrupt:
        say("\nStopped.")
        return 130


if __name__ == "__main__":
    sys.exit(main())
