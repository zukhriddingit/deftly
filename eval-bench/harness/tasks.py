"""Task suite: load `tasks/*.yaml`, validate their structure and enforce the safety rule.

Drift tasks point at a sandbox; their prompt, parameters, targets and expected state come from that
sandbox's spec.json (one source of truth). Native and dense tasks are real-mode only and describe
their setup, deterministic postcondition check and undo with a closed vocabulary of step types,
implemented in harness/macos.py. Order before each real run: `app_running` captures, `setup`,
the other captures, `prepare`, (for run 3) the drift setup. After the run: the drift undo, then `undo`.
Anything outside that vocabulary is rejected at load time, and every
file path must resolve inside eval-bench/tmp.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from drift_sandboxes.model import SANDBOX_NAMES, load_spec, task_prompt
from harness.paths import TASKS_DIR, inside_tmp
from harness.schemas import DRIFT_TYPES

CATEGORIES = ("native", "dense", "drift")
MODES = ("sim", "real")
SAFETY = ("sandbox_only", "read_only", "navigate_only", "creates_in_tmp")

# step type -> description of its argument; the implementation lives in harness/macos.py
STEP_TYPES = {
    "reset_tmp_dir": "path inside eval-bench/tmp; deleted and recreated",
    "remove_tmp_dir": "path inside eval-bench/tmp",
    "write_tmp_file": "{path, text}",
    "make_tmp_pdf": "{path, pages}",
    "open_settings_general": "navigate to the same starting pane",
    "reset_notes_search": "clear the Notes search control",
    "dismiss_first_run": "{process, buttons}; presses these buttons, in order, on the app's welcome sheets",
    "save_folder": "{app, path}; VM: the app's Save/Export sheet opens in this tmp folder; host: nothing",
    "restore_save_folder": "app; VM: restores the app's last-used folder; host: nothing",
    "open_app": "application name",
    "open_in_app": "{app, path}",
    "open_url": "{url, browser?} with url on the local sandbox server",
    "activate_app": "application name",
    "wait_ms": "milliseconds",
    "click_menu_item": "{process, menu, item}; only the View menu",
    "resize_front_window": "{process, w, h}",
    "restore_front_window": "{process}; size captured as front_window_size",
    "close_window_named": "{process, contains}",
    "close_browser_tabs": "{url_contains, browser?}",
    "quit_app_if_launched": "application name; only when the capture says it was not running",
}
# Only an explicitly VM-only definition can use these operations.
VM_STEPS = {
    "appearance",
    "dock_autohide",
    "restore_dock_autohide",
    "plain_text_default",
    "restore_text_default",
    "close_vm_workspace",
    "make_rotation_fixture",
    "make_photo_fixture",
    "set_preference",
    "delete_preference",
    "restore_preference",
    "chrome_pref",
    "quit_vm_app",
    "remove_user_service",
    "make_video_fixture",
    "open_in_shotcut",
    "restore_shotcut_settings",
    "place_front_window",
}
VM_CHECKS = {
    "dark_appearance",
    "dock_autohide",
    "rotated_image",
    "relocated_file",
    "preference_equals",
    "user_key_equivalent",
    "image_size",
    "chrome_pref_equals",
    "automator_service",
    "video_file",
}
# Apps a VM task may quit (closing their windows without saving) before and after a run.
QUITTABLE_APPS = ("Automator", "Shotcut")
# Test clips a VM task may draw (seconds), and the longest fade a video check may ask for.
VIDEO_FIXTURE_SECONDS = (1, 60)
MAX_FADE_SECONDS = 10
# A Quick Action saved in ~/Library/Services/<name>.workflow: a plain name, never a path.
SERVICE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9 _-]{0,59}")
# Preference domains a VM task may set and restore (the clone is discarded after the session).
PREF_DOMAINS = ("com.apple.dock", "com.apple.Preview", "com.apple.screencapture", "com.apple.menuextra.clock")
PREF_TYPES = ("int", "bool", "string")
# Chrome settings a VM task may reset in its session's own profile (dotted paths in Preferences).
CHROME_PREFS = ("download.prompt_for_download",)
CAPTURE_TYPES = ("menu_checked_among", "app_running", "front_window_size")
CHECK_TYPES = (
    "sandbox_state",
    "beacon_state",
    "path_exists",
    "file_equals",
    "front_window_title",
    "menu_item_checked",
    "search_field_value",
)
ALLOWED_MENUS = ("View",)
# Apps whose Save and Export sheets a VM task may point at its tmp folder (preference domains).
SAVE_FOLDER_APPS = {"TextEdit": "com.apple.TextEdit", "Preview": "com.apple.Preview"}
# A fresh account's welcome sheets: only buttons that close them without turning anything on.
FIRST_RUN_BUTTONS = ("Continue", "Not Now", "Cancel", "Skip")
URL_PREFIX = "http://127.0.0.1:18431/"
FORBIDDEN_PROMPT_WORDS = (
    "delete",
    "remove",
    "erase",
    "send",
    "pay",
    "purchase",
    "buy",
    "overwrite",
    "format",
    "empty",
    "rm ",
    "trash",
    "turn off",
    "disable",
    "change the setting",
)


@dataclass
class Task:
    id: str
    category: str
    title: str
    modes: list[str]
    prompt: str
    parameters: dict[str, str]
    max_steps: int
    safety: str
    check: dict[str, Any]
    undo: dict[str, Any]
    setup: list[dict] = field(default_factory=list)
    prepare: list[dict] = field(default_factory=list)
    capture: dict[str, Any] = field(default_factory=dict)
    drift_types: list[str] = field(default_factory=list)
    drift_setup: list[dict] = field(default_factory=list)
    drift_undo: list[dict] = field(default_factory=list)
    app: str | None = None
    bundle_id: str | None = None
    sandbox: str | None = None
    privacy_sensitive: bool = False
    vm_only: bool = False
    # Confirmations the prompt itself asks for; a stand-in user may give them (harness/stand_in.py).
    stand_in_confirms: list[dict] = field(default_factory=list)
    path: Path | None = None

    @property
    def is_sandbox(self) -> bool:
        return self.sandbox is not None


def _step_problems(steps: Any, where: str, vm_only: bool = False) -> list[str]:
    out: list[str] = []
    if not isinstance(steps, list):
        return [f"{where} must be a list"]
    for i, step in enumerate(steps):
        if not isinstance(step, dict) or len(step) != 1:
            out.append(f"{where}[{i}] must be a one-key mapping")
            continue
        ((kind, arg),) = step.items()
        if kind not in STEP_TYPES and not (vm_only and kind in VM_STEPS):
            out.append(f"{where}[{i}]: step type {kind!r} is not allowed")
            continue
        try:
            if kind in ("reset_tmp_dir", "remove_tmp_dir", "make_rotation_fixture"):
                inside_tmp(arg)
            elif kind in ("write_tmp_file", "make_tmp_pdf", "open_in_app"):
                inside_tmp(arg["path"])
            elif kind == "save_folder":
                inside_tmp(arg["path"])
                if arg["app"] not in SAVE_FOLDER_APPS:
                    out.append(f"{where}[{i}]: save_folder only for {sorted(SAVE_FOLDER_APPS)}")
            elif kind == "restore_save_folder" and arg not in SAVE_FOLDER_APPS:
                out.append(f"{where}[{i}]: restore_save_folder only for {sorted(SAVE_FOLDER_APPS)}")
            elif kind in ("set_preference", "delete_preference", "restore_preference"):
                if arg["domain"] not in PREF_DOMAINS or not isinstance(arg["key"], str):
                    out.append(f"{where}[{i}]: {kind} only for {PREF_DOMAINS}")
                if kind == "set_preference" and arg["type"] not in PREF_TYPES:
                    out.append(f"{where}[{i}]: set_preference type must be one of {PREF_TYPES}")
                if arg.get("restart") not in (None, "Dock"):
                    out.append(f"{where}[{i}]: restart may only name the Dock")
            elif kind == "quit_vm_app" and arg not in QUITTABLE_APPS:
                out.append(f"{where}[{i}]: quit_vm_app only for {QUITTABLE_APPS}")
            elif kind == "remove_user_service" and not (
                isinstance(arg, str) and SERVICE_NAME.fullmatch(arg)
            ):
                out.append(f"{where}[{i}]: remove_user_service needs a plain Quick Action name")
            elif kind == "chrome_pref" and (arg["key"] not in CHROME_PREFS or "value" not in arg):
                out.append(f"{where}[{i}]: chrome_pref only for {CHROME_PREFS}")
            elif kind == "make_photo_fixture":
                inside_tmp(arg["path"])
                if not (0 < int(arg["width"]) <= 4000 and 0 < int(arg["height"]) <= 4000):
                    out.append(f"{where}[{i}]: make_photo_fixture size must be 1..4000 pixels")
            elif kind == "make_video_fixture":
                inside_tmp(arg["path"])
                low, high = VIDEO_FIXTURE_SECONDS
                if not (str(arg["path"]).endswith(".mp4") and low <= int(arg["seconds"]) <= high):
                    out.append(f"{where}[{i}]: make_video_fixture draws a {low}..{high} s .mp4 clip")
            elif kind == "open_in_shotcut":
                inside_tmp(arg["path"])
                inside_tmp(arg["export_folder"])
            elif kind == "restore_shotcut_settings" and arg != "Shotcut":
                out.append(f"{where}[{i}]: restore_shotcut_settings takes Shotcut")
            elif kind == "place_front_window" and not (
                isinstance(arg.get("process"), str)
                and arg["process"].strip()
                # type(...) is int: YAML's true is an int to isinstance
                and all(type(arg.get(k)) is int and arg[k] >= 0 for k in ("x", "y"))
                # A size is optional (both or neither): resizing Shotcut's window broke Qt's
                # accessibility frames for its QML panels, so its drift only moves the window.
                and (("w" in arg) == ("h" in arg))
                and all(type(arg[k]) is int and arg[k] > 0 for k in ("w", "h") if k in arg)
            ):
                out.append(
                    f"{where}[{i}]: place_front_window needs a process, whole-point x and y,"
                    " and w and h or neither"
                )
            elif kind == "appearance" and arg not in ("dark", "light"):
                out.append(f"{where}: expected light or dark")
            elif kind == "open_url" and not str(arg["url"]).startswith(URL_PREFIX):
                out.append(f"{where}[{i}]: open_url may only open the local sandbox server ({URL_PREFIX})")
            elif kind == "click_menu_item" and arg.get("menu") not in ALLOWED_MENUS:
                out.append(f"{where}[{i}]: click_menu_item may only use the {ALLOWED_MENUS} menu(s)")
            elif kind == "dismiss_first_run" and (
                not isinstance(arg["buttons"], list)
                or not arg["buttons"]
                or not set(arg["buttons"]) <= set(FIRST_RUN_BUTTONS)
                or not isinstance(arg["process"], str)
            ):
                out.append(f"{where}[{i}]: dismiss_first_run may only press {FIRST_RUN_BUTTONS}")
        except PermissionError as e:
            out.append(f"{where}[{i}]: {e}")
        except (KeyError, TypeError, ValueError, AttributeError):
            out.append(f"{where}[{i}]: malformed argument for {kind}")
    return out


def _confirm_problems(confirms: Any) -> list[str]:
    """Each entry names one step the prompt asks for: a key (Return) or a control label (Replace).
    Only a VM run with --stand-in-confirm acts on them; on this Mac the user presses Space."""
    if confirms is None:
        return []
    if not isinstance(confirms, list) or not confirms:
        return ["stand_in_confirms must be a non-empty list"]
    out = []
    for i, c in enumerate(confirms):
        if (
            not isinstance(c, dict)
            or len(c) != 1
            or next(iter(c)) not in ("key", "label")
            or not isinstance(next(iter(c.values())), str)
            or len(next(iter(c.values())).strip()) < 3
        ):
            out.append(f"stand_in_confirms[{i}] must be {{key: <name>}} or {{label: <control label>}}")
    return out


def validate_raw(raw: dict, stem: str) -> list[str]:
    out: list[str] = []
    for k in ("id", "category", "title", "modes", "safety", "check", "undo"):
        if k not in raw:
            out.append(f"missing {k}")
    if out:
        return out
    vm_only = raw.get("vm_only", False) is True
    if not isinstance(raw.get("vm_only", False), bool):
        out.append("vm_only must be a boolean")
    if vm_only and raw["modes"] != ["real"]:
        out.append("VM tasks require real mode only")
    if raw["id"] != stem:
        out.append(f"id {raw['id']} does not match file name {stem}")
    out += _confirm_problems(raw.get("stand_in_confirms"))
    if raw["category"] not in CATEGORIES:
        out.append(f"category {raw['category']}")
    if not set(raw["modes"]) <= set(MODES) or not raw["modes"]:
        out.append(f"modes {raw['modes']}")
    if raw["safety"] not in SAFETY and not (vm_only and raw["safety"] == "vm_app_state"):
        out.append(f"safety {raw['safety']}")
    chk = raw["check"]
    checks = set(CHECK_TYPES) | VM_CHECKS if vm_only else set(CHECK_TYPES)
    if not isinstance(chk, dict) or chk.get("type") not in checks:
        return [*out, f"check type must be one of {sorted(checks)}"]
    elif chk["type"] in ("path_exists", "file_equals", "relocated_file", "rotated_image", "image_size"):
        try:
            inside_tmp(chk["path"])
            if chk["type"] == "relocated_file" or "source" in chk:
                inside_tmp(chk["source"])
            if chk["type"] == "image_size" and not (int(chk["width"]) > 0 and int(chk["height"]) > 0):
                out.append("check: image_size needs a positive width and height")
        except (KeyError, TypeError, ValueError, PermissionError) as e:
            out.append(f"check: {e}")
    elif chk["type"] == "chrome_pref_equals":
        if chk.get("key") not in CHROME_PREFS or "expected" not in chk:
            out.append(f"check: chrome_pref_equals needs a key in {CHROME_PREFS} and an expected value")
    elif chk["type"] == "video_file":
        try:
            inside_tmp(chk["path"])
            low, high = float(chk["duration"]["min"]), float(chk["duration"]["max"])
            if not 0 < low < high:
                out.append("check: video_file needs 0 < duration min < max")
            fade = chk.get("fade_out")
            if fade is not None:
                if not 0 < float(fade["seconds"]) <= min(MAX_FADE_SECONDS, low / 1.5):
                    out.append("check: video_file fade_out must fit inside the clip (1.5 x its seconds)")
                if not 0 < float(fade.get("tolerance", 0.2)) <= 1:
                    out.append("check: video_file fade_out tolerance must be 0..1 s")
            if not isinstance(chk.get("from_start", False), bool):
                out.append("check: video_file from_start must be a boolean")
            if chk.get("from_start") or fade is not None:
                inside_tmp(chk["source"])  # the clip the export is compared with, frame by frame
        except (KeyError, TypeError, ValueError, PermissionError) as e:
            out.append(f"check: video_file: {e}")
    elif chk["type"] == "automator_service":
        if not (isinstance(chk.get("name"), str) and SERVICE_NAME.fullmatch(chk["name"])):
            out.append("check: automator_service needs a plain Quick Action name")
        if not isinstance(chk.get("action"), str) or not isinstance(chk.get("parameters"), dict):
            out.append("check: automator_service needs an action bundle id and its parameters")
    elif chk["type"] in ("preference_equals", "user_key_equivalent"):
        if chk.get("domain") not in PREF_DOMAINS:
            out.append(f"check: {chk['type']} only for {PREF_DOMAINS}")
        need = ("key", "expected") if chk["type"] == "preference_equals" else ("menu_title", "expected")
        out += [f"check: {chk['type']} needs {k}" for k in need if not isinstance(chk.get(k), str)]
    undo = raw["undo"]
    if not isinstance(undo, dict) or not str(undo.get("description", "")).strip():
        out.append("undo needs a description")
    else:
        if vm_only and not undo.get("steps"):
            out.append("VM tasks require executable undo steps")
        out += _step_problems(undo.get("steps", []), "undo.steps", vm_only)

    if raw["category"] == "drift" or (vm_only and "sandbox" in raw):
        if vm_only and ("app" not in raw or "bundle_id" not in raw):
            out.append("VM sandbox task needs an explicit browser app and bundle_id")
        if not set(raw.get("drift_types", DRIFT_TYPES)) <= set(DRIFT_TYPES):
            out.append("unsupported sandbox drift")
        if raw.get("sandbox") not in SANDBOX_NAMES:
            out.append(f"drift task needs a sandbox in {SANDBOX_NAMES}")
        if chk.get("type") != "sandbox_state":
            out.append("drift tasks are checked with sandbox_state")
        if raw["safety"] != "sandbox_only":
            out.append("drift tasks have safety sandbox_only")
        if "prompt" in raw:
            out.append("drift tasks take their prompt from spec.json; do not repeat it")
    else:
        if raw["modes"] != ["real"]:
            out.append("native and dense tasks run in real mode only")
        if raw["safety"] == "sandbox_only":
            out.append("native and dense tasks must declare read_only, navigate_only or creates_in_tmp")
        for k in ("prompt", "app", "bundle_id", "setup"):
            if k not in raw:
                out.append(f"missing {k}")
        out += _step_problems(raw.get("setup", []), "setup", vm_only)
        out += _step_problems(raw.get("prepare", []), "prepare", vm_only)
        low = str(raw.get("prompt", "")).lower()
        for w in FORBIDDEN_PROMPT_WORDS:
            if vm_only and w in {"overwrite", "turn off", "disable", "change the setting"}:
                continue
            if w in low:
                out.append(
                    f"prompt contains {w!r}; native and dense tasks may only read, navigate or create in tmp"
                )
        for name, cap in (raw.get("capture") or {}).items():
            if not isinstance(cap, dict) or len(cap) != 1 or next(iter(cap)) not in CAPTURE_TYPES:
                out.append(f"capture {name}: must be one of {CAPTURE_TYPES}")
        drift = raw.get("drift")
        if drift is not None:
            if drift.get("type") not in (("moved", "appearance", "popup") if vm_only else ("moved",)):
                out.append("unsupported native/dense drift for this task")
            out += _step_problems(drift.get("setup", []), "drift.setup", vm_only)
            out += _step_problems(drift.get("undo", []), "drift.undo", vm_only)
    return out


def load_task(path: Path) -> Task:
    raw = yaml.safe_load(path.read_text())
    problems = validate_raw(raw, path.stem)
    if problems:
        raise ValueError(f"{path.name}: " + "; ".join(problems))
    common = dict(
        id=raw["id"],
        category=raw["category"],
        title=raw["title"],
        modes=list(raw["modes"]),
        max_steps=int(raw.get("max_steps", 12)),
        safety=raw["safety"],
        check=dict(raw["check"]),
        undo=dict(raw["undo"]),
        path=path,
        vm_only=raw.get("vm_only", False),
        privacy_sensitive=bool(raw.get("privacy_sensitive", False)),
        stand_in_confirms=[dict(c) for c in raw.get("stand_in_confirms") or []],
    )
    if "sandbox" in raw and (raw["category"] == "drift" or common["vm_only"]):
        spec = load_spec(raw["sandbox"])
        if spec["task_id"] != raw["id"] and not common["vm_only"]:
            raise ValueError(f"{path.name}: spec task_id {spec['task_id']} != {raw['id']}")
        return Task(
            **common,
            prompt=task_prompt(spec),
            parameters=dict(spec.get("parameters", {})),
            drift_types=list(raw.get("drift_types", DRIFT_TYPES)),
            sandbox=raw["sandbox"],
            app=raw.get("app", "Google Chrome"),
            bundle_id=raw.get("bundle_id", "com.google.Chrome"),
        )
    drift = raw.get("drift") or {}
    return Task(
        **common,
        prompt=raw["prompt"].replace("{eval_tmp}", str(inside_tmp("tmp")))
        if common["vm_only"]
        else raw["prompt"],
        parameters={k: str(v) for k, v in (raw.get("parameters") or {}).items()},
        setup=list(raw.get("setup") or []),
        prepare=list(raw.get("prepare") or []),
        capture=dict(raw.get("capture") or {}),
        drift_types=[drift["type"]] if drift else [],
        drift_setup=list(drift.get("setup", [])),
        drift_undo=list(drift.get("undo", [])),
        app=raw["app"],
        bundle_id=raw["bundle_id"],
    )


def load_tasks(directory: Path = TASKS_DIR) -> list[Task]:
    tasks = [load_task(p) for p in sorted(directory.glob("*.yaml"))]
    ids = [t.id for t in tasks]
    if len(set(ids)) != len(ids):
        raise ValueError("duplicate task ids")
    return tasks


def select_tasks(
    tasks: list[Task],
    mode: str,
    ids: list[str] | None = None,
    categories: list[str] | None = None,
    allow_personal_apps: bool = False,
    vm: bool = False,
) -> tuple[list[Task], list[str]]:
    """Tasks runnable in `mode`, plus a list of human-readable reasons for the ones left out."""
    chosen, skipped = [], []
    for t in tasks:
        if ids and t.id not in ids:
            continue
        if categories and t.category not in categories:
            continue
        if t.vm_only and not vm:
            skipped.append(f"{t.id}: requires --vm (disposable macOS guest)")
            continue
        if mode not in t.modes:
            skipped.append(f"{t.id}: not runnable in {mode} mode")
            continue
        if mode == "real" and t.privacy_sensitive and not (allow_personal_apps or vm):
            skipped.append(f"{t.id}: shows personal data ({t.app}); pass --allow-personal-apps to include it")
            continue
        chosen.append(t)
    return chosen, skipped
