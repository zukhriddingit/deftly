"""Setup fixes found in the VM on macOS 26: welcome sheets, Notes' search field, Calendar's
menu names, TextEdit's save folder and a browser window that fits the guest screen."""

import yaml

from harness import paths
from harness.macos import MacOS
from harness.tasks import load_tasks, validate_raw
from harness.vm_macos import GuestMacOS

TASKS = {task.id: task for task in load_tasks()}


class Recorder:
    def __init__(self, answers=None):
        self.commands = []
        self.answers = answers or {}

    def __call__(self, argv):
        self.commands.append(argv)
        for needle, answer in self.answers.items():
            if needle in argv[-1]:
                return answer
        return ""


def test_welcome_sheets_are_closed_with_named_buttons_only():
    rec = Recorder({'click button "Continue"': "pressed", 'click button "Cancel"': "none"})
    MacOS(run=rec).do_step("dismiss_first_run", {"process": "Notes", "buttons": ["Continue", "Cancel"]}, {})
    scripts = [c[-1] for c in rec.commands]
    assert len(scripts) == 2
    assert 'click button "Continue" of sheet 1 of w' in scripts[0]
    assert 'click button "Cancel" of sheet 1 of w' in scripts[1]
    assert "repeat 5 times" in scripts[0]  # 1 s for the first sheet
    assert "repeat 15 times" in scripts[1]  # 3 s once a sheet was closed: the next follows it
    assert all('tell process "Notes"' in s for s in scripts)

    raw = yaml.safe_load(TASKS["native_notes_search"].path.read_text())
    assert not validate_raw(raw, "native_notes_search")
    raw["setup"].append({"dismiss_first_run": {"process": "Notes", "buttons": ["Allow"]}})
    assert any("dismiss_first_run may only press" in p for p in validate_raw(raw, "native_notes_search"))


def test_notes_search_is_found_without_entire_contents():
    # macOS 26 returns an empty `entire contents` for a Notes window; the check walks the tree.
    rec = Recorder({"searchFields": "true"})
    mac = MacOS(run=rec)
    assert mac.search_field_has("Notes", "HANDIWORK_BENCH_7731")
    script = rec.commands[-1][-1]
    assert "entire contents" not in script
    assert 'subrole of el is "AXSearchField" and role of el is "AXTextField"' in script
    assert '"HANDIWORK_BENCH_7731"' in script
    mac.do_step("reset_notes_search", True, {})
    reset = rec.commands[-1][-1]
    assert 'set value of f to ""' in reset and "entire contents" not in reset
    assert "Note Body" not in reset  # only search fields are ever changed


def test_calendar_uses_the_macos_26_view_names():
    task = TASKS["native_calendar_month_view"]
    assert task.check["item"] == "By Month"
    views = task.capture["previous_view"]["menu_checked_among"]["items"]
    assert views == ["By Day", "By Week", "By Month", "By Year"]
    assert {"click_menu_item": {"process": "Calendar", "menu": "View", "item": "By Day"}} in task.prepare


def test_textedit_and_preview_sheets_start_in_the_task_folder_and_are_restored():
    commands = []
    prefs = {}

    def run(argv):
        commands.append(argv)
        if argv[:2] == ["defaults", "read"]:
            if argv[3] not in prefs:
                raise RuntimeError("The domain/default pair does not exist")
            return prefs[argv[3]]
        if argv[:2] == ["defaults", "write"]:
            prefs[argv[3]] = argv[-1]
        if argv[:2] == ["defaults", "delete"]:
            prefs.pop(argv[3], None)
        return ""

    guest = GuestMacOS(run=run)
    ctx = {}
    guest.do_step("save_folder", {"app": "TextEdit", "path": "tmp/textedit_task"}, ctx)
    assert prefs["NSNavLastRootDirectory"] == str(paths.inside_tmp("tmp/textedit_task"))
    guest.do_step("restore_save_folder", "TextEdit", ctx)
    assert "NSNavLastRootDirectory" not in prefs  # it did not exist before the task
    task = TASKS["native_textedit_save_plain"]
    assert {"save_folder": {"app": "TextEdit", "path": "tmp/textedit_task"}} in task.setup
    assert {"restore_save_folder": "TextEdit"} in task.undo["steps"]
    assert "{eval_tmp}" not in task.prompt and "tide.txt in the textedit_task" in task.prompt

    # A folder that was set before the task comes back as a string, in the app's own domain.
    commands.clear()
    prefs["NSNavLastRootDirectory"] = "/Users/admin/Documents"
    guest.do_step("save_folder", {"app": "Preview", "path": "tmp/preview_task"}, ctx)
    guest.do_step("restore_save_folder", "Preview", ctx)
    writes = [c for c in commands if c[:2] == ["defaults", "write"]]
    assert writes[0][2] == writes[1][2] == "com.apple.Preview"
    assert writes[1][-2:] == ["-string", "/Users/admin/Documents"]
    preview = TASKS["native_preview_export_png"]
    assert not preview.vm_only
    assert {"save_folder": {"app": "Preview", "path": "tmp/preview_task"}} in preview.setup
    host = Recorder()
    MacOS(run=host).do_step("save_folder", {"app": "Preview", "path": "tmp/preview_task"}, {})
    assert not host.commands  # this Mac's own Preview preference is never touched
    assert {"restore_save_folder": "Preview"} in preview.undo["steps"]

    raw = yaml.safe_load(preview.path.read_text())
    raw["setup"].append({"save_folder": {"app": "Finder", "path": "tmp/preview_task"}})
    raw["setup"].append({"save_folder": {"app": "Preview", "path": "../outside"}})
    problems = validate_raw(raw, "native_preview_export_png")
    assert any("save_folder only for" in p for p in problems) and any("setup[" in p for p in problems)


