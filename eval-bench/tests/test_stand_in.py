"""The stand-in user presses Space only for the confirmations a task's prompt asks for."""

import time

import pytest
import yaml

from harness.stand_in import StandIn, expected, parse_awaiting
from harness.tasks import load_tasks, validate_raw

TASKS = {task.id: task for task in load_tasks()}

RETURN_LINE = (
    "[handiwork info] plan awaiting Space id=p1: s4 hotkey key=Return 'hotkey' at '', "
    "focus [pid 5 window 'DevTools' AXTextArea 'Console prompt']"
)
REPLACE_LINE = "[handiwork info] plan awaiting Space id=p2: s6 click 'Replace' marked by the core"
TWO_STEPS = (
    "[handiwork info] plan awaiting Space id=p3: s2 click 'Replace' marked by the core; "
    "s3 click 'Delete draft' marked by the core"
)


def test_parse_names_each_step_that_needs_space():
    assert parse_awaiting(RETURN_LINE) == (
        "p1",
        [{"step": "s4", "action": "hotkey", "key": "Return", "mods": None, "label": "hotkey"}],
    )
    plan, steps = parse_awaiting(TWO_STEPS)
    assert plan == "p3" and [s["label"] for s in steps] == ["Replace", "Delete draft"]
    assert parse_awaiting("[handiwork info] plan awaiting Space id=p4: autopilot is off") == ("p4", [])
    assert parse_awaiting("[handiwork info] plan preview id=p5 steps=1") is None


def test_only_expected_confirmations_are_given():
    _, ret = parse_awaiting(RETURN_LINE)
    _, replace = parse_awaiting(REPLACE_LINE)
    _, both = parse_awaiting(TWO_STEPS)
    assert expected(ret, [{"key": "Return"}]) and not expected(ret, [{"label": "Replace"}])
    assert expected(replace, [{"label": "Replace"}]) and not expected(replace, [{"key": "Return"}])
    assert not expected(both, [{"label": "Replace"}])  # every step must be one the prompt asked for
    assert not expected([], [{"key": "Return"}])  # autopilot off: never
    # The daemon sends "enter" as Return (same key code), so the declaration covers both names.
    _, enter = parse_awaiting(RETURN_LINE.replace("key=Return", "key=enter"))
    assert expected(enter, [{"key": "Return"}]) and not expected(enter, [{"key": "Tab"}])


def test_watcher_reads_new_log_lines_and_presses_once_per_plan(tmp_path):
    log = tmp_path / "daemon.log"
    log.write_text(REPLACE_LINE + "\n")  # an old line from an earlier run is ignored
    presses = []
    stand_in = StandIn(log, press=lambda: presses.append(time.monotonic()), poll_s=0.01)
    with stand_in.watch([{"label": "Replace"}]) as watch:
        with log.open("a") as f:
            f.write(REPLACE_LINE.replace("p2", "p9") + "\n")
            f.write(REPLACE_LINE.replace("p2", "p9") + "\n")  # the same plan again
            f.write(TWO_STEPS + "\n")
            f.flush()
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline and not (watch.presses and watch.declined):
            time.sleep(0.02)
    assert watch.presses == 1 and len(presses) == 1
    assert watch.declined and "Delete draft" in watch.declined[0]


def test_tasks_declare_only_what_their_prompt_asks_for():
    assert TASKS["dense_devtools_console_probe"].stand_in_confirms == [{"key": "Return"}]
    textedit = TASKS["native_textedit_save_plain"]
    assert textedit.stand_in_confirms == [{"label": "Replace"}] and "Replace" in textedit.prompt
    vscode = TASKS["dense_vscode_edit_json"]
    # The find widget's Replace All too (fix40-check-2: the file has one "west").
    assert vscode.stand_in_confirms == [
        {"label": "Replace"}, {"label": "Replace All"}, {"label": "Replace All (⌘Enter)"}
    ] and "replace" in vscode.prompt
    # TextEdit's Find & Replace bar: the Replace button and the Replace text field (labels match exactly).
    replace_word = TASKS["native_textedit_replace_word"]
    assert replace_word.stand_in_confirms == [{"label": "Replace"}, {"label": "Replace text field"}]
    assert "replace" in replace_word.prompt
    assert all(not t.stand_in_confirms for t in TASKS.values() if t.id not in {
        "dense_devtools_console_probe", "native_textedit_save_plain", "dense_vscode_edit_json",
        "native_textedit_replace_word"})
    raw = yaml.safe_load(textedit.path.read_text())
    for bad in ([], [{"key": "Return", "label": "Replace"}], [{"text": "Replace"}], [{"label": "OK"}]):
        raw["stand_in_confirms"] = bad
        assert validate_raw(raw, "native_textedit_save_plain"), bad


def test_stand_in_needs_a_vm_and_the_daemon_log():
    import runner

    with pytest.raises(SystemExit):
        runner.parse_args(["--mode", "real", "--stand-in-confirm", "--daemon-log", "d.log"])
    with pytest.raises(SystemExit):
        runner.parse_args(["--mode", "real", "--vm", "--stand-in-confirm"])
    args = runner.parse_args(["--mode", "real", "--vm", "--stand-in-confirm", "--daemon-log", "d.log"])
    assert runner.Runner(args, []).stand_in is not None
