"""Guest task lifecycles with local fixtures, recorded GUI commands and an in-memory core."""

import json
import plistlib
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from PIL import Image

import analyze
import runner
from harness import paths
from harness.schemas import row_problems
from harness.tasks import load_tasks, select_tasks, validate_raw
from harness.vm_macos import (
    SHOTCUT_BIN,
    SHOTCUT_DOMAIN,
    THUMB_H,
    THUMB_W,
    GuestMacOS,
    best_offset,
    fade_out_length,
    fade_out_ok,
    frame_differences,
    photo_fixture,
    rotation_fixture,
)

TASKS = {task.id: task for task in load_tasks() if task.vm_only}


def test_vm_gates_and_host_defaults():
    tasks = load_tasks()
    host, skipped = select_tasks(tasks, "real", allow_personal_apps=True)
    assert len(host) == 15 and len(TASKS) >= 10
    assert all("--vm" in reason for reason in skipped)
    guest, skipped = select_tasks(tasks, "real", vm=True)
    assert guest == tasks and not skipped
    host_args = runner.parse_args(["--mode", "real"])
    assert not (host_args.vm or host_args.close_tabs or host_args.window_bounds or host_args.core_url)
    args = runner.parse_args(["--vm", "--mode", "real", "--drift-types", "appearance"])
    assert args.close_tabs and args.window_bounds and args.core_url == "http://192.168.64.1:18420"
    for invalid in (["--vm"], ["--mode", "real", "--drift-types", "appearance"]):
        with pytest.raises(SystemExit):
            runner.parse_args(invalid)


def test_host_task_cannot_declare_guest_operations():
    import yaml

    task = TASKS["native_settings_dock_autohide"]
    raw = yaml.safe_load(task.path.read_text())
    raw["vm_only"] = "false"
    assert any("boolean" in msg for msg in validate_raw(raw, task.id))
    raw.update(vm_only=False, safety="read_only", check={"type": "front_window_title"})
    problems = validate_raw(raw, task.id)
    assert any("not allowed" in msg for msg in problems)
    assert any("drift" in msg for msg in problems)


