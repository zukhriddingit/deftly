"""The task suite: structure, safety rule, and the real-mode commands it would issue (nothing executes)."""

from __future__ import annotations

from collections import Counter

import pytest
import yaml

from harness.macos import MacOS
from harness.paths import TASKS_DIR, TMP_ROOT, inside_tmp
from harness.tasks import load_tasks, select_tasks, validate_raw


@pytest.fixture(scope="module")
def tasks():
    return load_tasks()


def test_original_suite_five_per_category(tasks):
    tasks = [t for t in tasks if not t.vm_only]
    assert len(tasks) == 15
    assert Counter(t.category for t in tasks) == {"native": 5, "dense": 5, "drift": 5}
    assert {t.app for t in tasks if t.category == "native"} == {
        "Finder",
        "Preview",
        "System Settings",
        "Notes",
        "Calendar",
    }
    dense_apps = {t.app for t in tasks if t.category == "dense"}
    assert {"Visual Studio Code", "Cursor", "Google Chrome"} <= dense_apps


def test_drift_tasks_run_in_both_modes_others_only_real(tasks):
    for t in tasks:
        assert t.modes == (["sim", "real"] if t.category == "drift" else ["real"]), t.id
    sim, skipped = select_tasks(tasks, "sim")
    assert {t.category for t in sim} == {"drift"} and len(sim) == 5 and len(skipped) == len(tasks) - len(sim)


def test_personal_apps_need_opt_in(tasks):
    real, skipped = select_tasks(tasks, "real")
    assert {t.id for t in tasks if t.privacy_sensitive} == {
        "native_notes_search",
        "native_calendar_month_view",
    }
    assert not any(t.privacy_sensitive for t in real) and len(skipped) == len(tasks) - 13
    real_all, _ = select_tasks(tasks, "real", allow_personal_apps=True)
    assert len(real_all) == 15


def test_every_task_has_a_check_and_an_undo(tasks):
    for t in tasks:
        assert t.check["type"]
        assert t.undo["description"].strip()


def test_tmp_guard():
    assert inside_tmp("tmp/x/y") == (TMP_ROOT / "x" / "y").resolve()
    for bad in ("../secrets", "tmp/../runner.py", "/Users", "~/Documents", "tmp/../../shared"):
        with pytest.raises(PermissionError):
            inside_tmp(bad)


def _raw(task_id: str) -> dict:
    return yaml.safe_load((TASKS_DIR / f"{task_id}.yaml").read_text())


@pytest.mark.parametrize(
    "mutation,message",
    [
        (lambda r: r["setup"].append({"run_shell": "rm -rf ~"}), "not allowed"),
        (lambda r: r["setup"].append({"reset_tmp_dir": "../../"}), "refusing"),
        (lambda r: r["setup"].append({"open_url": {"url": "https://example.com"}}), "local sandbox"),
        (
            lambda r: r["setup"].append(
                {"click_menu_item": {"process": "Finder", "menu": "File", "item": "Move to Trash"}}
            ),
            "View",
        ),
        (lambda r: r.update(prompt="Delete every file in this folder"), "delete"),
        (lambda r: r.update(check={"type": "path_exists", "path": "/etc/hosts"}), "refusing"),
        (lambda r: r.update(undo={"description": ""}), "undo"),
        (lambda r: r.update(modes=["sim", "real"]), "real mode only"),
    ],
)
def test_safety_rule_is_enforced(mutation, message):
    raw = _raw("native_finder_new_folder")
    mutation(raw)
    problems = validate_raw(raw, "native_finder_new_folder")
    assert any(message in p for p in problems), problems


def test_drift_tasks_take_prompt_from_spec():
    raw = _raw("sandbox_exporter_export_csv")
    raw["prompt"] = "something else"
    assert any("spec.json" in p for p in validate_raw(raw, raw["id"]))


class Recorder:
    def __init__(self, answers: dict[str, str] | None = None):
        self.cmds: list[list[str]] = []
        self.answers = answers or {}

    def __call__(self, cmd: list[str]) -> str:
        self.cmds.append(cmd)
        joined = " ".join(cmd)
        for needle, answer in self.answers.items():
            if needle in joined:
                return answer
        return ""


def test_real_mode_commands_are_built_but_not_run(tasks, tmp_path, monkeypatch):
    """Drive the Finder task's setup, drift, check and undo with a recorder: only tmp is touched on disk."""
    t = next(t for t in tasks if t.id == "native_finder_new_folder")
    rec = Recorder({"get size of front window": "1000, 700", "(name of processes)": "true"})
    mac = MacOS(run=rec)
    monkeypatch.setattr("time.sleep", lambda s: None)
    ctx = {"run_id": "r1", "drift": "moved"}
    ctx.update(mac.capture(t, early=True))
    mac.do_steps(t.setup, ctx)
    ctx.update(mac.capture(t, early=False))
    assert ctx["front_window_size"] == (1000, 700)
    mac.do_steps(t.drift_setup, ctx)
    folder = TMP_ROOT / "finder_task"
    assert (folder / "readme.txt").exists()
    ok, _ = mac.check(t, "http://127.0.0.1:18431", "r1")
    assert ok is False  # the agent did not run, so no folder was created
    (folder / "handiwork_reports").mkdir()
    assert mac.check(t, "http://127.0.0.1:18431", "r1")[0] is True
    mac.do_steps(t.drift_undo, ctx)
    mac.do_steps(t.undo["steps"], ctx)
    assert not folder.exists()
    flat = [" ".join(c) for c in rec.cmds]
    assert any(c.startswith("open -a Finder ") and c.endswith("tmp/finder_task") for c in flat)
    assert any("set size of front window to {640, 460}" in c for c in flat)
    assert any("set size of front window to {1000, 700}" in c for c in flat)
    assert all(c.split()[0] in ("open", "osascript") for c in flat)


def test_calendar_undo_restores_captured_view(tasks):
    t = next(t for t in tasks if t.id == "native_calendar_month_view")
    rec = Recorder({'"By Week" of menu': "✓", "(name of processes)": "false"})
    mac = MacOS(run=rec)
    ctx = {"run_id": "r"}
    ctx.update(mac.capture(t, early=True))
    ctx.update(mac.capture(t, early=False))
    assert ctx == {"run_id": "r", "was_running": False, "previous_view": "By Week"}
    mac.do_steps(t.undo["steps"], ctx)
    flat = [" ".join(c) for c in rec.cmds]
    assert any('click menu item "By Week" of menu "View"' in c for c in flat)
    assert any('tell application "Calendar" to quit' in c for c in flat)
