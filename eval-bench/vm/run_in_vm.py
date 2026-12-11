"""Run from the host: python3 eval-bench/vm/run_in_vm.py BASE [--tasks ID,ID] [--arms a,b,c]."""

import argparse
import json
import os
import re
import shlex
import shutil
import subprocess
import tempfile
import time
import urllib.request
import uuid
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
GUEST = "/Users/admin/handiwork/repo"
SHARE = "/Volumes/My Shared Files/handiwork"
EXPORT = "/Volumes/My Shared Files/results"
# The host core's address on the VM bridge. HANDIWORK_VM_CORE (host:port) overrides it, so a second
# batch can run beside another one with its own core on another port.
CORE = os.environ.get("HANDIWORK_VM_CORE", "192.168.64.1:18420")
if not re.fullmatch(r"[0-9.]+:[0-9]{1,5}", CORE):
    raise SystemExit(f"HANDIWORK_VM_CORE must be host:port with a numeric IPv4 host, not {CORE!r}")
DAEMON = "/Users/admin/handiwork/bin/HandiworkDaemon"
REC = "/Users/admin/handiwork/rec"
# Daemon timing a demo recording may slow down so the overlay can be followed (RuntimeTuning).
DAEMON_TIMING = ("HANDIWORK_GLIDE_MS", "HANDIWORK_AUTOCONFIRM_MS", "HANDIWORK_SETTLE_MS")
CLEAR_NOTES = "clear_notifications.applescript"
TOKEN_ENV = "HANDIWORK_API_TOKEN"  # the host core's API token; it travels to the guest on stdin only
EXPORT_TIMEOUT_S = 1800  # a session's screen recording can take minutes to copy


BENCHMARK_MODEL = "claude-haiku-5-5"  # every benchmark and pilot in docs/results runs on this model


def core_model():
    """The model the host core answers with, from its /health (no token needed), or None if unreachable."""
    try:
        with urllib.request.urlopen(f"http://{CORE}/health", timeout=5) as reply:
            return json.load(reply).get("model")
    except (OSError, ValueError):
        return None


CORE_WAIT_S = 120  # a core started beside the driver can bind only once the clone's bridge exists


def check_core_model(expected):
    """Refuse a core on any model but `expected`. The core's default is not the benchmark's model: a
    forgotten HANDIWORK_ANTHROPIC_MODEL once ran three pilot batches on Opus (preview-rerun-1, -2,
    sheetfix-1). Called after the clone boots, because the core may bind only to its bridge."""
    deadline = time.monotonic() + CORE_WAIT_S
    model = core_model()
    while model is None and time.monotonic() < deadline:
        time.sleep(2)
        model = core_model()
    if model is None:
        raise RuntimeError(f"no core answered at http://{CORE}/health within {CORE_WAIT_S} s")
    if model != expected:
        raise RuntimeError(
            f"the core at {CORE} answers with {model}, not {expected}: restart it with "
            f"HANDIWORK_ANTHROPIC_MODEL={expected}, or pass --expect-model any"
        )


def start_recording(guest, guest_results):
    """Record the guest's screen with screencapture until stop_recording.

    screencapture -v stops cleanly only on a typed character, and only from a terminal, so it runs
    under script(1) reading a file that stop_recording appends to. A signal discards the movie.
    """
    time.sleep(15)  # the login notifications arrive in the first seconds after boot
    guest("osascript", f"{SHARE}/{CLEAR_NOTES}", check=False, timeout=60)
    guest(
        "/bin/sh",
        "-c",
        'mkdir -p "$1" && : > "$1/stop" '
        "&& perl -MTime::HiRes=time -e 'printf qq(%.3f\\n), time' > \"$2/record_start.txt\" "
        '&& (nohup sh -c "tail -f \\"$1/stop\\" | script -q /dev/null '
        'screencapture -x -C -k -v \\"$1/screen.mov\\"" > "$1/log" 2>&1 &)',
        "record",
        REC,
        guest_results,
    )
    # Apps launched during the session raise new alerts (Chrome's background-activity notice) over
    # the top right of the recording. Close them every ten seconds until the recording stops.
    guest(
        "/bin/sh",
        "-c",
        '(nohup sh -c \'while [ ! -s "$0/stop" ]; do osascript "$1" > /dev/null 2>&1; sleep 10; done\' '
        '"$1" "$2" > /dev/null 2>&1 &)',
        "record",
        REC,
        f"{SHARE}/{CLEAR_NOTES}",
    )


