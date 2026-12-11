"""GUI-only tasks added for the demo: System Settings hot corners and app shortcuts, Preview resize,
a Chrome setting and an Automator Quick Action. Their setup, check and undo pieces, without a VM."""

import json
import plistlib

import yaml

from harness.tasks import load_tasks, validate_raw
from harness.vm_macos import (
    GuestMacOS,
    parse_key_equivalents,
    photo_fixture,
    read_dotted,
    same_shortcut,
    set_dotted,
)

TASKS = {task.id: task for task in load_tasks()}
NEW = (
    "native_settings_hot_corner",
    "native_settings_app_shortcut",
    "native_preview_resize",
    "dense_chrome_download_prompt",
    "native_settings_clock_seconds",
    "native_settings_dock_recents",
    "native_automator_quick_action",
)


class Defaults:
    """A stand-in for `defaults` and the other commands the guest harness runs."""

    def __init__(self, prefs=None):
        self.prefs = dict(prefs or {})  # (domain, key) -> (type, value)
        self.commands = []

    def __call__(self, argv):
        self.commands.append(argv)
        if argv[:2] == ["defaults", "read"]:
            hit = self.prefs.get((argv[2], argv[3]))
            if hit is None:
                raise RuntimeError(f"The domain/default pair of ({argv[2]}, {argv[3]}) does not exist")
            return hit[1]
        if argv[:2] == ["defaults", "read-type"]:
            return "Type is " + self.prefs[(argv[2], argv[3])][0]
        if argv[:2] == ["defaults", "write"]:
            kind = {"-int": "integer", "-bool": "boolean", "-string": "string"}.get(argv[4], "dictionary")
            value = argv[5] if len(argv) > 5 else argv[4]
            self.prefs[(argv[2], argv[3])] = (kind, value)
        if argv[:2] == ["defaults", "delete"]:
            self.prefs.pop((argv[2], argv[3]), None)
        return ""


def test_new_tasks_validate():
    for task_id in NEW:
        raw = yaml.safe_load(TASKS[task_id].path.read_text())
        assert not validate_raw(raw, task_id), task_id


def test_preferences_outside_the_allowed_domains_are_refused():
    raw = yaml.safe_load(TASKS["native_settings_hot_corner"].path.read_text())
    bad = {"domain": "com.apple.security", "key": "x", "type": "int", "value": 1}
    raw["setup"].insert(0, {"set_preference": bad})
    assert any("set_preference only for" in p for p in validate_raw(raw, "native_settings_hot_corner"))
    raw = yaml.safe_load(TASKS["native_settings_hot_corner"].path.read_text())
    raw["check"]["domain"] = "-g"
    assert any("preference_equals only for" in p for p in validate_raw(raw, "native_settings_hot_corner"))


def test_hot_corner_setup_and_undo_restore_the_clones_own_values():
    run = Defaults({("com.apple.dock", "wvous-br-corner"): ("integer", "14\n")})
    guest = GuestMacOS(run=run)
    ctx = {}
    task = TASKS["native_settings_hot_corner"]
    for step in task.setup[:2]:
        guest.do_steps([step], ctx)
    assert run.prefs[("com.apple.dock", "wvous-br-corner")] == ("integer", "1")
    assert run.prefs[("com.apple.dock", "wvous-br-modifier")] == ("integer", "0")
    assert ["killall", "Dock"] in run.commands
    run.prefs[("com.apple.dock", "wvous-br-corner")] = ("integer", "13")  # the agent's change
    for step in task.undo["steps"][1:]:
        guest.do_steps([step], ctx)
    assert run.prefs[("com.apple.dock", "wvous-br-corner")] == ("integer", "14")
    assert ("com.apple.dock", "wvous-br-modifier") not in run.prefs  # was unset before the task


def test_hot_corner_check_reads_the_dock_preference():
    run = Defaults({("com.apple.dock", "wvous-br-corner"): ("integer", "13\n")})
    guest = GuestMacOS(run=run)
    guest.pref_settle_s = 0
    ok, detail = guest.check(TASKS["native_settings_hot_corner"], None, "r")
    assert ok and detail["value"].strip() == "13"
    run.prefs[("com.apple.dock", "wvous-br-corner")] = ("integer", "14\n")
    assert not guest.check(TASKS["native_settings_hot_corner"], None, "r")[0]


def test_app_shortcuts_are_parsed_and_compared_by_modifiers_and_key():
    text = '{\n    "Flip Horizontal" = "^~j";\n    Rotate = "@r";\n}\n'
    shortcuts = parse_key_equivalents(text)
    assert shortcuts == {"Flip Horizontal": "^~j", "Rotate": "@r"}
    assert same_shortcut("^~j", "~^J")
    assert not same_shortcut("^j", "^~j")
    assert not same_shortcut(None, "^~j")

    run = Defaults({("com.apple.Preview", "NSUserKeyEquivalents"): ("dictionary", text)})
    guest = GuestMacOS(run=run)
    guest.pref_settle_s = 0
    assert guest.check(TASKS["native_settings_app_shortcut"], None, "r")[0]
    run.prefs.pop(("com.apple.Preview", "NSUserKeyEquivalents"))
    assert not guest.check(TASKS["native_settings_app_shortcut"], None, "r")[0]