def test_guest_visible_frame_is_top_left_points():
    guest = GuestMacOS(run=lambda argv: "0,30,1024,678\n")
    assert guest.visible_frame() == (0, 30, 1024, 678)


def test_preview_undo_closes_every_scratch_window_in_the_guest():
    # An agent's File > Duplicate leaves "sample copy" documents (often with a Save sheet) behind;
    # the next run must not start on them. On this Mac only the task's own window is closed.
    rec = Recorder({"exists process": "true", "is running": "true"})
    guest = GuestMacOS(run=rec)
    guest.app_running = lambda process: True
    guest.do_step("close_window_named", {"process": "Preview", "contains": "sample"}, {})
    script = rec.commands[-1][-1]
    assert 'keystroke "w" using command down' in script and "key code 51 using command down" in script
    host = Recorder()
    MacOS(run=host).do_step("close_window_named", {"process": "Preview", "contains": "sample"}, {})
    assert 'whose name contains "sample"' in host.commands[-1][-1]


def test_preview_panels_are_closed_after_a_run_and_when_preview_opens(monkeypatch):
    """sheetfix-2: an Adjust Color panel an arm A run opened survived Cmd+W and covered the next
    run's Adjust Size sheet. Undo and the next open both close floating panels by their buttons."""
    monkeypatch.setattr("harness.vm_macos.time.sleep", lambda _: None)
    rec = Recorder({"exists process": "true", "is running": "true"})
    guest = GuestMacOS(run=rec)
    guest.app_running = lambda process: True
    guest.do_step("close_window_named", {"process": "Preview", "contains": "photo"}, {})
    undo = rec.commands[-1][-1]
    assert undo.index('"AXFloatingWindow"') < undo.index('keystroke "w" using command down')
    # fix38-check-1, checked in a VM clone: Adjust Color is a *system* floating window, which the
    # sheetfix-2 version of this step never closed.
    assert undo.index('"AXSystemFloatingWindow"') < undo.index('keystroke "w" using command down')
    rec.commands.clear()
    guest.do_step("open_in_app", {"app": "Preview", "path": "tmp/preview_resize/photo.png"}, {})
    assert rec.commands[0][:3] == ["open", "-a", "Preview"]
    assert sum('"AXCloseButton"' in c[-1] for c in rec.commands if c[0] == "osascript") == 2


def test_opening_an_app_that_was_just_force_quit_is_retried(monkeypatch):
    monkeypatch.setattr("harness.macos.time.sleep", lambda s: None)
    calls = []

    def run(argv):
        calls.append(argv)
        if len(calls) < 3:
            raise RuntimeError("open failed (1): _LSOpenURLsWithCompletionHandler() failed with error -600.")
        return ""

    MacOS(run=run).do_step("open_settings_general", None, {})
    assert len(calls) == 3


def test_other_open_failures_are_not_retried(monkeypatch):
    monkeypatch.setattr("harness.macos.time.sleep", lambda s: None)
    calls = []

    def run(argv):
        calls.append(argv)
        raise RuntimeError("open failed (1): Unable to find application named 'Nope'")

    import pytest

    with pytest.raises(RuntimeError):
        MacOS(run=run).do_step("open_app", "Nope", {})
    assert len(calls) == 1