def stop_recording(guest, guest_results):
    guest(
        "/bin/sh",
        "-c",
        'printf x >> "$1/stop"; i=0; '
        "while pgrep -x screencapture > /dev/null && [ $i -lt 120 ]; do sleep 1; i=$((i+1)); done; "
        'pkill -f "tail -f $1/stop"; mv "$1/screen.mov" "$2/screen.mov"',
        "record",
        REC,
        guest_results,
        check=False,
        timeout=180,
    )


def stage_repo(dest):
    # A mount of the actual checkout would expose .env even with a guest-side rsync exclusion.
    sources = ["eval-bench/" + name for name in ("runner.py", "pyproject.toml", "uv.lock", ".python-version")]
    sources.append("agent-core/src/handiwork_core/vlm/pricing.toml")
    for folder, patterns in {
        "eval-bench/harness": ["*.py"],
        "eval-bench/sim": ["*.py"],
        "eval-bench/tasks": ["*.yaml"],
        "eval-bench/drift_sandboxes": ["**/*.py", "**/*.js", "**/*.css", "**/*.html", "*/spec.json"],
        "shared/schemas": ["*.schema.json"],
    }.items():
        for pattern in patterns:
            sources.extend(path.relative_to(REPO) for path in (REPO / folder).glob(pattern))
    for relative in sources:
        source = REPO / relative
        if source.resolve() != source or any(p.startswith(".") for p in Path(relative).parts[:-1]):
            raise ValueError(f"unexpected linked or hidden source: {relative}")
        target = dest / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)