def pattern_frame(k: int) -> bytes:
    """Frame k of the fake test clip: a bar that moves one column per frame over a vertical
    gradient, and a corner patch that changes every 32 frames (so no two offsets look alike)."""
    out = bytearray()
    for y in range(THUMB_H):
        for x in range(THUMB_W):
            value = 40 + 4 * y + (150 if (x - k) % THUMB_W < 4 else 0)
            if x < 4 and y < 4:
                value = 20 + (k // THUMB_W) * 20
            out.append(min(255, value))
    return bytes(out)


class GuestCommands:
    FPS = 30

    def __init__(self):
        self.commands = []
        self.prefs = {"autohide": "1"}
        self.domains = {}  # domain -> the keys `defaults write` put in it
        self.shotcut = False  # running: a launcher (pid 501) and the app that owns the windows (502)
        self.unkillable = False  # Shotcut survives kill -9
        self.windowless_launches = 0  # how many more launches start Shotcut without a window
        self.videos = {}  # path -> {duration, start (s into the clip's pattern), gain(t), audio_only}
        self.melt_polls = 0  # how many more `ps` listings show Shotcut's export job running

    def add_video(self, path, duration, start=0.0, gain=None, audio_only=False, hold=1, blank_unless=None):
        """hold=2: every frame shown twice (a 15 fps export read at 30 fps); blank_unless=5: all
        but every fifth frame black (black frames where the offset search does not look)."""
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        Path(path).write_bytes(b"\0")
        self.videos[str(path)] = dict(
            duration=duration,
            start=start,
            gain=gain,
            audio_only=audio_only,
            hold=hold,
            blank_unless=blank_unless,
        )

    def frames(self, path):
        v = self.videos[path]
        if v["audio_only"]:
            raise RuntimeError("Output file does not contain any stream")
        out = []
        for i in range(round(v["duration"] * self.FPS)):
            frame = pattern_frame(round(v["start"] * self.FPS) + i - i % v["hold"])
            if v["blank_unless"] and i % v["blank_unless"]:
                frame = bytes(len(frame))
            gain = v["gain"](i / self.FPS) if v["gain"] else 1.0
            out.append(bytes(min(255, round(b * gain)) for b in frame))
        return b"".join(out)

    def processes(self):
        lines = ["  1 /sbin/launchd", "  900 /usr/local/bin/Shotcut", "  901 /usr/bin/tail"]
        if self.shotcut:
            lines += [f"  {pid} {SHOTCUT_BIN}/Shotcut" for pid in (501, 502)]
        if self.melt_polls > 0:
            self.melt_polls -= 1
            lines.append(f"  777 {SHOTCUT_BIN}/melt")
        return "\n".join(lines)

    def domain(self, argv):
        op, domain = argv[1], argv[2]
        if op == "export":
            keys = sorted(self.domains.get(domain, ()))
            return plistlib.dumps({k: self.prefs[k] for k in keys}, fmt=plistlib.FMT_XML).decode()
        if op == "import":
            for key, value in plistlib.loads(Path(argv[3]).read_bytes()).items():
                self.prefs[key] = value
                self.domains.setdefault(domain, set()).add(key)
            return ""
        if domain not in self.domains:  # delete
            raise RuntimeError(f"Domain ({domain}) not found.\nDefaults have not been changed.")
        for key in self.domains.pop(domain):
            self.prefs.pop(key, None)
        return ""

    def media(self, argv):
        if argv[0].endswith("/ffprobe"):
            if argv[-1] not in self.videos:
                raise RuntimeError(f"{argv[-1]}: No such file or directory")
            v = self.videos[argv[-1]]
            streams = [] if v["audio_only"] else [{"codec_type": "video", "duration": str(v["duration"])}]
            return json.dumps({"streams": streams, "format": {"duration": str(v["duration"])}})
        if "lavfi" in argv:  # a test clip
            self.add_video(argv[-1], float(argv[argv.index("-t") + 1]))
        else:  # every frame as raw grey thumbnails
            Path(argv[-1]).write_bytes(self.frames(argv[argv.index("-i") + 1]))
        return ""

    def __call__(self, argv):
        self.commands.append(argv)
        if argv[0] == "defaults" and (len(argv) == 3 or argv[1] in ("export", "import")):
            return self.domain(argv)
        if argv[0] == "defaults":
            op, key = argv[1], argv[3]
            if op == "read-type":
                return "Type is " + ("dictionary" if key == "NSUserKeyEquivalents" else "integer")
            if op == "read":
                if key not in self.prefs:
                    raise RuntimeError("The domain/default pair does not exist")
                return self.prefs[key]
            if op == "delete":
                del self.prefs[key]
            else:
                self.prefs[key] = "0" if argv[-1] == "false" else argv[-1]
                self.domains.setdefault(argv[2], set()).add(key)
        if argv[0].endswith(("/ffprobe", "/ffmpeg")):
            return self.media(argv)
        if argv[0] == "ps":
            return self.processes()
        if argv[:2] == ["kill", "-9"]:
            assert set(argv[2:]) <= {"501", "502", "777"}, f"killed a process it does not own: {argv}"
            if not self.unkillable:
                self.shotcut = False
        if argv[0] == "open" and "Shotcut" in argv:
            self.shotcut = True
            self.windowless = self.windowless_launches > 0
            self.windowless_launches = max(0, self.windowless_launches - 1)
        script = argv[-1]
        if "count windows of (first process whose unix id is" in script:
            return "1" if "unix id is 502)" in script and not getattr(self, "windowless", False) else "0"
        if "set dark mode to true" in script:
            self.prefs["AppleInterfaceStyle"] = "Dark"
        if "set dark mode to false" in script:
            self.prefs.pop("AppleInterfaceStyle", None)
        if "get size of front window" in script:
            return "1050, 720"
        if "name of processes" in script:
            # Chrome is closed (a Chrome settings task quits it before changing its profile).
            return "false" if '"Google Chrome"' in script else "true"
        if "get count of windows" in script:
            return "1"
        return ""


@pytest.fixture
def guest(tmp_path, monkeypatch):
    monkeypatch.setattr(GuestMacOS, "pref_settle_s", 0.0)  # recorded prefs never change later
    monkeypatch.setattr(GuestMacOS, "export_start_s", 0.0)  # no export job is about to start
    monkeypatch.setattr(paths, "EVAL_ROOT", tmp_path)
    monkeypatch.setattr(paths, "TMP_ROOT", tmp_path / "tmp")
    monkeypatch.setattr("time.sleep", lambda _: None)
    args = runner.parse_args(["--mode", "real", "--vm", "--results-dir", str(tmp_path)])
    r = runner.Runner(args, [])
    commands = GuestCommands()
    r.macos = GuestMacOS(run=commands, close_tabs=True, spawn=lambda argv: commands.commands.append(argv))
    r.macos.services_dir = tmp_path / "Services"  # never the host's own Quick Actions
    r.macos.shotcut_support = tmp_path / "Shotcut"  # never the host's own Shotcut data
    yield r
    r.tmpdir.rmdir()


@pytest.mark.parametrize("task_id", [k for k, v in TASKS.items() if not v.is_sandbox])
async def test_guest_postconditions_and_undo(guest, task_id):
    task = TASKS[task_id]
    cell = runner.Cell(task, runner.ARM_B, 3, task.drift_types[0], 0)
    mac = guest.macos
    if task.check["type"] == "chrome_pref_equals":
        mac.profile_dir = str(paths.EVAL_ROOT / "chrome-profile")
    ctx = {"run_id": "test", "drift": cell.drift}  # as the runner seeds it
    await guest._prepare_ui(cell, "test", ctx)  # also verifies the unsatisfied precondition
    if cell.drift == "appearance":
        assert mac.run.prefs["AppleInterfaceStyle"] == "Dark"
    c = task.check
    if c["type"] == "file_equals":
        target = paths.inside_tmp(c["path"])
        if cell.drift == "popup":
            assert target.read_text() == "Superseded draft."
        target.write_text(c["text"])
    elif c["type"] == "relocated_file":
        dest = paths.inside_tmp(c["path"])
        src = paths.inside_tmp(c["source"])
        dest.write_bytes(src.read_bytes())
        assert not mac.check(task, "", "test")[0]  # a copy leaves the source
        src.unlink()
    elif c["type"] == "rotated_image":
        path = paths.inside_tmp(c["path"])
        rotation_fixture().transpose(Image.Transpose.ROTATE_270).save(path)
        assert not mac.check(task, "", "test")[0]  # same dimensions, wrong rotation
        rotation_fixture().transpose(Image.Transpose.ROTATE_90).save(path)
    elif c["type"] == "dock_autohide":
        mac.run.prefs["autohide"] = "1"
    elif c["type"] == "dark_appearance":
        mac.run.prefs["AppleInterfaceStyle"] = "Dark"
    elif c["type"] == "preference_equals":
        assert not mac.check(task, "", "test")[0]  # the setup left another value
        mac.run.prefs[c["key"]] = c["expected"]
    elif c["type"] == "user_key_equivalent":
        assert not mac.check(task, "", "test")[0]
        mac.run.prefs["NSUserKeyEquivalents"] = f'{{\n    "{c["menu_title"]}" = "{c["expected"]}";\n}}'
    elif c["type"] == "image_size":
        assert not mac.check(task, "", "test")[0]
        photo_fixture(int(c["width"]), int(c["height"])).save(paths.inside_tmp(c["path"]))
    elif c["type"] == "chrome_pref_equals":
        prefs = Path(mac.profile_dir) / "Default" / "Preferences"
        assert not prefs.exists()  # a profile Chrome has not started yet is left alone
        assert not mac.check(task, "", "test")[0]
        prefs.parent.mkdir(parents=True)
        prefs.write_text(json.dumps({"download": {"prompt_for_download": c["expected"]}}))
    elif c["type"] == "automator_service":
        assert not mac.check(task, "", "test")[0]
        contents = mac.services_dir / f"{c['name']}.workflow" / "Contents"
        contents.mkdir(parents=True)
        action = {"BundleIdentifier": c["action"], "ActionParameters": dict(c["parameters"])}
        meta = {"serviceInputTypeIdentifier": c["input_type"], "serviceApplicationBundleID": c["application"]}
        (contents / "document.wflow").write_bytes(
            plistlib.dumps({"actions": [{"action": action}], "workflowMetaData": meta})
        )
    elif c["type"] == "video_file":
        assert not mac.check(task, "", "test")[0]  # nothing exported yet
        out = paths.inside_tmp(c["path"])

        def fade(seconds):
            return lambda t: min(1.0, max(0.0, (10.0 - t) / seconds))

        if "fade_out" in c:
            seconds = float(c["fade_out"]["seconds"])
            for wrong in (
                dict(duration=10.0),  # exported without the fade
                dict(duration=10.0, gain=fade(1.0)),  # Shotcut's default 1 s fade
                dict(duration=10.0, gain=fade(seconds + 0.5)),  # 2.5 s
                dict(duration=10.0, gain=lambda t: 0.8 * fade(seconds)(t)),  # also darkened overall
                dict(duration=10.0, gain=fade(seconds), audio_only=True),
                dict(duration=10.0, gain=lambda t: 1.0 if t < 10.0 - seconds else 0.0),  # a cut to black
            ):
                mac.run.add_video(out, **wrong)
                assert not mac.check(task, "", "test")[0], wrong
            mac.run.add_video(out, 10.0, gain=fade(seconds))
        else:
            for wrong in (
                dict(duration=10.0),  # exported untrimmed
                dict(duration=4.033, start=6.0),  # the last 4 s
                dict(duration=4.033, start=0.5),  # 4 s from half a second in
                dict(duration=4.033, audio_only=True),
                dict(duration=4.033, blank_unless=5),  # black frames between the sampled ones
            ):
                mac.run.add_video(out, **wrong)
                assert not mac.check(task, "", "test")[0], wrong
            mac.run.add_video(out, 4.033, hold=2)  # the right 4 s at half the frame rate
            assert mac.check(task, "", "test")[0]
            mac.run.add_video(out, 4.033)
    assert mac.check(task, "", "test")[0]
    await guest._cleanup_ui(cell, ctx)
    if c["type"] == "automator_service":
        assert not (mac.services_dir / f"{c['name']}.workflow").exists()
    assert mac.run.prefs == {"autohide": "1"}
    assert not paths.TMP_ROOT.exists() or not list(paths.TMP_ROOT.iterdir())
    assert all(cmd[0] != "osascript" or 'application "System Events"' in cmd[-1] for cmd in mac.run.commands)


@pytest.mark.parametrize("variant", ["exact", "extra", "whitespace"])
async def test_appearance_row_and_metadata_round_trip(guest, monkeypatch, variant):
    task = TASKS["native_textedit_replace_word"]
    cell = runner.Cell(task, runner.ARM_B, 3, "appearance", 0)
    monkeypatch.setenv("HANDIWORK_VM_RUN_NAME", "tahoe-test")

    def handle(req):
        if req.url.path == "/health":
            return httpx.Response(
                200, json=dict(daemon_version="1", provider="anthropic", model="test", memory_enabled=False)
            )
        run = json.loads(req.content)
        # Banners were closed after setup and before the agent started.
        assert any("AXNotificationCenterAlert" in cmd[-1] for cmd in guest.macos.run.commands)
        target = paths.inside_tmp(task.check["path"])
        target.write_text(task.check["text"] + (" " if variant == "whitespace" else ""))
        if variant == "extra":
            target.with_name("label copy.txt").write_bytes(target.read_bytes())
        return httpx.Response(
            200,
            json=dict(
                run_id=run["run_id"],
                arm=run["arm"],
                task_id=task.id,
                ok=True,
                steps=[],
                telemetry=dict(total_latency_ms=1, input_tokens=0, output_tokens=0, vlm_calls=0, cost_usd=0),
            ),
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as guest.http:
        res = await guest.execute(cell)
    row = res["row"]
    assert row["success"] == (variant == "exact")
    assert row["drift_type"] is None and not row_problems(row)
    rows, meta, _, _ = analyze.load(
        *(guest.results / s for s in ("runs.jsonl", "runs_meta.jsonl", "heal_checks.jsonl")),
        mode="real",
        session=None,
    )
    m = meta[row["run_id"]]
    assert m["extra_files"] == (["label copy.txt"] if variant == "extra" else [])
    assert m["vm"] is True and m["vm_run_name"] == "tahoe-test"
    assert rows[0]["drift_type"] == m["drift_type"] == "appearance"


async def test_safari_uses_exporter_spec_and_explicit_browser(guest):
    task = TASKS["dense_safari_export_csv"]
    reference = next(t for t in load_tasks() if t.id == "sandbox_exporter_export_csv")
    assert (task.sandbox, task.prompt, task.parameters) == (
        reference.sandbox,
        reference.prompt,
        reference.parameters,
    )
    guest.sandbox_url = "http://sandbox"
    guest.http = AsyncMock()
    guest.http.post.return_value = httpx.Response(200, request=httpx.Request("POST", "http://sandbox"))
    spec = runner.load_spec("exporter")
    guest.open_page = AsyncMock(
        return_value=dict(
            ready=True,
            source="page",
            sandbox="exporter",
            drift="moved",
            initial_state=spec["initial_state"],
            viewport={"w": 1200, "h": 800},
            boxes={},
        )
    )
    cell = runner.Cell(task, runner.ARM_B, 3, "moved", 0)
    await guest._prepare_ui(cell, "safari", {})
    guest.open_page.assert_awaited_once_with(
        "http://sandbox/exporter/?drift=moved&run=safari", "safari", "Safari"
    )
    guest.macos.app_running = Mock(side_effect=[True, False])
    await guest._cleanup_ui(cell, {"run_id": "safari"})
    assert guest.macos.run.commands[-1] == ["pkill", "-TERM", "-x", "Safari"]


async def test_missing_app_and_failed_setup_continue_with_next_task(guest, capsys):
    cursor = next(t for t in load_tasks() if t.app == "Cursor")
    broken = TASKS["native_textedit_replace_word"]
    next_task = TASKS["native_settings_dark"]
    guest.cells = [
        runner.Cell(t, runner.ARM_B, i, "none", 0) for t in (cursor, broken, next_task) for i in (1, 2)
    ]
    commands = guest.macos.run

    def run(cmd):
        if cmd == ["open", "-Ra", "Cursor"]:
            raise RuntimeError("open failed (1): Unable to find application named 'Cursor'")
        if cmd[:3] == ["open", "-a", "TextEdit"]:
            raise RuntimeError("fixture could not open")
        return commands(cmd)

    guest.macos.run = Mock(side_effect=run)
    posted = []

    def core(req):
        if req.url.path == "/health":
            return httpx.Response(
                200,
                json=dict(
                    daemon_version="1", provider="anthropic", model="claude-haiku-5-5", memory_enabled=False
                ),
            )
        assert req.url.path == "/api/run"
        run = json.loads(req.content)
        posted.append(run["task_id"])
        return httpx.Response(
            200,
            json=dict(
                task_id=run["task_id"],
                run_id=run["run_id"],
                arm=run["arm"],
                ok=False,
                steps=[],
                telemetry=dict(cost_usd=0, vlm_calls=0, input_tokens=0, output_tokens=0, total_latency_ms=10),
            ),
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(core)) as guest.http:
        await guest.run()
    summary = json.loads(guest.write_session([]).read_text())
    meta = [json.loads(s) for s in (guest.results / "runs_meta.jsonl").read_text().splitlines()]
    skips = [m for m in meta if not m["logged"]]
    assert [m["outcome"] for m in skips] == ["missing_app", "preparation_failed"]
    assert posted == [next_task.id] * 2
    assert summary["harness_errors"] == 1 and summary["rows"] == 2
    assert summary["tasks_not_run"] == [
        f"{cursor.id}: Cursor not installed",
        f"{broken.id}: fixture could not open",
    ]
    assert f"skip {cursor.id}: Cursor not installed" in capsys.readouterr().out
    assert [c.args[0] for c in guest.macos.run.call_args_list].count(["open", "-Ra", "Cursor"]) == 1


@pytest.mark.parametrize("model,bound", [("claude-haiku-5-5", 0.0088), ("unlisted", 0.704)])
async def test_unknown_cost_continues_to_reservation_limit(guest, model, bound, capsys):
    task = TASKS["native_textedit_replace_word"]
    guest.cells = [runner.Cell(task, runner.ARM_B, i, "none", 0) for i in (1, 2, 3)]
    guest.args.budget_usd = bound * 2 + 0.01
    calls = []

    def core(req):
        if req.url.path == "/health":
            return httpx.Response(
                200, json=dict(daemon_version="1", provider="anthropic", model=model, memory_enabled=False)
            )
        run = json.loads(req.content)
        unknown = not calls
        calls.append(run)
        return httpx.Response(
            200,
            json=dict(
                task_id=task.id,
                arm=run["arm"],
                run_id=run["run_id"],
                ok=False,
                steps=[],
                error="MODEL_TIMEOUT" if unknown else None,
                telemetry=dict(
                    vlm_calls=2 if unknown else 1,
                    usage_unknown=unknown,
                    price_unknown=unknown,
                    cost_usd=0 if unknown else 0.01,
                    input_tokens=0,
                    output_tokens=0,
                    total_latency_ms=1,
                ),
            ),
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(core)) as guest.http:
        await guest.run()
    rows = [json.loads(s) for s in (guest.results / "runs.jsonl").read_text().splitlines()]
    assert [r["estimated_cost_usd"] for r in rows] == [None, 0.01]
    summary = json.loads(guest.write_session([]).read_text())
    assert summary["unknown_calls"] == 2 and summary["spent_known"] == 0.01
    assert summary["spent_bound"] == pytest.approx(guest.args.budget_usd)
    assert len(summary["skipped_runs"]) == 1 and "BUDGET REACHED" in capsys.readouterr().out


async def test_guest_chrome_profile_lifetime(tmp_path, monkeypatch):
    from harness.macos import MacOS

    monkeypatch.setattr(GuestMacOS, "visible_frame", lambda self: (0, 24, 1024, 700))
    args = runner.parse_args(["--mode", "real", "--vm", "--browser-profile-dir", str(tmp_path)])

    async def health(*_):
        return httpx.Response(200, json={})

    monkeypatch.setattr(httpx.AsyncClient, "get", health)
    args.sandbox_url = "http://unused"
    profiles = set()
    for _ in range(2):
        r = runner.Runner(args, [])
        monkeypatch.setattr(r, "_wait_daemon", AsyncMock())
        try:
            await r.setup()
            r.macos.spawn = Mock()
            r.macos.open_url("http://sandbox", new_window=True)
            cmd = r.macos.spawn.call_args.args[0]
            profile = Path(r.macos.profile_dir)
            assert profile.parent == tmp_path and profile.is_dir()
            assert {"--no-first-run", "--no-default-browser-check", f"--user-data-dir={profile}"} <= set(cmd)
            profiles.add(profile)
        finally:
            await r.teardown()
        assert not profile.exists()
    assert len(profiles) == 2
    host = MacOS(run=Mock())
    host.open_url("http://sandbox")
    host.run.assert_called_once_with(["open", "-a", "Google Chrome", "http://sandbox"])


async def test_guest_auxiliary_page_is_ready_before_activation(guest, monkeypatch):
    task = next(t for t in load_tasks() if t.id == "dense_canvas_duplicate_shape")
    guest.sandbox_url = "http://sandbox"
    guest.args.browser = guest.macos.browser = "Safari"
    guest.macos.profile_dir = "/tmp/test-chrome-profile"
    guest.macos.spawn = Mock()
    guest.http = AsyncMock()
    guest.http.post.return_value = httpx.Response(200, request=httpx.Request("POST", "http://sandbox"))
    guest._wait_layout = AsyncMock(
        return_value={
            "ready": True,
            "sandbox": "canvas",
            "source": "page",
            "drift": "none",
            "initial_state": task.check["initial_state"],
        }
    )

    def activate(app):
        guest._wait_layout.assert_awaited_once()
        assert app == "Google Chrome"

    monkeypatch.setattr(guest.macos, "activate", activate)
    monkeypatch.setattr(guest.macos, "acheck", AsyncMock(return_value=(False, {})))
    await guest._prepare_ui(
        runner.Cell(task, runner.ARM_B, 1, "none", 0), "aux", {"run_id": "aux", "drift": "none"}
    )
    assert guest.macos.spawn.call_args.args[0][0].endswith("/Google Chrome")


def test_dismiss_notifications_presses_only_close():
    from harness.vm_macos import DISMISS_NOTIFICATIONS, GuestMacOS

    class Run(GuestCommands):
        def __call__(self, argv):
            super().__call__(argv)
            if "AXNotificationCenterAlert" in argv[-1]:
                raise RuntimeError("Notification Center is not running")
            return ""

    assert '{"Close", "Clear All"}' in DISMISS_NOTIFICATIONS and "Allow" not in DISMISS_NOTIFICATIONS
    assert GuestMacOS(run=Run()).dismiss_notifications() == 0
    commands_run = []

    def counted(argv):
        commands_run.append(argv)
        return "6"

    assert GuestMacOS(run=counted).dismiss_notifications() == 6
    assert commands_run[0][:2] == ["osascript", "-e"] and 'application "System Events"' in commands_run[0][-1]


async def test_vscode_starts_from_its_binary_not_open(guest):
    task = TASKS["dense_vscode_sort_lines"]
    cell = runner.Cell(task, runner.ARM_B, 1, "none", 0)
    ctx = {}
    await guest._prepare_ui(cell, "test", ctx)
    commands = guest.macos.run.commands
    assert not any(cmd[:2] == ["open", "-a"] for cmd in commands)
    launch = next(cmd for cmd in commands if cmd[0].endswith("/Contents/MacOS/Code"))
    assert "--disable-workspace-trust" in launch and launch[-1].endswith("vscode_sort/ports.txt")
    await guest._cleanup_ui(cell, ctx)


def test_finder_metadata_is_not_an_extra_file(tmp_path):
    from harness.macos import fixture_entries

    (tmp_path / "Archive").mkdir()
    for name in (".DS_Store", "Archive/.DS_Store", "._draft.txt", "draft.txt", ".hidden"):
        (tmp_path / name).write_text("x")
    assert fixture_entries(tmp_path) == {"Archive", "draft.txt", ".hidden"}


def test_preference_check_waits_for_settings_to_write_the_value(monkeypatch):
    """full-haiku-24: two arm C replays ended on the click on Dark and the check read the
    preference at once. The check now waits up to pref_settle_s; the value must still change."""
    from harness.vm_macos import GuestMacOS

    task = TASKS["native_settings_dark"]
    mac = GuestMacOS.__new__(GuestMacOS)
    reads = iter([None, None, "Dark"])
    monkeypatch.setattr(mac, "_preference", lambda domain, key: next(reads))
    monkeypatch.setattr("harness.vm_macos.time.sleep", lambda s: None)
    ok, evidence = mac.check(task, "", "test")
    assert ok and evidence["AppleInterfaceStyle"] == "Dark" and "settled_after_s" in evidence

    mac.pref_settle_s = 0.0  # never written: still a failure
    monkeypatch.setattr(mac, "_preference", lambda domain, key: None)
    assert not mac.check(task, "", "test")[0]


def test_fade_and_start_measures_tell_the_asked_export_from_others():
    clip = [pattern_frame(k) for k in range(300)]

    def faded(seconds, scale=1.0):
        gains = [scale * min(1.0, max(0.0, (299 - i) / (30 * seconds))) for i in range(300)]
        return [bytes(round(b * g) for b in f) for f, g in zip(clip, gains, strict=True)]

    m = fade_out_length(faded(2.0), clip, 10.0)
    assert m["seconds"] == pytest.approx(2.0, abs=0.1) and fade_out_ok(m, 2.0)
    assert not fade_out_ok(fade_out_length(faded(2.5), clip, 10.0), 2.0)
    assert not fade_out_ok(fade_out_length(faded(1.0), clip, 10.0), 2.0)  # Shotcut's default
    assert not fade_out_ok(fade_out_length(clip, clip, 10.0), 2.0)  # no fade
    assert not fade_out_ok(fade_out_length(faded(2.0, 0.8), clip, 10.0), 2.0)  # darkened throughout
    assert not fade_out_ok(fade_out_length([], clip, 10.0), 2.0)  # nothing decoded
    dimmed = [bytes(b // 2 for b in f) if 100 <= i < 150 else f for i, f in enumerate(faded(2.0))]
    m = fade_out_length(dimmed, clip, 10.0)  # a right fade, and a dark stretch earlier
    assert abs(m["seconds"] - 2.0) < 0.1 and not fade_out_ok(m, 2.0)
    partial = [
        bytes(round(b * (0.4 + 0.6 * g)) for b in f)
        for f, g in zip(clip, [1.0] * 240 + [1 - i / 60 for i in range(60)], strict=True)
    ]
    m = fade_out_length(partial, clip, 10.0)  # fades steadily for 2 s, but only to 40%
    assert abs(m["seconds"] - 2.0) <= 0.2 and 0.25 <= m["midpoint_ratio"] <= 0.75 and not fade_out_ok(m, 2.0)
    cut = clip[:240] + [bytes(len(clip[0]))] * 60
    m = fade_out_length(cut, clip, 10.0)  # 2 s of black at the end, but no fade
    assert m["seconds"] == pytest.approx(2.0, abs=0.05) and not fade_out_ok(m, 2.0)
    flicker = [
        bytes(round(b * (g if i % 10 else min(1.0, g + 0.3))) for b in f)
        for i, (f, g) in enumerate(zip(clip, [1.0] * 240 + [1 - i / 60 for i in range(60)], strict=True))
    ]
    m = fade_out_length(flicker, clip, 10.0)  # brightens again inside the fade
    assert m["largest_rise"] > 0.05 and not fade_out_ok(m, 2.0)
    # Measured on real Shotcut exports of the test clip (the calibration in the README).
    real = {"last_ratio": 0.0, "brightest_after_end": None, "lowest_before_fade": 0.985, "largest_rise": 0.0}
    assert fade_out_ok(
        {**real, "seconds": 1.967, "midpoint_ratio": 0.425, "off_line": 0.086, "worst_frame": 0.269}, 2.0
    )
    assert not fade_out_ok(
        {**real, "seconds": 2.433, "midpoint_ratio": 0.418, "off_line": 0.089, "worst_frame": 0.254}, 2.0
    )
    # A step down to half and then black, the pictures scrambled, and bright frames after the end.
    step = clip[:240] + [bytes(b // 2 for b in f) for f in clip[240:285]] + [bytes(len(clip[0]))] * 15
    m = fade_out_length(step, clip, 10.0)
    assert m["off_line"] > 0.2 and not fade_out_ok(m, 2.0)
    scrambled = faded(2.0)[:240] + [bytes(reversed(f)) for f in faded(2.0)[240:]]
    m = fade_out_length(scrambled, clip, 10.0)
    assert m["worst_frame"] > 0.4 and not fade_out_ok(m, 2.0)
    m = fade_out_length(faded(2.0) + [clip[-1]] * 4, clip, 10.0)
    assert m["brightest_after_end"] == 1.0 and m["last_ratio"] == 1.0 and not fade_out_ok(m, 2.0)
    m = fade_out_length(faded(2.0) + [clip[-1]] * 4 + [bytes(len(clip[0]))], clip, 10.0)  # bright, then dark
    assert m["last_ratio"] == 0.0 and m["brightest_after_end"] == 1.0 and not fade_out_ok(m, 2.0)

    assert best_offset(clip[:121], clip)[0] == 0
    assert best_offset(clip[1:122], clip)[0] == 1
    assert best_offset(clip[180:300], clip)[0] == 180
    assert best_offset(clip, clip[:121]) == (None, None)  # longer than the clip
    assert max(frame_differences(clip[:121], clip, 0)) < 0.01
    holes = [f if i % 5 == 0 else bytes(len(f)) for i, f in enumerate(clip[:121])]
    assert best_offset(holes, clip)[0] == 0 and max(frame_differences(holes, clip, 0)) > 0.4
    # Levels mapped as Shotcut's export maps them still match at the right offset.
    mapped = [bytes(16 + b * 219 // 255 for b in f) for f in clip[90:211]]
    assert best_offset(mapped, clip)[0] == 90


def test_shotcut_task_validation():
    import copy

    import yaml

    raw = yaml.safe_load(TASKS["dense_shotcut_fade_out"].path.read_text())
    assert validate_raw(raw, "dense_shotcut_fade_out") == []

    def problems(edit):
        bad = copy.deepcopy(raw)
        edit(bad)
        return validate_raw(bad, "dense_shotcut_fade_out")

    assert problems(lambda r: r["check"].update(fade_out={"seconds": 7}))  # longer than fits in 9.8 s
    assert problems(lambda r: r["check"].update(fade_out={"seconds": 2, "tolerance": 3}))
    assert problems(lambda r: r["check"].update(path="/Users/admin/Movies/faded.mp4"))
    assert problems(lambda r: r["check"].update(duration={"min": 10.2, "max": 9.8}))
    assert problems(lambda r: r["check"].pop("source"))  # a fade is measured against the clip
    assert problems(lambda r: r["check"].update(source="/Users/admin/Movies/clip.mp4"))
    assert problems(lambda r: r["check"].update(from_start="yes"))
    for step in (
        {"make_video_fixture": {"path": "tmp/x/a.mp4", "seconds": 0}},
        {"make_video_fixture": {"path": "tmp/x/a.mp4", "seconds": "ten"}},
        {"make_video_fixture": {"path": "tmp/x/a.mov", "seconds": 5}},
        {"open_in_shotcut": {"path": "/tmp/a.mp4", "export_folder": "tmp/x"}},
    ):
        assert problems(lambda r, step=step: r["setup"].insert(0, step)), step
    assert problems(lambda r: r["undo"]["steps"].insert(0, {"restore_shotcut_settings": "Automator"}))
    placed = lambda edit: lambda r: edit(r["drift"]["setup"][0]["place_front_window"])  # noqa: E731
    assert problems(placed(lambda a: a.update(w="988", h=560)))
    assert problems(placed(lambda a: a.update(w=988, h=0)))
    assert problems(placed(lambda a: a.update(w=988)))  # a size needs both
    assert not problems(placed(lambda a: a.update(w=988, h=560)))
    assert problems(placed(lambda a: a.pop("process")))
    assert problems(placed(lambda a: a.update(process=" ")))
    assert problems(placed(lambda a: a.update(w=True, h=560)))
    assert problems(placed(lambda a: a.update(x=True)))
    assert problems(lambda r: r.update(prompt="In Shotcut, remove the clip's audio and export it."))


def test_shotcut_window_steps_reach_the_app_process(guest):
    """Shotcut runs as a launcher and an app process, both named Shotcut. System Events'
    `process "Shotcut"` is the launcher, which owns no window."""
    mac = guest.macos
    with pytest.raises(RuntimeError, match="no window"):
        mac.activate("Shotcut")
    mac.run.shotcut = True
    mac.do_step("place_front_window", {"process": "Shotcut", "x": 36, "y": 60}, {})
    mac.do_step("place_front_window", {"process": "Shotcut", "x": 36, "y": 70, "w": 988, "h": 560}, {})
    mac.activate("Shotcut")
    assert mac.front_window_size("Shotcut") == (1050, 720)
    scripts = [cmd[-1] for cmd in mac.run.commands if cmd[0] == "osascript"]
    acted = [s for s in scripts if "count windows" not in s]
    assert acted and all("(first process whose unix id is 502)" in s for s in acted)
    moved = [s for s in acted if "set position of front window to {36, 60}" in s]
    assert moved and not any("set size" in s for s in moved)  # moved, not resized
    placed = "set position of front window to {36, 70}\nset size of front window to {988, 560}"
    assert any(placed in s for s in acted)
    assert not any('process "Shotcut"' in s for s in scripts)


def test_shotcut_settings_and_autosaves_are_reset_for_each_run_and_restored(guest):
    mac, run = guest.macos, guest.macos.run
    run(["defaults", "write", SHOTCUT_DOMAIN, "layout.mode", "-int", "3"])  # the clone's own setting
    autosave = mac.shotcut_support / "autosave"
    autosave.mkdir(parents=True)
    (autosave / "Project.mlt").write_text("<mlt/>")  # the clone's own recovery file
    clip = paths.inside_tmp("tmp/shotcut_x/clip.mp4")
    ctx = {}
    mac.do_step("make_video_fixture", {"path": "tmp/shotcut_x/clip.mp4", "seconds": 10}, ctx)
    opened = {"path": "tmp/shotcut_x/clip.mp4", "export_folder": "tmp/shotcut_x"}
    for _ in range(2):  # a later run's setup keeps the first run's copy of the settings
        mac.do_step("open_in_shotcut", opened, ctx)
        assert "layout.mode" not in run.prefs
        assert (run.prefs["encode.path"], run.prefs["encode.freeSpaceCheck"], run.prefs["noupgrade"]) == (
            str(clip.parent),
            "0",
            "true",
        )
        assert not autosave.exists()  # no "recover auto-saved files?" question at launch
        autosave.mkdir()
        (autosave / "Untitled.mlt").write_text("<mlt/>")  # Shotcut auto-saved the run's edits
    opens = [cmd for cmd in run.commands if cmd[0] == "open"]
    assert opens == [["open", "--env", "SDL_AUDIODRIVER=dummy", "-a", "Shotcut", "--args", str(clip)]] * 2
    before = len(run.commands)
    mac.do_step("quit_vm_app", "Shotcut", ctx)
    # A force-quit of the app's own processes, found by executable path (the fake refuses any
    # other pid, such as 900, an unrelated /usr/local/bin/Shotcut); never keystrokes.
    quit_cmds = run.commands[before:]
    assert not run.shotcut and ["kill", "-9", "501", "502"] in quit_cmds
    assert not any(cmd[0] in ("pkill", "killall") for cmd in run.commands)
    assert not any("keystroke" in cmd[-1] or "key code" in cmd[-1] for cmd in quit_cmds)
    mac.do_step("restore_shotcut_settings", "Shotcut", ctx)
    assert run.prefs == {"autohide": "1", "layout.mode": "3"}
    assert sorted(p.name for p in autosave.iterdir()) == ["Project.mlt"]  # the run's own is gone
    mac.do_step("restore_shotcut_settings", "Shotcut", {})  # setup never ran: nothing to restore
    assert run.prefs == {"autohide": "1", "layout.mode": "3"}


def test_shotcut_that_will_not_quit_stops_the_undo(guest):
    mac = guest.macos
    mac.run.shotcut = mac.run.unkillable = True
    ctx = {"shotcut_settings": plistlib.dumps({}, fmt=plistlib.FMT_XML).decode()}
    with pytest.raises(RuntimeError, match="did not quit"):
        mac.do_step("restore_shotcut_settings", "Shotcut", ctx)
    assert not any(cmd[:2] == ["defaults", "delete"] for cmd in mac.run.commands)  # settings untouched


def test_an_audio_only_file_has_no_video_duration(guest):
    mac = guest.macos
    path = paths.inside_tmp("tmp/shotcut_x/sound.mp4")
    mac.run.add_video(path, 4.02, audio_only=True)  # ffprobe gives no stream, a 4.02 s container
    assert mac._video_duration(path) is None and mac._gray_frames(path) == []
    mac.run.add_video(path, 4.033)
    assert mac._video_duration(path) == 4.033 and len(mac._gray_frames(path)) == 121


def test_video_check_waits_for_the_export_job(guest):
    task = TASKS["dense_shotcut_trim_clip"]
    mac = guest.macos
    mac.do_step("make_video_fixture", {"path": task.check["source"], "seconds": 10}, {})
    mac.run.add_video(paths.inside_tmp(task.check["path"]), 4.033)
    mac.run.melt_polls = 3  # Shotcut's melt is still writing the file
    ok, evidence = mac.check(task, "", "test")
    assert ok and evidence["duration_s"] == 4.033 and evidence["start_offset_frames"] == 0
    assert mac.run.melt_polls == 0
    mac.run.melt_polls = 10**6  # still running at the deadline: not graded, whatever file exists
    mac.export_finish_s = 0.05
    ok, evidence = mac.check(task, "", "test")
    assert not ok and evidence == {**evidence, "exists": True, "export_finished": False}


def test_tests_cannot_drive_this_mac():
    import subprocess

    host = (
        ["osascript", "-e", "return 1"],
        ["killall", "Finder"],
        ["/usr/bin/pkill", "-x", "TextEdit"],
        ["kill", "-9", "1"],
    )
    for argv in host:
        with pytest.raises(AssertionError, match="on this Mac"):
            subprocess.run(argv)
    with pytest.raises(AssertionError, match="on this Mac"):
        subprocess.Popen(["open", "-a", "TextEdit"])


async def test_vm_cleanup_acts_inside_the_guest(guest):
    """The menu Escape and the Finder relaunch go through the guest's runner (here the fake)."""
    task = TASKS["native_finder_rename_file"]
    cell = runner.Cell(task, runner.ARM_B, 1, "none", 0)
    ctx = {"run_id": "test", "drift": "none"}
    await guest._prepare_ui(cell, "test", ctx)
    await guest._cleanup_ui(cell, ctx)
    commands = guest.macos.run.commands
    assert ["killall", "Finder"] in commands
    escapes = [c for c in commands if c[0] == "osascript" and c[-1].endswith("key code 53")]
    assert len(escapes) == 2


def test_autosaves_are_left_alone_when_the_setup_stopped_before_them(guest):
    mac, run = guest.macos, guest.macos.run
    autosave = mac.shotcut_support / "autosave"
    autosave.mkdir(parents=True)
    (autosave / "Project.mlt").write_text("<mlt/>")
    ctx = {}
    real = run.__call__

    def failing(argv):
        if argv[:2] == ["defaults", "write"]:
            raise RuntimeError("defaults write failed")
        return real(argv)

    mac.run = failing
    with pytest.raises(RuntimeError, match="defaults write failed"):
        mac._reset_shotcut_settings(ctx, paths.inside_tmp("tmp/shotcut_x"))
    mac.run = run
    mac.do_step("restore_shotcut_settings", "Shotcut", ctx)
    assert (autosave / "Project.mlt").exists()  # the clone's own recovery file survives
    mac._reset_shotcut_settings(ctx, paths.inside_tmp("tmp/shotcut_x"))
    mac.do_step("restore_shotcut_settings", "Shotcut", ctx)
    mac.do_step("restore_shotcut_settings", "Shotcut", ctx)  # a second undo changes nothing
    assert sorted(p.name for p in autosave.iterdir()) == ["Project.mlt"]


async def test_a_failed_shotcut_undo_force_quits_only_shotcut(guest):
    task = TASKS["dense_shotcut_trim_clip"]
    cell = runner.Cell(task, runner.ARM_B, 1, "none", 0)
    ctx = {"run_id": "test", "drift": "none"}
    await guest._prepare_ui(cell, "test", ctx)
    mac = guest.macos
    fake = mac.run

    def restore_fails(argv):
        if argv[:2] == ["defaults", "delete"]:
            raise RuntimeError("defaults delete failed: permission denied")
        return fake(argv)

    mac.run = restore_fails
    await guest._cleanup_ui(cell, ctx)  # undo fails; the runner then force-quits the app
    assert ["kill", "-9", "501", "502"] in fake.commands  # by exact executable, never by name
    assert not any(cmd[0] in ("pkill", "killall") for cmd in fake.commands)
    fake.shotcut = fake.unkillable = True
    with pytest.raises(RuntimeError, match="did not quit"):
        await guest._cleanup_ui(cell, ctx)


def test_a_rewritten_source_clip_fails_the_check(guest):
    """The check compares the export with the clip after the run; a clip rewritten to match a
    wrong export (seconds 6 to 10 as the "source") must not pass."""
    task = TASKS["dense_shotcut_trim_clip"]
    mac = guest.macos
    clip = paths.inside_tmp(task.check["source"])
    mac.do_step("make_video_fixture", {"path": task.check["source"], "seconds": 10}, {})
    mac.run.add_video(paths.inside_tmp(task.check["path"]), 4.033, start=6.0)
    assert not mac.check(task, "", "test")[0]  # the wrong 4 s
    mac.run.add_video(clip, 4.033, start=6.0)
    clip.write_bytes(b"rewritten")  # the clip now holds the same wrong 4 s
    ok, evidence = mac.check(task, "", "test")
    assert not ok and evidence["source_unchanged"] is False


def test_a_run_made_autosave_is_never_kept_as_the_clones_own(guest):
    mac = guest.macos
    autosave = mac.shotcut_support / "autosave"
    kept = mac.shotcut_support / "autosave.handiwork-kept"
    folder = paths.inside_tmp("tmp/shotcut_x")
    ctx = {}
    mac._reset_shotcut_settings(ctx, folder)  # the clone has no autosave folder
    autosave.mkdir(parents=True)
    (autosave / "Untitled.mlt").write_text("<mlt/>")  # Shotcut auto-saved during the run
    mac._reset_shotcut_settings(ctx, folder)  # setup again with the same context
    assert not autosave.exists() and not kept.exists() and ctx["shotcut_autosave"] == "none"
    autosave.mkdir()
    (autosave / "Untitled.mlt").write_text("<mlt/>")
    mac.do_step("restore_shotcut_settings", "Shotcut", ctx)
    assert not autosave.exists() and not kept.exists()


def test_a_windowless_shotcut_launch_is_retried_once(guest, monkeypatch):
    monkeypatch.setattr(GuestMacOS, "shotcut_window_waits", (0.01, 0.01))
    mac, run = guest.macos, guest.macos.run
    opened = {"path": "tmp/shotcut_x/clip.mp4", "export_folder": "tmp/shotcut_x"}
    mac.do_step("make_video_fixture", {"path": "tmp/shotcut_x/clip.mp4", "seconds": 10}, {})
    run.windowless_launches = 1
    mac.do_step("open_in_shotcut", opened, {})  # the second launch shows its window
    assert sum(cmd[0] == "open" for cmd in run.commands) == 2 and mac._shotcut_window_pid() == 502
    run.windowless_launches = 2
    with pytest.raises(RuntimeError, match="no window after 2 launches"):
        mac.do_step("open_in_shotcut", opened, {})
    assert not run.shotcut  # the windowless one was force-quit, not left running