def test_a_running_app_is_quit_before_its_save_folder_is_set(monkeypatch):
    """The folder preference is read at launch, so a running app is quit before it is written."""
    monkeypatch.setattr("harness.vm_macos.time.sleep", lambda _: None)
    commands, running = [], iter(["true", "true", "false"])

    def run(argv):
        commands.append(argv)
        script = argv[-1] if argv[0] == "osascript" else ""
        if "name of processes" in script:
            return next(running, "false")
        if argv[:2] == ["defaults", "read"]:
            raise RuntimeError("The domain/default pair does not exist")
        return ""

    guest = GuestMacOS(run=run)
    monkeypatch.setattr(guest, "_close_workspace", lambda process: commands.append(["close", process]))
    guest.do_step("save_folder", {"app": "Preview", "path": "tmp/preview_task"}, {})
    quit_at = next(i for i, c in enumerate(commands) if c[0] == "osascript" and 'keystroke "q"' in c[-1])
    write_at = next(i for i, c in enumerate(commands) if c[:2] == ["defaults", "write"])
    assert ["close", "Preview"] in commands[:quit_at] and quit_at < write_at
    assert not any(c[0] == "pkill" for c in commands)  # it quit on its own


def test_an_app_that_has_not_run_yet_is_launched_once_before_its_save_folder_is_set(monkeypatch):
    """full-haiku-24 and -25: the session's first Preview export opened in Documents; every later
    one, after Preview had run once, opened in the task folder."""
    monkeypatch.setattr("harness.vm_macos.time.sleep", lambda _: None)
    commands, state = [], {"running": False}

    def run(argv):
        commands.append(argv)
        script = argv[-1] if argv[0] == "osascript" else ""
        if argv[:2] == ["open", "-g"]:
            state["running"] = True
        if 'keystroke "q"' in script:
            state["running"] = False
        if "name of processes" in script:
            return "true" if state["running"] else "false"
        if argv[:2] == ["defaults", "read"]:
            raise RuntimeError("The domain/default pair does not exist")
        return ""

    guest = GuestMacOS(run=run)
    monkeypatch.setattr(guest, "_close_workspace", lambda process: commands.append(["close", process]))
    for _ in range(2):
        guest.do_step("save_folder", {"app": "Preview", "path": "tmp/preview_task"}, {})
    launches = [i for i, c in enumerate(commands) if c[:2] == ["open", "-g"]]
    quits = [i for i, c in enumerate(commands) if c[0] == "osascript" and 'keystroke "q"' in c[-1]]
    writes = [i for i, c in enumerate(commands) if c[:2] == ["defaults", "write"]]
    assert len(launches) == 1 and launches[0] < quits[0] < writes[0]  # launched once per session
    assert len(writes) == 2 and not state["running"]


def test_vs_code_starts_with_its_editor_exposed_to_accessibility(monkeypatch, tmp_path):
    """fixes-haiku-33, VS Code edit JSON, arm C: the editor's tree held only "The editor is not
    accessible at this time", so the learning run's clicks compiled without selectors."""
    import json

    from harness import vm_macos

    monkeypatch.setattr(vm_macos.tempfile, "gettempdir", lambda: str(tmp_path))
    settings = tmp_path / "handiwork-vscode-profile" / "User" / "settings.json"
    settings.parent.mkdir(parents=True)
    settings.write_text(json.dumps({"files.autoSave": "off"}))
    started = []
    guest = GuestMacOS(run=lambda argv: "")
    monkeypatch.setattr(guest, "spawn", lambda argv: started.append(json.loads(settings.read_text())))
    monkeypatch.setattr(guest, "_ui", lambda process, script: "1")
    guest.open_vscode(tmp_path / "survey.json")
    assert started == [{"files.autoSave": "off", "editor.accessibilitySupport": "on"}]


def test_vs_code_undo_closes_its_editors_before_its_window():
    """fixes-haiku-34: Quick Open's undo clicked the window's close button, VS Code kept the
    window's editors, and arm B's next setup started with target_module.py open (skipped)."""
    rec = Recorder({"exists process": "true", "is running": "true"})
    guest = GuestMacOS(run=rec)
    guest.app_running = lambda process: True
    guest.do_step("close_window_named", {"process": "Code", "contains": "vscode_nav"}, {})
    assert 'keystroke "w" using command down' in rec.commands[-1][-1]


def test_an_app_that_quits_with_its_last_window_is_closed():
    """full-haiku-49: System Settings quits when its last window closes, and the closing script then
    could not find the process: 60 undos reported failure. Only an app still open has failed."""
    import pytest

    def fails(argv):
        raise RuntimeError('osascript failed (1): Can’t get process "System Settings". (-1728)')

    for running, raised in (([True, False], False), ([True, True], True)):
        guest = GuestMacOS(run=fails)
        answers = iter(running)
        guest.app_running = lambda process, answers=answers: next(answers)
        if raised:
            with pytest.raises(RuntimeError):
                guest.do_step("close_vm_workspace", "System Settings", {})
        else:
            guest.do_step("close_vm_workspace", "System Settings", {})