def recovery_steps(name, results, guest_results, record):
    """What to run on the host to copy a kept clone's results out and then remove it."""
    lines = [
        shlex.join(["tart", "run", name, "--no-graphics", f"--dir=results:{results}"]) + " &",
        shlex.join(
            ["tart", "exec", name, "rsync", "-a", "--omit-dir-times", "--no-perms"]
            + [guest_results + "/", EXPORT + "/"]
        ),
    ]
    if record:
        lines.append(shlex.join(["tart", "exec", name, "ls", "-l", REC, guest_results]))
        lines.append(shlex.join(["tart", "exec", name, "cat", REC + "/log"]))
    lines.append(shlex.join(["tart", "stop", name]) + " && " + shlex.join(["tart", "delete", name]))
    return lines


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("base", help="prepared, logged-in Tahoe base clone")
    parser.add_argument("--run-name", default=f"handiwork-{uuid.uuid4().hex[:12]}")
    parser.add_argument("--tasks", help="comma-separated task IDs (default: all real tasks)")
    parser.add_argument("--arms", default="a,b,c")
    parser.add_argument("--trials", type=int, default=1)
    parser.add_argument("--budget-usd", type=float, default=2)
    parser.add_argument(
        "--preflight",
        action="store_true",
        help="run the runner's no-click preflight for --tasks (one sandbox task) instead of the benchmark",
    )
    parser.add_argument(
        "--stand-in-confirm",
        action="store_true",
        help="let the harness press Space for the confirmations a task's prompt asks for (stand_in_confirms)",
    )
    parser.add_argument(
        "--daemon",
        type=Path,
        help="host-built HandiworkDaemon binary to install in the clone (default: the one in the base)",
    )
    parser.add_argument("--drift-types", help="passed to the runner: the drift types for run 3")
    parser.add_argument(
        "--daemon-env",
        action="append",
        default=[],
        metavar="NAME=MS",
        help=f"daemon timing for a demo recording, one of {', '.join(DAEMON_TIMING)} (repeatable)",
    )
    parser.add_argument(
        "--expect-model",
        default=BENCHMARK_MODEL,
        help=f"refuse to start unless the core reports this model (default {BENCHMARK_MODEL}, or 'any')",
    )
    parser.add_argument(
        "--record",
        action="store_true",
        help="record the guest screen to <results>/screen.mov, with the start time in record_start.txt",
    )
    args = parser.parse_args()
    if args.daemon is not None and not args.daemon.is_file():
        parser.error(f"--daemon: no such file: {args.daemon}")
    timing = ""
    for item in args.daemon_env:
        key, _, value = item.partition("=")
        if key not in DAEMON_TIMING or not value.isdigit():
            parser.error(f"--daemon-env takes NAME=MS with NAME in {DAEMON_TIMING}: {item}")
        timing += f"{key}={value} "
    token = os.environ.get(TOKEN_ENV)
    if not token or "\n" in token:
        # The core binds to the VM bridge, which it refuses to do without a token.
        parser.error(f"set {TOKEN_ENV} to the token the host core was started with")
    name = args.run_name
    if (
        not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", name)
        or name == args.base
        or args.base.startswith("-")
    ):
        parser.error("choose a distinct run name using letters, numbers, dots, underscores or hyphens")
    results = REPO / "eval-bench" / "results" / "vm" / name
    guest_results = f"/Users/admin/handiwork/results/{name}"
    env = {
        k: os.environ[k] for k in ("PATH", "HOME", "TMPDIR", "USER", "LANG", "TART_HOME") if k in os.environ
    }

    def tart(*argv, background=False, check=True, timeout=120, secret=None):
        cmd = ["tart", *argv]
        print(shlex.join(cmd), flush=True)  # a secret goes on stdin and is never printed
        if background:
            return subprocess.Popen(cmd, env=env)
        stdin = {} if secret is None else {"input": (secret + "\n").encode()}
        return subprocess.run(cmd, env=env, check=check, timeout=timeout, **stdin)

    def guest(*argv, **options):
        return tart("exec", name, *argv, **options)

    def guest_with_secret(secret, script, *argv, **options):
        """Run `script` under /bin/sh with the first stdin line in $secret (read before $@)."""
        wrapped = "IFS= read -r secret; " + script
        return tart("exec", "-i", name, "/bin/sh", "-c", wrapped, *argv, secret=secret, **options)

    with tempfile.TemporaryDirectory(prefix="handiwork-vm-share-") as temp:
        stage_repo(Path(temp))
        if args.record:
            shutil.copyfile(Path(__file__).with_name(CLEAR_NOTES), Path(temp) / CLEAR_NOTES)
        if results.exists():
            parser.error(f"output directory already exists: {results}")
        tart("clone", args.base, name, timeout=600)
        boot = None
        keep = None  # why the clone must survive this session, or None to delete it
        try:
            results.mkdir(parents=True, exist_ok=False)
            boot = tart(
                "run",
                name,
                "--no-graphics",
                f"--dir=handiwork:{temp}:ro",
                f"--dir=results:{results}",
                background=True,
            )
            deadline = time.monotonic() + 180
            while boot.poll() is None and time.monotonic() < deadline:
                try:
                    if guest("true", check=False, timeout=5).returncode == 0:
                        break
                except subprocess.TimeoutExpired:
                    pass
                time.sleep(2)
            else:
                raise RuntimeError("guest agent did not become ready within 180 seconds")
            if args.expect_model != "any":
                check_core_model(args.expect_model)

            # Apps in the guest beep at refused keys and errors, and the VM plays its sound on the
            # host's speakers. The benchmark never needs sound.
            mute = ("-e", "set volume output muted true", "-e", "set volume alert volume 0")
            guest("osascript", *mute, check=False)
            guest("mkdir", "-p", GUEST, guest_results, os.path.dirname(DAEMON))
            guest("rsync", "-a", SHARE + "/", GUEST + "/")
            # A removed task must not survive in a pre-provisioned guest checkout.
            guest("rsync", "-a", "--delete", SHARE + "/eval-bench/tasks/", GUEST + "/eval-bench/tasks/")
            if args.daemon is not None:
                cmd = ["tart", "exec", "-i", name, "/bin/sh", "-c", f"cat > {DAEMON} && chmod +x {DAEMON}"]
                print(shlex.join(cmd), "<", args.daemon, flush=True)
                with args.daemon.open("rb") as binary:
                    subprocess.run(cmd, env=env, check=True, stdin=binary, timeout=120)
            guest("sh", "-c", ": > /Users/admin/handiwork/daemon.log")
            guest_with_secret(
                token,
                'HANDIWORK_BENCHMARK_AUTOPILOT=1 HANDIWORK_API_TOKEN="$secret" HANDIWORK_WS_URL="$1" '
                + timing
                + "nohup /Users/admin/handiwork/bin/HandiworkDaemon "
                + "</dev/null >/Users/admin/handiwork/daemon.log 2>&1 &",
                "daemon",
                f"ws://{CORE}/ws",
            )
            marker = guest(
                "sh", "-c",
                "for i in 1 2 3 4 5 6 7 8 9 10; do "
                "grep -Fxq '[handiwork info] benchmark build' /Users/admin/handiwork/daemon.log && exit 0; "
                "sleep 1; done; exit 1",
                check=False,
            )
            if marker.returncode:
                raise RuntimeError("Guest daemon did not report a benchmark build. Build with "
                                   "-Xswiftc -DHANDIWORK_BENCHMARK and pass the binary with --daemon.")
            cmd = [
                "env",
                f"HANDIWORK_VM_RUN_NAME={name}",
                "/opt/homebrew/bin/uv",
                "run",
                "--frozen",
                "--directory",
                GUEST + "/eval-bench",
                "python",
                "runner.py",
                "--mode",
                "real",
                "--vm",
                "--core-url",
                f"http://{CORE}",
                "--vlm",
                "anthropic",
                "--results-dir",
                guest_results,
                "--trials",
                str(args.trials),
                "--arms",
                args.arms,
                "--budget-usd",
                str(args.budget_usd),
            ]
            if args.tasks:
                cmd.extend(["--tasks", args.tasks])
            if args.preflight:
                cmd.extend(["--preflight", "--preflight-dump-daemon", DAEMON])
            if args.stand_in_confirm:
                cmd.extend(["--stand-in-confirm", "--daemon-log", "/Users/admin/handiwork/daemon.log"])
            if args.drift_types:
                cmd.extend(["--drift-types", args.drift_types])
            if args.record:
                start_recording(guest, guest_results)
            runner_failed = True
            try:
                # The runner bounds each individual request. It reads the token from stdin into its
                # environment, so the token is in no command line on the host or in the guest.
                guest_with_secret(
                    token,
                    f'{TOKEN_ENV}="$secret"; export {TOKEN_ENV}; exec "$@" </dev/null',
                    "runner",
                    *cmd,
                    timeout=None,
                )
                runner_failed = False
            finally:
                if args.record:
                    stop_recording(guest, guest_results)
                # The daemon's own log explains refused or aborted steps; keep it with the results.
                guest("cp", "/Users/admin/handiwork/daemon.log", guest_results + "/daemon.log", check=False)
                try:
                    guest(
                        "rsync",
                        "-a",
                        "--omit-dir-times",
                        "--no-perms",
                        guest_results + "/",
                        EXPORT + "/",
                        timeout=EXPORT_TIMEOUT_S,
                    )
                except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
                    keep = "copying the results to the host failed"
                    raise
                movie = results / "screen.mov"
                if args.record and not (movie.is_file() and movie.stat().st_size > 0):
                    keep = "the requested screen recording is missing"
                    if not runner_failed:
                        raise RuntimeError(f"{keep}: no {movie}")
        finally:
            try:
                if boot is not None and boot.poll() is None:
                    tart("stop", name)
            finally:
                try:
                    if boot is not None:
                        boot.wait(timeout=30)
                finally:
                    if keep:
                        # The clone holds the only copy of whatever did not reach the host.
                        print(f"\nKEPT clone {name}: {keep}. Its results are in {guest_results}.", flush=True)
                        print("To recover them, then remove the clone:", flush=True)
                        for line in recovery_steps(name, results, guest_results, args.record):
                            print("  " + line, flush=True)
                    else:
                        tart("delete", name)
    print(f"Results: {results}")


if __name__ == "__main__":
    main()
