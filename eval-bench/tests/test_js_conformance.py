"""The page's JavaScript model (static/sandbox.js) and the Python model behave identically.

Runs the same operations through both and compares state, focus, popup status and beacons.
Skipped when `node` is not installed.
"""

from __future__ import annotations

import json
import shutil
import subprocess

import pytest

from drift_sandboxes.model import (
    DRIFT_TYPES,
    SANDBOX_NAMES,
    SANDBOX_ROOT,
    SandboxModel,
    load_spec,
    resolve_view,
    task_steps,
)

NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(NODE is None, reason="node is not installed")

JS_DRIVER = r"""
const api = require(process.argv[process.argv.length - 1]);
const input = JSON.parse(require('fs').readFileSync(0, 'utf8'));
const out = [];
for (const c of input.cases) {
  const m = new api.HandiworkModel(c.view);
  const results = [];
  for (const op of c.ops) {
    if (op[0] === 'click') results.push(m.clickKey(op[1]));
    else if (op[0] === 'at') results.push(m.clickAt(op[1], op[2]));
    else if (op[0] === 'type') results.push(m.typeText(op[1]));
    else if (op[0] === 'key') results.push(m.pressKey(op[1], op[2]));
    else if (op[0] === 'set') { m.setText(op[1], op[2]); results.push(null); }
  }
  out.push({state: m.state, focus: m.focus, popup: m.popupStatus, beacons: m.beacons, results,
            layout: m.layout()});
}
process.stdout.write(JSON.stringify(out));
"""


def _python(view: dict, ops: list) -> dict:
    m = SandboxModel(view)
    results = []
    for op in ops:
        if op[0] == "click":
            results.append(m.click_key(op[1]))
        elif op[0] == "at":
            results.append(m.click_at(op[1], op[2]))
        elif op[0] == "type":
            results.append(m.type_text(op[1]))
        elif op[0] == "key":
            results.append(m.press_key(op[1], op[2]))
        elif op[0] == "set":
            m.set_text(op[1], op[2])
            results.append(None)
    return {
        "state": m.state,
        "focus": m.focus,
        "popup": m.popup_status,
        "beacons": m.beacons,
        "results": results,
        "layout": m.layout(),
    }


def _ops(spec: dict, view: dict) -> list[list]:
    """The scripted solution, popup dismissals, plus misclicks, keyboard use and coordinate clicks."""
    ops: list[list] = []
    popup = view["popup"]
    dismiss = popup["buttons"][0]["key"] if popup else None
    for s in task_steps(spec):
        if dismiss:
            ops.append(["click", dismiss])
        ops.append(["click", s["target"]] if s["action"] == "click" else ["type", s["text"]])
    if dismiss:
        ops.append(["click", dismiss])
    ops += [
        ["key", "tab", []],
        ["key", "tab", ["shift"]],
        ["key", "return", []],
        ["type", "zz"],
        ["key", "a", ["cmd"]],
        ["key", "delete", []],
        ["at", 5, 5],
        ["at", 600, 400],
    ]
    for e in view["elements"]:
        x, y = e["frame"]["x"] + 3, e["frame"]["y"] + 3
        ops.append(["at", x, y])
    return ops


def test_js_and_python_models_agree():
    cases = []
    for name in SANDBOX_NAMES:
        spec = load_spec(name)
        for drift in DRIFT_TYPES:
            view = resolve_view(spec, drift)
            cases.append({"view": view, "ops": _ops(spec, view)})
            # a deliberately wrong order: type before focusing, click a hidden element, dismiss twice
            wrong = [["type", "early"], ["click", spec["steps"][-1]["target"]], ["click", "no-such-key"]]
            if view["popup"]:
                wrong += [["click", view["popup"]["buttons"][-1]["key"]]] * 2
            cases.append({"view": view, "ops": wrong + _ops(spec, view)[::-1]})
    proc = subprocess.run(
        [NODE, "-e", JS_DRIVER, str(SANDBOX_ROOT / "static" / "sandbox.js")],
        input=json.dumps({"cases": cases}),
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert proc.returncode == 0, proc.stderr
    js = json.loads(proc.stdout)
    assert len(js) == len(cases)
    for case, got in zip(cases, js, strict=True):
        want = _python(case["view"], case["ops"])
        label = f"{case['view']['sandbox']}/{case['view']['drift']}"
        assert got == json.loads(json.dumps(want)), label


def test_stage_scales_to_fit_the_viewport():
    """The integrator's case: Chrome at 125 % zoom in a 1512 x 949 pt window shows 1165 x 721 CSS px.
    The 1200 x 800 stage must shrink to fit (never grow), so no control falls below the fold."""
    script = (
        "const api = require(process.argv[process.argv.length - 1]);"
        "process.stdout.write(JSON.stringify(["
        "api.fitScale(1165, 721, 1200, 800), api.fitScale(1920, 1080, 1200, 800),"
        "api.fitScale(1200, 800, 1200, 800),"
        "api.fitScale(600, 2000, 1200, 800)]));"
    )
    proc = subprocess.run(
        [NODE, "-e", script, str(SANDBOX_ROOT / "static" / "sandbox.js")],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert proc.returncode == 0, proc.stderr
    tight, roomy, exact, narrow = json.loads(proc.stdout)
    assert tight == 0.901 and 1200 * tight <= 1165 and 800 * tight <= 721
    assert roomy == 1 and exact == 1 and narrow == 0.5