def test_app_shortcut_undo_restores_a_dictionary_it_deleted():
    text = '{\n    Rotate = "@r";\n}\n'
    run = Defaults({("com.apple.Preview", "NSUserKeyEquivalents"): ("dictionary", text)})
    guest = GuestMacOS(run=run)
    ctx = {}
    guest.do_steps(TASKS["native_settings_app_shortcut"].setup[:1], ctx)
    assert ("com.apple.Preview", "NSUserKeyEquivalents") not in run.prefs
    guest.do_steps(TASKS["native_settings_app_shortcut"].undo["steps"][1:], ctx)
    assert run.prefs[("com.apple.Preview", "NSUserKeyEquivalents")][1] == text


def test_resize_check_wants_the_exact_size_and_png(tmp_path, monkeypatch):
    import harness.vm_macos as vm

    monkeypatch.setattr(vm, "inside_tmp", lambda p: tmp_path / p)
    (tmp_path / "tmp/preview_resize").mkdir(parents=True)
    guest = GuestMacOS(run=Defaults())
    task = TASKS["native_preview_resize"]
    assert guest.check(task, None, "r") == (False, {"exists": False})
    photo_fixture(800, 600).save(tmp_path / "tmp/preview_resize/photo_800.png")
    assert guest.check(task, None, "r")[0]
    photo_fixture(800, 640).save(tmp_path / "tmp/preview_resize/photo_800.png")
    assert not guest.check(task, None, "r")[0]
    photo_fixture(800, 600).save(tmp_path / "tmp/preview_resize/photo_800.png", format="JPEG")
    assert not guest.check(task, None, "r")[0]


def test_chrome_preference_paths(tmp_path):
    data = {}
    set_dotted(data, "download.prompt_for_download", False)
    assert data == {"download": {"prompt_for_download": False}}
    prefs = tmp_path / "Preferences"
    prefs.write_text(json.dumps(data))
    assert read_dotted(prefs, "download.prompt_for_download") is False
    assert read_dotted(prefs, "download.default_directory") is None
    assert read_dotted(tmp_path / "missing", "download.prompt_for_download") is None


def test_chrome_setup_leaves_a_profile_chrome_has_not_started(tmp_path):
    run = Defaults()
    guest = GuestMacOS(run=run, profile_dir=str(tmp_path))
    guest.do_steps(TASKS["dense_chrome_download_prompt"].setup[:1], {})
    assert not (tmp_path / "Default").exists()
    assert not any(cmd[0] == "pkill" for cmd in run.commands)


def test_chrome_setup_quits_chrome_then_resets_the_setting(tmp_path):
    run = Defaults()
    guest = GuestMacOS(run=run, profile_dir=str(tmp_path))
    guest.app_running = lambda app: False
    prefs = tmp_path / "Default" / "Preferences"
    prefs.parent.mkdir()
    prefs.write_text(json.dumps({"download": {"prompt_for_download": True}, "other": 1}))
    guest.do_steps(TASKS["dense_chrome_download_prompt"].setup[:1], {})
    assert json.loads(prefs.read_text()) == {"download": {"prompt_for_download": False}, "other": 1}


def test_window_size_waits_for_a_slow_first_window(monkeypatch):
    monkeypatch.setattr("time.sleep", lambda _: None)
    answers = iter(["error", "error", "800, 600"])

    def run(argv):
        a = next(answers)
        if a == "error":
            raise RuntimeError(
                'osascript failed (1): Can’t get window 1 of process "Preview". Invalid index. (-1719)'
            )
        return a

    assert GuestMacOS(run=run).front_window_size("Preview") == (800, 600)


def test_chrome_check_never_quits_chrome(tmp_path):
    run = Defaults()
    guest = GuestMacOS(run=run, profile_dir=str(tmp_path))
    guest.pref_settle_s = 0
    prefs = tmp_path / "Default" / "Preferences"
    prefs.parent.mkdir()
    prefs.write_text(json.dumps({"download": {"prompt_for_download": False}}))
    assert not guest.check(TASKS["dense_chrome_download_prompt"], None, "r")[0]
    assert not any(cmd[0] == "pkill" for cmd in run.commands)


# The parts of a Quick Action Automator 2.10 saved in a clone (macOS 26.6) that the check reads.
def save_quick_action(services, name, image_type="JPEG", app="com.apple.finder"):
    contents = services / f"{name}.workflow" / "Contents"
    contents.mkdir(parents=True)
    doc = {
        "actions": [
            {
                "action": {
                    "BundleIdentifier": "com.apple.Automator.ChangeImageType",
                    "ActionName": "Change Type of Images",
                    "ActionParameters": {"imageType": image_type},
                }
            }
        ],
        "workflowMetaData": {
            "serviceInputTypeIdentifier": "com.apple.Automator.fileSystemObject.image",
            "workflowTypeIdentifier": "com.apple.Automator.servicesMenu",
        },
    }
    if app:  # "any application" stores no application
        doc["workflowMetaData"]["serviceApplicationBundleID"] = app
    (contents / "document.wflow").write_bytes(plistlib.dumps(doc))


def test_quick_action_check_reads_the_saved_workflow(tmp_path):
    guest = GuestMacOS(run=Defaults())
    guest.services_dir = tmp_path
    guest.pref_settle_s = 0
    task = TASKS["native_automator_quick_action"]
    ok, details = guest.check(task, None, "r")
    assert not ok and details["exists"] is False
    save_quick_action(tmp_path, "Convert to JPEG")
    ok, details = guest.check(task, None, "r")
    assert ok and details["workflow"]["actions"][0]["parameters"] == {"imageType": "JPEG"}
    json.dumps(details)  # the details go into the session's JSON


def test_quick_action_check_wants_jpeg_in_finder(tmp_path):
    guest = GuestMacOS(run=Defaults())
    guest.pref_settle_s = 0
    task = TASKS["native_automator_quick_action"]
    for name, kwargs in (("png", {"image_type": "PNG"}), ("any", {"app": None})):
        guest.services_dir = tmp_path / name
        save_quick_action(guest.services_dir, "Convert to JPEG", **kwargs)
        assert not guest.check(task, None, "r")[0], name
    guest.services_dir = tmp_path / "other-name"
    save_quick_action(guest.services_dir, "Make JPEG")
    assert not guest.check(task, None, "r")[0]


def test_quick_action_undo_removes_only_that_bundle(tmp_path):
    run = Defaults()
    guest = GuestMacOS(run=run)
    guest.services_dir = tmp_path
    guest.app_running = lambda app: False
    save_quick_action(tmp_path, "Convert to JPEG")
    save_quick_action(tmp_path, "Keep Me")
    guest.do_steps(TASKS["native_automator_quick_action"].undo["steps"], {})
    assert sorted(p.name for p in tmp_path.iterdir()) == ["Keep Me.workflow"]
    assert ["/System/Library/CoreServices/pbs", "-flush"] in run.commands
    guest.do_steps(TASKS["native_automator_quick_action"].undo["steps"], {})  # nothing left: no error


def test_quick_action_steps_refuse_paths_and_other_apps():
    raw = yaml.safe_load(TASKS["native_automator_quick_action"].path.read_text())
    raw["undo"]["steps"] = [{"remove_user_service": "../Preferences"}, {"quit_vm_app": "Finder"}]
    problems = validate_raw(raw, "native_automator_quick_action")
    assert any("remove_user_service needs a plain" in p for p in problems)
    assert any("quit_vm_app only for" in p for p in problems)
    raw = yaml.safe_load(TASKS["native_automator_quick_action"].path.read_text())
    raw["check"]["name"] = "a/b"
    problems = validate_raw(raw, "native_automator_quick_action")
    assert any("automator_service needs a plain" in p for p in problems)


def test_preview_resize_starts_on_inches_and_undo_restores_the_clones_unit():
    """full-haiku-35: Preview keeps the Adjust Size unit (`PVImageSizeSizeUnit`, 5 = pixels), so
    arm B started on the pixels arm C's learning run had chosen. Every run now starts as a fresh
    account does (no key: inches), even if Preview writes the old unit back while save_folder
    quits it, and undo restores the clone's own value."""
    key = ("com.apple.Preview", "PVImageSizeSizeUnit")
    task = TASKS["native_preview_resize"]
    kinds = [next(iter(s)) for s in task.setup]
    at = [i for i, k in enumerate(kinds) if k == "delete_preference"]
    assert at == [0, kinds.index("open_in_app") - 1] and at[0] < kinds.index("save_folder") < at[1]
    prefs = [task.setup[i] for i in at]
    for before in (("integer", "5\n"), None):
        run = Defaults({key: before} if before else {})
        guest = GuestMacOS(run=run)
        ctx = {}
        guest.do_steps([prefs[0]], ctx)
        run.prefs[key] = ("integer", "5")  # Preview, quit by save_folder, writes pixels back
        guest.do_steps([prefs[1]], ctx)
        assert key not in run.prefs  # the run starts on inches
        run.prefs[key] = ("integer", "1")  # the agent's Adjust Size sheet
        guest.do_steps([task.undo["steps"][-1]], ctx)
        if before:
            assert run.prefs[key][1].strip() == "5"
        else:
            assert key not in run.prefs
